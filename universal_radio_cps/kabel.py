"""Programski kabli: prepozna kabel brez gonilnika in ga namesti iz skladišča (brez spleta)."""
import csv
import json
import logging
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import paths, warehouse

LOG = logging.getLogger(__name__)

# VID -> (čip, mapa gonilnika v skladišču, datoteka INF)
CHIPS = {
    "067B": ("Prolific PL2303", "Gonilniki/Prolific-ser2pl-3.8.28", "ser2pl.inf"),
    "1A86": ("WCH CH340", "Gonilniki/CH341SER", "CH341SER.INF"),
}
DM1701_DFU = ("0483", "DF11")
ABBREE_USB = ("EFFF", "FFFF")
WINUSB = {
    DM1701_DFU: ("Baofeng DM-1701 (DFU)", "Baofeng DM-1701 DFU"),
    ABBREE_USB: ("Abbree 880", "Abbree PD880UV"),
}
USB_ID = re.compile(r"^USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})\\.+$", re.IGNORECASE)


def _powershell(script: str, timeout=30) -> str:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    result = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                            timeout=timeout, creationflags=flags, encoding="utf-8", errors="replace")
    if result.returncode:
        raise OSError(result.stderr.strip() or f"Pregled naprav je vrnil kodo {result.returncode}.")
    return result.stdout


def _devices(*, include_usb=False) -> list[dict]:
    if sys.platform != "win32":
        return []
    detailed = "^USB\\\\VID_(067B|1A86|0483|EFFF)&PID_"
    selection = "^USB\\\\VID_" if include_usb else detailed
    script = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $ErrorActionPreference = 'Stop'; "
              f"Get-PnpDevice -PresentOnly | Where-Object {{ $_.InstanceId -match '{selection}' }} "
              "| ForEach-Object { $dev = $_; "
              f"if ($dev.InstanceId -notmatch '{detailed}') {{ [pscustomobject]@{{id=$dev.InstanceId}}; return }}; "
              "$svc = Get-PnpDeviceProperty -InstanceId $dev.InstanceId -KeyName DEVPKEY_Device_Service -ErrorAction SilentlyContinue; "
              "$prob = Get-PnpDeviceProperty -InstanceId $dev.InstanceId -KeyName DEVPKEY_Device_ProblemCode -ErrorAction SilentlyContinue; "
              "$service = if ($null -ne $svc.Data) { [string]$svc.Data } else { [string]$dev.Service }; "
              "$problem = if ($null -ne $prob.Data) { [string]$prob.Data } else { [string]$dev.Problem }; "
              "[pscustomobject]@{id=$dev.InstanceId; problem=$problem; service=$service; status=[string]$dev.Status} "
              "} | ConvertTo-Json -Compress")
    raw = _powershell(script).strip()
    if not raw:
        LOG.debug("PnP scan: no matching devices")
        return []
    devices = json.loads(raw)
    devices = devices if isinstance(devices, list) else [devices]
    LOG.debug("PnP scan: %s", [
        {"usb": str(d.get("id", "")).split("\\")[1:2],
         "service": d.get("service"), "status": d.get("status"), "problem": d.get("problem")}
        for d in devices if "service" in d])
    return devices


def cables_without_driver(devices=None) -> list[dict]:
    """Priklopljeni kabli ali postaje, ki potrebujejo gonilnik."""
    try:
        if devices is None:
            devices = _devices()
    except (OSError, subprocess.TimeoutExpired):
        LOG.exception("PnP driver scan failed")
        return []
    out = []
    for item in devices:
        match = USB_ID.fullmatch(item["id"])
        if match is None:
            continue
        vid, pid = (value.upper() for value in match.groups())
        if vid in CHIPS and not _no_problem(item):
            out.append({**item, "chip": CHIPS[vid][0], "vid": vid})
        elif (vid, pid) in WINUSB and (vid, pid) != DM1701_DFU and _winusb_missing(item):
            out.append({**item, "chip": WINUSB[vid, pid][0], "vid": vid, "pid": pid})
    return out


def usb_inventory():
    """En seznam PnP za oznake USB in morebitne manjkajoče gonilnike."""
    devices = _devices(include_usb=True)
    ids = set()
    for item in devices:
        match = re.match(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", item["id"], re.IGNORECASE)
        if match:
            ids.add(":".join(match.groups()).lower())
    return cables_without_driver(devices), ids


def _no_problem(device):
    problem = str(device.get("problem", "")).strip().upper()
    return problem in ("0", "CM_PROB_NONE") or (
        not problem and str(device.get("status", "")).strip().upper() == "OK"
    )


def _winusb_ready(device):
    return str(device.get("service") or "").strip().casefold() == "winusb" and _no_problem(device)


def _winusb_missing(device):
    service = str(device.get("service") or "").strip().casefold()
    problem = str(device.get("problem", "")).strip().upper()
    # Do not offer reinstallation merely because a USB request failed or
    # because a PnP property could not be queried.
    if service == "winusb":
        return False
    return bool(service) or problem in ("28", "CM_PROB_FAILED_INSTALL")


def _winusb_device(vid, pid):
    label, _name = WINUSB[vid, pid]
    prefix = f"USB\\VID_{vid}&PID_{pid}\\"
    matches = [item for item in _devices() if item["id"].upper().startswith(prefix)]
    if len(matches) != 1:
        raise ValueError(f"Priklopljena mora biti samo ena postaja {label}.")
    return matches[0]


def dm1701_preflight(*, allow_stm_read=False):
    """Inspect PnP and competing applications before using the requested USB transport."""
    device = _winusb_device(*DM1701_DFU)
    if not _no_problem(device):
        raise ValueError(f"Windows poroča težavo USB: {device.get('problem')}.")
    service = str(device.get("service") or "").strip()
    LOG.info("DM1701 preflight service=%s problem=%s status=%s", service, device.get("problem"), device.get("status"))
    if sys.platform == "win32":
        try:
            result = subprocess.run(["tasklist.exe", "/FO", "CSV", "/NH"],
                                    capture_output=True, text=True, errors="replace",
                                    timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
                                    check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Ni mogoče preveriti, ali je drug CPS odprt.") from error
        conflicts = competing_radio_apps(result.stdout)
        LOG.info("DM1701 competing applications=%s", conflicts)
        if conflicts:
            raise ValueError("Zapri druge programe za postajo: " + ", ".join(conflicts)
                             + ". Gonilnik ostane nespremenjen.")
    if service.casefold() == "sttub30" and sys.platform == "win32":
        if allow_stm_read:
            return device
        from . import stm_bridge
        report = stm_bridge.probe()
        raise ValueError("STM x86 diagnostika:\n" + report +
                         "\nTa postopek zahteva WinUSB. Zapis ni bil začet.")
    if service.casefold() != "winusb":
        raise ValueError(f"USB je zaznan (gonilnik {service or 'neznan'}), "
                         "vendar vgrajeni USB adapter tega gonilnika še ne podpira. "
                         "Gonilnika ne bom zamenjal. Zapis ni bil začet.")
    return device


def competing_radio_apps(output):
    names = {"cps-dmr.exe", "opengd77cps.exe", "dmrconf.exe", "radio_tool.exe",
             "dfusedemo.exe", "dfu_file_mgr.exe", "dmr firmware download.exe",
             "dmr firmware download(user).exe", "dmr firmware download(boot).exe"}
    return sorted({row[0] for row in csv.reader(output.splitlines())
                   if row and row[0].strip().casefold() in names}, key=str.casefold)


def missing_winusb(vid, pid):
    device = _winusb_device(vid, pid)
    if _winusb_ready(device):
        return None
    if _winusb_missing(device):
        return {**device, "chip": WINUSB[vid, pid][0], "vid": vid, "pid": pid}
    raise RuntimeError("Stanja gonilnika ni mogoče zanesljivo potrditi. "
                       f"Storitev: {device.get('service') or 'neznana'}, "
                       f"težava: {device.get('problem') or 'neznana'}. "
                       "Preveri napravo v Upravitelju naprav; gonilnika ne bom nameščal znova.")


def driver_inf(vid: str) -> Path:
    _chip, folder, inf = CHIPS[vid.upper()]
    for root in (warehouse.LOCAL, warehouse.NAS):
        candidate = Path(root) / folder / inf
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    raise FileNotFoundError(f"Gonilnika za {CHIPS[vid.upper()][0]} ni v skladišču.")


def _elevated(executable, arguments):
    def literal(value):
        return "'" + str(value).replace("'", "''") + "'"

    command_line = subprocess.list2cmdline([str(arg) for arg in arguments])
    script = (f"$ErrorActionPreference = 'Stop'; $p = Start-Process -FilePath {literal(executable)} "
              f"-ArgumentList {literal(command_line)} -Verb RunAs -Wait -PassThru -WindowStyle Hidden; exit $p.ExitCode")
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                                timeout=300, creationflags=flags, errors="replace")
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Namestitev gonilnika je presegla časovno omejitev. Preveri okna Windows in stanje naprave.") from error
    if result.returncode:
        LOG.warning("Namestitev gonilnika: koda %s, %s", result.returncode,
                    (result.stderr or result.stdout or "").strip())
    return result.returncode


def install(vid: str) -> Path:
    """Namesti gonilnik s pnputil kot skrbnik (Windows vpraša za dovoljenje) in počaka na konec."""
    inf = driver_inf(vid)
    code = _elevated("pnputil.exe", ("/add-driver", inf, "/install"))
    # pnputil: 0 = nameščeno, 259 = že najnovejši, 3010 = potreben ponovni zagon
    if code not in (0, 259, 3010):
        raise RuntimeError("Gonilnik ni bil nameščen (dovoljenje zavrnjeno ali napaka). "
                           f"Koda {code}.")
    LOG.info("gonilnik %s nameščen (%s)", inf, code)
    return inf


def install_winusb(vid, pid, instance):
    device = _winusb_device(vid, pid)
    if device["id"].casefold() != instance.casefold():
        raise ValueError("Priklopljena naprava se je zamenjala. Znova izberi gonilnik.")
    if _winusb_ready(device):
        return
    if (vid, pid) == DM1701_DFU:
        raise RuntimeError("Za DM-1701 ohrani gonilnik uradnega CPS oziroma STM DfuSe. "
                           "Universal Radio CPS ga ne bo zamenjal z WinUSB.")
    if not _winusb_missing(device):
        raise RuntimeError("Ni potrjeno, da manjka WinUSB. Znova preveri napravo.")
    item = next(item for item in warehouse.entries() if item["id"] == "wdi-simple-opengd77")
    label, name = WINUSB[vid, pid]
    # Zvišani namestitveni program lahko ustvari datoteke, ki jih navaden uporabnik ne more odstraniti.
    with tempfile.TemporaryDirectory(prefix="winusb-", dir=paths.app_data_dir(), ignore_cleanup_errors=True) as directory:
        exe = Path(directory) / "wdi-simple.exe"
        warehouse.acquire(item, exe)
        # Recheck after staging: the download can take time and another device
        # must not receive the driver intended for the selected radio.
        current = _winusb_device(vid, pid)
        if current["id"].casefold() != instance.casefold():
            raise ValueError("Priklopljena naprava se je zamenjala. Znova izberi gonilnik.")
        if _winusb_ready(current):
            return
        if not _winusb_missing(current):
            raise RuntimeError("Stanje gonilnika se je spremenilo. Znova preveri napravo.")
        code = _elevated(exe, ("--vid", f"0x{vid}", "--pid", f"0x{pid}", "--type", "0",
                               "--name", name, "--dest", Path(directory) / "gonilnik",
                               "--inf", f"universalradiocps_{vid}_{pid}.inf", "--timeout", "120000",
                               "--silent", "--log", "4"))
    # A nonzero installer exit is not conclusive if Windows has already
    # bound the correct driver. Verify the actual PnP state in either case.
    if code:
        LOG.warning("Namestitveni program WinUSB je vrnil kodo %s; preverjam PnP.", code)
    # PnP can temporarily remove the device and report an old service while
    # installation/re-enumeration finishes. Never treat installer exit 0 as proof.
    deadline = time.monotonic() + 30
    last = None
    while True:
        try:
            prefix = f"USB\\VID_{vid}&PID_{pid}\\"
            matches = [item for item in _devices() if item["id"].upper().startswith(prefix)]
            exact = [item for item in matches if item["id"].casefold() == instance.casefold()]
            if len(matches) == 1 and len(exact) == 1:
                last = exact[0]
                if _winusb_ready(last):
                    LOG.info("Windows je potrdil WinUSB za %s", label)
                    return
            elif matches:
                raise RuntimeError(f"Med namestitvijo se je spremenila naprava {label}. Znova izberi priklopljeno postajo.")
        except (OSError, subprocess.TimeoutExpired) as error:
            LOG.warning("PnP med namestitvijo: %s", error)
        if time.monotonic() >= deadline:
            break
        time.sleep(1)
    detail = (f"Storitev: {last.get('service') or 'ni nameščena'}, težava: {last.get('problem', 'neznana')}."
              if last else "Windows naprave po namestitvi ne zazna.")
    raise RuntimeError(f"Windows še ni potrdil gonilnika WinUSB za {label} (koda namestitve {code}). {detail} "
                       "Znova priklopi isto postajo in preveri. Dnevnik: C:\\Windows\\INF\\setupapi.dev.log.")
