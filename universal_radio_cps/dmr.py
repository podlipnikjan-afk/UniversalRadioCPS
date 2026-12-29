"""DMR postaje brez uradnih CPS: vgrajeni dmrconf (qdmr) za branje, zapis in datoteke.

Kodni načrt (codeplug) je YAML v formatu qdmr. Urejamo ga z ruamel.yaml, da ostanejo vsa polja,
ki jih aplikacija ne prikazuje, nespremenjena.
"""
import io
import logging
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from . import anytone_rdt, paths

LOG = logging.getLogger(__name__)

# ključ dmrconf -> (ime za uporabnika, USB VID:PID ali None za programski kabel, potrebuje --device)
RADIOS = {
    "dm1701": ("Baofeng DM-1701 (tovarniški firmware)", "0483:df11", False),
    "openuv380": ("Baofeng DM-1701 z OpenGD77", "1fc9:0094", True),
    "d878uv2": ("Anytone AT-D878UVII", "28e9:018a", True),
    "d168uv": ("Anytone AT-D168UV", "28e9:018a", True),
    "dm32uv": ("Baofeng DM-32UV", None, True),
    "opengd77": ("Radioddity GD-77 z OpenGD77", "1fc9:0094", True),
    "d878uv": ("Anytone AT-D878UV", "28e9:018a", True),
    "d578uv2": ("Anytone AT-D578UVII", "28e9:018a", True),
    "rt84": ("Retevis RT84", "0483:df11", False),
    "md-uv380": ("TyT MD-UV380", "0483:df11", False),
    "gd77": ("Radioddity GD-77", "15a2:0073", False),
}
# Frekvenčna območja (MHz), ki jih postaja sprejme v kodnem načrtu (qdmr limits).
BANDS = {key: ((136.0, 174.0), (400.0, 480.0)) for key in RADIOS}


def in_band(radio: str, mhz: float) -> bool:
    return any(low <= mhz <= high for low, high in BANDS.get(radio, ((0, 10_000),)))


# Anytone ima dve različici USB krmilnika
ANYTONE_IDS = {"28e9:018a", "2e3c:5740"}
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_YAML_SUFFIX = ".yaml"


class DMRError(RuntimeError):
    pass


class DMRProcessError(DMRError):
    def __init__(self, message, returncode):
        self.returncode = returncode
        super().__init__(message)


class DFUCleanupError(DMRError):
    """dmrconf failed while leaving DFU after an operation."""


def dmrconf_exe() -> Path:
    here = Path(__file__).resolve().parent
    for candidate in (here / "dmrconf" / "dmrconf.exe",
                      here.parent / "vendor" / "dmrconf" / "dmrconf.exe"):
        if candidate.is_file():
            return candidate
    raise DMRError("Vgrajeni DMR program (dmrconf) manjka. Namesti združljiv DMR pomočnik.")


def _friendly(stderr: str) -> str:
    text = _ANSI.sub("", stderr)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = [line.split(": ", 1)[-1] for line in lines if line.startswith("ERROR")]
    detail = errors[-1] if errors else (lines[-1] if lines else "neznana napaka")
    if "No matching USB devices" in text or "Cannot detect radio" in text:
        return "Postaje ne najdem. Preveri kabel, prižgi postajo in poskusi znova."
    if "Cannot open" in text and "device" in text.lower():
        return f"Kabla ni mogoče odpreti (morda ga uporablja drug program). {detail}"
    if re.search(r"out[ -]of[ -]band", text, re.I):
        return ("Frekvenca je zunaj dovoljenega ali podprtega območja. "
                "Preveri model, RX/TX in dovoljenje za oddajanje. " + detail)
    return detail


def _reported_errors(stderr: str) -> list[str]:
    return [line.strip() for line in _ANSI.sub("", stderr).splitlines()
            if re.search(r"\b(ERROR|FAIL(?:ED|URE)?|CANNOT|COULD NOT)\b", line, re.I)]


def _only_dfu_cleanup_error(stderr: str) -> bool:
    errors = _reported_errors(stderr)
    if len(errors) != 2 or any("dfu_libusb.cc" not in line.casefold() for line in errors):
        return False
    write_error = re.search(r"\bCannot write to device:\s*\S.*$", errors[0], re.I)
    leave_error = re.search(r"\bCannot leave DFU mode\.?$", errors[1], re.I)
    return bool(write_error and leave_error)


def run(args, timeout=600, progress=None) -> subprocess.CompletedProcess:
    """Požene dmrconf brez okna konzole. Ob napaki sproži DMRError z berljivim sporočilom."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    exe = dmrconf_exe()
    LOG.info("dmrconf operation=%s timeout=%ss", args[0] if args else "none", timeout)
    process = subprocess.Popen([str(exe), *map(str, args)], cwd=str(exe.parent), stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, creationflags=flags, text=True,
                               encoding="utf-8", errors="replace")
    started = time.monotonic()
    while True:
        remaining = max(0, timeout - (time.monotonic() - started))
        try:
            stdout, stderr = process.communicate(timeout=min(0.25, remaining) if progress else remaining)
            break
        except subprocess.TimeoutExpired as error:
            elapsed = time.monotonic() - started
            if elapsed >= timeout:
                process.kill()
                process.communicate()
                LOG.warning("dmrconf operation=%s timeout after %.2fs", args[0] if args else "none", elapsed)
                raise DMRError("Postaja se ne odziva. Izklopi in vklopi jo ter poskusi znova.") from error
            if progress:
                progress(min(90, 5 + elapsed * 1.5))
    LOG.info("dmrconf rc=%s elapsed=%.2fs stdout_chars=%d stderr_chars=%d",
             process.returncode, time.monotonic() - started, len(stdout), len(stderr))
    result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
    clean_stderr = _ANSI.sub("", stderr)
    # An abnormal process exit takes precedence over a familiar cleanup message.
    if process.returncode < 0 or process.returncode >= 128:
        raise DMRProcessError(f"dmrconf se je nepričakovano končal (0x{process.returncode & 0xFFFFFFFF:08X}). "
                              "Rezultat ni potrjen.", process.returncode)
    if "Cannot leave DFU mode" in clean_stderr:
        if _only_dfu_cleanup_error(clean_stderr):
            raise DFUCleanupError(_friendly(stderr))
        errors = _reported_errors(clean_stderr)
        if errors:
            raise DMRError("dmrconf je sporočil več napak: " + " | ".join(errors))
    if process.returncode != 0 or "ERROR in" in clean_stderr:
        message = _friendly(stderr)
        if not stderr.strip():
            message = f"dmrconf se je končal s kodo 0x{result.returncode & 0xFFFFFFFF:08X}."
        raise DMRProcessError(message, result.returncode)
    return result


def usb_devices() -> set[str]:
    """VID:PID vseh priklopljenih USB naprav (tudi DFU/HID brez COM vrat)."""
    if sys.platform != "win32":
        return set()
    flags = subprocess.CREATE_NO_WINDOW
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-PnpDevice -PresentOnly | Where-Object InstanceId -like 'USB\\VID_*' | "
             "ForEach-Object InstanceId"],
            capture_output=True, text=True, timeout=20, creationflags=flags)
        if result.returncode:
            LOG.warning("USB enumeration failed rc=%d", result.returncode)
            return set()
        out = result.stdout
    except (OSError, subprocess.TimeoutExpired):
        LOG.exception("USB enumeration failed")
        return set()
    found = set()
    for match in re.finditer(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", out, re.I):
        found.add(f"{match.group(1)}:{match.group(2)}".lower())
    LOG.debug("USB enumeration: %s", sorted(found))
    return found


def serial_port(radio: str, ports=None) -> str | None:
    """COM vrata postaje, ki se na USB predstavi kot serijska naprava (Anytone, OpenGD77).

    dmrconf jih na Windows brez --device ne najde zanesljivo. None, če postaja vrat ne potrebuje
    (DFU, programski kabel) ali ni priklopljena.
    """
    _label, usb, needs_device = RADIOS[radio]
    if not usb or not needs_device:
        return None
    if ports is None:
        from serial.tools import list_ports

        ports = list_ports.comports()
    ids = ANYTONE_IDS if usb in ANYTONE_IDS else {usb}
    for port in ports:
        if port.vid and f"{port.vid:04x}:{port.pid:04x}" in ids:
            LOG.info("Serial interface model=%s port=%s", radio, port.device)
            return port.device
    LOG.warning("Serial interface missing model=%s expected_usb=%s", radio, sorted(ids))
    return None


def likely_radios(devices=None) -> list[str]:
    """Ključi dmrconf za postaje, katerih USB je priklopljen."""
    devices = usb_devices() if devices is None else devices
    keys = []
    for key, (_label, usb, _device) in RADIOS.items():
        ids = ANYTONE_IDS if usb in ANYTONE_IDS else {usb}
        if usb and devices & ids:
            keys.append(key)
    return keys


def detect(device=None) -> str:
    args = ["detect"] + (["--device", device] if device else [])
    out = run(args, timeout=60).stdout
    match = re.search(r"Found:\s*(.+)", out)
    if not match:
        raise DMRError("Postaja ni bila prepoznana.")
    return match.group(1).strip()


DM1701_USB = {"0483:df11": ("dm1701", "Baofeng DM-1701"),
             "1fc9:0094": ("openuv380", "Open MD-UV380")}


def identify_dm1701(devices):
    interfaces = devices & DM1701_USB.keys()
    LOG.info("DM1701 identification candidates=%s", sorted(interfaces))
    if not interfaces:
        if "0000:0002" in devices:
            raise DMRError(
                "Windows zaznava neprepoznan USB vmesnik (0000:0002), "
                "vendar identiteta DM-1701 ni potrjena. To je lahko tudi druga naprava. "
                "Preveri Upravitelja naprav in podatkovni kabel. Zapis ni bil začet."
            )
        raise DMRError(
            "Windows ne zazna podprtega USB vmesnika DM-1701. "
            "Preveri povezavo in Upravitelja naprav. Zapis ni bil začet."
        )
    if len(interfaces) != 1:
        raise DMRError("Zaznanih je več možnih vmesnikov DM-1701. "
                       "Priklopljena mora biti samo ena postaja. Zapis ni bil začet.")
    interface, = interfaces
    key, expected = DM1701_USB[interface]
    port = serial_port(key)
    if key == "openuv380" and not port:
        raise DMRError("Windows še ni dodelil vrat COM za OpenGD77. Znova priklopi kabel.")
    detected = detect(port).strip().casefold()
    confirmed = (("dm-1701" in detected or "dm1701" in detected)
                 if key == "dm1701" else
                 ("open" in detected and ("md-uv380" in detected or "gd77" in detected)))
    LOG.info("DM1701 protocol confirmation model=%s confirmed=%s", key, confirmed)
    if not confirmed:
        raise DMRError("Priklopljena naprava se ni predstavila kot DM-1701 ali združljiva postaja OpenGD77.")
    return key, port


def backup_dir() -> Path:
    folder = paths.backup_dir() / "DMR"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _stamp(radio: str, label: str) -> Path:
    name = re.sub(r"[^\w.-]+", "_", f"{radio}_{label}_{datetime.now():%Y%m%d-%H%M%S.%f}")
    return backup_dir() / (name + _YAML_SUFFIX)


def _radio_args(radio: str, device: str | None):
    args = ["--radio", radio]
    if device:
        args += ["--device", device]
    return args


def read_radio(radio: str, device: str | None = None, label="prebrano", progress=None,
               cleanup_warning=None, *, timeout=900) -> Path:
    """Prebere postajo v YAML in ga shrani med varnostne kopije. Vrne pot do kopije."""
    target = _stamp(radio, label)
    try:
        run(["read", "--yaml", *_radio_args(radio, device), target], timeout=timeout, progress=progress)
    except DFUCleanupError as error:
        if radio != "dm1701" or cleanup_warning is None:
            raise DMRError(
                f"dmrconf ni mogel zapustiti načina DFU. Branje ni potrjeno; postajo izklopi in jo znova prižgi. "
                f"Če je nastala nepreverjena datoteka, je tukaj: {target}. Podrobnosti: {error}"
            ) from error
        try:
            if not target.is_file() or target.stat().st_size < 50:
                raise DMRError("Datoteke z branjem ni ali je premajhna.")
            if not isinstance(Codeplug(target).data, dict):
                raise DMRError("Datoteka ni veljaven kodni načrt.")
            verify(target, radio)
        except (DMRError, OSError, YAMLError, ValueError) as validation_error:
            raise DMRError(
                f"dmrconf ni mogel zapustiti načina DFU, kopije pa ni bilo mogoče potrditi. "
                f"Postajo izklopi in jo znova prižgi. Datoteka je ohranjena tukaj: {target}. "
                f"Podrobnosti preverjanja: {validation_error}"
            ) from error
        cleanup_warning(
            f"Kopija je lokalno preverjena: {target}\n\n"
            "dmrconf je pri zapiranju sporočil »Cannot leave DFU mode«. Postaja lahko ostane v načinu DFU. "
            "Ne zapisuj vanjo; izklopi jo in jo nato prižgi običajno."
        )
        return target
    except DMRError as error:
        if target.is_file():
            raise DMRError(f"{error} Datoteka ni potrjena in je ohranjena tukaj: {target}.") from error
        raise
    if not target.is_file() or target.stat().st_size < 50:
        raise DMRError("Branje postaje ni dalo podatkov.")
    try:
        if not isinstance(Codeplug(target).data, dict):
            raise DMRError("Datoteka ni veljaven kodni načrt.")
        verify(target, radio)
    except (DMRError, OSError, YAMLError, ValueError) as error:
        raise DMRError(f"Kopija ni potrjena. Ohranjena je tukaj: {target}. Podrobnosti: {error}") from error
    return target


def decode_file(path: Path, radio: str) -> Path:
    """Odpre datoteko uradnega CPS (.rdt) ali binarni kodni načrt (.dfu) in vrne YAML kopijo."""
    path = Path(path)
    target = _stamp(radio, path.stem)
    if path.suffix.casefold() == ".rdt":
        with path.open("rb") as stream:
            anytone = anytone_rdt.model(stream.read(17))
        if anytone:
            if radio != anytone:
                raise DMRError(f"Datoteka RDT pripada modelu {RADIOS[anytone][0]}.")
            data = anytone_rdt.load(path)
            with tempfile.TemporaryDirectory(dir=target.parent) as temp:
                stage = Path(temp) / "uvoz.yaml"
                with stage.open("w", encoding="utf-8") as stream:
                    _yaml().dump(data, stream)
                stage.replace(target)
            return target
    manufacturer = path.suffix.lower() in (".rdt", ".data", ".dat")
    run(["decode", *(["-m"] if manufacturer else []), "--radio", radio, path, target], timeout=120)
    if not target.is_file():
        raise DMRError("Datoteke ni bilo mogoče prebrati.")
    return target


def verify(codeplug: Path, radio: str):
    run(["verify", "--radio", radio, codeplug], timeout=120)
    if radio == "openuv380":
        _verify_roundtrip(codeplug, radio)


def _verify_roundtrip(codeplug: Path, radio: str):
    """Zavrne načrt, ki se pri pretvorbi za OpenGD77 ne ohrani v celoti."""
    source = Codeplug(codeplug)
    with tempfile.TemporaryDirectory() as folder:
        binary = Path(folder) / "preveri.dfu"
        decoded = Path(folder) / "preveri.yaml"
        run(["encode", "--radio", radio, codeplug, binary], timeout=120)
        run(["decode", "--radio", radio, binary, decoded], timeout=120)
        target = Codeplug(decoded)
        expected = [_write_channel_values(channel) for channel in source.channels()]
        if expected != [_write_channel_values(channel) for channel in target.channels()]:
            raise DMRError("Pri pretvorbi za OpenGD77 se spremenijo nastavitve kanalov.")
        for name in ("contacts", "zones", "groupLists", "radioIDs"):
            if len(source.section(name)) != len(target.section(name)):
                raise DMRError(f"Pri pretvorbi za OpenGD77 se izgubijo vnosi ({name}).")
        differing = readback_differences(source.data, target.data)
        if differing:
            raise DMRError("Pri pretvorbi za OpenGD77 ni mogoče potrditi vseh nastavitev. "
                           "Različni razdelki: " + ", ".join(differing))


def export_receive_only(plug, target: Path, radio: str):
    """Prepare a separate, verified receive-only codeplug; never touch USB.

    Do not silently modify the editor, original backup, or transmitting settings.
    The encoded file must decode with every channel still receive-only.
    """
    import copy

    target = Path(target)
    if radio != "dm1701" or target.suffix.casefold() != ".dfu":
        raise DMRError("Izvoz je namenjen tovarniškemu DM-1701 (.dfu).")
    if target.resolve() == Path(plug.path).resolve():
        raise DMRError("Izvirne varnostne kopije ni dovoljeno prepisati.")
    prepared = copy.deepcopy(plug)
    channels = prepared.channels()
    if not channels or any(kind not in ("fm", "dmr") or not isinstance(body, dict)
                           for kind, body in channels):
        raise DMRError("Kodni načrt nima potrjenih kanalov.")
    for _, body in channels:
        body["rxOnly"] = True
    expected = [(kind, str(body.get("name", "")), mhz_value(body.get("rxFrequency")))
                for kind, body in channels]
    if any(frequency is None for _, _, frequency in expected):
        raise DMRError("Neveljavna sprejemna frekvenca.")
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        folder = Path(folder)
        source = prepared.save(folder / "sprejem.yaml")
        binary = folder / "sprejem.dfu"
        roundtrip = folder / "prebrano.yaml"
        verify(source, radio)
        run(["encode", "--radio", radio, source, binary], timeout=120)
        if not binary.is_file() or binary.stat().st_size < 50:
            raise DMRError("Binarnega kodnega načrta ni bilo mogoče pripraviti.")
        run(["decode", "--radio", radio, binary, roundtrip], timeout=120)
        verify(roundtrip, radio)
        actual = Codeplug(roundtrip).channels()
        if ([(kind, str(body.get("name", "")), mhz_value(body.get("rxFrequency")))
             for kind, body in actual] != expected
                or any(body.get("rxOnly") is not True for _, body in actual)):
            raise DMRError("Preverjanje sprejemnega kodnega načrta ni uspelo. Izvoz ni bil shranjen.")
        binary.replace(target)
    return {"path": str(target), "channels": len(expected)}


def _diagnostic_yaml_equal(left, right):
    """Compare decoded YAML values without mistaking tagged scalar identity for data."""
    from collections.abc import Mapping
    from ruamel.yaml.comments import TaggedScalar

    if isinstance(left, TaggedScalar) or isinstance(right, TaggedScalar):
        return (isinstance(left, TaggedScalar) and isinstance(right, TaggedScalar)
                and str(left.tag) == str(right.tag)
                and _diagnostic_yaml_equal(left.value, right.value))
    if isinstance(left, Mapping) or isinstance(right, Mapping):
        return (isinstance(left, Mapping) and isinstance(right, Mapping)
                and left.keys() == right.keys()
                and all(_diagnostic_yaml_equal(left[k], right[k]) for k in left))
    if isinstance(left, (list, tuple)) or isinstance(right, (list, tuple)):
        return (isinstance(left, (list, tuple)) and isinstance(right, (list, tuple))
                and len(left) == len(right)
                and all(_diagnostic_yaml_equal(a, b) for a, b in zip(left, right)))
    return left == right


def audio_diagnostic(data):
    """Report available audio metadata, not measured RF or audio performance."""
    settings = data.get("settings")
    settings = settings if isinstance(settings, dict) else {}
    audio = settings.get("audio")
    audio = audio if isinstance(audio, dict) else {}
    fields = (("micGain", "Splošni mikrofon"),
              ("fmMicGain", "FM mikrofon"),
              ("squelch", "Zapora šuma"),
              ("maxSpeakerVolume", "Omejitev zvočnika"))
    messages = []
    for key, label in fields:
        value = audio.get(key)
        if value is None or str(value).strip().lower() in {"", "none", "null", "!default"}:
            messages.append(f"{label}: ni izrecnega podatka")
        else:
            messages.append(f"{label}: podatek prisoten")
    return " · ".join(messages)


def diagnostic_yaml_differences(expected, actual):
    """Read-only diagnostic; never used to authorize a transfer."""
    keys = set(expected) | set(actual)
    return sorted(str(key) for key in keys
                  if key not in expected or key not in actual
                  or not _diagnostic_yaml_equal(expected[key], actual[key]))


def readback_differences(expected, actual):
    """Read-only comparison of all decoded codeplug sections.

    Version describes the YAML exporter, not a radio setting. Differences
    may also be caused by codec normalization; never infer RF authorization.
    """
    keys = (set(expected) | set(actual)) - {"version"}
    return sorted(str(key) for key in keys
                  if key not in expected or key not in actual
                  or not _same_yaml_snapshot(expected[key], actual[key]))


def _same_yaml_snapshot(left, right):
    """Exact round-trip YAML representation, including tags and scalar types."""
    a, b = io.StringIO(), io.StringIO()
    _yaml().dump(left, a)
    _yaml().dump(right, b)
    return a.getvalue() == b.getvalue()


def _opengd77_tx_scope(plug):
    """Conservative local policy for OpenGD77 writes; never infer a licence."""
    channels = plug.data.get("channels")
    if not isinstance(channels, list):
        return False
    for item in channels:
        if not isinstance(item, dict) or len(item) != 1:
            return False
        kind, body = next(iter(item.items()))
        if kind not in ("fm", "dmr") or not isinstance(body, dict):
            return False
        if body.get("rxOnly") is True:
            continue
        if body.get("rxOnly") is not False:
            return False
        tx = mhz_value(body.get("txFrequency"))
        if tx is None or not (144 <= tx <= 146 or 430 <= tx <= 440):
            return False
    return True


def write_radio(codeplug: Path, radio: str, device: str | None = None, progress=None, preview=None, *,
                capture=None) -> dict:
    """Preveri kopijo pred zapisom in kanale po ponovnem branju."""
    desired = Codeplug(codeplug)
    if radio == "openuv380" and not _opengd77_tx_scope(desired):
        raise DMRError("Zapis ni bil začet: zahtevana konfiguracija vsebuje oddajne nastavitve "
                       "zunaj podprtega radioamaterskega območja ali nejasne podatke. "
                       "Dovoljenje za oddajanje mora potrditi pooblaščena oseba.")
    LOG.info("DMR write stage=verify-request radio=%s", radio)
    verify(codeplug, radio)
    expected = [_write_channel_values(channel) for channel in desired.channels()]
    if capture is None:
        def capture(label, progress=None):
            return read_radio(radio, device, label, progress=progress)
    LOG.info("DMR write stage=backup radio=%s", radio)
    before = capture("pred-zapisom", progress=lambda v: progress and progress(v * 0.29))
    original = Codeplug(before)
    LOG.info("DMR write stage=verify-backup radio=%s", radio)
    verify(before, radio)
    if radio == "openuv380" and not _opengd77_tx_scope(original):
        raise DMRError("Zapis ni bil začet: varne samodejne vrnitve trenutne kopije "
                       f"ni mogoče potrditi. Ohrani kopijo {before} in se obrni na serviserja.")
    same_preview = preview is None
    if preview is not None:
        # Preserve tags and scalar types instead of Python object identity.
        same_preview = (_same_yaml_snapshot(original.data, preview)
                        if radio == "openuv380" else original.data == preview)
    if not same_preview:
        differing = diagnostic_yaml_differences(preview, original.data)
        sections = ", ".join(differing) or "brez vsebinske razlike; stroga primerjava YAML ni uspela"
        LOG.warning("DMR write blocked: preview differs from backup radio=%s sections=%s", radio, sections)
        raise DMRError(
            "Postaja se je po prikazu razlik spremenila. Ponovi pregled razlik pred zapisom. "
            f"Različni razdelki: {sections}. "
            f"Zapis ni bil začet. Nova kopija: {before}."
        )
    stage = "zapis"
    try:
        LOG.info("DMR write stage=transfer radio=%s", radio)
        run(["write", "--yaml", *_radio_args(radio, device), codeplug], timeout=900,
            progress=lambda v: progress and progress(30 + v * 0.4))
        stage = "ponovno branje"
        LOG.info("DMR write stage=readback radio=%s", radio)
        after = capture("po-zapisu", progress=lambda v: progress and progress(70 + v * 0.3))
        stage = "primerjava kanalov"
        LOG.info("DMR write stage=compare radio=%s", radio)
        actual = [_write_channel_values(channel) for channel in Codeplug(after).channels()]
        if expected != actual:
            raise DMRError("Po zapisu se kanali ne ujemajo.")
    except Exception as error:
        LOG.warning("DMR write failed stage=%s radio=%s", stage, radio, exc_info=True)
        if preview is None:
            raise DMRError(f"Stopnja: {stage}. {error} Kopija pred zapisom: {before}") from error
        try:
            run(["write", "--yaml", *_radio_args(radio, device), before], timeout=900,
                progress=lambda v: progress and progress(85 + v * 0.1))
            restored = capture("po-vrnitvi")
            restored_data = Codeplug(restored).data
            restored_ok = (_same_yaml_snapshot(restored_data, original.data)
                           if radio == "openuv380" else restored_data == original.data)
            if not restored_ok:
                raise DMRError("Ponovno prebrana vsebina se razlikuje od kopije.")
        except Exception as restore_error:
            raise DMRError(f"Zapis ni uspel. Vrnitve ni bilo mogoče potrditi. Ohrani kopijo {before}. "
                           f"Prvotna napaka ({stage}): {error}. Napaka pri vrnitvi: {restore_error}") from error
        raise DMRError(f"Zapis ni uspel. Prejšnja vsebina je vrnjena in preverjena. Stopnja: {stage}. Podrobnosti: {error}") from error
    # Channel equality alone misses settings, zones, contacts and scan lists.
    # A codec can normalize defaults. Report uncertainty without another write.
    differing = readback_differences(desired.data, Codeplug(after).data)
    if differing:
        raise DMRError(
            "Zapis izveden, popolne skladnosti kopije ni mogoče potrditi. "
            "Različni razdelki: " + ", ".join(differing)
            + f". Kopija pred zapisom: {before}. Ponovno branje: {after}. "
            "Možna je normalizacija pri pretvorbi. Samodejnega ponovnega zapisa ni."
        )
    return {"backup": str(before), "readback": str(after), "channels": len(actual)}


# ------------------------------------------------------------------ YAML kodni načrt

def _yaml():
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    return yaml


class Codeplug:
    """Kodni načrt qdmr: kanali, cone, kontakti, skupine, ID postaje."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = _yaml().load(self.path.read_text(encoding="utf-8"))
        self.dirty = False

    def section(self, name):
        if self.data.get(name) is None:
            self.data[name] = []
        return self.data[name]

    def channels(self):
        """[(vrsta 'fm'/'dmr', slovar polj)]"""
        return [next(iter(item.items())) for item in self.section("channels")]

    def contacts(self):
        return [next(iter(item.items())) for item in self.section("contacts")]

    def zones(self):
        return list(self.section("zones"))

    def add_display_zone(self, name, upper, lower):
        """Create an ordered two-channel zone for the DM-1701 display."""
        name = name.strip()
        if not name or len(name) > 16:
            raise ValueError("Ime cone mora imeti od 1 do 16 znakov.")
        if any(str(zone.get("name", "")).casefold() == name.casefold() for zone in self.zones()):
            raise ValueError("Cona s tem imenom že obstaja.")
        fm_ids = {str(body["id"]) for kind, body in self.channels() if kind == "fm"}
        if upper == lower or not {upper, lower} <= fm_ids:
            raise ValueError("Izberi dva različna analogna FM kanala.")
        zone = {"id": self.new_id("zone"), "name": name, "A": [upper, lower], "B": [upper, lower]}
        self.section("zones").append(zone)
        self.dirty = True
        return zone

    def group_lists(self):
        return list(self.section("groupLists"))

    def radio_ids(self):
        return [next(iter(item.items()))[1] for item in self.section("radioIDs")]

    def names(self, section):
        """id -> ime za kanale, kontakte, skupine."""
        out = {}
        for item in self.section(section):
            body = next(iter(item.values())) if section in ("channels", "contacts", "radioIDs") else item
            out[str(body.get("id"))] = str(body.get("name", ""))
        return out

    def new_id(self, prefix):
        used = set()
        for name in ("channels", "contacts", "groupLists", "zones", "radioIDs", "scanLists"):
            used |= set(self.names(name)) if name in ("channels", "contacts", "radioIDs") else {
                str(item.get("id")) for item in self.section(name)}
        n = 1
        while f"{prefix}{n}" in used:
            n += 1
        return f"{prefix}{n}"

    def save(self, path: Path | None = None) -> Path:
        target = Path(path) if path else self.path
        buffer = io.StringIO()
        _yaml().dump(self.data, buffer)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(buffer.getvalue(), encoding="utf-8")
        tmp.replace(target)
        self.path = target
        self.dirty = False
        return target


def mhz_value(text) -> float | None:
    match = re.fullmatch(r"\s*([0-9]+(?:[.,][0-9]+)?)\s*(MHz|kHz|Hz)?\s*", str(text or ""), re.I)
    if not match:
        return None
    value = float(match.group(1).replace(",", "."))
    unit = (match.group(2) or "MHz").lower()
    return value / 1000 if unit == "khz" else value / 1_000_000 if unit == "hz" else value


def mhz_text(value: float) -> str:
    return f"{value:.5f}".rstrip("0").rstrip(".") + " MHz"


def tone_text(tone) -> str:
    """{ctcss: 88.5 Hz} -> »88.5«, {dcs: 23} -> »D023N«, {dcs: -23} -> »D023I«."""
    if not tone:
        return ""
    if "ctcss" in tone:
        return str(tone["ctcss"]).replace(" Hz", "")
    if "dcs" in tone:
        code = int(tone["dcs"])
        return f"D{abs(code):03d}{'I' if code < 0 else 'N'}"
    return ""


def tone_parse(text: str):
    """Obratno od tone_text; prazno = brez tona."""
    text = (text or "").strip().upper().replace(",", ".")
    if not text or text in ("BREZ", "-"):
        return None
    match = re.fullmatch(r"D?(\d{1,3})([NIR])", text) or (re.fullmatch(r"D(\d{1,3})", text))
    if match:
        code = int(match.group(1))
        inverted = len(match.groups()) > 1 and match.group(2) in ("I", "R")
        return {"dcs": -code if inverted else code}
    try:
        value = float(text.replace("HZ", "").strip())
    except ValueError as error:
        raise ValueError("Ton vpiši kot 88.5 (CTCSS) ali D023N (DCS).") from error
    if not 60 <= value <= 260:
        raise ValueError("CTCSS ton mora biti med 60 in 260 Hz.")
    return {"ctcss": f"{value:g} Hz"}


def _write_channel_values(item) -> tuple:
    _, body = item
    return (*channel_summary(item), bool(body.get("rxOnly")),
            tone_text(body.get("rxTone")), tone_text(body.get("txTone")))


def channel_summary(item) -> tuple:
    kind, body = item
    return (kind, str(body.get("name", "")), mhz_value(body.get("rxFrequency")),
            mhz_value(body.get("txFrequency")), str(body.get("timeSlot", "")),
            str(body.get("colorCode", "")))
