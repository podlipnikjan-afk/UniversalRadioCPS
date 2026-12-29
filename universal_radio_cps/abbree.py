"""Abbree 880 (PD880UV, DMR) brez uradnega CPS-D.

Protokol iz dekompiliranega CPS-D (zakrita .NET koda, 2026-12-01; podrobnosti v docs/abbree-protokol.md):
- USB WinUSB, VID 0xEFFF / PID 0xFFFF, vmesnik 0, bulk OUT/IN; pošiljanje celega sporočila (+ prazen paket,
  če je dolžina večkratnik 64), prejem po 64 B do kratkega paketa.
- »<MODE:CPS>« (odkrito) → »<OK:…«, nato 128 B ničel → 128 B.
- Ostalo AES-128-CBC s PKCS7: privzeti ključ in IV spodaj (geslo postaje: ključ = MD5(geslo)).
- Način: šifriran 1 bajt (0 = branje) → potrditev 0xF0 (odkrito).
- Okvir: 0x7E, ukaz, dolžina (u16 LE), vsebina, 0x00, 0x7F (skupaj dolžina + 6). Podatki o napravi: ukaz 0x52 z vsebino [1, 0].
- Branje: ukaz 0x52 brez vsebine → postaja pošilja okvirje 0x7E 0x44 … (tip zapisa na odmiku 4,
  število zapisov u16 na odmiku 6); vsakega potrdimo z 0xF0; konec je en bajt 0xF2.
- Kanal (tip 19, različica 0): u16 ID, u16 cona, u8 vrsta (0 DMR, 1 analogni, 2/3 mešani), u8, 2 B zastavic,
  u32 RX Hz, u32 TX Hz, 12 B digitalni del, 8 B analogni del, u8 čas oddaje/15, u8, ime UTF-16LE 32 B.
"""
import base64
import json
import re
import struct
import time
import uuid
from contextlib import contextmanager, suppress
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import paths

VID, PID = 0xEFFF, 0xFFFF
KEY = base64.b64decode("Mz1P5tzyCsaTRqcTJ2l7ZQ==")
IV = base64.b64decode("bMrGE1wklnEMvWc6ctCXxg==")
ACK, NAK, DONE = 0xF0, 0xF1, 0xF2
FRAME_START, FRAME_END, DATA = 0x7E, 0x7F, 0x44
CMD_READ, CMD_WRITE = 0x52, 0x57
# Preverjeno na pravi PD880UV fw 1.0.0.5 (2026-12-02): branje = način 1 (0 in 2 dasta NAK, 4 = posodobitev firmwara, NE uporabljati). Zapis še ni preizkušen.
MODE_READ, MODE_WRITE = (1,), (1,)
RECORD_CHANNEL = 19
# Imena (32 B UTF-16) v zapisih: tip → odmik. 14 alarm, 15 kontakt (več zapisov), 17 skupina za sprejem, 20 skeniranje, 21 roam.
NAME_OFFSETS = {14: 9, 15: 8, 17: 36, 20: 43, 21: 39}
RECORD_CONTACT, ALL_CALL = 15, 0xFFFFFF  # DMR ID kontakta: u24 na odmiku 40
RECORD_RX_GROUP = 17
RECORD_SCAN = 20
NO_SCAN_LIST = 255
SCAN_PRIORITY = {"priority_1": 34, "priority_2": 36}
SCAN_PRIORITY_SPECIAL = {254: "Trenutni kanal", 65535: "Brez"}
SCAN_TX_MODES = {0: "Izbrani kanal", 1: "Zadnji aktivni kanal", 2: "Določeni kanal"}
RECORD_GENERAL, RECORD_MESSAGE = 4, 6  # 4: ime postaje (UTF-16, 32 B) + nastavitve; 6: bajt 0 + sporočilo ob vklopu (UTF-16, 512 B)
RECORD_ZONE = 18  # cona: u16 ID, ime UTF-16 na odmiku 4 (32 B), nato zastavice in seznam ID-jev kanalov
GENERAL_OPTIONS = {
    "reject_strange": (44, "Zavrni neznane klice", {"Ne": 0, "Da": 1}),
    "battery_saver": (45, "Varčevanje z baterijo", {"Izključeno": 0, "Vključeno": 2}),
    "disable_leds": (47, "Izklopi lučke", {"Ne": 0, "Da": 1}),
}
CHANNEL_SIZE = 70
CHANNEL_TYPES = {0: "DMR", 1: "Analogni", 2: "Mešani", 3: "Mešani"}
CHANNEL_TIMEOUTS = tuple(range(15, 496, 15))
CHANNEL_POWER = {0: "Nizka", 1: "Visoka", 2: "Srednja"}
CHANNEL_BANDWIDTH = {0: "Široka", 1: "Ozka"}
DMR_CHANNEL_OPTIONS = {
    "color_code": ("Barvna koda DMR", 16, 0, 0xFF, {i: str(i) for i in range(16)}),
    "slot": ("Časovna reža DMR", 17, 0, 3, {0: "1", 1: "2", 2: "Virtualni trunking"}),
    "trunk_slot": ("Oddajna reža virtualnega trunkinga", 17, 2, 3, {0: "Brez", 1: "1", 2: "2"}),
    "voice_priority": ("Prednost govora", 18, 0, 3, {i: str(i) for i in range(4)}),
}
DMR_CHANNEL_REFERENCES = {"rx_group": ("Sprejemna skupina", 24, "B", 255),
                          "tx_contact": ("Oddajni kontakt", 25, "<H", 65535)}
MODELS = {"PD880UV", "PD880UV0"}
MAX_FRAMES = 20000
MAX_READ_BYTES = 16 * 1024**2
MAX_BACKUP = 32 * 1024**2
CPS_DAT_MAGIC = b"ABCDEFGHIJKLMN\x00\x00"
# Vrstni red zapisov CPS. Geslo (tip 3) se pošlje zadnje.
WRITE_ORDER = tuple(range(4, 22))


class AbbreeError(RuntimeError):
    pass


# ------------------------------------------------------------------ šifriranje in okvirji

def _cipher(key=KEY):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    return Cipher(algorithms.AES(key), modes.CBC(IV))


def encrypt(data: bytes, key=KEY) -> bytes:
    from cryptography.hazmat.primitives import padding
    padder = padding.PKCS7(128).padder()
    plain = padder.update(data) + padder.finalize()
    enc = _cipher(key).encryptor()
    return enc.update(plain) + enc.finalize()


def decrypt(data: bytes, key=KEY) -> bytes:
    from cryptography.hazmat.primitives import padding
    dec = _cipher(key).decryptor()
    plain = dec.update(data) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(plain) + unpadder.finalize()


def key_for_password(password: str | None) -> bytes:
    if not password:
        return KEY
    import hashlib
    return hashlib.md5(password.encode("ascii")).digest()


def frame(command: int, payload: bytes | None = None) -> bytes:
    if not payload:
        return bytes([FRAME_START, command, 0, 0, 0, FRAME_END])
    return bytes([FRAME_START, command]) + struct.pack("<H", len(payload)) + payload + bytes([0, FRAME_END])


def parse_data_frame(data: bytes):
    """Okvir s podatki postaje → (tip zapisa, različica, [zapisi]) ali None za prazen okvir."""
    if len(data) < 6 or data[0] != FRAME_START or data[1] != DATA or data[-2:] != b"\x00\x7f":
        raise AbbreeError("Neveljaven okvir podatkov.")
    length = struct.unpack_from("<H", data, 2)[0]
    if len(data) != length + 6:
        raise AbbreeError("Dolžina okvirja se ne ujema.")
    if length == 0:
        return None
    if length < 4:
        raise AbbreeError("Glava zapisov Abbree je nepopolna.")
    count = struct.unpack_from("<H", data, 6)[0]
    if count == 0:
        if length == 4:
            return data[4], data[5], []
        raise AbbreeError("Okvir Abbree vsebuje podatke brez zapisa.")
    if length == 4 or (length - 4) % count:
        raise AbbreeError("Velikost zapisov se ne ujema.")
    size = (length - 4) // count
    records = [data[8 + i * size:8 + (i + 1) * size] for i in range(count)]
    return data[4], data[5], records


def decode_tone(raw: bytes) -> str:
    """BCD, zastavici 0x8/0xC za DCS, 0xFFFF za izklop."""
    if raw in (b"\xff\xff", b"\0\0"):
        return ""
    text = raw[::-1].hex().upper()
    if text[0] in "8C" and re.fullmatch(r"[0-7]{3}", text[1:]):
        return "D" + text[1:] + ("N" if text[0] == "8" else "I")
    if re.fullmatch(r"\d{4}", text) and 600 <= int(text) <= 2600:
        return f"{int(text) / 10:.1f}"
    return f"0x{text}"


def encode_tone(text: str) -> bytes:
    text = text.strip().replace(",", ".").upper()
    if text in ("", "BREZ", "NONE"):
        return b"\xff\xff"
    match = re.fullmatch(r"D([0-7]{3})([NIR])", text)
    if match:
        return bytes.fromhex(("8" if match[2] == "N" else "C") + match[1])[::-1]
    if re.fullmatch(r"\d{2,3}(?:\.\d)?", text) and 60 <= Decimal(text) <= 260:
        return bytes.fromhex(f"{int(Decimal(text) * 10):04d}")[::-1]
    raise AbbreeError("Vnesi ton kot 88.5 (CTCSS), D023N ali D023I (DCS) ali pusti prazno.")


def decode_channel(record: bytes) -> dict:
    """Kanalni zapis (tip 19, različica 0)."""
    if len(record) != CHANNEL_SIZE:
        raise AbbreeError("Kanal Abbree različice 0 mora imeti 70 bajtov.")
    channel_id, zone_id = struct.unpack_from("<HH", record, 0)
    kind = record[4]
    rx_hz, tx_hz = struct.unpack_from("<ii", record, 8)
    name_offset = 16 + 12 + 8 + 2
    name = record[name_offset:name_offset + 32].decode("utf-16-le", "replace").split("\x00")[0]
    return {"id": channel_id, "zone": zone_id, "kind": CHANNEL_TYPES.get(kind, str(kind)),
            "scan_list": record[5] if kind in CHANNEL_TYPES and not (kind == 0 and record[6] & 1) else None,
            "rx": rx_hz / 1_000_000, "tx": tx_hz / 1_000_000, "timeout": record[36] * 15,
            "rekey_delay": record[37], "name": name,
            "power": record[7] & 15, "squelch": record[7] >> 4,
            "bandwidth": record[28] & 1 if kind in (1, 2, 3) else None,
            "rx_tone": decode_tone(record[32:34]) if kind in (1, 2, 3) else "",
            "tx_tone": decode_tone(record[34:36]) if kind in (1, 2, 3) else "",
            "dmr": {field: (record[offset] >> shift) & mask
                    for field, (_, offset, shift, mask, _) in DMR_CHANNEL_OPTIONS.items()} if kind in (0, 2, 3) else {},
            "dmr_references": {field: struct.unpack_from(fmt, record, offset)[0]
                               for field, (_, offset, fmt, _) in DMR_CHANNEL_REFERENCES.items()}
            if kind in (0, 2, 3) else {}}


def modify_channel(record, changes, bands=(), scan_lists=(), *, dmr_references=None):
    """Posodobi izbrana polja, preostale bajte ohrani dobesedno."""
    channel = decode_channel(record)
    if record[4] not in CHANNEL_TYPES or set(changes) - {
            "name", "rx", "tx", "rx_tone", "tx_tone", "scan_list", "timeout", "rekey_delay",
            "power", "squelch", "bandwidth", *DMR_CHANNEL_OPTIONS, *DMR_CHANNEL_REFERENCES}:
        raise AbbreeError("Vrsta kanala ali polje za urejanje v tem zapisu Abbree ni podprto.")
    result = bytearray(record)
    for field in changes.keys() & DMR_CHANNEL_REFERENCES.keys():
        label, offset, fmt, none = DMR_CHANNEL_REFERENCES[field]
        value = changes[field]
        available = (dmr_references or {}).get(field, ())
        if not channel["dmr"] or (value != none and value not in available):
            raise AbbreeError(f"Izberi obstoječi zapis za polje »{label}«.")
        struct.pack_into(fmt, result, offset, value)
    if "trunk_slot" in changes and changes.get("slot", channel["dmr"].get("slot")) != 2:
        raise AbbreeError("Oddajno režo trunkinga nastavi pri izbranem virtualnem trunkingu.")
    for field in changes.keys() & DMR_CHANNEL_OPTIONS.keys():
        label, offset, shift, mask, options = DMR_CHANNEL_OPTIONS[field]
        value = changes[field]
        if not channel["dmr"] or value not in options:
            raise AbbreeError(f"Nastavitev »{label}« ni veljavna za ta kanal.")
        result[offset] = (result[offset] & ~(mask << shift)) | (value << shift)
    if "power" in changes:
        power = changes["power"]
        if power not in CHANNEL_POWER:
            raise AbbreeError("Izberi veljavno stopnjo moči.")
        result[7] = (result[7] & 0xF0) | power
    if "squelch" in changes:
        squelch = changes["squelch"]
        if channel["bandwidth"] is None or squelch not in range(10):
            raise AbbreeError("Stopnja dušenja šuma mora biti med 0 in 9 na analognem ali mešanem kanalu.")
        result[7] = (result[7] & 0x0F) | (squelch << 4)
    if "bandwidth" in changes:
        bandwidth = changes["bandwidth"]
        if channel["bandwidth"] is None or bandwidth not in CHANNEL_BANDWIDTH:
            raise AbbreeError("Izberi veljavno pasovno širino analognega ali mešanega kanala.")
        result[28] = (result[28] & 0xFE) | bandwidth
    if "timeout" in changes:
        timeout = str(changes["timeout"]).strip()
        if timeout not in {str(value) for value in channel_timeouts(channel["kind"])}:
            raise AbbreeError("Izberi časovnik oddaje v korakih po 15 sekund.")
        result[36] = int(timeout) // 15
    if "rekey_delay" in changes:
        delay = str(changes["rekey_delay"]).strip()
        if not delay.isascii() or not delay.isdigit() or len(delay) > 3 or int(delay) > 255:
            raise AbbreeError("Premor pred ponovno oddajo mora biti od 0 do 255 sekund.")
        result[37] = int(delay)
    if "scan_list" in changes:
        scan = changes["scan_list"]
        if channel["scan_list"] is None or (scan != NO_SCAN_LIST and scan not in scan_lists):
            raise AbbreeError("Izberi obstoječi seznam skeniranja za ta kanal.")
        result[5] = scan
    if "name" in changes and changes["name"] != channel["name"]:
        name = changes["name"].strip()
        label = name.encode("utf-16-le")
        if not label or len(label) > 32 or any(ord(char) < 32 for char in name):
            raise AbbreeError("Ime kanala mora imeti od 1 do 16 znakov UTF-16, brez kontrolnih znakov.")
        result[38:70] = label.ljust(32, b"\0")
    for field, offset in (("rx", 8), ("tx", 12)):
        if field in changes:
            try:
                value = Decimal(str(changes[field]).replace(",", ".")) * 1_000_000
            except InvalidOperation as error:
                raise AbbreeError("Frekvenco vnesi v MHz, na primer 145.500.") from error
            if not value.is_finite() or not 1 <= value <= 2**31 - 1 or value != value.to_integral_value():
                raise AbbreeError("Frekvenca mora biti pozitivna in natančna do enega Hz.")
            previous = struct.unpack_from("<i", record, offset)[0]
            if value != previous and bands and not any(low <= value <= high for low, high in bands):
                raise AbbreeError("Frekvenca je izven območij, ki jih je sporočila postaja.")
            struct.pack_into("<i", result, offset, int(value))
    for field, offset in (("rx_tone", 32), ("tx_tone", 34)):
        if field in changes and changes[field] != channel[field]:
            if record[4] not in (1, 2, 3):
                raise AbbreeError("Toni so na voljo za analogne in mešane kanale.")
            result[offset:offset + 2] = encode_tone(changes[field])
    return bytes(result)


def channel_timeouts(kind):
    return (*CHANNEL_TIMEOUTS, 510) if kind == "Analogni" else CHANNEL_TIMEOUTS


def decode_zone(record: bytes) -> dict:
    if len(record) < 36:
        raise AbbreeError("Zapis cone Abbree je prekratek.")
    members = []
    if len(record) == 172:  # 36: bitna slika zasedenih mest (64 b), 44: 64 x u16 ID kanala
        used = int.from_bytes(record[36:44], "little")
        members = [struct.unpack_from("<H", record, 44 + 2 * slot)[0] for slot in range(64) if used >> slot & 1]
    return {"id": struct.unpack_from("<H", record)[0],
            "name": record[4:36].decode("utf-16-le", "replace").split("\x00")[0], "members": members}


def decode_contact(record: bytes) -> dict:
    return {"name": decode_name(RECORD_CONTACT, record), "dmr_id": int.from_bytes(record[40:43], "little")}


def rx_group_contacts(profile) -> dict[int, str]:
    """Interni ID-ji digitalnih skupinskih kontaktov, ki jih CPS ponudi sprejemni skupini."""
    return {struct.unpack_from("<H", record)[0]: decode_name(RECORD_CONTACT, record)
            for version, record in _records(profile).get(RECORD_CONTACT, ())
            if version == 0 and len(record) == 43 and record[2] == 1}


def dmr_reference_names(profile):
    records = _records(profile)
    return {
        "rx_group": {struct.unpack_from("<H", record)[0]: decode_name(RECORD_RX_GROUP, record)
                     for version, record in records.get(RECORD_RX_GROUP, ())
                     if version == 0 and len(record) == 68 and struct.unpack_from("<H", record)[0] < 255},
        "tx_contact": {struct.unpack_from("<H", record)[0]: decode_name(RECORD_CONTACT, record)
                       for version, record in records.get(RECORD_CONTACT, ())
                       if version == 0 and len(record) == 43 and record[2] in (1, 2, 3)
                       and record[:2] != b"\xff\xff"},
    }


def scan_list_names(profile) -> dict[int, str]:
    return {record[0]: decode_name(RECORD_SCAN, record)
            for version, record in _records(profile).get(RECORD_SCAN, ())
            if version == 0 and len(record) == 75 and record[0] < 128}


def _new_scan_list(number, changes, channels):
    record = bytearray(75)
    record[:3] = bytes([number, 1, 254])
    record[34:38] = b"\xff" * 4
    record[39:43] = b"\x06\x04\xfe\x00"
    return modify_scan(bytes(record), changes, channels)


def rx_group_members(record: bytes) -> list[int]:
    if len(record) != 68 or record[2] > 16:
        raise AbbreeError("Zapis sprejemne skupine Abbree ni podprt.")
    return list(struct.unpack_from(f"<{record[2]}H", record, 4))


def scan_members(record: bytes) -> list[int]:
    # Član 0 je rezerviran za oznako trenutnega kanala, ki jo CPS preskoči pri uvozu.
    if len(record) != 75 or not 1 <= record[1] <= 16 or record[2:4] != b"\xfe\x00":
        raise AbbreeError("Zapis seznama skeniranja Abbree ni podprt.")
    return list(struct.unpack_from(f"<{record[1] - 1}H", record, 4))


def modify_scan(record, changes, channels):
    remaining = dict(changes)
    if {"tx_mode", "tx_channel"} & remaining.keys():
        if len(record) != 75:
            raise AbbreeError("Način oddaje v tem zapisu skeniranja ni podprt.")
        old_channel = struct.unpack_from("<H", record, 41)[0]
        mode = remaining.pop("tx_mode", (record[40] >> 3) & 3)
        channel = remaining.pop("tx_channel", old_channel)
        if mode not in SCAN_TX_MODES:
            raise AbbreeError("Izberi veljaven način oddaje med skeniranjem.")
        if (mode == 2 or channel != old_channel) and channel not in channels:
            raise AbbreeError("Izberi obstoječi kanal za oddajo med skeniranjem.")
        record = record[:40] + bytes([(record[40] & ~0x18) | (mode << 3)]) + struct.pack("<H", channel) + record[43:]
    if SCAN_PRIORITY.keys() & remaining.keys() or "members" in remaining:
        old_choices = {field: struct.unpack_from("<H", record, offset)[0]
                       for field, offset in SCAN_PRIORITY.items()} if len(record) == 75 else {}
        old_members = scan_members(record)
        members = remaining.get("members", old_members)
        priorities = {field: remaining.pop(field, old) for field, old in old_choices.items()}
        for field, choice in priorities.items():
            old = old_choices[field]
            if choice not in SCAN_PRIORITY_SPECIAL and choice not in members and (choice != old or old in old_members):
                raise AbbreeError("Prednostni kanal mora biti član seznama skeniranja.")
        first, second = priorities.values()
        if first == second and first != 65535 and priorities != old_choices:
            raise AbbreeError("Izberi različna prednostna kanala.")
        for field, offset in SCAN_PRIORITY.items():
            if priorities[field] != old_choices[field]:
                record = record[:offset] + struct.pack("<H", priorities[field]) + record[offset + 2:]
    if "stay_time" in remaining:
        if len(record) != 75:
            raise AbbreeError("Čas zadržanja v tem zapisu skeniranja ni podprt.")
        try:
            ticks = Decimal(str(remaining.pop("stay_time")).replace(",", ".")) * 2
            if not ticks.is_finite() or not 1 <= ticks <= 20 or ticks != int(ticks):
                raise ValueError
        except (InvalidOperation, ValueError) as error:
            raise AbbreeError("Čas zadržanja mora biti od 0,5 do 10 sekund v korakih po 0,5 s.") from error
        record = record[:39] + bytes([int(ticks)]) + record[40:]
    if "members" in remaining:
        members = remaining.pop("members")
        previous = scan_members(record)
        if (len(members) > 15 or len(set(members)) != len(members)
                or set(members) - ({channel for channel in channels if channel < 254} | set(previous))):
            raise AbbreeError("Izberi do 15 različnih kanalov za skeniranje.")
        active = struct.pack(f"<{len(members)}H", *members)
        slots = active.ljust(max(len(previous), len(members)) * 2, b"\0")
        record = record[:1] + bytes([len(members) + 1]) + record[2:4] + slots + record[4 + len(slots):]
    return modify_name(RECORD_SCAN, record, remaining) if remaining else record


def modify_rx_group(record, changes, contacts):
    remaining = dict(changes)
    if "members" in remaining:
        members = remaining.pop("members")
        previous = rx_group_members(record)
        if len(members) > 16 or len(set(members)) != len(members) or set(members) - contacts.keys() - set(previous):
            raise AbbreeError("Izberi do 16 različnih skupinskih kontaktov.")
        active = struct.pack(f"<{len(members)}H", *members)
        slots = active.ljust(max(len(previous), len(members)) * 2, b"\0")
        record = record[:2] + bytes([len(members)]) + record[3:4] + slots + record[4 + len(slots):]
    return modify_name(RECORD_RX_GROUP, record, remaining) if remaining else record


def modify_zone(record, changes):
    """Preimenuje cono ali nastavi njene kanale; preostale bajte ohrani dobesedno."""
    if set(changes) - {"name", "members"}:
        raise AbbreeError("Pri coni sta podprta ime in seznam kanalov.")
    if "members" in changes:
        members = [int(value) for value in changes["members"]]
        if len(record) != 172 or not 1 <= len(members) <= 64 or len(set(members)) != len(members) \
                or not all(0 <= value <= 0xFFFF for value in members):
            raise AbbreeError("Cona mora imeti od 1 do 64 različnih kanalov.")
        slots = struct.pack("<64H", *members, *[0] * (64 - len(members)))
        record = record[:36] + ((1 << len(members)) - 1).to_bytes(8, "little") + slots + record[172:]
        if "name" not in changes:
            return record
    name = changes.get("name", decode_zone(record)["name"]).strip()
    label = name.encode("utf-16-le")
    if not label or len(label) > 30 or any(ord(char) < 32 for char in name):
        raise AbbreeError("Ime cone mora imeti od 1 do 15 znakov, brez kontrolnih znakov.")
    return record[:4] + label.ljust(32, b"\x00") + record[36:]


def decode_name(kind: int, record: bytes) -> str:
    offset = NAME_OFFSETS[kind]
    return record[offset:offset + 32].decode("utf-16-le", "replace").split("\x00")[0]


def modify_name(kind: int, record: bytes, changes) -> bytes:
    """Preimenuje alarm/kontakt/skupino/skeniranje/roam; preostale bajte ohrani dobesedno."""
    if set(changes) - ({"name", "dmr_id"} if kind == RECORD_CONTACT else {"name"}):
        raise AbbreeError("Pri tem zapisu je podprto samo preimenovanje.")
    if "dmr_id" in changes:
        text = str(changes["dmr_id"]).strip()
        if not text.isdigit() or not 1 <= int(text) < ALL_CALL or decode_contact(record)["dmr_id"] == ALL_CALL:
            raise AbbreeError("DMR ID kontakta mora biti med 1 in 16777214 (All Call se ne spreminja).")
        record = record[:40] + int(text).to_bytes(3, "little") + record[43:]
        if "name" not in changes:
            return record
    offset = NAME_OFFSETS[kind]
    name = changes["name"].strip()
    label = name.encode("utf-16-le")
    if not label or len(label) > 32 or any(ord(char) < 32 for char in name):
        raise AbbreeError("Ime mora imeti od 1 do 16 znakov, brez kontrolnih znakov.")
    return record[:offset] + label.ljust(32, bytes([0])) + record[offset + 32:]


def decode_general_ids(record: bytes) -> dict:
    return {"device_id": int.from_bytes(record[32:36], "little"), "repeater_id": int.from_bytes(record[36:40], "little")}


def general_options(record):
    for field, (offset, title, labels) in GENERAL_OPTIONS.items():
        if len(record) > offset:
            current = next((name for name, value in labels.items() if value == record[offset]), None)
            if current is not None:
                yield field, title, current


def decode_radio_text(kind: int, record: bytes) -> str:
    start, size = (0, 32) if kind == RECORD_GENERAL else (1, 512)
    return record[start:start + size].decode("utf-16-le", "replace").split("\x00")[0]


def modify_radio_text(kind: int, record: bytes, changes) -> bytes:
    """Ime postaje (tip 4) ali sporočilo ob vklopu (tip 6): spremeni samo besedilo, preostale bajte ohrani."""
    numbers = {"device_id": 32, "repeater_id": 36} if kind == RECORD_GENERAL else {}
    options = GENERAL_OPTIONS if kind == RECORD_GENERAL else {}
    if set(changes) - {"text", *numbers, *options}:
        raise AbbreeError("Izbrano polje v tem zapisu ni podprto.")
    record = bytearray(record)
    for field, offset in numbers.items():
        if field in changes:
            value = int(changes[field])
            if not 0 <= value <= 0xFFFFFF:
                raise AbbreeError("ID mora biti med 0 in 16777215.")
            record[offset:offset + 4] = value.to_bytes(4, "little")
    for field, (offset, title, labels) in options.items():
        if field in changes:
            value = changes[field]
            if len(record) <= offset or record[offset] not in labels.values() or value not in labels:
                raise AbbreeError(f"Nastavitev »{title}« ni podprta v tej kopiji.")
            record[offset] = labels[value]
    record = bytes(record)
    if "text" not in changes:
        return record
    start, size = (0, 32) if kind == RECORD_GENERAL else (1, 512)
    text = changes["text"].strip()
    label = text.encode("utf-16-le")
    if (not label and kind == RECORD_GENERAL) or len(label) > size or any(ord(char) < 32 for char in text):
        raise AbbreeError(f"Besedilo mora imeti do {size // 2} znakov brez kontrolnih znakov (ime ne sme biti prazno).")
    return record[:start] + label.ljust(size, bytes(2)[:1]) + record[start + size:]


# ------------------------------------------------------------------ USB

def usb_devices() -> list:
    """Vse priklopljene postaje Abbree 880."""
    import usb.backend.libusb1
    import usb.core
    dll = None
    here = Path(__file__).resolve().parent
    for candidate in (here / "dmrconf" / "libusb-1.0.dll", here.parent / "vendor" / "dmrconf" / "libusb-1.0.dll"):
        if candidate.is_file():
            dll = str(candidate)
            break
    backend = usb.backend.libusb1.get_backend(find_library=lambda _name: dll) if dll else None
    return list(usb.core.find(find_all=True, idVendor=VID, idProduct=PID, backend=backend))


class Link:
    """WinUSB povezava prek libusb (pyusb) z vgrajenim libusb-1.0.dll."""

    def __init__(self, key=KEY, device=None):
        devices = [device] if device is not None else usb_devices()
        if len(devices) != 1:
            raise AbbreeError("Prižgi in prek USB priklopi samo eno postajo Abbree 880.")
        self.device = devices[0]
        import usb.util
        try:
            interface = self.device.get_active_configuration()[(0, 0)]
            endpoints = {usb.util.endpoint_direction(ep.bEndpointAddress): ep for ep in interface
                         if usb.util.endpoint_type(ep.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK}
            self.out, self.inp = endpoints[usb.util.ENDPOINT_OUT], endpoints[usb.util.ENDPOINT_IN]
        except (KeyError, usb.core.USBError) as error:
            self.close()
            raise AbbreeError("Vmesnik USB Abbree ni dostopen. Preveri gonilnik WinUSB.") from error
        self.key = key

    def send(self, data: bytes, encrypted=True):
        payload = encrypt(data, self.key) if encrypted else data
        if self.out.write(payload, timeout=3000) != len(payload):
            raise AbbreeError("USB ni prenesel celotnega okvirja Abbree.")
        if len(payload) % 64 == 0:
            self.out.write(b"", timeout=3000)

    def receive(self, encrypted=True) -> bytes:
        data = bytearray()
        while True:
            chunk = bytes(self.inp.read(64, timeout=5000))
            data.extend(chunk)
            if len(data) > 65568:
                raise AbbreeError("Okvir Abbree je predolg.")
            if len(chunk) < 64:
                break
        try:
            return decrypt(bytes(data), self.key) if encrypted and len(data) > 1 else bytes(data)
        except ValueError as error:
            raise AbbreeError("Šifriran odgovor Abbree je neveljaven. Preveri geslo postaje.") from error

    def close(self):
        import usb.util
        usb.util.dispose_resources(self.device)


@contextmanager
def _connection(key, factory):
    link = factory(key)
    try:
        yield link
    finally:
        link.close()


def _ack(link, message):
    if link.receive(encrypted=False) != bytes([ACK]):
        raise AbbreeError(message)


def _device_info(data):
    item = parse_data_frame(data)
    if not item or item[0] != 1 or len(item[2]) != 1 or len(item[2][0]) not in (20, 24):
        raise AbbreeError("Postaja Abbree ni vrnila veljavnih podatkov o modelu.")
    _, version, (record,) = item
    model = record[:8].rstrip(b" \0").decode("ascii", errors="replace")
    if model not in MODELS:
        raise AbbreeError("Priklopljena postaja se ni predstavila kot Abbree PD880UV.")
    if (version == 0 and len(record) != 20) or (version != 0 and len(record) != 24):
        raise AbbreeError("Različica glave Abbree se ne ujema z velikostjo zapisa.")
    bounds = struct.unpack_from("<HHHH" if version else "<HH", record, 12)
    bands = [(low * 1_000_000, high * 1_000_000) for low, high in zip(bounds[::2], bounds[1::2])
             if 10 <= low < high <= 1300]
    return model, bands


def _enter(link, mode):
    link.send(b"<MODE:CPS>", encrypted=False)
    if not link.receive(encrypted=False).startswith(b"<OK:"):
        raise AbbreeError("Postaja ni sprejela programskega načina.")
    link.send(bytes(128), encrypted=False)
    if len(link.receive(encrypted=False)) != 128:
        raise AbbreeError("Postaja se ni pravilno odzvala.")
    for candidate in mode:
        link.send(bytes([candidate]))
        if link.receive(encrypted=False) == bytes([ACK]):
            break
    else:
        raise AbbreeError("Postaja je zavrnila programski način. Preveri geslo.")
    link.send(frame(CMD_READ, b"\x01\x00"))
    info = link.receive()
    model, _bands = _device_info(info)
    return model, info


def _profile(model, frames, info=None):
    bands = _device_info(info)[1] if info is not None else ()
    channels = []
    for data in frames:
        parsed = parse_data_frame(data)
        if parsed and parsed[:2] == (RECORD_CHANNEL, 0):
            channels.extend(decode_channel(raw) for raw in parsed[2])
    return {"model": model, "channels": channels, "frames": frames, "device_info": info, "bands": bands}


def _read(link, progress=None):
    model, info = _enter(link, MODE_READ)
    link.send(frame(CMD_READ))
    frames = []
    total = 0
    try:
        for _ in range(MAX_FRAMES + 1):
            data = link.receive()
            if data == bytes([DONE]):
                return _profile(model, frames, info)
            total += len(data)
            if len(frames) == MAX_FRAMES or total > MAX_READ_BYTES:
                raise AbbreeError("Podatki postaje Abbree presegajo dovoljeno velikost kopije.")
            parse_data_frame(data)
            frames.append(data)
            link.send(bytes([ACK]), encrypted=False)
            if progress:
                progress(min(95, len(frames)))
    except Exception:
        with suppress(Exception):
            link.send(bytes([NAK]), encrypted=False)
        raise


def read_radio(password: str | None = None, link=None, progress=None) -> dict:
    """Prebere postajo in shrani celotno surovo kopijo, ki jo vrne CPS."""
    if link is not None:
        result = _read(link, progress)
    else:
        with _connection(key_for_password(password), Link) as connection:
            result = _read(connection, progress)
    result["backup"] = str(save_backup(result))
    return result


def apply_changes(profile, changes):
    """Vrne osnutek in ohrani bajte vseh drugih zapisov."""
    remaining = dict(changes)
    scan_edits = {key[1]: remaining.pop(key) for key in changes if key[0] == "scan"}
    scan_lists = scan_list_names(profile)
    added = {number for number, values in scan_edits.items() if values.get("add")}
    removed = {number for number, values in scan_edits.items() if values.get("remove")}
    if (added & (scan_lists.keys() | removed) or removed - scan_lists.keys()
            or any(not 0 <= number < 128 for number in scan_edits)
            or (removed and not (scan_lists.keys() - removed or added))):
        raise AbbreeError("Seznama ni mogoče dodati ali odstraniti. Postaja mora imeti vsaj en seznam.")
    if removed and any(version != 0 or len(record) != CHANNEL_SIZE
                       for version, record in _records(profile).get(RECORD_CHANNEL, ())):
        raise AbbreeError("Sklicev neznane različice kanala ni mogoče preveriti.")
    scan_choices = (scan_lists.keys() | added) - removed
    references = (dmr_reference_names(profile)
                  if any(DMR_CHANNEL_REFERENCES.keys() & values.keys() for values in changes.values()) else None)
    channels = {channel["id"] for channel in profile.get("channels", ())}
    edited_channels = set()
    frames = []
    seen = {}  # zaporedna številka zapisa po tipu, čez vse okvirje
    for data in profile["frames"]:
        parsed = parse_data_frame(data)
        if parsed and parsed[:2] == (RECORD_CHANNEL, 0):
            records = []
            for record in parsed[2]:
                pair = struct.unpack_from("<HH", record)
                if pair in edited_channels:
                    raise AbbreeError("Kopija vsebuje podvojen ID izbranega kanala v isti coni.")
                edited = remaining.pop(pair, None)
                if edited is not None:
                    edited_channels.add(pair)
                updated = modify_channel(record, edited, profile.get("bands", ()), scan_choices,
                                         dmr_references=references) if edited is not None else record
                if removed and decode_channel(updated)["scan_list"] in removed:
                    raise AbbreeError("Seznam je še dodeljen kanalu. Najprej spremeni dodelitev na kanalu.")
                records.append(updated)
            data = frame(DATA, data[4:8] + b"".join(records))
        elif parsed and parsed[1] == 0 and parsed[0] in NAME_OFFSETS:
            records = []
            for index, record in enumerate(parsed[2], seen.get(parsed[0], 0)):
                seen[parsed[0]] = index + 1
                edited = remaining.pop(("rec", parsed[0], index), None)
                if parsed[0] == RECORD_SCAN and len(record) == 75:
                    number = record[0]
                    stable_edit = scan_edits.pop(number, None)
                    if number in removed:
                        continue
                    if stable_edit is not None:
                        edited = {**(edited or {}), **stable_edit}
                if edited is not None:
                    if parsed[0] == RECORD_RX_GROUP:
                        record = modify_rx_group(record, edited, rx_group_contacts(profile))
                    elif parsed[0] == RECORD_SCAN:
                        record = modify_scan(record, edited, channels)
                    else:
                        record = modify_name(parsed[0], record, edited)
                records.append(record)
            if not records and parsed[0] == RECORD_SCAN and parsed[2]:
                continue
            data = frame(DATA, data[4:6] + struct.pack("<H", len(records)) + b"".join(records))
        elif parsed and parsed[:2] in ((RECORD_GENERAL, 0), (RECORD_MESSAGE, 0)):
            records = []
            for record in parsed[2]:
                edited = remaining.pop(("radio", parsed[0]), None)
                records.append(modify_radio_text(parsed[0], record, edited) if edited is not None else record)
            data = frame(DATA, data[4:8] + b"".join(records))
        elif parsed and parsed[:2] == (RECORD_ZONE, 0):
            records = []
            for record in parsed[2]:
                edited = remaining.pop(("zone", struct.unpack_from("<H", record)[0]), None)
                records.append(modify_zone(record, edited) if edited is not None else record)
            data = frame(DATA, data[4:8] + b"".join(records))
        frames.append(data)
    for number in sorted(added):
        values = {key: value for key, value in scan_edits.pop(number).items() if key != "add"}
        new_record = _new_scan_list(number, values, channels)
        position = next((i for i, data in enumerate(frames)
                         if (parsed := parse_data_frame(data)) and parsed[0] > RECORD_SCAN), len(frames))
        frames.insert(position, frame(DATA, bytes([RECORD_SCAN, 0, 1, 0]) + new_record))
    if remaining or scan_edits:
        raise AbbreeError("Izbranega kanala v trenutni kopiji Abbree ni več.")
    known = {struct.unpack_from("<H", data, 8 + i * CHANNEL_SIZE)[0]
             for data in frames if (p := parse_data_frame(data)) and p[:2] == (RECORD_CHANNEL, 0)
             for i in range(len(p[2]))}
    for key, values in changes.items():
        if key[0] == "zone" and set(map(int, values.get("members", ()))) - known:
            raise AbbreeError("V coni je kanal, ki ga v postaji ni.")
    return _profile(profile["model"], frames, profile.get("device_info"))


def _records(profile):
    entries = {}
    for data in profile["frames"]:
        parsed = parse_data_frame(data)
        if parsed:
            kind, version, records = parsed
            entries.setdefault(kind, []).extend((version, record) for record in records)
    return {kind: records for kind, records in entries.items() if records}


def _write_commands(profile, key):
    entries = _records(profile)
    kinds = entries.keys()
    if not {4, 18, RECORD_CHANNEL} <= kinds or kinds - {1, 2, *WRITE_ORDER}:
        raise AbbreeError("Kopija Abbree ne vsebuje prepoznanega celotnega kodnega načrta za povratni zapis.")
    channel_records = entries[RECORD_CHANNEL]
    if any(version != 0 for version, _record in channel_records):
        raise AbbreeError("Različica kanala Abbree v tej kopiji ni podprta za zapis.")
    channels = [struct.unpack_from("<HH", record) for _version, record in channel_records]
    if len(channels) != len(set(channels)):
        raise AbbreeError("Kopija vsebuje podvojen ID kanala v isti coni.")
    commands = []
    for kind in WRITE_ORDER:
        if kind == 6 and kind not in kinds:
            commands.append(frame(CMD_WRITE, bytes([6, 0, 0, 0])))
        for version, record in entries.get(kind, ()):
            commands.append(frame(CMD_WRITE, bytes([kind, version, 1, 0]) + record))
    commands.append(frame(CMD_WRITE, b"\x03\x00\x01\x00" + key))
    return commands


def write_channels(profile, changes, password=None, progress=None, *, factory=Link, restore_on_failure=False,
                   desired_profile=None):
    """Preizkusni zapis CPS. Sveža kopija, preverjena postaja, zapis in ponovna primerjava."""
    key = key_for_password(password)
    with _connection(key, factory) as link:
        before = _read(link)
    before_path = save_backup(before)
    if before["device_info"] != profile.get("device_info") or _records(before) != _records(profile):
        raise AbbreeError("Postaja ali njene nastavitve so se spremenile. Znova preberi kanale pred zapisom.")
    if not before["bands"] and any({"rx", "tx"} & set(values) for values in changes.values()):
        raise AbbreeError("Območja frekvenc te postaje ni bilo mogoče potrditi.")
    if desired_profile is None:
        expected = apply_changes(before, changes)
    else:
        desired_records, live_records = _records(desired_profile), _records(before)
        if (desired_profile.get("device_info") != before["device_info"] or
                any(desired_records.get(kind) != live_records.get(kind) for kind in (1, 2))):
            raise AbbreeError("Kopija in postaja se razlikujeta po različici ali podatkih naprave.")
        expected = desired_profile
    started = False

    def send(profile, report):
        nonlocal started
        commands = _write_commands(profile, key)
        with _connection(key, factory) as link:
            try:
                _model, info = _enter(link, MODE_WRITE)
                if info != before["device_info"]:
                    raise AbbreeError("Priklopljena postaja se je pred zapisom zamenjala.")
                started = True
                for index, command in enumerate(commands, 1):
                    link.send(command)
                    _ack(link, f"Postaja je zavrnila zapis {index}/{len(commands)}.")
                    if report:
                        report(5 + 80 * index / len(commands))
                link.send(bytes([DONE]), encrypted=False)
            except Exception:
                with suppress(Exception):
                    link.send(bytes([NAK]), encrypted=False)
                raise

    try:
        if progress:
            progress(5)
        send(expected, progress)
        if progress:
            progress(90)
        time.sleep(1)
        with _connection(key, factory) as link:
            after = _read(link)
        after_path = save_backup(after)
        if after["device_info"] != before["device_info"] or _records(after) != _records(expected):
            raise AbbreeError(f"Ponovno prebrani zapisi se ne ujemajo. Kopija po zapisu: {after_path}.")
    except Exception as error:
        if restore_on_failure and started:
            try:
                time.sleep(1)
                send(before, None)
                time.sleep(1)
                with _connection(key, factory) as link:
                    restored = _read(link)
                if restored["device_info"] != before["device_info"] or _records(restored) != _records(before):
                    raise AbbreeError("Ponovno prebrana vsebina se razlikuje od kopije.")
            except Exception as restore_error:
                raise AbbreeError(f"Zapis ni uspel. Vrnitve ni bilo mogoče potrditi. Ohrani kopijo {before_path}. "
                                  f"Podrobnosti: {restore_error}") from error
            raise AbbreeError(f"Zapis ni uspel. Prejšnja vsebina je vrnjena in preverjena. Podrobnosti: {error}") from error
        raise AbbreeError(f"Zapis Abbree ni potrjen. Varnostna kopija pred zapisom: {before_path}. {error}") from error
    after["backup"] = str(after_path)
    if restore_on_failure:
        after["previous_backup"] = str(before_path)
    return after


def save_profile(result: dict, target: Path) -> Path:
    data = {"model": result["model"], "frames": [base64.b64encode(f).decode() for f in result["frames"]]}
    if result.get("device_info") is not None:
        data["device_info"] = base64.b64encode(result["device_info"]).decode()
    return _save_bytes(target, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))


def _save_bytes(target: Path, data: bytes) -> Path:
    stage = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        stage.write_bytes(data)
        stage.replace(target)
    finally:
        stage.unlink(missing_ok=True)
    return target


def save_cps_dat(profile: dict, target: Path) -> Path:
    """Izvozi osnutek z metapodatki CPS-D, ohranjenimi iz uvožene datoteke."""
    info = profile.get("device_info")
    if not info or not _records(profile).get(2):
        raise AbbreeError("Izvoz CPS-D zahteva osnutek iz obstoječe datoteke CPS-D .dat.")
    if _device_info(info)[0] != profile["model"]:
        raise AbbreeError("Model v glavi osnutka se ne ujema.")
    # CPS-D pričakuje različico 0 tudi pri 24-bajtnem zapisu modela.
    info = info[:5] + b"\x00" + info[6:]
    payload = uuid.uuid4().bytes_le + b"".join(profile["frames"])
    data = CPS_DAT_MAGIC + encrypt(info) + encrypt(payload)
    if len(data) > MAX_BACKUP:
        raise AbbreeError("Izvoz CPS-D je prevelik.")
    return _save_bytes(target, data)


def save_backup(result: dict) -> Path:
    folder = paths.backup_dir() / "Abbree"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"abbree_{datetime.now():%Y%m%d-%H%M%S}_{uuid.uuid4().hex[:8]}.abbree"
    return save_profile(result, target)


def open_profile(path: Path) -> dict:
    path = Path(path)
    with path.open("rb") as stream:
        raw = stream.read(MAX_BACKUP + 1)
    if len(raw) > MAX_BACKUP:
        raise AbbreeError("Kopija Abbree je prevelika.")
    if path.suffix.casefold() == ".dat":
        result = _open_cps_dat(raw)
        result["backup"] = str(path)
        return result
    try:
        data = json.loads(raw)
        model = data["model"]
        frames = data["frames"]
        if model not in MODELS or not isinstance(frames, list) or len(frames) > MAX_FRAMES:
            raise ValueError
        raw_frames = [base64.b64decode(value, validate=True) for value in frames]
        info = base64.b64decode(data["device_info"], validate=True) if "device_info" in data else None
        if info is not None and _device_info(info)[0] != model:
            raise ValueError
    except (ValueError, KeyError, TypeError) as error:
        raise AbbreeError("Datoteka ni veljavna kopija Abbree 880.") from error
    result = _profile(model, raw_frames, info)
    result["backup"] = str(path)
    return result


def _open_cps_dat(raw: bytes) -> dict:
    """Pretvori izvoz CPS-D v profil in ohrani tudi zapise, ki jih še ne urejamo."""
    try:
        if not raw.startswith(CPS_DAT_MAGIC) or len(raw) <= 64 or len(raw) % 16:
            raise ValueError
        info = decrypt(raw[16:64])
        # CPS-D 1.0.53 shrani 24-bajtno glavo z oznako 0, na žici je ta glava različica 1.
        if parse_data_frame(info) and info[4:8] == b"\x01\x00\x01\x00" and len(info) == 34:
            info = info[:5] + b"\x01" + info[6:]
        model, _bands = _device_info(info)
        payload = decrypt(raw[64:])[16:]
        frames = []
        cursor = 0
        while cursor < len(payload):
            if len(payload) - cursor < 6 or len(frames) >= MAX_FRAMES:
                raise ValueError
            end = cursor + 6 + struct.unpack_from("<H", payload, cursor + 2)[0]
            data = payload[cursor:end]
            parse_data_frame(data)
            frames.append(data)
            cursor = end
        if not frames:
            raise ValueError
        return _profile(model, frames, info)
    except (ValueError, AbbreeError) as error:
        raise AbbreeError("Datoteka ni veljaven izvoz CPS-D za Abbree PD880UV.") from error
