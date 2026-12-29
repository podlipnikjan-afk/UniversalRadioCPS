"""Varnostna kopija po namestitvi in prenos kanalov DM-1701 v OpenGD77."""

import hashlib
import struct
import tempfile
import zlib
from datetime import datetime
from pathlib import Path

from . import dm1701_firmware as firmware, dmr, paths

RADIO = "openuv380"


def backup_running_radio(job):
    root = paths.backup_dir()
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".opengd77-", dir=root) as folder:
        stage = Path(folder) / "podatki"
        stage.mkdir()
        with firmware._running_radio() as (port, block_size):
            info = firmware._read_serial(port, 9, 0, 0)
            if len(info) < 44 or int.from_bytes(info[40:42], "little") != 0x4018:
                raise firmware.FirmwareError("Velikosti SPI pomnilnika DM-1701 ni mogoče potrditi.")
            regions = (("SPI", 1, 16 * 1024**2), ("EEPROM", 2, 64 * 1024), ("MCU-ROM", 5, 1024**2))
            total = sum(size for _, _, size in regions)
            completed = 0
            checksums = []
            for name, area, size in regions:
                with (stage / f"{name}.bin").open("xb") as stream:
                    digest = hashlib.sha256()
                    for offset in range(0, size, block_size):
                        data = firmware._read_serial(port, area, offset, min(block_size, size - offset))
                        stream.write(data)
                        digest.update(data)
                        completed += len(data)
                        if offset % (128 * 1024) == 0:
                            job.set_progress(100 * completed / total, f"Varnostna kopija {name} …")
                    checksums.append(f"{digest.hexdigest()}  {name}.bin")
        (stage / "SHA256.txt").write_text("\n".join(checksums) + "\n", encoding="ascii")
        target = root / ("DM-1701 OpenGD77 " + datetime.now().strftime("%Y-%m-%d %H%M%S.%f"))
        stage.rename(target)
    return target


def _snapshot(plug):
    channels = [dmr._write_channel_values(channel) for channel in plug.channels()]
    names = plug.names("channels")
    contacts = sorted((kind, body["name"], str(body.get("number", "")), str(body.get("type", "")))
                      for kind, body in plug.contacts())
    zones = [(zone["name"], [names.get(str(key), key) for key in zone.get("A", [])],
              [names.get(str(key), key) for key in zone.get("B", [])]) for zone in plug.zones()]
    return channels, contacts, zones, len(plug.group_lists()), len(plug.radio_ids())


def prepare(source, job):
    source = Path(source)
    if source.suffix.casefold() == ".yaml":
        dmr.verify(source, "dm1701")
    else:
        source = dmr.decode_file(source, "dm1701")
    original = dmr.Codeplug(source)
    entries = _snapshot(original)
    if not entries[0]:
        raise dmr.DMRError("Kopija nima kanalov.")
    if any(item.get("channels") for item in original.section("scanLists")):
        raise dmr.DMRError("Kopija vsebuje sezname za skeniranje. Najprej uredi ustrezne cone v urejevalniku.")
    job.set_progress(35, "Pretvarjam kanale, kontakte in cone …")
    target = dmr._stamp(RADIO, "pripravljeno-za-prenos")
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        binary = Path(folder) / "prenos.dfu"
        converted = Path(folder) / "prenos.yaml"
        dmr.run(["encode", "--radio", RADIO, source, binary], timeout=30)
        dmr.run(["decode", "--radio", RADIO, binary, converted], timeout=30)
        if _snapshot(dmr.Codeplug(converted)) != entries:
            raise dmr.DMRError("Pretvorba je spremenila kanale, kontakte, cone, skupine ali ID postaje.")
        binary.replace(target.with_suffix(".dfu"))
        converted.replace(target)
    return target, len(entries[0]), len(entries[1]), len(entries[2])


def _read_back(template, port, block_size):
    data = bytearray(template)
    if len(data) < 27 or data[:11] != struct.pack("<5sBIB", b"DfuSe", 1, len(data) - 16, 2):
        raise dmr.DMRError("Neveljavna oblika kodnega načrta OpenGD77.")
    cursor = 11
    for _ in range(data[10]):
        if cursor + 274 > len(data) - 16 or data[cursor:cursor + 6] != b"Target":
            raise dmr.DMRError("Neveljaven pomnilniški razdelek kodnega načrta.")
        count = struct.unpack_from("<I", data, cursor + 270)[0]
        cursor += 274
        for _ in range(count):
            if cursor + 8 > len(data) - 16:
                raise dmr.DMRError("Neveljaven pomnilniški razpon kodnega načrta.")
            address, length = struct.unpack_from("<II", data, cursor)
            cursor += 8
            if address + length > 16 * 1024**2 or cursor + length > len(data) - 16:
                raise dmr.DMRError("Kodni načrt presega pomnilnik DM-1701.")
            offset = 0
            while offset < length:
                start = address + offset
                size = min(block_size, length - offset)
                if 0x7590 <= start < 0x7600:
                    size = min(size, 32, 0x7600 - start)
                elif start < 0x7590 < start + size:
                    size = 0x7590 - start
                data[cursor + offset:cursor + offset + size] = firmware._read_serial(port, 1, start, size)
                offset += size
            cursor += length
    if cursor != len(data) - 16:
        raise dmr.DMRError("Napačna dolžina kodnega načrta OpenGD77.")
    struct.pack_into("<I", data, len(data) - 4, zlib.crc32(data[:-4]) ^ 0xffffffff)
    return data


def _template():
    # Razponi, ki jih qdmr OpenUV380 zapiše v razdelek SPI datoteke DfuSe.
    regions = ((0x80, 24544), (0x7500, 15104), (0x20000, 4512), (0x9B000, 81504))
    payload = b"".join(struct.pack("<II", address, size) + bytes(size) for address, size in regions)
    target_header = "<6sBI255sII"
    targets = (struct.pack(target_header, b"Target", 1, 0, b"", 0, 0)
               + struct.pack(target_header, b"Target", 1, 0, b"", len(payload), len(regions)) + payload)
    header = struct.pack("<5sBIB", b"DfuSe", 1, len(targets) + 11, 2)
    return header + targets + struct.pack("<HHHH3sBI", 0xFFFF, 0xFFFF, 0xFFFF, 0x011A, b"UFD", 16, 0)


def read_channels(label="prebrano", progress=None):
    """Prebere kodni načrt v eni seji. qdmr uporabi samo za lokalno dekodiranje."""
    if progress:
        progress(5)
    with firmware._running_radio() as (port, block_size):
        data = _read_back(_template(), port, block_size)
    if progress:
        progress(90)
    target = dmr._stamp(RADIO, label)
    binary = target.with_suffix(".dfu")
    binary.write_bytes(data)
    dmr.run(["decode", "--radio", RADIO, binary, target], timeout=30)
    dmr.Codeplug(target).channels()
    if progress:
        progress(100)
    return target


def write_initial(source, backup, job):
    source, backup = Path(source), Path(backup)
    for name, size in (("SPI", 16 * 1024**2), ("EEPROM", 64 * 1024), ("MCU-ROM", 1024**2)):
        file = backup / f"{name}.bin"
        if not file.is_file() or file.stat().st_size != size:
            raise firmware.FirmwareError(f"Varnostna kopija {name} manjka ali je nepopolna.")
    plug = dmr.Codeplug(source)
    expected = _snapshot(plug)
    if not expected[0]:
        raise dmr.DMRError("Pripravljeni kodni načrt je prazen.")
    for _, body in plug.channels():
        if not all(dmr.in_band(RADIO, dmr.mhz_value(body.get(field)) or 0)
                   for field in ("rxFrequency", "txFrequency")):
            raise dmr.DMRError("Kanal vsebuje frekvenco zunaj podprtega območja.")
    dmr.verify(source, RADIO)
    with firmware._running_radio() as (port, _):
        device = port.port
    job.set_progress(20, "Prvi zapis kodnega načrta OpenGD77 …")
    dmr.run(["write", "--yaml", "--init-codeplug", *dmr._radio_args(RADIO, device), source],
            timeout=120, progress=lambda value: job.set_progress(20 + value * 0.6))
    job.set_progress(85, "Preverjam zapis kanalov …")
    with firmware._running_radio() as (port, block_size):
        data = _read_back(source.with_suffix(".dfu").read_bytes(), port, block_size)
    target = dmr._stamp(RADIO, "po-prenosu")
    binary = target.with_suffix(".dfu")
    binary.write_bytes(data)
    dmr.run(["decode", "--radio", RADIO, binary, target], timeout=30)
    if _snapshot(dmr.Codeplug(target)) != expected:
        raise dmr.DMRError(f"Kodni načrt po zapisu se ne ujema. Kopija pred zapisom: {backup}.")
    return target
