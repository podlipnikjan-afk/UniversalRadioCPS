import struct

import pytest

from universal_radio_cps import abbree, paths, vse


def zone(members):
    record = struct.pack("<HH", 0, 1) + "Vsi".encode("utf-16-le").ljust(32, b"\0")
    record += ((1 << len(members)) - 1).to_bytes(8, "little")
    return record + struct.pack("<64H", *members, *[0] * (64 - len(members)))


def test_zone_members_edit_and_roundtrip():
    record = zone([0, 1, 2])
    changed = abbree.modify_zone(record, {"members": [2, 0]})
    assert abbree.decode_zone(changed)["members"] == [2, 0]
    assert abbree.modify_zone(changed, {"members": [0, 1, 2]}) == record
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_zone(record, {"members": []})


def test_label_and_backup_name(tmp_path, monkeypatch):
    store = {}
    monkeypatch.setattr(paths, "load_config", lambda: dict(store))
    monkeypatch.setattr(paths, "save_config", store.update)
    vse.set_label("1-10", " Rumena ")
    assert store["oznake"] == {"1-10": "Rumena"}
    source = tmp_path / "kopija.img"
    source.write_bytes(b"x")
    assert vse.tag_backup(str(source), "1-10", "Rumena").endswith("kopija [USB 1-10 Rumena].img")
