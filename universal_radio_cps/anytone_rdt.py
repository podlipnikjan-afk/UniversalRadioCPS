"""Bralnik kodnih načrtov AnyTone AT-D878UVII (V1299) in AT-D168UV (V1292)."""

import struct
from pathlib import Path

FORMATS = {(b"V1299", b"D878UVII"): "d878uv2", (b"V1292", b"D168UV\0\0"): "d168uv"}
MAX_SIZE = 32 * 1024**2
MAX_HEADER = 32768
VFO_IDS = (4000, 4001)


class RdtError(ValueError):
    pass


def model(head):
    return FORMATS.get((head[:5], head[9:17]))


class Reader:
    def __init__(self, data, pos=0, end=None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end

    def take(self, count):
        start = self.pos
        self.pos += count
        if self.pos > self.end:
            raise RdtError(f"Datoteka RDT je nepopolna pri odmiku 0x{start:X}.")
        return self.data[start:self.pos]

    def uint(self, size=1):
        return int.from_bytes(self.take(size), "little")

    def name(self, limit=16):
        field = self.data[self.pos:min(self.pos + limit, self.end)]
        stop = field.find(b"\0")
        if stop >= 0:
            return self.take(stop + 1)[:-1].decode("cp1252", errors="replace")
        return self.take(limit).decode("cp1252", errors="replace")


def _channel_table(data, start, suffix_size):
    reader = Reader(data, start, len(data) - 5)
    count = reader.uint(2)
    records = []
    prior = -1
    for _ in range(count):
        head = reader.take(48)
        index, rx, shift, tx = struct.unpack_from("<HIBI", head)
        if (not prior < index <= 4001 or not 1_000_000 <= rx <= 130_000_000
                or shift > 2 or head[11] > 3 or head[12] > 3 or head[13] > 1):
            raise RdtError("Tabela kanalov AnyTone ni veljavna.")
        name = reader.name()
        if any(ord(char) < 32 for char in name):
            raise RdtError("Ime kanala AnyTone vsebuje kontrolni znak.")
        reader.take(suffix_size)
        tx = (rx if shift == 0 else rx + tx if shift == 1 else rx - tx)
        records.append((index, rx, tx, name, head))
        prior = index
    if tuple(item[0] for item in records[-2:]) != VFO_IDS:
        raise RdtError("Datoteka AnyTone nima obeh zapisov VFO na koncu tabele kanalov.")
    return records[:-2], reader


def _locate_channels(data, suffix_size):
    # CPS ima spremenljivo dolgo glavo. Kandidati morajo tvoriti celotno tabelo
    # z naraščajočimi indeksi in končnima zapisoma VFO A/B.
    offsets = []
    for start in range(220, min(len(data) - 155, MAX_HEADER)):
        count, index, rx, shift = struct.unpack_from("<HHIB", data, start)
        if not (2 <= count <= 4002 and start + 2 + count * (49 + suffix_size) < len(data)
                and index + count <= 4002 and 1_000_000 <= rx <= 130_000_000 and shift <= 2):
            continue
        offsets.append((count, start))
    selected = None
    for count, start in sorted(offsets, reverse=True):
        if selected is not None and count < len(selected[0]) + 2:
            break
        try:
            records, reader = _channel_table(data, start, suffix_size)
        except RdtError:
            continue
        if selected is not None:
            raise RdtError("Datoteka AnyTone ima več možnih tabel kanalov.")
        selected = records, reader
    if selected is None:
        raise RdtError("Tabele kanalov v datoteki AnyTone RDT ni mogoče prepoznati.")
    return selected


def _refs(indices, mapping):
    """Prazna mesta v seznamih CPS niso sklici na kanal ali kontakt."""
    return list(dict.fromkeys(mapping[index] for index in indices if index in mapping))


def _radio_ids(reader, name_size):
    ids = {}
    for _ in range(reader.uint()):
        index = reader.uint()
        number = reader.uint(3)
        name = reader.name(name_size) or f"ID {number}"
        ids[index] = {"id": f"id{index + 1}", "name": name, "number": number}
    return ids


def _zones(reader, channels, inline_flags):
    zones = []
    count = reader.uint()
    for _ in range(count):
        index, members = reader.take(2)
        refs = _refs((reader.uint(2) for _ in range(members)), channels)
        reader.take(4)  # izbrana kanala A/B v CPS-u
        name = reader.name()
        zones.append({"id": f"zone{index + 1}", "name": name or f"Cona {index + 1}", "A": refs, "B": []})
        if inline_flags:
            reader.take(1)  # zastavica skrite cone
    if not inline_flags:
        reader.take(count)
    return zones


def _scan_lists(reader, channels):
    scans = {}
    for _ in range(reader.uint()):
        index = reader.uint()
        name = reader.name() or f"Skeniranje {index + 1}"
        head = reader.take(12)
        refs = _refs((int.from_bytes(reader.take(3)[1:], "little") for _ in range(head[-1])), channels)
        scans[index] = {"id": f"scan{index + 1}", "name": name, "channels": refs}
    return scans


def _contacts(reader):
    # Analogni imenik ima bajt za dolžino številke in nato ime.
    for _ in range(reader.uint()):
        reader.take(1)
        reader.take(reader.uint())
        reader.name()
    length = reader.uint(2)
    end = reader.pos + length
    if end > reader.end:
        raise RdtError("Tabela digitalnih kontaktov AnyTone je nepopolna.")
    contacts = {}
    while reader.pos < end - 1:
        start = reader.pos
        alert = reader.uint()
        number = reader.uint(3)
        index = reader.uint(2)
        flags = reader.uint()
        # Vsak znak je sedem bitov, od najmanj pomembnega bita naprej.
        packed = int.from_bytes(reader.data[reader.pos:min(end, reader.pos + 14)], "little")
        name = bytes((packed >> (7 * i)) & 127 for i in range(16)).split(b"\0", 1)[0].decode("ascii")
        size = len(name) + (11 if len(name) <= 9 else 10)
        if (start + size > end - 1 or not name or not index
                or not number or any(ord(char) < 32 for char in name) or index - 1 in contacts):
            raise RdtError("Zapis digitalnega kontakta AnyTone ni veljaven.")
        reader.take(size - 7)
        contacts[index - 1] = {"id": f"cont{index}", "name": name, "number": number,
                               "type": "GroupCall" if flags & 0x10 else "PrivateCall", "ring": bool(alert)}
    if length and (reader.pos != end - 1 or reader.take(1) != b"\0"):
        raise RdtError("Zaključek tabele digitalnih kontaktov AnyTone ni veljaven.")
    return contacts


def _group_lists(reader, contacts, d168uv):
    if d168uv:
        reader.take(1)
        reader.take(reader.uint(4))  # podatkovna zbirka klicnih znakov
        reader.take(2)
    else:
        reader.take(8)  # nastavitve sporočil CPS
    for _ in range(reader.uint()):
        reader.take(1)
        reader.name(256)
    reader.take(reader.uint() * 4)  # vnosi DTMF
    group_contacts = {i: item["id"] for i, item in contacts.items() if item["type"] == "GroupCall"}
    groups = {}
    for _ in range(reader.uint()):
        index = reader.uint()
        name = reader.name() or f"Skupina {index + 1}"
        refs = _refs((reader.uint(2) for _ in range(reader.uint())), group_contacts)
        groups[index] = {"id": f"grp{index + 1}", "name": name, "contacts": refs}
    return groups


def _tone(head, offset):
    from chirp.chirp_common import TONES

    mode, ctcss, dcs = struct.unpack_from("<BBH", head, offset)
    if mode == 1:
        if ctcss == 0:
            return None
        if ctcss == 0x33:
            value = struct.unpack_from("<H", head, 26)[0] / 10
        elif 1 <= ctcss <= len(TONES):
            value = TONES[ctcss - 1]
        else:
            raise RdtError(f"Nepoznan indeks tona CTCSS v datoteki AnyTone ({ctcss}).")
        return {"ctcss": f"{value:g} Hz"}
    if mode == 2 and dcs < 1024:
        code = int(f"{dcs & 511:o}")
        return {"dcs": -code if dcs >= 512 else code}
    if mode:
        raise RdtError(f"Nepoznan način tona v datoteki AnyTone ({mode}).")
    return None


def _frequency(value):
    return f"{value // 100000}.{value % 100000:05d} MHz"


def _channel(record, ids, contacts, groups, scans):
    index, rx, tx, name, head = record
    if tx <= 0:
        raise RdtError(f"Oddajna frekvenca kanala {index + 1} v datoteki AnyTone ni veljavna.")
    mode = head[11]
    result = {"id": f"ch{index + 1}", "name": name or f"Kanal {index + 1}",
              "rxFrequency": _frequency(rx), "txFrequency": _frequency(tx),
              "power": ("Low", "Mid", "High", "Max")[head[12]], "rxOnly": bool(head[15])}
    if head[34] in scans:
        result["scanList"] = scans[head[34]]["id"]
    if mode in (0, 2):
        result.update(admit={1: "Tone", 2: "Free"}.get(head[32], "Always"),
                      bandwidth="Wide" if head[13] else "Narrow", rxTone=_tone(head, 18), txTone=_tone(head, 22))
        return {"fm": result}
    result.update(admit={1: "Free", 2: "ColorCode", 3: "ColorCode"}.get(head[32], "Always"),
                  timeSlot="TS2" if head[41] else "TS1", colorCode=head[40])
    for field, lookup, ref in (("radioId", ids, head[30]), ("groupList", groups, head[35] - 1),
                               ("contact", contacts, struct.unpack_from("<H", head, 28)[0])):
        if ref in lookup:
            result[field] = lookup[ref]["id"]
    return {"dmr": result}


def load(path):
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_SIZE + 1)
    radio = model(data)
    if len(data) > MAX_SIZE or radio is None or not data.endswith(data[:5]):
        raise RdtError("Oblika datoteke AnyTone RDT ni podprta.")
    if int.from_bytes(data[5:9], "little") != len(data) - 14:
        raise RdtError("Dolžina v glavi datoteke AnyTone RDT se ne ujema.")
    d168uv = radio == "d168uv"
    records, reader = _locate_channels(data, 35 if d168uv else 27)
    channels = {record[0]: f"ch{record[0] + 1}" for record in records}
    ids = _radio_ids(reader, 32 if d168uv else 16)
    zones = _zones(reader, channels, inline_flags=d168uv)
    scans = _scan_lists(reader, channels)
    contacts = _contacts(reader)
    groups = _group_lists(reader, contacts, d168uv)
    settings = {"defaultID": next(iter(ids.values()))["id"]} if ids else {}
    return {"version": "0.14.0", "settings": settings, "radioIDs": [{"dmr": value} for value in ids.values()],
            "contacts": [{"dmr": value} for value in contacts.values()], "groupLists": list(groups.values()),
            "channels": [_channel(record, ids, contacts, groups, scans) for record in records],
            "zones": zones, "scanLists": list(scans.values())}
