import io

import pytest

from universal_radio_cps import dm32_bootloader as loader


class Port:
    def __init__(self, replies):
        self.replies = io.BytesIO(replies)
        self.writes = []

    def read(self, length):
        return self.replies.read(length)

    def write(self, data):
        self.writes.append(data)
        return len(data)


ID = b"\x06M\x01\x09BFUV32-V2"


def test_identify_stops_before_entering_write_sequence():
    port = Port(ID)
    loader.identify(port)
    assert port.writes == [b"R", b"M\x00\x00\x00\x01", b"\x06"]


def test_transfer_frames_and_progress():
    port = Port(ID + b"\x06CC\x06CC\x06C\x06")
    progress = []
    loader.transfer(port, loader.DM32_HEADER + b"x" * 1025, lambda *args: progress.append(args))
    assert port.writes[3:6] == [b"E\x00\x00\x00\x00", b"1", b"\x01"]
    assert port.writes[6][:17] == b"\x00\xffDM32.bin\x001025\x00\x00"
    assert port.writes[8][0:2] == b"\x01\xfe"
    assert port.writes[10][0:4] == b"\x02\xfdx\x00"
    assert port.writes[-1] == b"\x04"
    assert progress == [(1024, 1025), (1025, 1025)]
    assert loader._block(3, b"123456789")[-2:] == b"\x31\xc3"


def test_transfer_rejects_bad_image_before_serial_traffic():
    port = Port(ID)
    with pytest.raises(loader.DM32FirmwareError, match="Neveljavna"):
        loader.transfer(port, b"invalid", lambda *_: None)
    assert not port.writes


def test_transfer_stops_on_missing_model_confirmation():
    port = Port(b"\x06M\x01\x09other")
    with pytest.raises(loader.DM32FirmwareError, match="model"):
        loader.transfer(port, loader.DM32_HEADER + b"x", lambda *_: None)
    assert port.writes[-1] == b"\x06"


def test_release_requires_supported_source_and_expected_readback():
    assert loader.check_source({1: b"DM32.01.01.046\x00"}) == "DM32.01.01.046"
    with pytest.raises(loader.DM32FirmwareError, match="ni potrjena"):
        loader.check_source({1: b"DM32.01.01.049"})
    with pytest.raises(loader.DM32FirmwareError, match="pričakovana"):
        loader.check_result({1: b"DM32.01.01.046"})
    assert loader.check_result({1: b"DM32.01.L01.048"}) == loader.TARGET_VERSION


def test_factory_image_rejects_replaced_file(tmp_path, monkeypatch):
    from hashlib import sha256

    image = tmp_path / loader.DM32_IMAGE
    original = loader.DM32_HEADER + b"published"
    monkeypatch.setattr(loader, "DM32_048_SHA256", sha256(original).hexdigest())
    image.write_bytes(original)
    assert loader.verified_factory_image(image) == original
    image.write_bytes(loader.DM32_HEADER + b"modified!")
    with pytest.raises(loader.DM32FirmwareError, match="SHA-256"):
        loader.verified_factory_image(image)


def test_full_backup_cannot_be_reused_after_settings_change():
    info = {1: b"DM32.01.L01.048"}
    backup = {4: (0x1000, b"saved")}
    loader.check_backup(info, {4: (0x2000, b"saved")}, info, backup)
    with pytest.raises(loader.DM32FirmwareError, match="Nastavitve se razlikujejo"):
        loader.check_backup(info, {4: (0x2000, b"other")}, info, backup)
    with pytest.raises(loader.DM32FirmwareError, match="Različica se razlikuje"):
        loader.check_backup({1: b"DM32.01.01.046"}, backup, info, backup)
