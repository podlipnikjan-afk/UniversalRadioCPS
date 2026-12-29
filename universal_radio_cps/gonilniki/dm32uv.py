"""Baofeng DM-32UV: branje in zapis prek programskega kabla (115200).

Protokol: infamy/DM32-Protocol-Spec (MIT), preverjen na fw DM32.01.01.046.
Spomin postaje je razdeljen na strani po 4 KB; zadnji bajt strani je logična številka bloka.
"""
import datetime
import json
import struct
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path

BAUD = 115200
PAGE = 0x1000
CHANNEL = 48
CHANNEL_BLOCKS = range(0x12, 0x42)
RAW_REGIONS = {0x0E: "slika-ob-vklopu", 0x0F: "kontakti"}
EMPTY_PAGE = b"\xff" * PAGE
CPS_SIZE = 659456
CPS_LAYOUT = {
    0x04: 5, 0x67: 6, 0x0A: 7, 0x11: 8, 0x65: 9, 0x66: 10, 0x0F: 11,
    **{block: 17 + block - 0x5C for block in range(0x5C, 0x65)},
    **{block: 28 + block - 0x44 for block in range(0x44, 0x49)},
    **{block: 33 + block - 0x12 for block in CHANNEL_BLOCKS},
}


class DM32Error(RuntimeError):
    pass


class DM32Absent(DM32Error):
    """Na vratih ni DM-32UV. silent = na iskanje ni prišel noben bajt (lahko je ugasnjena ali še zaposlena)."""

    def __init__(self, message: str, silent: bool = False):
        super().__init__(message)
        self.silent = silent


def _exact(port, size: int, what: str) -> bytes:
    data = bytearray()
    while len(data) < size:
        part = port.read(size - len(data))
        if not part:
            raise DM32Error(f"Postaja ne odgovarja ({what}: {len(data)}/{size} B).")
        data += part
    return bytes(data)


def _ask(port, send: bytes, size: int, what: str, starts: bytes = b"", pause=time.sleep, wait: float = 0.05) -> bytes:
    port.write(send)
    pause(wait)
    reply = _exact(port, size, what)
    if not reply.startswith(starts):
        raise DM32Error(f"Nepričakovan odgovor ({what}): {reply[:16].hex(' ')}")
    return reply


def settle(port, pause=time.sleep) -> None:
    """Po odprtju vrat postaja pošlje začetne bajte in na PSEARCH ne odgovori, dokler se ne umiri (~800 ms).

    Brez tega postaja pogosto molči (ikona PC se ne pokaže), čeprav uradni CPS dela.
    Časi po neonplug / DM32-Protocol-Spec, 02-CONNECTION-SEQUENCE.md (INIT_DELAY, CLEAR_BUFFER_DELAY).
    """
    pause(0.4)
    port.reset_input_buffer()
    pause(0.2)
    port.reset_input_buffer()
    pause(0.2)


def connect(port, pause=time.sleep, slow=lambda: None, *, extra=()) -> dict:
    """Rokovanje, podatki o postaji in vstop v programski način. Vrne {id: bajti} V-okvirjev."""
    settle(port, pause)
    search(port, pause)
    slow()  # naprej so odgovori lahko počasnejši
    pause(0.05)
    _ask(port, b"PASSSTA", 3, "geslo", b"P", pause)
    pause(0.05)
    _ask(port, b"SYSINFO", 1, "podatki", b"\x06", pause)
    pause(0.01)
    info = {}
    for number in sorted({0x01, 0x03, 0x0A, 0x0B, 0x0F, *extra}):
        head = _ask(port, bytes((0x56, 0, 0, 0, number)), 3, f"V{number:02X}", bytes((0x56, number)), pause)
        info[number] = _exact(port, head[2], f"V{number:02X}")
        if head[2]:
            pause(0.05)
    _ask(port, b"\xff\xff\xff\xff\x0cPROGRAM", 1, "programski način", b"\x06", pause, 0.01)
    pause(0.01)
    _ask(port, b"\x02", 8, "programski način 2", b"", pause, 0.01)
    pause(0.01)
    _ask(port, b"\x06", 1, "programski način 3", b"\x06", pause, 0.01)
    return info


def search(port, pause=time.sleep) -> str:
    """Prvi korak rokovanja; vrne oznako modela. DM32Absent, če se na vratih ne oglasi DM-32UV."""
    port.write(b"PSEARCH")
    pause(0.15)  # postaja potrebuje čas za odgovor
    reply = port.read(8)
    if reply[:1] != b"\x06" or not any(mark in reply for mark in (b"DP570", b"DM32", b"DM-32")):
        raise DM32Absent(f"Postaja ne odgovarja kot DM-32UV: {reply!r}", silent=not reply)
    return reply[1:].replace(b"\0", b"").decode("ascii", "replace").strip()


def read_memory(port, address: int, size: int, pause=time.sleep) -> bytes:
    encoded_address = address.to_bytes(3, "little")
    head = _ask(port, b"R" + encoded_address + struct.pack("<H", size), 6,
                f"branje {address:06X}", b"W" + encoded_address, pause, 0.025 if size == 1 else 0.05)
    length = struct.unpack("<H", head[4:])[0]
    if length != size:
        raise DM32Error(f"Napačna dolžina pri {address:06X}: {length} namesto {size}.")
    data = _exact(port, length, f"branje {address:06X}")
    pause(0.03)  # postaja mora biti pripravljena na naslednji ukaz
    return data


def _write_block(port, address, block, data, pause=time.sleep):
    if len(data) != PAGE:
        raise DM32Error(f"Napačna velikost bloka {block:02X}.")
    payload = data[:-1] + bytes((block,))
    command = b"W" + address.to_bytes(3, "little") + struct.pack("<H", PAGE) + payload
    _ask(port, command, 1, f"zapis bloka {block:02X}", b"\x06", pause, 0.05)
    pause(0.15)


def read_blocks(port, info: dict, progress=None, pause=time.sleep) -> dict:
    """Prebere vse zasedene strani nastavitev. Vrne {logični blok: (naslov, 4096 B)}."""
    start, end = struct.unpack("<II", info[0x0A][:8])
    pages = range(start, end, PAGE)  # end je zadnji bajt zadnje strani
    used = {}
    for index, address in enumerate(pages):
        block = read_memory(port, address + PAGE - 1, 1, pause)[0]
        if block not in (0x00, 0xFF):
            if block in used:
                raise DM32Error(f"Blok {block:02X} je v spominu dvakrat.")
            used[block] = address
        pause(0.005)
        if progress:
            progress(index / len(pages) * 0.3)
    blocks = {}
    for index, (block, address) in enumerate(sorted(used.items())):
        blocks[block] = (address, read_memory(port, address, PAGE, pause))
        pause(0.15)  # po 4 KB postaja potrebuje premor pred naslednjo zahtevo
        if progress:
            progress(0.3 + (index + 1) / len(used) * 0.7)
    return blocks


def _open(device: str, timeout: float):
    import serial

    port = serial.Serial()
    port.port, port.baudrate, port.timeout, port.write_timeout = device, BAUD, timeout, 5
    port.dtr = port.rts = True  # kot uradni CPS; ob zaprtju padec DTR postajo vrne iz programskega načina
    port.open()
    return port


def _read_session(device, read, attempts, *, extra=()):
    """Odpre vrata, prebere postajo in vrata zapre (s tem postaja zapusti programski način).

    Če postaja na prvo iskanje molči (npr. še ni zapustila programskega načina), se vrata zaprejo in po
    premoru odprejo znova – edini način ponovitve, ki ga postaja sprejme.
    DM32Absent pomeni, da na vratih ni DM-32UV.
    """
    for attempt in range(attempts):
        if attempt:
            time.sleep(1.0)  # REOPEN_DELAY (0,4 s) z rezervo
        port = _open(device, 2.5)
        try:
            info = connect(port, slow=lambda: setattr(port, "timeout", 5), extra=extra)
            port.timeout = 15  # 4 KB odgovor
            return info, read(port, info)
        except DM32Absent as error:
            if attempt + 1 >= attempts or not error.silent:
                raise  # druga postaja je odgovorila nekaj drugega: ni DM-32UV
        finally:
            port.close()
    raise AssertionError("nedosegljivo")


def read_radio(device: str, progress=None, attempts: int = 2) -> tuple:
    return _read_session(device, lambda port, info: read_blocks(port, info, progress), attempts)


def _region_pages(info, region):
    raw = info.get(region, b"")
    if len(raw) != 8:
        raise DM32Error(f"Postaja ni sporočila veljavnega območja {region:02X}.")
    start, end = struct.unpack("<II", raw)
    if start % PAGE or (end + 1) % PAGE or not 0 < start <= end <= 0xFFFFFF:
        raise DM32Error(f"Neveljaven naslov območja {region:02X}: {start:06X}–{end:06X}.")
    return range(start, end + 1, PAGE)


def read_region(port, info, region, progress=None, pause=time.sleep):
    """Prebere surove strani brez sklepanja iz zadnjega bajta ali števila kontaktov."""
    pages = _region_pages(info, region)
    used = {}
    for index, address in enumerate(pages, 1):
        data = read_memory(port, address, PAGE, pause)
        if data != EMPTY_PAGE:
            used[address] = data
        pause(0.15)
        if progress:
            progress(index / len(pages))
    return used


def read_full_backup(device, progress=None):
    """Prebere nastavitve in obe surovi območji v isti programski seji."""
    def read(port, info):
        blocks = read_blocks(port, info, lambda value: progress and progress(value * 0.1))
        regions = {}
        for region, start, span in ((0x0E, 0.1, 0.05), (0x0F, 0.15, 0.85)):
            regions[region] = read_region(
                port, info, region, lambda value: progress and progress(start + value * span))
        return blocks, regions

    info, (blocks, regions) = _read_session(device, read, 2, extra=(0x0E,))
    return info, blocks, regions


def save_backup(info: dict, blocks: dict, folder, *, regions=None) -> str:
    """Surova kopija: ZIP z info.json in po eno datoteko na prebran blok. Ime se nikoli ne ponovi."""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H%M%S")
    target = Path(folder) / f"{stamp} Baofeng DM-32UV - prebrano iz postaje {uuid.uuid4().hex[:8]}.dm32"
    return write_backup(target, info, blocks, regions)


def write_backup(target, info, blocks, regions=None):
    stage = target.with_name(f".{target.name}.{uuid.uuid4().hex}.shranjujem")
    try:
        with zipfile.ZipFile(stage, "w", zipfile.ZIP_DEFLATED) as archive:
            metadata = {"info": {f"{k:02X}": v.hex() for k, v in info.items()},
                        "naslovi": {f"{k:02X}": blocks[k][0] for k in blocks}}
            if regions is not None:
                metadata["obmocja"] = {
                    "0A": {"vrsta": "nastavitve", "meje": info[0x0A].hex()},
                    **{f"{key:02X}": {"vrsta": RAW_REGIONS[key], "meje": info[key].hex(),
                                     "strani": [f"{address:06X}" for address in sorted(pages)]}
                       for key, pages in regions.items()},
                }
                for key, pages in regions.items():
                    for address, data in sorted(pages.items()):
                        archive.writestr(f"{RAW_REGIONS[key]}/{address:06X}.bin", data)
            archive.writestr("info.json", json.dumps(metadata))
            for block in sorted(blocks):
                archive.writestr(f"blok-{block:02X}.bin", blocks[block][1])
        stage.rename(target)
    finally:
        stage.unlink(missing_ok=True)
    return str(target)


def load_backup(path):
    """Odpre tudi stare kopije, v katerih so samo bloki nastavitev."""
    with zipfile.ZipFile(path) as archive:
        metadata = json.loads(archive.read("info.json"))
        info = {int(key, 16): bytes.fromhex(value) for key, value in metadata["info"].items()}
        blocks = {}
        for key, address in metadata["naslovi"].items():
            block = int(key, 16)
            data = archive.read(f"blok-{block:02X}.bin")
            if len(data) != PAGE or data[-1] != block:
                raise DM32Error(f"Napačni podatki bloka {block:02X} v kopiji.")
            blocks[block] = address, data
        regions = {}
        for region, name in RAW_REGIONS.items():
            details = metadata.get("obmocja", {}).get(f"{region:02X}")
            if details is None:
                continue
            pages = _region_pages(info, region)
            regions[region] = {}
            for entry in details["strani"]:
                address = int(entry, 16)
                if address not in pages or address in regions[region]:
                    raise DM32Error(f"Neveljavna stran {address:06X} v kopiji.")
                data = archive.read(f"{name}/{address:06X}.bin")
                if len(data) != PAGE:
                    raise DM32Error(f"Napačna velikost strani {address:06X} v kopiji.")
                regions[region][address] = data
    return info, blocks, regions


def cps_blocks(raw):
    """Prebere na teh mestih prepoznane bloke izvoza DMR CPS 1.45."""
    if len(raw) != CPS_SIZE or not raw[48:52] == b"DM32":
        raise DM32Error("Datoteka ni podprta kopija .data za DM-32UV iz DMR CPS.")
    blocks = {}
    for block, page in CPS_LAYOUT.items():
        address = page * PAGE
        data = raw[address:address + PAGE]
        if data[-1] == block or block in CHANNEL_BLOCKS:
            blocks[block] = address, data
    return blocks


def _wire_name(text, size=16):
    if not text or len(text) >= size or any(not 0x20 <= ord(char) <= 0x7E for char in text):
        raise DM32Error(f"Vnesi ime z 1–{size - 1} znaki brez šumnikov.")
    return text.encode("ascii") + b"\0"


def rename_channel(blocks, number, name):
    if not 1 <= number <= len(channels(blocks)):
        raise DM32Error("Izbrani kanal ne obstaja.")
    remaining = number - 1
    for block in CHANNEL_BLOCKS:
        start = 16 if block == CHANNEL_BLOCKS[0] else 0
        count = (PAGE - 1 - start) // CHANNEL
        if remaining < count:
            address, old = blocks[block]
            at = start + remaining * CHANNEL
            encoded = _wire_name(name)
            data = old[:at] + encoded + old[at + len(encoded):]
            return {**blocks, block: (address, data)}
        remaining -= count
    raise DM32Error("Številka kanala je zunaj pomnilnika postaje.")


GNSS_MODES = ("GPS", "BDS", "GPS + BDS")
GNSS_DISTANCE_UNITS = ("Metrična", "Britanska")
GNSS_SPEED_UNITS = ("km/h", "mph", "vozli")
GNSS_ZONES = tuple(f"UTC{hour:+d}" if hour else "UTC" for hour in range(-12, 14))


def gnss_settings(blocks):
    data = blocks.get(0x04, (None, b""))[1]
    if len(data) <= 0x41 or data[0x40] == 0xFF:
        return None
    flags, zone = data[0x40:0x42]
    return bool(flags & 1), (flags >> 2) & 3, zone, bool(flags & 0x40), (flags >> 1) & 1, (flags >> 4) & 3


def edit_gnss(blocks, enabled, mode, zone, dms, distance_unit, speed_unit):
    """Update documented GNSS settings in a draft, preserving unrelated bits."""
    previous = gnss_settings(blocks)
    if previous is None:
        raise DM32Error("V kopiji ni nastavitev GNSS.")
    if not 0 <= mode < len(GNSS_MODES) or not 0 <= zone < len(GNSS_ZONES):
        raise DM32Error("Izberi veljaven način in časovni pas GNSS.")
    if distance_unit not in (0, 1) or not (0 <= speed_unit < len(GNSS_SPEED_UNITS) or speed_unit == previous[-1]):
        raise DM32Error("Izberi veljavno enoto razdalje in hitrosti.")
    address, original = blocks[0x04]
    data = bytearray(original)
    data[0x40] = ((data[0x40] & 0x80) | int(enabled) | (distance_unit << 1) |
                  (mode << 2) | (speed_unit << 4) | (int(dms) << 6))
    data[0x41] = zone
    return {**blocks, 0x04: (address, bytes(data))}


def save_cps(path, original, changed):
    """Uredi znana polja v izvirnem ovoju .data in ohrani vse ostale bajte."""
    before = cps_blocks(original)
    if changed.keys() != before.keys():
        raise DM32Error("Dodajanje ali odstranjevanje blokov v kopiji .data ni podprto.")
    result = bytearray(original)
    for block, (address, data) in before.items():
        modified = changed[block][1]
        if len(modified) != PAGE or modified[-1] != data[-1]:
            raise DM32Error(f"Velikost ali oznaka bloka {block:02X} se razlikuje.")
        if data != modified:
            result[address:address + PAGE] = modified
    with Path(path).open("xb") as stream:
        stream.write(result)


def _content(blocks):
    return {block: data for block, (_, data) in blocks.items()}


def _write_changed(port, live, desired, pause=time.sleep):
    """Naslove uporabi samo iz odkritja v tekoči seji."""
    for block, data in sorted(_content(desired).items()):
        address, old = live.get(block, (0xFFF001, None))
        if data != old:
            _write_block(port, address, block, data, pause)


def write_draft(device, first, desired, folder, progress=None):
    """Write supported draft fields after verifying a fresh backup."""
    before = _content(first)
    target = _content(desired)
    if before.keys() != target.keys():
        raise DM32Error("Osnutek ne sme dodati ali odstraniti blokov.")
    changed = {block for block in before if before[block] != target[block]}
    permitted = first
    original_gnss = gnss_settings(first)
    desired_gnss = gnss_settings(desired)
    if original_gnss != desired_gnss and desired_gnss is not None:
        permitted = edit_gnss(permitted, *desired_gnss)
    if changed.intersection(CHANNEL_BLOCKS):
        original_channels, desired_channels = channels(first), channels(desired)
        if len(original_channels) != len(desired_channels):
            raise DM32Error("Osnutek ne sme dodati ali odstraniti kanalov.")
        for number, (old, new) in enumerate(zip(original_channels, desired_channels), 1):
            if old["name"] != new["name"]:
                permitted = rename_channel(permitted, number, new["name"])
    if before == target or _content(permitted) != target:
        raise DM32Error("Osnutek mora vsebovati samo spremembe imen kanalov ali nastavitev GNSS.")
    original_blocks = {block: first[block] for block in changed}
    backup = None
    started = False

    def apply(port, info):
        nonlocal backup, started
        live = read_blocks(port, info, progress)
        if _content(live) != before:
            raise DM32Error("Nastavitve postaje so se spremenile. Najprej jo znova preberi.")
        folder.mkdir(parents=True, exist_ok=True)
        backup = save_backup(info, live, folder)
        if _content(load_backup(backup)[1]) != before:
            raise DM32Error("Kopija pred zapisom se ne ujema z odčitkom.")
        started = True
        _write_changed(port, live, desired)

    def rollback(port, info):
        live = read_blocks(port, info)
        if {k: v for k, v in _content(live).items() if k not in changed} != {
                k: v for k, v in before.items() if k not in changed} or not changed <= live.keys():
            raise DM32Error("Drugi bloki so se spremenili. Samodejna vrnitev ni potrjena.")
        _write_changed(port, live, original_blocks)

    try:
        _read_session(device, apply, 1)
        time.sleep(1.0)
        info, blocks = read_radio(device, progress)
        if _content(blocks) != target:
            raise DM32Error("Ponovno branje se ne ujema z osnutkom.")
    except Exception as error:
        if not started:
            raise
        try:
            time.sleep(1.0)
            _read_session(device, rollback, 1)
            time.sleep(1.0)
            _, restored = read_radio(device)
            if _content(restored) != before:
                raise DM32Error("Vrnitev nastavitev ni potrjena.")
        except Exception as restore_error:
            raise DM32Error(f"Zapis in vrnitev nista potrjena. Kopija: {backup}. {restore_error}") from error
        raise DM32Error(f"Zapis ni potrjen. Prvotne nastavitve so obnovljene. Kopija: {backup}. {error}") from error
    return info, blocks, backup


@contextmanager
def restore_settings_test(device, cps_path, first, second, desired, progress=None):
    """Za preizkus z nujno vrnitvijo. Uradna kopija .data je zahtevana pred zapisom.

    Klicatelj shrani in preveri obe začetni kopiji ter po zapisu preveri upravljanje v DMR CPS.
    """
    cps = cps_blocks(Path(cps_path).read_bytes())
    if _content(first) != _content(second) or first.keys() != desired.keys():
        raise DM32Error("Začetni kopiji se razlikujeta ali preizkus dodaja/odstranjuje bloke.")
    changed = {block for block in first if first[block][1] != desired[block][1]}
    if len(changed) != 1 or any(cps.get(block, (None, None))[1] != first[block][1] for block in changed):
        raise DM32Error("Uradna kopija .data se ne ujema ali preizkus spreminja več kot en blok.")
    started = False

    def transfer(port, info):
        nonlocal started
        live = read_blocks(port, info)
        if _content(live) != _content(first):
            raise DM32Error("Vsebina se je od zadnjega branja spremenila. Ponovi kopiranje.")
        started = True
        _write_changed(port, live, desired)

    def restore(port, info):
        live = read_blocks(port, info)
        _write_changed(port, live, first)

    try:
        _read_session(device, transfer, 1)
        time.sleep(1.0)
        _, written = read_radio(device, progress)
        if _content(written) != _content(desired):
            raise DM32Error("Razlike po zapisu se ne ujemajo s preizkusno spremembo.")
        yield written
    finally:
        if started:
            try:
                time.sleep(1.0)
                _read_session(device, restore, 1)
                time.sleep(1.0)
                _, restored = read_radio(device, progress)
                if _content(restored) != _content(first):
                    raise DM32Error("Vrnitev po bajtih ni potrjena.")
            except Exception as error:
                raise DM32Error(f"Vrnitev ni potrjena. Uporabi uradni DMR CPS in kopijo {cps_path}. {error}") from error


def _name(data):
    return data.split(b"\0", 1)[0].split(b"\xff", 1)[0].decode("ascii", "replace")


def sections(blocks, info=None, regions=None):
    """Razčleni znana polja kopije za prikaz. Neznana polja ostanejo v kopiji."""
    zones, scan, groups, contacts, settings = [], [], [], [], []
    if 0x5C in blocks:
        count = min(blocks[0x5C][1][0], 250)
        for index in range(count):
            page, slot = divmod(index, 28)
            if 0x5C + page not in blocks:
                break
            at = (16 if page == 0 else 0) + slot * 145
            data = blocks[0x5C + page][1][at:at + 145]
            members = struct.unpack_from("<64H", data, 17)[:min(64, data[16])]
            zones.append((index + 1, _name(data[:11]), ", ".join(str(member) for member in members)))
    if 0x11 in blocks:
        data = blocks[0x11][1]
        for index in range(min(data[0], 32)):
            at = 1 + index * 57
            record = data[at:at + 57]
            members = struct.unpack_from("<15H", record, 0x1A)
            scan.append((index + 1, _name(record[:11]),
                         ", ".join(str(member) for member in members if member not in (0, 0xFFFF))))
    if 0x0F in blocks:
        data = blocks[0x0F][1]
        mask, = struct.unpack_from("<I", data)
        for index in range(32):
            if not (mask & (1 << index)):
                continue
            at = 17 + index * 109
            record = data[at:at + 109]
            ids = []
            for offset in range(11, 107, 3):
                number = int.from_bytes(record[offset:offset + 3], "little")
                if number in (0, 0xFFFFFF):
                    break
                ids.append(str(number))
            groups.append((index + 1, _name(record[:11]), ", ".join(ids)))
    for block in range(0x44, 0x49):
        if block not in blocks:
            continue
        data = blocks[block][1]
        for index, at in enumerate(range(1, PAGE - 24, 24), 1):
            name = _name(data[at + 1:at + 17])
            if name:
                number = int.from_bytes(data[at + 18:at + 21], "little")
                kind = {3: "Posamični klic", 4: "Skupinski klic", 5: "Klic vsem"}.get(data[at + 21], "—")
                contacts.append((name, number, kind))
    if info is not None and regions is not None and 0x0F in regions:
        pages = _region_pages(info, 0x0F)
        region = regions[0x0F]
        count = int.from_bytes(region.get(pages.start, EMPTY_PAGE)[:4], "little")
        if count <= len(pages) * 44:
            for index in range(count):
                page, slot = divmod(index, 44)
                at = (16 if page == 0 else 0) + slot * 92
                data = region.get(pages[page], EMPTY_PAGE)[at:at + 92]
                name = _name(data[:16])
                if name:
                    contacts.append((name, int.from_bytes(data[16:19], "little"), "Imenik"))
    if info and info.get(0x01):
        settings.append(("Firmware", info[0x01].rstrip(b"\x00\xff ").decode("ascii", errors="replace")))
    if 0x04 in blocks:
        data = blocks[0x04][1]
        settings.extend((("Prikaz ob vklopu", {0: "Slika", 1: "Besedilo", 2: "Napetost baterije"}.get(data[0], "—")),
                         ("Besedilo ob vklopu, prva vrstica", _name(data[1:15])),
                         ("Besedilo ob vklopu, druga vrstica", _name(data[15:29]))))
        if len(data) > 0x3B:
            if data[0x30] <= 5:
                settings.append(("Svetlost zaslona", str(data[0x30] + 1)))
            colors = ("Bela", "Črna", "Oranžna", "Rdeča", "Rumena", "Zelena", "Cian", "Modra")
            for offset, label in ((0x34, "Barva klicnega znaka"), (0x35, "Barva besedila v pripravljenosti"),
                                  (0x38, "Barva kanala A"), (0x39, "Barva kanala B"),
                                  (0x3A, "Barva cone A"), (0x3B, "Barva cone B")):
                color = data[offset] & 0x0F
                if color < len(colors):
                    settings.append((label, colors[color]))
        gnss = gnss_settings(blocks)
        if gnss is not None:
            enabled, mode, zone, dms, distance_unit, speed_unit = gnss
            settings.extend((("GNSS", "Vklopljen" if enabled else "Izklopljen"),
                             ("Način GNSS", GNSS_MODES[mode] if mode < len(GNSS_MODES) else "Neznan"),
                             ("Časovni pas GNSS", GNSS_ZONES[zone] if zone < len(GNSS_ZONES) else "Neznan"),
                             ("Zapis koordinat", "DMS" if dms else "DDD"),
                             ("Enota razdalje", GNSS_DISTANCE_UNITS[distance_unit])))
            if speed_unit < len(GNSS_SPEED_UNITS):
                settings.append(("Enota hitrosti", GNSS_SPEED_UNITS[speed_unit]))
    return {"zones": zones, "scan": scan, "groups": groups, "contacts": contacts, "settings": settings}


def _frequency(raw: bytes) -> float | None:
    digits = raw[::-1].hex()
    return int(digits) / 100_000 if digits.isdigit() and int(digits) else None


def _tone(raw: bytes):
    """None, CTCSS v Hz (float) ali DCS kot niz, npr. 'D023N'."""
    low, high = raw
    if raw in (b"\xff\xff", b"\x00\x00"):
        return None
    if high & 0x80:
        return f"D{high & 0x0F:X}{low:02X}{'I' if high & 0x40 else 'N'}"
    digits = f"{high:02x}{low:02x}"
    return int(digits) / 10 if digits.isdigit() else None


def decode_channel(record: bytes) -> dict:
    mode, wide = record[0x18] >> 4, bool(record[0x19] & 0x80)
    digital = mode in (1, 3)
    return {
        "name": record[:16].split(b"\0")[0].split(b"\xff")[0].decode("ascii", "replace"),
        "rx": _frequency(record[0x10:0x14]),
        "tx": _frequency(record[0x14:0x18]),
        "digital": digital,
        "power": ("Low", "Medium", "High", "?")[(record[0x18] >> 1) & 3],
        "wide": wide,
        "tx_forbidden": bool(record[0x18] & 0x08),
        "color_code": record[0x1D] & 0x0F if digital else None,
        "slot": 1 + ((record[0x1D] >> 4) & 1) if digital else None,
        "rx_tone": None if digital else _tone(record[0x21:0x23]),
        "tx_tone": None if digital else _tone(record[0x23:0x25]),
    }


def channels(blocks: dict) -> list:
    """Seznam kanalov iz prebranih blokov ({logični blok: (naslov, bajti)})."""
    if CHANNEL_BLOCKS[0] not in blocks:
        raise DM32Error("Blok kanalov manjka.")
    count = struct.unpack_from("<H", blocks[CHANNEL_BLOCKS[0]][1])[0]
    result = []
    for block in CHANNEL_BLOCKS:
        offset = 16 if block == CHANNEL_BLOCKS[0] else 0
        for slot in range((PAGE - 1 - offset) // CHANNEL):
            if len(result) >= count:
                return result
            if block not in blocks:
                raise DM32Error(f"Manjka blok kanalov {block:02X}.")
            at = offset + slot * CHANNEL
            result.append(decode_channel(blocks[block][1][at:at + CHANNEL]))
    return result
