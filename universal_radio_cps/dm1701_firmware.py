"""Priprava in preverjen zapis OpenGD77 na Baofeng DM-1701 prek DfuSe."""

import hashlib
import io
import re
import struct
import time
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from serial import Serial, SerialException
from serial.tools import list_ports

from . import dmr, paths, warehouse

VID, PID = 0x0483, 0xDF11
BLOCK = 1024
START, END = 0x0800C000, 0x08100000
# Zadnji naslov v tabeli CPS je meja in ga zanka za brisanje izpusti.
SECTORS = (START, 0x08010000, *range(0x08020000, END, 0x20000))
DONOR_HASH = "d8a653307222e576ee416ab6d4704d14758fa71c1b0e826ffd840f26266cf11f"
DONOR_OFFSET, DONOR_LENGTH, MERGE_OFFSET = 797820, 297904, 430972
CIPHERS = Path(__file__).with_name("dfu")
DNLOAD, UPLOAD, GETSTATUS, CLRSTATUS, ABORT = 1, 2, 3, 4, 6
IDLE, DNLOAD_SYNC, BUSY, DNLOAD_IDLE, UPLOAD_IDLE, ERROR = 2, 3, 4, 5, 9, 10
LANG_MARKER = b"GD77LANG"
OPENGD77_USB = (0x1FC9, 0x0094)
DM1701_OPEN_TYPES = (8, 10)  # BGR in RGB različici zaslona.
MCU_FLASH_BASE = 0x08000000
STOCK_RECOVERY = {
    "datoteka": "Baofeng/DM-1701/DM-1701-CSV-V02.06.bin",
    "velikost": 1272320,
    "sha256": "0314efd4c62625661a2d693261ae682dff8a1b075a30620f3dbda4be065de32d",
    "vir": "https://raw.githubusercontent.com/daniel5600/BAOFENG-DM1701-Original-Firmware/main/DM-1701%28CSV%29-V02.06.bin",
}



class FirmwareError(RuntimeError):
    pass


@dataclass(frozen=True)
class Image:
    plain: bytes
    encoded: bytes
    version: str


def _xor(data, name, offset=0):
    table = CIPHERS / f"{name}_encode_cipher.bin"
    if not table.is_file():
        raise FirmwareError("Firmware encoding table is not included in this source-only edition.")
    cipher = table.read_bytes()
    if len(cipher) != BLOCK:
        raise FirmwareError("Vgrajena tabela za pripravo firmwara ima napačno velikost.")
    return bytes(value ^ cipher[(index + offset) % BLOCK] for index, value in enumerate(data))


def _merge_language(firmware, language):
    if firmware.count(b"IGNRLANG") >= 2:
        return
    if len(language) < 12 or not language.startswith(LANG_MARKER) or language.count(LANG_MARKER) != 1:
        raise FirmwareError("Slovenska jezikovna datoteka ni veljavna.")
    positions = [match.start() for match in re.finditer(LANG_MARKER, firmware)]
    for english, target in zip(positions, positions[1:]):
        if firmware[english + 8:english + 19] != language[8:12] + b"English":
            continue
        if target + len(language) > len(firmware) or len(language) != target - english:
            raise FirmwareError("Slovenska jezikovna datoteka ne ustreza prostoru v firmwaru.")
        firmware[target:target + len(language)] = language
        return
    raise FirmwareError("Različici firmwara in slovenske jezikovne datoteke se ne ujemata.")


def _archive(item, roots, local_package=None):
    files = (Path(local_package),) if local_package is not None else (
        warehouse.within(root, item["datoteka"]) for root in roots)
    for path in files:
        if path.is_file():
            with path.open("rb") as stream:
                data = stream.read(item["velikost"] + 1)
            if len(data) != item["velikost"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
                raise FirmwareError(f"SHA-256 ali velikost paketa {path.name} se ne ujema s katalogom.")
            return zipfile.ZipFile(io.BytesIO(data))
    raise FirmwareError(f"V skladišču na D: ali NAS-u manjka {item['naslov']}.")


def _member(bundle, name, limit):
    matches = [entry for entry in bundle.infolist()
               if not entry.is_dir() and PurePosixPath(entry.filename).name == name]
    if len(matches) != 1 or not 0 < matches[0].file_size <= limit:
        raise FirmwareError(f"Arhiv ne vsebuje veljavne datoteke {name}.")
    return bundle.read(matches[0])


DISPLAY_TEST = {
    "id": "opendm1701-fw-display-test",
    "naslov": "DM-1701 · dve imeni (preizkusni R20260131)",
    "verzija": "R20260131-display-test",
    "velikost": 223983,
    "sha256": "e4c69e73f892135d7d8887713a68a37f46563c495c66ceab3f98cb35b0e71264",
}


def firmware_items(entries):
    return [item for item in entries
            if item["vrsta"] == "firmware" and item["postaje"] == ["dm1701"]
            and (item["id"] == "opendm1701-fw" or item["id"].startswith("opendm1701-fw-"))]


def prepare(slovenian=True, roots=None, *, package_id="opendm1701-fw", local_package=None):
    """Sestavi sliko iz dveh paketov s pripetima kontrolnima vsotama."""
    if roots is None:
        roots = (warehouse.LOCAL, warehouse.NAS)
    entries = warehouse.entries()
    if package_id == DISPLAY_TEST["id"]:
        if local_package is None:
            raise FirmwareError("Za preizkus dveh imen izberi preverjeni lokalni paket.")
        firmware_item = DISPLAY_TEST
        slovenian = False
    else:
        firmware_item = next((item for item in firmware_items(entries) if item["id"] == package_id), None)
    if firmware_item is None:
        raise FirmwareError("Izbrani paket ni potrjen OpenGD77 za Baofeng DM-1701.")
    items = {item["id"]: item for item in entries}
    with _archive(firmware_item, roots, local_package) as bundle:
        firmware = bytearray(_member(bundle, "OpenDM1701.bin", END - START))
        language = _member(bundle, "Slovenian.gla", BLOCK * 8) if slovenian else None
    if (firmware.startswith(b"OutSecurityBin\x00\x00") or b"OpenGD77" not in firmware
            or len(firmware) < MERGE_OFFSET + DONOR_LENGTH):
        raise FirmwareError("Paket ne vsebuje veljavnega firmwara OpenGD77 za DM-1701.")
    with _archive(items["md9600-donor"], roots) as bundle:
        donor = _member(bundle, "MD9600-CSV(2571V5)-V26.45.bin", 2 * 1024**2)
    if hashlib.sha256(donor).hexdigest() != DONOR_HASH or len(donor) < DONOR_OFFSET + DONOR_LENGTH:
        raise FirmwareError("SHA-256 ali dolžina donorja MD-9600 se ne ujema.")
    part = donor[DONOR_OFFSET:DONOR_OFFSET + DONOR_LENGTH]
    firmware[MERGE_OFFSET:MERGE_OFFSET + DONOR_LENGTH] = _xor(part, "md9600", 892)
    if language is not None:
        _merge_language(firmware, language)
    return Image(bytes(firmware), _xor(firmware, "dm1801"), firmware_item["verzija"])


class Dfu:
    def __init__(self, device):
        self.device = device

    def _out(self, request, block=0, data=b""):
        if self.device.ctrl_transfer(0x21, request, block, 0, data, timeout=3000) != len(data):
            raise FirmwareError(f"DFU ni sprejel celotnega zahtevka {request}, blok {block}.")

    def _in(self, request, block, length):
        data = bytes(self.device.ctrl_transfer(0xA1, request, block, 0, length, timeout=3000))
        if len(data) != length:
            raise FirmwareError(f"DFU je vrnil nepopoln odgovor na zahtevek {request}, blok {block}.")
        return data

    def _status(self):
        reply = self._in(GETSTATUS, 0, 6)
        return reply[0], reply[4], int.from_bytes(reply[1:4], "little") / 1000

    def _wait(self, ready, pending=(DNLOAD_SYNC, BUSY), recover=False):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            status, state, delay = self._status()
            if state == ERROR and recover:
                self._out(CLRSTATUS)
                recover = False
                continue
            if status or state not in ready + pending:
                raise FirmwareError(f"DFU je vrnil napako 0x{status:02X} v stanju {state}.")
            if state in ready:
                return state
            time.sleep(min(max(delay, 0.001), max(0, deadline - time.monotonic())))
        raise FirmwareError("DFU se ni pravočasno odzval.")

    def idle(self, recover=False):
        if self._wait((IDLE, DNLOAD_IDLE, UPLOAD_IDLE), recover=recover) != IDLE:
            self._out(ABORT)
            self._wait((IDLE,))

    def download(self, block, data):
        self._out(DNLOAD, block, data)
        self._wait((IDLE, DNLOAD_IDLE))

    def model(self):
        self.idle(recover=True)
        self.download(0, b"\xA2\x01")
        self.idle()
        model = self._in(UPLOAD, 0, BLOCK).split(b"\0", 1)[0].strip().upper()
        self.idle()
        return model

    def address(self, command, address):
        self.download(0, bytes((command,)) + address.to_bytes(4, "little"))

    def leave(self):
        from usb.core import USBError

        from .stm_bridge import BootDeviceError

        self.idle()
        self.address(0x21, MCU_FLASH_BASE)
        try:
            self._out(DNLOAD)
            self._wait((IDLE, 8), pending=(6, 7))
        except USBError as error:
            # Med zaključnim praznim DNLOAD se postaja lahko odklopi. Potrdi jo naknadno branje.
            if error.backend_error_code != -4:  # LIBUSB_ERROR_NO_DEVICE
                raise
        except BootDeviceError as error:
            # STTub30 lahko med končnim GETSTATUS že izgubi stari DFU vmesnik.
            if (error.request, error.code) != (GETSTATUS, "12340002"):
                raise


def _confirm_bootloader_layout(layout):
    # Both the stock CPS mode and bootloader use the same USB VID/PID.
    # Require the known DM-1701 bootloader descriptor before any DFU transfer.
    expected = "@Internal Flash /0x0800C000/01*016Kg,01*064Kg,07*128Kg"
    if re.sub(r"\s+", "", layout or "").casefold() != re.sub(r"\s+", "", expected).casefold():
        raise FirmwareError("Zagonski način za firmware ni potrjen. "
                            "Zapis ni bil začet. Preveri način postaje in ponovi.")


@contextmanager
def _connection():
    from . import kabel, stm_bridge

    device = kabel.dm1701_preflight(allow_stm_read=True)
    if str(device.get("service", "")).casefold() == "sttub30":
        with stm_bridge.boot_connection() as (transport, layout):
            _confirm_bootloader_layout(layout)
            yield Dfu(transport)
    else:
        with _winusb_connection() as link:
            yield link


@contextmanager
def _winusb_connection():
    import usb.backend.libusb1
    import usb.core
    import usb.util

    dll = dmr.dmrconf_exe().with_name("libusb-1.0.dll")
    backend = usb.backend.libusb1.get_backend(find_library=lambda _name: str(dll))
    if backend is None:
        raise FirmwareError("Vgrajene knjižnice libusb za DFU ni mogoče naložiti.")
    devices = list(usb.core.find(find_all=True, idVendor=VID, idProduct=PID, backend=backend))
    if len(devices) != 1:
        raise FirmwareError("Priklopi samo eno postajo DM-1701 v načinu za firmware (DFU).")
    device = devices[0]
    try:
        config = device.get_active_configuration()
        interface = config[(0, 0)]
        if (interface.bInterfaceClass, interface.bInterfaceSubClass) != (0xFE, 1):
            raise FirmwareError("Priklopljena naprava nima pričakovanega vmesnika DFU.")
        _confirm_bootloader_layout(usb.util.get_string(device, interface.iInterface))
        usb.util.claim_interface(device, 0)
        yield Dfu(device)
    finally:
        usb.util.dispose_resources(device)


def _program(link, image, update):
    # DM-1701 uporablja številčenje blokov od 2 pri vsakem naslovu sektorja.
    # https://github.com/RadioFoundry/RadioFoundry/blob/main/docs/spec/hardware-dm1701.md#152-flashing-protocol-dfuse-style-as-the-loader-drives-it
    regions = [(address, min(limit - START, len(image.encoded)))
               for address, limit in zip(SECTORS, (*SECTORS[1:], END))
               if address - START < len(image.encoded)]
    link.idle()
    link.download(0, b"\x91\x01")
    time.sleep(0.1)
    link.idle()
    link.download(0, b"\x91\x31")
    time.sleep(0.1)
    link.idle()
    for index, (address, _) in enumerate(regions):
        update(10 + 16 * index / len(regions), "Brišem sektorje firmwara …")
        link.address(0x41, address)
    for address, stop in regions:
        link.address(0x21, address)
        start = address - START
        for index in range(start, stop, BLOCK):
            update(27 + 68 * index / len(image.encoded), "Nalagam firmware …")
            data = image.encoded[index:min(index + BLOCK, stop)].ljust(BLOCK, b"\xFF")
            link.download((index - start) // BLOCK + 2, data)
    update(98, "Zaključujem način DFU …")
    link.leave()


def stock_recovery_path():
    target = paths.app_data_dir() / "Firmware" / Path(STOCK_RECOVERY["datoteka"]).name
    warehouse.acquire(STOCK_RECOVERY, target)
    return target


def flash(image, channels, job, *, from_stock=False, recovery=None):
    from usb.core import USBError

    if not channels.is_file() or channels.stat().st_size < 50:
        raise FirmwareError("Varnostna kopija kanalov manjka ali je nepopolna.")
    if not 0 < len(image.encoded) == len(image.plain) <= END - START:
        raise FirmwareError("Slika firmwara ne ustreza območju za zapis.")
    if from_stock:
        recovery = stock_recovery_path() if recovery is None else recovery
        if not warehouse.verified(recovery, STOCK_RECOVERY):
            raise FirmwareError("Obnovitveni paket Baofeng DM-1701 V02.06 ni potrjen.")
    try:
        with _connection() as link:
            job.set_progress(5, "Preverjam model postaje v načinu DFU …")
            if link.model() not in (b"DM-1701", b"DM1701"):
                raise FirmwareError("V načinu DFU ni potrjen model Baofeng DM-1701.")
            try:
                _program(link, image, job.set_progress)
            except (FirmwareError, OSError, ValueError, USBError) as error:
                raise FirmwareError(f"Prenos firmwara ni zaključen. Varnostna kopija kanalov: {channels}.\n{error}") from error
    except (USBError, NotImplementedError, ValueError) as error:
        raise FirmwareError(f"Dostop do DFU ni uspel pred brisanjem. Preveri način in povezavo USB.\n{error}") from error


def _read_serial(port, area, address, length):
    packet = struct.pack(">cBIH", b"R", area, address, length)
    if port.write(packet) != len(packet):
        raise FirmwareError("OpenGD77 ni sprejel celotnega zahtevka za branje.")
    header = port.read(3)
    if len(header) != 3 or header[:1] != b"R":
        raise FirmwareError("OpenGD77 ni vrnil veljavnega odgovora na zahtevek za branje.")
    size = int.from_bytes(header[1:3], "big")
    if (length and size != length) or not 0 < size <= BLOCK:
        raise FirmwareError("OpenGD77 je vrnil nepričakovano dolžino odgovora.")
    data = port.read(size)
    if len(data) != size:
        raise FirmwareError("Odgovor OpenGD77 je nepopoln.")
    return data


@contextmanager
def _running_radio():
    ports = [port.device for port in list_ports.comports() if (port.vid, port.pid) == OPENGD77_USB]
    if len(ports) != 1:
        raise FirmwareError("Priklopi in običajno prižgi samo eno postajo DM-1701 z OpenGD77.")
    try:
        with Serial(ports[0], 115200, timeout=1.5, write_timeout=1.5) as port:
            info = _read_serial(port, 9, 0, 0)
            if len(info) < 40 or int.from_bytes(info[4:8], "little") not in DM1701_OPEN_TYPES:
                raise FirmwareError("OpenGD77 ni potrdil modela Baofeng DM-1701.")
            block_size = BLOCK if info[24:32] > b"20211002" else 32
            yield port, block_size
    except SerialException as error:
        raise FirmwareError(f"Povezava z OpenGD77 ni uspela.\n{error}") from error


def prepare_update(radio, slovenian, package_id, job, *, local_package=None):
    """Preveri firmware in izdela potrjeno kopijo, preden uporabnik preklopi postajo v DFU."""
    job.set_progress(5, "Preverjam paketa s SHA-256 in pripravljam firmware …")
    image = prepare(slovenian, package_id=package_id, local_package=local_package)
    job.set_progress(20, "Berem kanale in shranjujem kopijo …")
    channels = backup_channels(radio, job)
    if radio == "dm1701":
        dmr.verify(dmr.decode_file(channels, radio), radio)
    return image, channels


def backup_channels(radio, job):
    if radio == "openuv380":
        with _running_radio() as (port, _size):
            device = port.port
    elif radio == "dm1701":
        # Use the model-checked native reader first. Do not start qdmr before
        # this backup: a failed DFU exit can change the radio's USB mode.
        return _backup_stock_usb(job, "Prednostno neodvisno branje USB")
    else:
        raise FirmwareError("Nepodprt model za varnostno kopijo pred firmwarom.")
    channels = dmr.read_radio(radio, device, "pred-firmwarom", progress=lambda v: job.set_progress(20 + 0.79 * v))
    dmr.Codeplug(channels).channels()
    return channels


def _backup_stock_usb(job, original_error):
    """Fallback to the existing native USB reader, never to an empty backup."""
    from . import dmr_usb

    job.set_progress(25, "Berem in preverjam kopijo DM-1701 …")
    try:
        first, _ = dmr_usb.backup_with_active_driver(job)
        # STM izdela dve ujemajoči se branji znotraj ene bralne seje.
        if first.suffix == ".dfu":
            if first.stat().st_size < 50:
                raise FirmwareError("Preverjena USB kopija je nepopolna.")
            return first
        second, _ = dmr_usb.backup_with_active_driver(job)
        if first.stat().st_size < 50 or first.stat().st_size != second.stat().st_size:
            raise FirmwareError(f"USB kopiji nista popolni: {first}, {second}")
        if warehouse.digest(first) != warehouse.digest(second):
            raise FirmwareError(f"USB kopiji se razlikujeta: {first}, {second}")
    except (OSError, ValueError, FirmwareError) as error:
        raise FirmwareError(
            "Varnostne kopije DM-1701 ni mogoče potrditi. Firmware ni bil zapisan. "
            "Zapri CPS in druga orodja USB, izklopi postajo in jo običajno znova prižgi; "
            "preveri povezavo USB in ponovi pripravo. "
            f"Postopek: {original_error}\nNeodvisno branje USB: {error}"
        ) from error
    job.set_progress(99, "Dve neodvisni branji USB se ujemata; kopija je shranjena.")
    return first


def verify(image, job):
    """Po ponovnem zagonu primerja vse bajte slike z branjem MCU ROM v OpenGD77."""
    job.set_progress(2, "Iščem DM-1701 z OpenGD77 …")
    with _running_radio() as (port, block_size):
        for offset in range(0, len(image.plain), block_size):
            expected = image.plain[offset:offset + block_size]
            # Protokol MCU ROM uporablja odmike od začetka flasha.
            address = START - MCU_FLASH_BASE + offset
            if _read_serial(port, 5, address, len(expected)) != expected:
                raise FirmwareError(f"Prebrani firmware se ne ujema s sliko v območju od 0x{START + offset:08X}.")
            job.set_progress(5 + 95 * (offset + len(expected)) / len(image.plain), "Berem in primerjam firmware …")
