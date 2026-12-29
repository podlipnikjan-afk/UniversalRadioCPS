"""Preizkus oblike CPS V1299 in odpiranja pravih kodnih načrtov."""

import struct
from pathlib import Path

import pytest

from universal_radio_cps import anytone_rdt, dmr, library, paths, warehouse


def channel(index, name, digital=False, suffix_size=27):
    raw = bytearray(48)
    struct.pack_into("<HIBI", raw, 0, index, 14_567_500, 2, 60_000)
    raw[11], raw[12], raw[34], raw[40], raw[41] = int(digital), 2, 255, 7, 1
    if digital:
        raw[34], raw[35] = 0, 1
    else:
        struct.pack_into("<BBHBBH", raw, 18, 1, 22, 0, 2, 0, 512 + 0o23)
    return bytes(raw) + name + (b"\0" if len(name) < 16 else b"") + bytes(suffix_size)


def make_rdt(model="d878uv2"):
    d168uv = model == "d168uv"
    suffix_size = 35 if d168uv else 27
    table = struct.pack("<H", 4) + b"".join((channel(0, b"Repetitor", suffix_size=suffix_size),
                                             channel(6, b"Digitalni-kanal7", True, suffix_size),
                                             channel(4000, b"VFO A", suffix_size=suffix_size),
                                             channel(4001, b"VFO B", suffix_size=suffix_size)))
    id_name = b"Daljse ime radia 168" if d168uv else b"Moj ID"
    ids = b"\x01\x00" + (2930123).to_bytes(3, "little") + id_name + b"\0"
    zones = b"\x01\x00\x02" + struct.pack("<4H", 6, 0, 6, 0) + b"Moja cona\0\0"
    scans = b"\x01\x00Skeniranje\0" + bytes(11) + b"\x01\0\x06\0"
    contact_name = b"Lokalni"
    packed = sum(c << (i * 7) for i, c in enumerate(contact_name)).to_bytes(11, "little")
    contact = b"\x00\x09\x00\x00\x01\x00\x10" + packed
    contacts = b"\x00" + struct.pack("<H", len(contact) + 1) + contact + b"\0"
    group_prefix = b"\x00\x03\x00\x00\x00abc" + bytes(4) if d168uv else bytes(10)
    groups = group_prefix + b"\x01\x00Sprejem\0\x01\x00\x00"
    version, signature = (b"V1292", b"D168UV\0\0") if d168uv else (b"V1299", b"D878UVII")
    body = signature + bytes(251) + table + ids + zones + scans + contacts + groups
    return version + len(body).to_bytes(4, "little") + body + version


@pytest.mark.parametrize("model,other", [("d878uv2", "d168uv"), ("d168uv", "d878uv2")])
def test_native_rdt_import_validates_and_links_sections(tmp_path, monkeypatch, model, other):
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_HOME", str(tmp_path / "app"))
    paths.save_config({"library_dir": str(tmp_path / "knjiznica")})
    original = tmp_path / "primer.rdt"
    data = make_rdt(model)
    original.write_bytes(data)
    assert library.classify(original)["dmr"] == model
    with pytest.raises(dmr.DMRError, match=dmr.RADIOS[model][0]):
        dmr.decode_file(original, other)
    imported = dmr.decode_file(original, model)
    dmr.verify(imported, model)
    decoded = dmr.Codeplug(imported)
    analog, digital = (channel for _kind, channel in decoded.channels())
    assert analog["rxFrequency"] == "145.67500 MHz" and analog["txFrequency"] == "145.07500 MHz"
    assert analog["rxTone"] == {"ctcss": "136.5 Hz"} and analog["txTone"] == {"dcs": -23}
    assert digital["name"] == "Digitalni-kanal7" and digital["timeSlot"] == "TS2"
    assert digital["contact"] == "cont1" and digital["groupList"] == "grp1"
    assert decoded.zones()[0]["A"] == ["ch7", "ch1"]
    assert decoded.group_lists()[0]["contacts"] == ["cont1"]
    assert decoded.radio_ids()[0]["number"] == 2930123
    assert decoded.section("scanLists")[0]["channels"] == ["ch7"]
    assert original.read_bytes() == data


def test_damaged_rdt_rejected(tmp_path):
    file = tmp_path / "okvara.rdt"
    data = make_rdt()
    file.write_bytes(data[:113] + data[114:])
    with pytest.raises(anytone_rdt.RdtError, match="Dolžina v glavi"):
        anytone_rdt.load(file)


