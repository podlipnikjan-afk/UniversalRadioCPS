"""Serial transport for the DM-32UV factory firmware bootloader."""
from binascii import crc_hqx
from hashlib import sha256

from .baofeng_firmware import DM32_HEADER, DM32_IMAGE


class DM32FirmwareError(OSError):
    pass


def _send(port, data):
    if port.write(data) != len(data):
        raise DM32FirmwareError("Serijski prenos ni poslal celotnega ukaza.")


def _expect(port, expected, phase):
    received = port.read(len(expected))
    if received != expected:
        raise DM32FirmwareError(f"Zagonski nalagalnik DM-32UV: {phase}, odgovor {received.hex() or 'manjka'}.")


def identify(port):
    """Stop at identification, before entering the write sequence."""
    _send(port, b"R")
    _expect(port, b"\x06", "začetek")
    _send(port, b"M\x00\x00\x00\x01")
    _expect(port, b"M\x01\x09", "poizvedba modela")
    _send(port, b"\x06")
    _expect(port, b"BFUV32-V2", "model")


def _block(number, payload):
    return bytes((number, 255 - number)) + payload + crc_hqx(payload, 0).to_bytes(2, "big")


# SHA-256 of DM32_IMAGE extracted from the catalog-verified manufacturer archive.
DM32_048_SHA256 = "fda860febfcf1a234eed7fa73272112891074aac83746e4f8dfe224a2a700f8f"


def verified_factory_image(path):
    if path.name != DM32_IMAGE:
        raise DM32FirmwareError("Izbrana datoteka ni potrjena slika DM-32UV L01 .048.")
    with path.open("rb") as stream:
        image = stream.read(1024 * 1024 + 1)
    if sha256(image).hexdigest() != DM32_048_SHA256:
        raise DM32FirmwareError("SHA-256 slike DM-32UV L01 .048 se ne ujema.")
    return image


def transfer(port, image, progress):
    """Send an already selected factory image on an exclusive serial port."""
    header_size = len(DM32_HEADER)
    if not image.startswith(DM32_HEADER) or not header_size < len(image) <= header_size + 0xF4000:
        raise DM32FirmwareError("Neveljavna slika firmwara DM-32UV.")
    payload = image[header_size:]
    identify(port)
    _send(port, b"E\x00\x00\x00\x00")
    _expect(port, b"\x06", "priprava zapisa")
    for command in (b"1", b"\x01"):
        _send(port, command)
        _expect(port, b"C", "začetek prenosa")

    meta = (b"DM32.bin\x00" + str(len(payload)).encode("ascii")).ljust(128, b"\x00")
    _send(port, _block(0, meta))
    _expect(port, b"\x06C", "priprava pomnilnika")
    for offset in range(0, len(payload), 1024):
        _send(port, b"\x02")
        _expect(port, b"C", "zahteva za blok")
        number = (offset // 1024 + 1) & 0xFF
        _send(port, _block(number, payload[offset:offset + 1024].ljust(1024, b"\x00")))
        _expect(port, b"\x06", f"potrditev bloka {offset // 1024 + 1}")
        progress(min(offset + 1024, len(payload)), len(payload))
    _send(port, b"\x04")


SOURCE_VERSIONS = {"DM32.01.01.046", "DM32.01.L01.048"}
TARGET_VERSION = "DM32.01.L01.048"


def firmware_version(info):
    return info.get(0x01, b"").rstrip(b"\x00\xff ").decode("ascii", errors="replace")


def check_source(info):
    version = firmware_version(info)
    if version not in SOURCE_VERSIONS:
        raise DM32FirmwareError(f"Različica {version or 'neznana'} ni potrjena za sliko L01 .048.")
    return version


def check_backup(current_info, current_blocks, backup_info, backup_blocks):
    version = check_source(backup_info)
    if check_source(current_info) != version:
        raise DM32FirmwareError("Različica se razlikuje od celotne kopije. Preberi novo kopijo.")
    fresh = {key: data for key, (_, data) in current_blocks.items()}
    snapshot = {key: data for key, (_, data) in backup_blocks.items()}
    if not snapshot or fresh != snapshot:
        raise DM32FirmwareError("Nastavitve se razlikujejo od celotne kopije. Preberi novo kopijo.")


def check_result(info):
    version = firmware_version(info)
    if version != TARGET_VERSION:
        raise DM32FirmwareError(f"Po ponovnem zagonu je DM-32UV vrnila {version or 'neznano različico'}, "
                                f"pričakovana je {TARGET_VERSION}.")
    return version
