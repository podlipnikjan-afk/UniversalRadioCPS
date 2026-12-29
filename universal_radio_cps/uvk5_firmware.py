"""Nalaganje firmwara v Quansheng UV-K5 / K5(8) / K6 / UV-5R Plus prek programskega kabla.

Prenos iz egzumer/uvtools (js/fwpack.js, js/qsSerial.js, js/tool_patcher.js; Apache-2.0).
Postaja mora biti v načinu zagonskega nalagalnika: izklopljena, drži PTT in jo prižgi (bela lučka sveti).

Paket: AB CD, dolžina u16 LE, (vsebina + CRC16-XMODEM LE) XOR s 16-bajtnim ključem, DC BA.
Postaja v nalagalniku ponavlja paket 0x18; pošljemo 0x30 (različica firmwara) → 0x18 z različico nalagalnika
(bajt 0x14: 2 = UV-K5, 3 = K5(8)/K6, 4 = UV-5R Plus); nato bloki 0x19 po 0x100 B, vsak potrjen s paketom 0x1A.
"""
import hashlib
import time

PACKET_XOR = bytes([0x16, 0x6C, 0x14, 0xE6, 0x2E, 0x91, 0x0D, 0x40,
                    0x21, 0x35, 0xD5, 0x40, 0x13, 0x03, 0xE9, 0x80])
FIRMWARE_XOR = bytes([
    0x47, 0x22, 0xc0, 0x52, 0x5d, 0x57, 0x48, 0x94, 0xb1, 0x60, 0x60, 0xdb, 0x6f, 0xe3, 0x4c, 0x7c,
    0xd8, 0x4a, 0xd6, 0x8b, 0x30, 0xec, 0x25, 0xe0, 0x4c, 0xd9, 0x00, 0x7f, 0xbf, 0xe3, 0x54, 0x05,
    0xe9, 0x3a, 0x97, 0x6b, 0xb0, 0x6e, 0x0c, 0xfb, 0xb1, 0x1a, 0xe2, 0xc9, 0xc1, 0x56, 0x47, 0xe9,
    0xba, 0xf1, 0x42, 0xb6, 0x67, 0x5f, 0x0f, 0x96, 0xf7, 0xc9, 0x3c, 0x84, 0x1b, 0x26, 0xe1, 0x4e,
    0x3b, 0x6f, 0x66, 0xe6, 0xa0, 0x6a, 0xb0, 0xbf, 0xc6, 0xa5, 0x70, 0x3a, 0xba, 0x18, 0x9e, 0x27,
    0x1a, 0x53, 0x5b, 0x71, 0xb1, 0x94, 0x1e, 0x18, 0xf2, 0xd6, 0x81, 0x02, 0x22, 0xfd, 0x5a, 0x28,
    0x91, 0xdb, 0xba, 0x5d, 0x64, 0xc6, 0xfe, 0x86, 0x83, 0x9c, 0x50, 0x1c, 0x73, 0x03, 0x11, 0xd6,
    0xaf, 0x30, 0xf4, 0x2c, 0x77, 0xb2, 0x7d, 0xbb, 0x3f, 0x29, 0x28, 0x57, 0x22, 0xd6, 0x92, 0x8b])
VERSION_OFFSET, VERSION_LENGTH = 0x2000, 16
MAX_SIZE = 0xEFFF
BOOTLOADERS = {2: "UV-K5", 3: "UV-K5(8) / K6", 4: "UV-5R Plus"}


class FirmwareError(RuntimeError):
    pass


def crc16(data: bytes, crc: int = 0) -> int:
    """CRC16-CCITT/XMODEM (polinom 0x1021, začetek 0)."""
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def _xor(data: bytes, key: bytes) -> bytes:
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def unpack(packed: bytes) -> tuple[bytes, bytes]:
    """Zapakiran firmware (.bin s CRC) → (firmware, različica 16 B). CRC mora biti pravilen."""
    if len(packed) < VERSION_OFFSET + VERSION_LENGTH + 2:
        raise FirmwareError("Datoteka je prekratka za zapakiran firmware UV-K5.")
    body, crc = packed[:-2], packed[-2:]
    if crc16(body).to_bytes(2, "little") != crc:
        raise FirmwareError("Kontrolna vsota firmwara ni pravilna. Datoteka ni zapakiran firmware za UV-K5.")
    decoded = _xor(body, FIRMWARE_XOR)
    version = decoded[VERSION_OFFSET:VERSION_OFFSET + VERSION_LENGTH]
    firmware = decoded[:VERSION_OFFSET] + decoded[VERSION_OFFSET + VERSION_LENGTH:]
    if len(firmware) > MAX_SIZE:
        raise FirmwareError("Firmware je prevelik za UV-K5.")
    return firmware, version


def package_bytes(path, item):
    """Preberi samo preverjeno velikost in preveri zgoščeno vrednost iste vsebine."""
    size = item["velikost"]
    if not 0 < size <= MAX_SIZE + VERSION_LENGTH + 2:
        raise FirmwareError("Velikost paketa UV-K5 v skladišču je neveljavna.")
    with path.open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise FirmwareError("Velikost ali SHA-256 datoteke se ne ujema z izbranim paketom.")
    return data


def version_text(version: bytes) -> str:
    return version.split(b"\x00")[0].decode("ascii", "replace")


def packetize(data: bytes) -> bytes:
    crc = crc16(data).to_bytes(2, "little")
    return b"\xAB\xCD" + len(data).to_bytes(2, "little") + _xor(data + crc, PACKET_XOR) + b"\xDC\xBA"


def unpacketize(packet: bytes) -> bytes:
    length = int.from_bytes(packet[2:4], "little")
    plain = _xor(packet[4:4 + length + 2], PACKET_XOR)
    return plain[:length]  # kot uvtools: CRC odgovorov postaje ne preverjamo (nalagalnik ga ne nastavi vedno)


def flash_command(block: bytes, address: int, total: int) -> bytes:
    block = block.ljust(0x100, b"\x00")
    final = (total + 0xFF) & ~0xFF
    if final > 0xF000:
        raise FirmwareError("Firmware je prevelik.")
    return bytes([0x19, 0x05, 0x0C, 0x01, 0x8A, 0x8D, 0x9F, 0x1D, address >> 8, address & 0xFF,
                  final >> 8, 0x00, 0x01, 0x00, 0x00, 0x00]) + block


class Flasher:
    def __init__(self, pipe):
        self.pipe = pipe
        self.buffer = b""

    def read_packet(self, kind: int, timeout=3.0) -> bytes:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.buffer += self.pipe.read(256)
            while True:
                start = self.buffer.find(b"\xAB\xCD")
                if start < 0:
                    self.buffer = self.buffer[-1:]
                    break
                self.buffer = self.buffer[start:]
                if len(self.buffer) < 4:
                    break
                length = int.from_bytes(self.buffer[2:4], "little")
                if len(self.buffer) < length + 8:
                    break
                packet, self.buffer = self.buffer[:length + 8], self.buffer[length + 8:]
                if packet[-2:] != b"\xDC\xBA":
                    continue
                data = unpacketize(packet)
                if data[:1] == bytes([kind]):
                    return data
            time.sleep(0.01)
        raise FirmwareError("Postaja ni v načinu za nalaganje. Izklopi jo, drži PTT in jo prižgi.")

    def send(self, data: bytes):
        self.pipe.write(packetize(data))

    def flash(self, firmware: bytes, version: bytes, progress=None, expected_bootloader=None) -> str:
        if not 0 < len(firmware) <= MAX_SIZE or len(version) != VERSION_LENGTH:
            raise FirmwareError("Velikost slike ali oznaka različice firmwara UV-K5 je napačna.")
        self.read_packet(0x18, timeout=20)
        self.send(bytes([0x30, 0x05, len(version), 0x00]) + version)
        reply = self.read_packet(0x18)
        bootloader = reply[0x14] if len(reply) > 0x14 else 0
        if ord("0") <= bootloader <= ord("9"):
            bootloader -= ord("0")
        if bootloader not in BOOTLOADERS:
            raise FirmwareError(f"Različica nalagalnika UV-K5 ni podprta (oznaka {bootloader}).")
        name = BOOTLOADERS[bootloader]
        required = version[0]
        if ord("0") <= required <= ord("9"):
            required -= ord("0")
        if required != ord("*") and required != bootloader:
            raise FirmwareError(f"Firmware ni za to postajo (nalagalnik: {name}).")
        if expected_bootloader and bootloader != expected_bootloader:
            raise FirmwareError(f"Postaja je {name}, firmware pa je za drugo različico.")
        for address in range(0, len(firmware), 0x100):
            self.send(flash_command(firmware[address:address + 0x100], address, len(firmware)))
            self.read_packet(0x1A, timeout=3)
            if progress:
                progress(100 * (address + 0x100) / len(firmware))
        return name


def flash_file(port: str, packed: bytes, progress=None, *, expected_bootloader=None) -> dict:
    import serial
    firmware, version = unpack(packed)
    pipe = serial.Serial(port, 38400, timeout=0.05)
    try:
        model = Flasher(pipe).flash(firmware, version, progress, expected_bootloader)
    finally:
        pipe.close()
    return {"model": model, "version": version_text(version), "size": len(firmware)}
