import pytest

from universal_radio_cps import abbree


def contact(name, dmr_id):
    record = bytearray(43)
    record[8:40] = name.encode("utf-16-le").ljust(32, b"\0")
    record[40:43] = dmr_id.to_bytes(3, "little")
    return bytes(record)


def test_contact_id_changes_only_id():
    record = contact("Skupina", 1)
    changed = abbree.modify_name(abbree.RECORD_CONTACT, record, {"dmr_id": "2930001"})
    assert abbree.decode_contact(changed) == {"name": "Skupina", "dmr_id": 2930001}
    assert changed[:40] == record[:40]


def test_contact_index_runs_across_frames():
    frames = [abbree.frame(abbree.DATA, bytes([15, 0, 1, 0]) + contact(name, 5)) for name in ("A", "B")]
    result = abbree.apply_changes({"model": "PD880UV", "frames": frames}, {("rec", 15, 1): {"name": "C"}})
    assert [abbree.decode_name(15, r) for _v, r in abbree._records(result)[15]] == ["A", "C"]


def test_zone_members():
    record = bytearray(172)
    record[36:44] = (0b101).to_bytes(8, "little")
    record[44:50] = bytes([7, 0, 0, 0, 9, 0])
    assert abbree.decode_zone(bytes(record))["members"] == [7, 9]


def test_rx_group_members_reference_internal_group_contact_ids():
    first = bytes([7, 0, 1]) + contact("Skupinski", 293)[3:]
    private = bytes([8, 0, 2]) + contact("Zasebni", 123)[3:]
    group = b"\x05\x00\x00\x77" + bytes(64)
    frames = [abbree.frame(abbree.DATA, bytes([15, 0, 2, 0]) + first + private),
              abbree.frame(abbree.DATA, bytes([17, 0, 1, 0]) + group)]
    profile = {"model": "PD880UV", "frames": frames}
    key = ("rec", 17, 0)
    assert abbree.rx_group_contacts(profile) == {7: "Skupinski"}
    result = abbree.apply_changes(profile, {key: {"members": [7]}})
    updated = abbree._records(result)[17][0][1]
    assert abbree.rx_group_members(updated) == [7]
    assert updated[3] == 0x77 and updated[6:] == group[6:]
    with pytest.raises(abbree.AbbreeError):
        abbree.apply_changes(profile, {key: {"members": [8]}})


def test_scan_members_keep_reserved_slot_and_other_settings():
    record = b"\x00\x01\xfe\x00" + bytes(range(4, 75))
    changed = abbree.modify_scan(record, {"members": [0, 7]}, {0, 7})
    assert abbree.scan_members(changed) == [0, 7]
    assert changed[2:4] == record[2:4] and changed[8:] == record[8:]
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_scan(record, {"members": [254]}, {0, 7})


def test_scan_stay_time_changes_only_its_byte():
    record = bytes(range(75))
    changed = abbree.modify_scan(record, {"stay_time": "3,5"}, set())
    assert changed == record[:39] + b"\x07" + record[40:]
    for invalid in ("0", "10.5", "2.3", "NaN"):
        with pytest.raises(abbree.AbbreeError):
            abbree.modify_scan(record, {"stay_time": invalid}, set())


def test_scan_priorities_require_distinct_members():
    record = b"\x00\x01\xfe\x00" + bytes(30) + b"\xfe\x00\xff\xff" + bytes(37)
    edited = abbree.modify_scan(record, {"members": [7, 8], "priority_1": 7, "priority_2": 8}, {7, 8})
    assert edited[34:38] == b"\x07\x00\x08\x00"
    assert edited[38:] == record[38:]
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_scan(edited, {"members": [8]}, {7, 8})
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_scan(edited, {"priority_1": 8}, {7, 8})
    assert abbree.modify_scan(edited, {"members": [8], "priority_1": 65535}, {7, 8})[34:36] == b"\xff\xff"


def test_scan_tx_mode_preserves_unrelated_flags_and_validates_channel():
    record = bytes(40) + b"\xa4\xff\xff" + bytes(32)
    edited = abbree.modify_scan(record, {"tx_mode": 2, "tx_channel": 320}, {320})
    assert edited == record[:40] + b"\xb4\x40\x01" + record[43:]
    assert abbree.modify_scan(record, {"tx_mode": 1}, set())[40:43] == b"\xac\xff\xff"
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_scan(record, {"tx_mode": 2}, {320})
