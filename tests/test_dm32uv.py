import struct

import pytest

from universal_radio_cps.gonilniki import dm32uv

PROTECTIVA = (b"Protectiva".ljust(11, b"\0").ljust(16, b"\xff")
              + bytes.fromhex("2556184425561844" "04800b2020000080" "00ffffffffc00100" "ff030000ffffffff"))


class FakeRadio:
    """Minimalen DM-32UV: dve strani po 4 KB, logična bloka 0x04 in 0x12."""

    def __init__(self):
        channels = bytearray(b"\xff" * 4096)
        channels[:16] = struct.pack("<H", 1).ljust(16, b"\0")
        channels[16:64] = PROTECTIVA
        channels[-1] = 0x12
        settings = bytearray(4096)
        settings[-1] = 0x04
        self.memory = {0x1000: bytes(channels), 0x2000: bytes(settings), 0x3000: b"\xff" * 4096}
        self.reply = bytearray()
        self.sent = []

    def reset_input_buffer(self):
        self.reply.clear()

    def write(self, data):
        self.sent.append(bytes(data))
        fixed = {b"PSEARCH": b"\x06DP570UV", b"PASSSTA": b"P\0\0", b"SYSINFO": b"\x06",
                 b"\xff\xff\xff\xff\x0cPROGRAM": b"\x06", b"\x02": b"\xff" * 8, b"\x06": b"\x06"}
        if data in fixed:
            self.reply += fixed[data]
        elif data[:1] == b"V":
            body = struct.pack("<II", 0x1000, 0x3FFF) if data[4] == 0x0A else b"x"
            self.reply += bytes((0x56, data[4], len(body))) + body
        elif data[:1] == b"R":
            address = int.from_bytes(data[1:4], "little")
            size = int.from_bytes(data[4:6], "little")
            page = address & ~0xFFF
            self.reply += b"W" + data[1:6] + self.memory[page][address - page:address - page + size]

    def read(self, size):
        part, self.reply = bytes(self.reply[:size]), self.reply[size:]
        return part


def test_read_and_decode():
    radio = FakeRadio()
    info = dm32uv.connect(radio, pause=lambda _s: None)
    blocks = dm32uv.read_blocks(radio, info)
    assert sorted(blocks) == [0x04, 0x12]
    channel, = dm32uv.channels(blocks)
    assert channel["name"] == "Protectiva"
    assert channel["rx"] == channel["tx"] == 441.85625
    assert channel["power"] == "High" and not channel["digital"]
    assert not any(frame[:1] == b"W" for frame in radio.sent)


def test_full_backup_saves_sparse_regions_and_loads_old_copies(tmp_path):
    radio = FakeRadio()
    radio.memory[0x4000] = b"x" + dm32uv.EMPTY_PAGE[1:]
    info = dm32uv.connect(radio, pause=lambda _s: None)
    blocks = dm32uv.read_blocks(radio, info, pause=lambda _s: None)
    info[0x0F] = struct.pack("<II", 0x3000, 0x4FFF)
    info[0x0E] = struct.pack("<II", 0x3000, 0x3FFF)
    regions = {key: dm32uv.read_region(radio, info, key, pause=lambda _s: None) for key in dm32uv.RAW_REGIONS}
    assert regions == {0x0E: {}, 0x0F: {0x4000: radio.memory[0x4000]}}
    old = dm32uv.save_backup(info, blocks, tmp_path)
    path = dm32uv.save_backup(info, blocks, tmp_path, regions=regions)
    assert dm32uv.load_backup(old) == (info, blocks, {})
    assert dm32uv.load_backup(path) == (info, blocks, regions)


def test_full_backup_reads_one_programming_session(monkeypatch):
    class FullRadio(FakeRadio):
        def write(self, data):
            if data[:1] == b"V" and data[4] in (0x0E, 0x0F):
                region = {0x0E: (0x3000, 0x3FFF), 0x0F: (0x4000, 0x4FFF)}[data[4]]
                self.reply += bytes((0x56, data[4], 8)) + struct.pack("<II", *region)
            else:
                super().write(data)

        def close(self):
            self.closed = True

    radio = FullRadio()
    radio.memory[0x4000] = b"x" + dm32uv.EMPTY_PAGE[1:]
    ports = []
    monkeypatch.setattr(dm32uv, "_open", lambda device, _timeout: ports.append(device) or radio)
    connect = dm32uv.connect
    no_wait = lambda _seconds: None
    monkeypatch.setattr(dm32uv, "connect",
                        lambda port, **kwargs: connect(port, pause=no_wait, **kwargs))
    blocks, region = dm32uv.read_blocks, dm32uv.read_region
    monkeypatch.setattr(dm32uv, "read_blocks", lambda *args: blocks(*args, pause=no_wait))
    monkeypatch.setattr(dm32uv, "read_region", lambda *args: region(*args, pause=no_wait))
    progress = []
    _, blocks, regions = dm32uv.read_full_backup("COM9", progress.append)
    assert ports == ["COM9"] and radio.closed
    assert dm32uv.channels(blocks)[0]["name"] == "Protectiva"
    assert regions == {0x0E: {}, 0x0F: {0x4000: radio.memory[0x4000]}}
    assert progress[-1] == 1


def test_cps_round_trip_changes_only_channel_name(tmp_path):
    raw = bytearray(b"\xff" * dm32uv.CPS_SIZE)
    raw[48:52] = b"DM32"
    address = 33 * dm32uv.PAGE
    raw[address:address + dm32uv.PAGE] = FakeRadio().memory[0x1000]
    blocks = dm32uv.cps_blocks(raw)
    saved = tmp_path / "test.data"
    dm32uv.save_cps(saved, raw, dm32uv.rename_channel(blocks, 1, "NOVO"))
    actual = saved.read_bytes()
    expected = raw[:address + 16] + b"NOVO\0" + raw[address + 21:]
    assert actual == expected


def test_writer_uses_fresh_addresses_stamps_block_and_aborts_on_missing_ack():
    radio = FakeRadio()
    radio.write = lambda data: (radio.sent.append(data), radio.reply.extend(b"\x06"))
    data = bytes(dm32uv.PAGE)
    live = {0x04: (0x21000, dm32uv.EMPTY_PAGE), 0x12: (0x10000, data)}
    dm32uv._write_changed(radio, live, {0x04: (0x9000, data), 0x12: (1, data), 0x13: (0x4000, data)},
                          pause=lambda _s: None)
    first, second = radio.sent
    assert first[:6] == b"W\x00\x10\x02\x00\x10" and first[-1] == 0x04
    assert second[:6] == b"W\x01\xf0\xff\x00\x10" and second[-1] == 0x13
    assert len(first) == len(second) == 4102
    radio.sent.clear()
    radio.write = lambda data: (radio.sent.append(data), radio.reply.extend(b"\x15"))
    with pytest.raises(dm32uv.DM32Error):
        dm32uv._write_changed(radio, {}, {0x12: (0, data), 0x13: (0, data)}, pause=lambda _s: None)
    assert len(radio.sent) == 1


def test_tones():
    assert dm32uv._tone(bytes.fromhex("0010")) == 100.0
    assert dm32uv._tone(bytes.fromhex("2380")) == "D023N"
    assert dm32uv._tone(b"\xff\xff") is None


def test_silent_radio():
    radio = FakeRadio()
    radio.write = lambda _data: None
    with pytest.raises(dm32uv.DM32Error):
        dm32uv.connect(radio, pause=lambda _s: None)


def test_settle_before_search():
    """Postaja odgovori na PSEARCH šele po ~800 ms in dveh praznjenjih medpomnilnika (spec. 02, korak 1b)."""
    radio = FakeRadio()
    radio.reply += b"\x00init"
    waits = []
    dm32uv.connect(radio, pause=waits.append)
    assert sum(waits[:3]) >= 0.8 and radio.sent[0] == b"PSEARCH"


def test_read_radio_reopens_when_silent(monkeypatch):
    """Ob tišini se vrata zaprejo in po premoru odprejo znova; tuja postaja (ne-prazen odgovor) ne dobi ponovitve."""
    opened = []

    class Silent(FakeRadio):
        def write(self, data):
            self.sent.append(bytes(data))

        def close(self):
            pass

    def fake_open(device, timeout):
        opened.append(device)
        return Silent()

    monkeypatch.setattr(dm32uv, "_open", fake_open)
    monkeypatch.setattr(dm32uv.time, "sleep", lambda _s: None)
    with pytest.raises(dm32uv.DM32Absent) as error:
        dm32uv.read_radio("COM9", attempts=2)
    assert error.value.silent and opened == ["COM9", "COM9"]

    class Other(Silent):
        def read(self, size):
            return b"\x15"

    opened.clear()
    monkeypatch.setattr(dm32uv, "_open", lambda device, timeout: opened.append(device) or Other())
    with pytest.raises(dm32uv.DM32Absent) as error:
        dm32uv.read_radio("COM9", attempts=2)
    assert not error.value.silent and opened == ["COM9"]


def test_sections_report_gnss_settings_without_assuming_a_fix():
    data = bytearray(4096)
    data[0x40] = 0x49
    settings = dict(dm32uv.sections({0x04: (0, bytes(data))})["settings"])
    assert settings["GNSS"] == "Vklopljen"
    assert settings["Način GNSS"] == "GPS + BDS"
    data[0x40] = 0xFF
    assert "GNSS" not in dict(dm32uv.sections({0x04: (0, bytes(data))})["settings"])


def test_gnss_edit_preserves_unrelated_flags_and_bytes():
    data = bytearray(4096)
    data[0x40:0x42] = bytes((0xB2, 12))
    blocks = {0x04: (4096, bytes(data)), 0x05: (8192, b"untouched")}
    changed = dm32uv.edit_gnss(blocks, True, 2, 13, True, 0, 2)
    assert dm32uv.gnss_settings(changed) == (True, 2, 13, True, 0, 2)
    assert changed[0x04][1][0x40:0x42] == bytes((0xE9, 13))
    assert changed[0x04][1][:0x40] == bytes(data[:0x40])
    assert changed[0x04][1][0x42:] == bytes(data[0x42:])
    assert changed[0x05] == blocks[0x05]


@pytest.mark.parametrize("fail_readback", [False, True])
def test_write_gnss_saves_backup_and_verifies_or_restores(tmp_path, monkeypatch, fail_readback):
    original = bytearray(4096)
    original[0x41] = 12
    original[-1] = 4
    first = {4: (0x1000, bytes(original))}
    desired = dm32uv.edit_gnss(first, True, 2, 13, False, 0, 0)
    live = dict(first)
    reads = 0

    def write(_port, address, block, data, _pause):
        live[block] = address, data

    def read_again(_device, _progress=None):
        nonlocal reads
        reads += 1
        return {}, first if fail_readback and reads == 1 else dict(live)

    monkeypatch.setattr(dm32uv, "_read_session", lambda device, action, attempts: action(None, {}))
    monkeypatch.setattr(dm32uv, "read_blocks", lambda *_args: dict(live))
    monkeypatch.setattr(dm32uv, "read_radio", read_again)
    monkeypatch.setattr(dm32uv, "_write_block", write)
    monkeypatch.setattr(dm32uv.time, "sleep", lambda _: None)
    if fail_readback:
        with pytest.raises(dm32uv.DM32Error, match="obnovljene"):
            dm32uv.write_draft("COM8", first, desired, tmp_path)
        assert live == first
    else:
        _, readback, _ = dm32uv.write_draft("COM8", first, desired, tmp_path)
        assert readback == live == desired
    backup, = tmp_path.glob("*.dm32")
    assert dm32uv.load_backup(backup)[1] == first


def test_sections_display_firmware_and_documented_display_values():
    data = bytearray(4096)
    data[0x30] = 4
    data[0x38:0x3A] = bytes((0xA7, 0xFF))
    data[0x40] = 0x1B
    settings = dict(dm32uv.sections({4: (0, bytes(data))}, {1: b"DM32.01.L01.048\x00"})["settings"])
    assert settings["Firmware"] == "DM32.01.L01.048"
    assert settings["Svetlost zaslona"] == "5"
    assert settings["Barva kanala A"] == "Modra"
    assert "Barva kanala B" not in settings
    assert settings["Enota razdalje"] == "Britanska"
    assert settings["Enota hitrosti"] == "mph"


def test_dm32_draft_writes_channel_name_but_rejects_frequency_bytes(tmp_path, monkeypatch):
    memory = FakeRadio().memory
    first = {0x12: (0x1000, memory[0x1000]), 4: (0x2000, memory[0x2000])}
    desired = dm32uv.rename_channel(first, 1, "NOVO")
    live = dict(first)
    monkeypatch.setattr(dm32uv, "_read_session", lambda device, action, attempts: action(None, {}))
    monkeypatch.setattr(dm32uv, "read_blocks", lambda *_args: dict(live))
    monkeypatch.setattr(dm32uv, "read_radio", lambda *_args: ({}, dict(live)))
    monkeypatch.setattr(dm32uv, "_write_block",
                        lambda port, address, block, data, pause: live.update({block: (address, data)}))
    monkeypatch.setattr(dm32uv.time, "sleep", lambda _: None)

    data = bytearray(desired[0x12][1])
    data[32] ^= 1
    tampered = {**desired, 0x12: (0x1000, bytes(data))}
    with pytest.raises(dm32uv.DM32Error, match="samo spremembe"):
        dm32uv.write_draft("COM8", first, tampered, tmp_path)
    assert live == first
    assert not list(tmp_path.iterdir())

    _, verified, _ = dm32uv.write_draft("COM8", first, desired, tmp_path)
    assert dm32uv.channels(verified)[0]["name"] == "NOVO"
    assert verified[0x12][1][32:] == first[0x12][1][32:]
    assert verified[4] == first[4]
