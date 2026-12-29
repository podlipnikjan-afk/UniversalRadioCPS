"""UV-K5 firmware: razpakiranje pravega firmwara in nalaganje v simuliran nalagalnik."""
from pathlib import Path

import pytest

from universal_radio_cps import uvk5_firmware as fw

EGZUMER = Path(__file__).with_name("fixtures") / "egzumer_v0.22.packed.bin"


class Bootloader:
    """Simuliran nalagalnik UV-K5: ponavlja 0x18, sprejme 0x30 in bloke 0x19."""

    def __init__(self, bootloader=2):
        self.flash = bytearray(0xF000)
        self.out = fw.packetize(bytes([0x18, 0x05, 0x20, 0x00]) + bytes(0x20))
        self.bootloader = bootloader
        self.blocks = 0

    def write(self, data):
        payload = fw.unpacketize(data)
        if payload[0] == 0x30:
            reply = bytearray(0x24)
            reply[0], reply[1], reply[0x14] = 0x18, 0x05, self.bootloader
            self.out += fw.packetize(bytes(reply))
        elif payload[0] == 0x19:
            address = payload[8] << 8 | payload[9]
            self.flash[address:address + 0x100] = payload[16:16 + 0x100]
            self.blocks += 1
            self.out += fw.packetize(bytes([0x1A, 0x05, 0x08, 0x00]) + bytes(8))

    def read(self, amount):
        chunk, self.out = self.out[:amount], self.out[amount:]
        return chunk


def test_unpack_rejects_damaged_file():
    with pytest.raises(fw.FirmwareError):
        fw.unpack(b"\x01" * 100)  # same ničle imajo CRC 0 in bi bile »veljavne«


@pytest.mark.skipif(not EGZUMER.is_file(), reason="ni firmwara v skladišču")
def test_flash_egzumer_into_simulated_bootloader():
    firmware, version = fw.unpack(EGZUMER.read_bytes())
    assert fw.version_text(version) == "*EGZUMER v0.22"
    radio = Bootloader()
    model = fw.Flasher(radio).flash(firmware, version)
    assert model == "UV-K5"
    assert radio.blocks == (len(firmware) + 0xFF) // 0x100
    assert bytes(radio.flash[:len(firmware)]) == firmware


def test_version_mismatch_is_refused():
    radio = Bootloader(bootloader=3)
    with pytest.raises(fw.FirmwareError):
        fw.Flasher(radio).flash(b"\x00" * 0x200, b"\x02" + b"\x00" * 15)


def test_ascii_version_from_stock_firmware_and_bootloader():
    radio = Bootloader(bootloader=ord("3"))
    assert fw.Flasher(radio).flash(bytes(256), b"3.00.01".ljust(16, b"\0")) == "UV-K5(8) / K6"


def test_wildcard_does_not_write_to_unknown_bootloader():
    radio = Bootloader(bootloader=ord("9"))
    with pytest.raises(fw.FirmwareError, match="ni podprta"):
        fw.Flasher(radio).flash(bytes(256), b"*EGZUMER v0.22".ljust(16, b"\0"))
    assert radio.blocks == 0


def test_local_package_must_match_selected_digest(tmp_path):
    import hashlib

    data = b"example firmware"
    path = tmp_path / "firmware.bin"
    path.write_bytes(data)
    item = {"velikost": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    assert fw.package_bytes(path, item) == data
    path.write_bytes(b"X" + data[1:])
    with pytest.raises(fw.FirmwareError, match="SHA-256"):
        fw.package_bytes(path, item)


def test_wildcard_version_cannot_override_selected_model():
    radio = Bootloader(bootloader=3)
    with pytest.raises(fw.FirmwareError, match="za drugo različico"):
        fw.Flasher(radio).flash(bytes(256), b"*EGZUMER v0.22".ljust(16, b"\0"), expected_bootloader=2)
    assert radio.blocks == 0
