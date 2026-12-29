"""Protokol Abbree 880 in izkušnja s simulatorjem postaje."""
import json
import struct
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest

from universal_radio_cps import abbree, desktop, library, paths

READ_INFO = b"\x7e\x52\x02\x00\x01\x00\x00\x7f"
READ_ALL = b"\x7e\x52\x00\x00\x00\x7f"


def channel_record(channel_id, zone, kind, rx_hz, tx_hz, name, tones=b"\xff" * 4):
    record = struct.pack("<HHBB", channel_id, zone, kind, 0) + b"\x42\x10"
    record += struct.pack("<ii", rx_hz, tx_hz) + bytes(range(16)) + tones + bytes([4, 0])
    return record + name.encode("utf-16-le").ljust(32, b"\x00")


def data_frame(kind, records, version=0):
    body = bytes([kind, version]) + struct.pack("<H", len(records)) + b"".join(records)
    return bytes([0x7E, 0x44]) + struct.pack("<H", len(body)) + body + bytes([0, 0x7F])


class SimRadio:
    info = data_frame(1, [b"PD880UV0" + bytes(4) + struct.pack("<HHHH", 136, 174, 400, 480) + bytes(4)], 1)

    def __init__(self):
        self.records = {
            (2, 0): [bytes(17)],
            (4, 0): [bytes(128)],
            (5, 0): [bytes(10)],
            (16, 1): [b"podatki, ki jih ne urejamo"],
            (18, 0): [bytes(40)],
            (19, 0): [channel_record(1, 1, 1, 145_500_000, 145_500_000, "KLIC", b"\x85\x08\x23\xc0"),
                      channel_record(2, 1, 0, 438_225_000, 430_625_000, "S55 DMR")],
        }
        self.modes = []
        self.writes = []
        self.aborted = False
        self.committed = False
        self.nack_at = None
        self.ignore_new_channels = False

    def connect(self, key):
        assert key == abbree.KEY
        return FakeLink(self)


def test_import_cps_dat_preserves_records(tmp_path):
    sim = SimRadio()
    frames = [data_frame(kind, records, version) for (kind, version), records in sim.records.items()]
    info = sim.info[:5] + b"\x00" + sim.info[6:]
    source = tmp_path / "postaja.dat"
    original = abbree.CPS_DAT_MAGIC + abbree.encrypt(info) + abbree.encrypt(bytes(16) + b"".join(frames))
    source.write_bytes(original)
    assert library.classify(source)["kind"] == "abbree"
    profile = abbree.open_profile(source)
    assert profile["frames"] == frames
    assert profile["device_info"] == sim.info
    assert len(profile["channels"]) == 2
    edited = abbree.apply_changes(profile, {(1, 1): {"name": "NOVO"}})
    draft = abbree.save_profile(edited, tmp_path / "osnutek.abbree")
    assert abbree.open_profile(draft)["channels"][0]["name"] == "NOVO"
    exported = abbree.save_cps_dat(abbree.open_profile(draft), tmp_path / "izvoz.dat")
    assert abbree.open_profile(exported)["frames"] == edited["frames"]
    assert abbree.open_profile(exported)["device_info"] == sim.info
    assert source.read_bytes() == original
    source.write_bytes(original[:-16])
    with pytest.raises(abbree.AbbreeError, match="CPS-D"):
        abbree.open_profile(source)


def test_assign_scan_list_to_channel():
    channel = channel_record(1, 1, 1, 145_500_000, 145_500_000, "KLIC")
    scan = b"\x03" + bytes(74)
    frames = [data_frame(19, [channel]), data_frame(20, [scan])]
    profile = {"model": "PD880UV", "frames": frames}
    edited = abbree.apply_changes(profile, {(1, 1): {"scan_list": 3}})
    assert edited["channels"][0]["scan_list"] == 3
    assert abbree._records(edited)[19][0][1] == channel[:5] + b"\x03" + channel[6:]
    with pytest.raises(abbree.AbbreeError):
        abbree.apply_changes(profile, {(1, 1): {"scan_list": 4}})


def test_channel_timeout_and_rekey_delay_round_trip():
    record = channel_record(1, 1, 1, 145_500_000, 145_500_000, "KLIC")
    edited = abbree.modify_channel(record, {"timeout": "510", "rekey_delay": "255"})
    assert edited == record[:36] + bytes([34, 255]) + record[38:]
    assert abbree.decode_channel(edited)["timeout"] == 510
    assert abbree.decode_channel(edited)["rekey_delay"] == 255
    dmr = record[:4] + b"\x00" + record[5:]
    for fields in ({"timeout": 510}, {"timeout": 20}, {"rekey_delay": 256}, {"rekey_delay": -1}):
        with pytest.raises(abbree.AbbreeError):
            abbree.modify_channel(dmr, fields)


def test_channel_power_bandwidth_and_squelch_preserve_neighboring_bits():
    record = channel_record(1, 1, 1, 145_500_000, 145_500_000, "KLIC")
    edited = abbree.modify_channel(record, {"power": 2, "squelch": 4, "bandwidth": 1})
    expected = bytearray(record)
    expected[7] = 0x42
    expected[28] |= 1
    assert edited == expected
    channel = abbree.decode_channel(edited)
    assert (channel["power"], channel["bandwidth"], channel["squelch"]) == (2, 1, 4)
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_channel(record, {"squelch": 10})


def test_dmr_channel_options_preserve_other_bits():
    record = channel_record(1, 1, 0, 438_000_000, 430_000_000, "DMR")
    changes = {"color_code": 15, "slot": 2, "trunk_slot": 1, "voice_priority": 3}
    edited = abbree.modify_channel(record, changes)
    assert abbree.decode_channel(edited)["dmr"] == changes
    assert edited == record[:16] + bytes([15, (record[17] & 0xF0) | 6, (record[18] & 0xFC) | 3]) + record[19:]
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_channel(record, {"slot": 1, "trunk_slot": 1})


def test_dmr_channel_references_use_existing_internal_ids():
    record = channel_record(1, 1, 0, 438_000_000, 430_000_000, "DMR")
    group = b"\x03\x00" + bytes(66)
    contact = b"\x42\x01\x02" + bytes(40)
    original = abbree._profile("PD880UV", [data_frame(19, [record]), data_frame(17, [group]),
                                           data_frame(15, [contact])])
    updated = abbree.apply_changes(original, {(1, 1): {"rx_group": 3, "tx_contact": 322}})
    assert updated["channels"][0]["dmr_references"] == {"rx_group": 3, "tx_contact": 322}
    assert abbree._records(updated)[19][0][1] == record[:24] + b"\x03\x42\x01" + record[27:]
    with pytest.raises(abbree.AbbreeError):
        abbree.apply_changes(original, {(1, 1): {"rx_group": 4}})


def test_add_and_remove_scan_list_with_channel_references():
    channel = bytearray(channel_record(1, 1, 1, 145_500_000, 145_500_000, "KLIC"))
    channel[5] = abbree.NO_SCAN_LIST
    frames = [data_frame(19, [channel]), data_frame(20, [b"\x00" + bytes(74)])]
    original = abbree._profile("PD880UV", frames)
    edited = abbree.apply_changes(original, {("scan", 1): {"add": True, "name": "Sken"},
                                             (1, 1): {"scan_list": 1}})
    assert abbree.scan_list_names(edited)[1] == "Sken"
    assert edited["channels"][0]["scan_list"] == 1
    with pytest.raises(abbree.AbbreeError, match="dodeljen"):
        abbree.apply_changes(edited, {("scan", 1): {"remove": True}})
    restored = abbree.apply_changes(edited, {("scan", 1): {"remove": True},
                                             (1, 1): {"scan_list": abbree.NO_SCAN_LIST}})
    assert restored["frames"] == original["frames"]
    with pytest.raises(abbree.AbbreeError, match="vsaj en seznam"):
        abbree.apply_changes(original, {("scan", 0): {"remove": True}})


class FakeLink:
    def __init__(self, radio):
        self.radio = radio
        self.step = 0
        self.frames = []
        self.response = None
        self.mode = None
        self.acks = 0
        self.pending = {}

    def send(self, data, encrypted=True):
        assert self.response is None
        if self.step == 0:
            assert not encrypted and data == b"<MODE:CPS>"
            self.response = (b"<OK:PD880UV>", False)
        elif self.step == 1:
            assert not encrypted and data == bytes(128)
            self.response = (bytes(128), False)
        elif self.step == 2:
            assert encrypted and data in (b"\x00", b"\x01", b"\x02", b"\x04")
            self.mode = {4: 0, 2: 1}.get(data[0], data[0])  # firmware 1.0.0.5: 4 = branje, 2 = zapis
            self.radio.modes.append(self.mode)
            self.response = (b"\xf0", False)
        elif self.step == 3:
            assert encrypted and data == READ_INFO
            self.response = (self.radio.info, True)
        elif self.mode == 0 or (self.step == 4 and data == READ_ALL):
            self.mode = 0
            if self.step == 4:
                assert encrypted and data == READ_ALL
                self.frames = [data_frame(kind, records, version)
                               for (kind, version), records in self.radio.records.items()]
            else:
                assert not encrypted and data == b"\xf0"
                self.acks += 1
            self.response = (self.frames.pop(0) if self.frames else b"\xf2", True)
        elif not encrypted:
            assert data in (b"\xf1", b"\xf2")
            if data == b"\xf1":
                self.radio.aborted = True
            else:
                self.radio.committed = True
                self.radio.records.update({key: data for key, data in self.pending.items()
                                           if key[0] != 19 or not self.radio.ignore_new_channels})
        else:
            assert data[:2] == b"\x7e\x57" and data[-2:] == b"\x00\x7f"
            assert int.from_bytes(data[2:4], "little") == len(data) - 6
            kind, version, count = struct.unpack_from("<BBH", data, 4)
            assert count in (0, 1)
            raw = data[8:-2]
            self.radio.writes.append((kind, version, count, raw))
            if kind not in (3, 6):
                assert count == 1
                self.pending.setdefault((kind, version), []).append(raw)
            self.response = (b"\xf1" if len(self.radio.writes) == self.radio.nack_at else b"\xf0", False)
        self.step += 1

    def receive(self, encrypted=True):
        data, is_encrypted = self.response
        self.response = None
        assert is_encrypted == encrypted
        return data

    def close(self):
        pass


@pytest.fixture
def local_library(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_HOME", str(tmp_path))
    root = tmp_path / "knjiznica"
    paths.save_config({"library_dir": str(root)})
    monkeypatch.setattr(abbree.time, "sleep", lambda _seconds: None)
    return root


def test_encryption_roundtrip_and_password_key():
    assert abbree.decrypt(abbree.encrypt(READ_ALL)) == READ_ALL
    assert len(abbree.encrypt(bytes(16))) == 32
    assert abbree.key_for_password("1234") != abbree.KEY and len(abbree.key_for_password("1234")) == 16


def test_frame_parsing_rejects_bad_frames():
    assert abbree.frame(0x52, b"\x01\x00") == READ_INFO
    with pytest.raises(abbree.AbbreeError):
        abbree.parse_data_frame(b"\x7e\x44\x05\x00\x00\x7f")


@pytest.mark.parametrize(("label", "raw"), [("88.5", "8508"), ("D023N", "2380"), ("D023I", "23c0"), ("", "ffff")])
def test_known_cps_tone_values(label, raw):
    assert abbree.encode_tone(label).hex() == raw
    assert abbree.decode_tone(bytes.fromhex(raw)) == label


def test_read_and_reopen_abbree_profile(local_library):
    radio = SimRadio()
    link = radio.connect(abbree.KEY)
    result = abbree.read_radio(link=link)
    assert result["model"] == "PD880UV0"
    assert result["bands"] == [(136_000_000, 174_000_000), (400_000_000, 480_000_000)]
    assert [(c["name"], c["rx"], c["kind"], c["rx_tone"], c["tx_tone"]) for c in result["channels"]] == [
        ("KLIC", 145.5, "Analogni", "88.5", "D023I"), ("S55 DMR", 438.225, "DMR", "", "")]
    assert result["channels"][1]["tx"] == 430.625
    assert link.acks == len(radio.records)
    backup = Path(result["backup"])
    assert backup.parent == local_library / "Varnostne kopije" / "Abbree"
    assert abbree.open_profile(backup) == result
    assert any(item["path"] == str(backup) for item in library.list_backups())
    legacy = backup.with_suffix(".json")
    legacy_data = json.loads(backup.read_text(encoding="utf-8"))
    legacy_data.pop("device_info")
    legacy_data["channels"] = [{"name": "Stari povzetek"}]
    legacy.write_text(json.dumps(legacy_data), encoding="utf-8")
    assert abbree.open_profile(legacy)["channels"] == result["channels"]
    assert library.classify(legacy)["kind"] == "abbree"


@pytest.mark.parametrize("changes", [{}, {(1, 1): {"name": "LOKALNI", "rx": "145,512505", "rx_tone": "", "tx_tone": "D125N"}}])
def test_write_and_read_back_entire_configuration(local_library, changes):
    radio = SimRadio()
    original = radio.records.copy()
    profile = abbree.read_radio(link=radio.connect(abbree.KEY))
    after = abbree.write_channels(profile, changes, factory=radio.connect)
    assert radio.modes == [1, 1, 1, 1]
    assert radio.committed and not radio.aborted
    assert [kind for kind, *_ in radio.writes] == [4, 5, 6, 16, 18, 19, 19, 3]
    assert radio.writes[2] == (6, 0, 0, b"")
    assert radio.writes[-1] == (3, 0, 1, abbree.KEY)
    assert len(list((local_library / "Varnostne kopije" / "Abbree").glob("*.abbree"))) == 3
    assert abbree.open_profile(after["backup"]) == after
    if changes:
        analog, digital = radio.records[(19, 0)]
        before_analog, before_digital = original[(19, 0)]
        assert digital == before_digital
        assert analog[:8] == before_analog[:8] and analog[12:32] == before_analog[12:32]
        assert analog[32:36] == bytes.fromhex("ffff2581") and analog[36:38] == before_analog[36:38]
        assert struct.unpack_from("<i", analog, 8) == (145_512_505,)
        assert after["channels"][0]["name"] == "LOKALNI"
        original[(19, 0)] = [analog, before_digital]
    assert radio.records == original


@pytest.mark.parametrize("failure", ["stale", "nack", "readback"])
def test_failed_writes_preserve_backup_and_report_failure(local_library, failure):
    radio = SimRadio()
    profile = abbree.read_radio(link=radio.connect(abbree.KEY))
    changes = {(1, 1): {"tx_tone": "D125N"}}
    if failure == "stale":
        radio.records[(18, 0)] = [bytes([1]) * 40]
        message = "znova preberi"
    elif failure == "nack":
        radio.nack_at = 2
        message = "zavrnila zapis 2/"
    else:
        radio.ignore_new_channels = True
        message = "Ponovno prebrani zapisi se ne ujemajo"
    with pytest.raises(abbree.AbbreeError, match=f"(?i){message}"):
        abbree.write_channels(profile, changes, factory=radio.connect)
    if failure == "stale":
        assert not radio.writes and radio.modes == [1, 1]
    elif failure == "nack":
        assert radio.aborted and not radio.committed and len(radio.writes) == 2
    else:
        assert radio.committed and radio.modes[-1] == 1
    assert len(library.list_backups()) >= 2


def test_draft_rejects_out_of_band_and_digital_tones(local_library):
    radio = SimRadio()
    profile = abbree.read_radio(link=radio.connect(abbree.KEY))
    with pytest.raises(abbree.AbbreeError, match="izven območij"):
        abbree.apply_changes(profile, {(1, 1): {"rx": 99.1}})
    with pytest.raises(abbree.AbbreeError, match="analogne in mešane"):
        abbree.apply_changes(profile, {(2, 1): {"tx_tone": "D125N"}})


@pytest.mark.gui
def test_desktop_opens_edits_and_saves_abbree(tmp_path, local_library, monkeypatch):
    profile = abbree.read_radio(link=SimRadio().connect(abbree.KEY))
    target = tmp_path / "osnutek.abbree"
    monkeypatch.setattr(desktop.filedialog, "asksaveasfilename", lambda **_kwargs: str(target))
    window = tk.Tk()
    app = desktop.Desktop(window, profile["backup"])
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not any(isinstance(w, tk.Toplevel) for w in window.winfo_children()):
            window.update()
            window.tk.call("after", 15)
        dialog = next(w for w in window.winfo_children() if isinstance(w, tk.Toplevel))
        editor = dialog.controller
        grid = editor.grids[0]
        assert grid.set("0", "rx_tone") == "88.5"
        key = editor.data[0][0][0]
        editor.change(key, {"name": "LOKALNI", "tx_tone": "D125N"})
        assert grid.set("0", "name") == "LOKALNI" and grid.set("0", "tx_tone") == "D125N"
        editor.save()
        assert abbree.open_profile(target)["channels"][0]["tx_tone"] == "D125N"
        assert abbree.open_profile(profile["backup"]) == profile
    finally:
        window.destroy()



def test_zone_rename_keeps_members():
    record = struct.pack("<HH", 0, 1) + "Vsi".encode("utf-16-le").ljust(32, b"\0") + bytes(range(1, 40))
    renamed = abbree.modify_zone(record, {"name": "Nova"})
    assert abbree.decode_zone(renamed) == {"id": 0, "name": "Nova", "members": []}
    assert renamed[:4] == record[:4] and renamed[36:] == record[36:] and len(renamed) == len(record)
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_zone(record, {"members": []})
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_zone(record, {"name": "x" * 20})


def test_radio_name_and_power_on_message_edit_only_their_text():
    general = ("Example Radio".encode("utf-16-le")).ljust(32, b"\0") + bytes(range(32))
    message = b"\x07" + "Poklici me".encode("utf-16-le").ljust(512, b"\0")
    assert abbree.decode_radio_text(4, general) == "Example Radio"
    changed = abbree.modify_radio_text(4, general, {"text": "Nova"})
    assert abbree.decode_radio_text(4, changed) == "Nova" and changed[32:] == general[32:] and len(changed) == 64
    renamed = abbree.modify_radio_text(6, message, {"text": "Hej"})
    assert renamed[0] == 7 and abbree.decode_radio_text(6, renamed) == "Hej" and len(renamed) == 513
    assert abbree.decode_radio_text(6, abbree.modify_radio_text(6, message, {"text": ""})) == ""
    for bad in ({"text": ""}, {"text": "x" * 17}):
        with pytest.raises(abbree.AbbreeError):
            abbree.modify_radio_text(4, general, bad)


def test_general_options_change_only_the_bytes_observed_in_cps():
    original = bytearray(64)
    original[45] = 2
    result = abbree.modify_radio_text(abbree.RECORD_GENERAL, original, {
        "reject_strange": "Da", "battery_saver": "Izključeno", "disable_leds": "Da"})
    assert [index for index, (old, new) in enumerate(zip(original, result)) if old != new] == [44, 45, 47]
    assert [(field, value) for field, _, value in abbree.general_options(result)] == [
        ("reject_strange", "Da"), ("battery_saver", "Izključeno"), ("disable_leds", "Da")]


def test_rename_alarm_contact_group_scan_roam_and_general_ids():
    for kind, offset, size in ((14, 9, 41), (15, 8, 43), (17, 36, 68), (20, 43, 75), (21, 39, 71)):
        record = bytes(range(offset)) + "Staro".encode("utf-16-le").ljust(32, b"\0") + bytes(size - offset - 32)
        renamed = abbree.modify_name(kind, record, {"name": "Novo ime"})
        assert abbree.decode_name(kind, renamed) == "Novo ime"
        assert renamed[:offset] == record[:offset] and renamed[offset + 32:] == record[offset + 32:] and len(renamed) == size
        with pytest.raises(abbree.AbbreeError):
            abbree.modify_name(kind, record, {"name": ""})
    general = ("Ime".encode("utf-16-le")).ljust(32, b"\0") + (1).to_bytes(4, "little") + (16777210).to_bytes(4, "little") + bytes(24)
    changed = abbree.modify_radio_text(4, general, {"device_id": 7, "repeater_id": 99})
    assert abbree.decode_general_ids(changed) == {"device_id": 7, "repeater_id": 99}
    assert changed[:32] == general[:32] and changed[40:] == general[40:] and len(changed) == 64
    with pytest.raises(abbree.AbbreeError):
        abbree.modify_radio_text(4, general, {"device_id": 2**24})
