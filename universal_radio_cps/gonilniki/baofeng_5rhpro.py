"""Baofeng 5RH Pro (protokol programa »5RH PRO CPS 1.21«, dekompiliran 2026-12-01).

Prenos (115200 baud, vse po rokovanju je XOR z naključnim »seed«):
  1. 16 B »T_Info« (12×0x00, 4×0xFF) → postaja odgovori »A«
  2. »PROGRAM« ^ seed + seed → »A« ^ seed
  3. geslo 8 B (privzeto 0xFF) ^ seed → »A« ^ seed
  4. »INFORMATION« ^ seed → 16 B (ime modela do 0xFF, bajt 8 = frekvenčni pas)
  5. »R« ali »W« ^ seed → »A« ^ seed
  6. strani po 4096 B: »R« naslov_hi naslov_lo 0 → 4 B glava + 4096 B; »W« … + 4096 B → »A«
  7. »END\\0« ^ seed → »A« ^ seed
Pomnilnik 0xC000 B: 0x0000 podatki o postaji (ime, frekvenčna območja), 0x0080 640 kanalov × 48 B,
0x7A20 bitna slika zasedenosti (bit 0 = kanal je v uporabi).
"""
import logging
import random

from chirp import bitwise, chirp_common, directory, errors, memmap
from chirp.settings import RadioSettings

LOG = logging.getLogger(__name__)

MEM_SIZE = 0xC000
PAGE = 0x1000
CHANNELS = 640

MEM_FORMAT = """
#seekto 0x0000;
struct {
  char name[16];
  struct { lbcd start[4]; lbcd end[4]; } rx[4];
  struct { lbcd start[4]; lbcd end[4]; } tx[4];
} device;

#seekto 0x0080;
struct {
  lbcd rxfreq[4];
  lbcd txfreq[4];
  u8 rxtone_h;
  u8 rxtone_l;
  u8 txtone_h;
  u8 txtone_l;
  u8 unknown12[4];
  u8 power:2,
     wide:2,
     offsetdir:2,
     reverse:1,
     talkaround:1;
  u8 fivetoneptt:2,
     dtmfptt:2,
     sqtype:4;
  u8 signaltype:3,
     unknown18:3,
     hop:2;
  u8 busylock:2,
     txdisable:1,
     unknown19:5;
  u8 cepin24:1,
     cepindcs:1,
     compand:1,
     scramble:1,
     unknown20:4;
  u8 unknown21[3];
  u8 step;
  u8 dtmfidx;
  u8 twotoneidx;
  u8 fivetoneidx;
  u8 mdcidx;
  u8 scanlist;
  u8 emerglist;
  u8 unknown31;
  char name[16];
} memory[640];

#seekto 0x7A20;
u8 unused[80];
"""

POWER_LEVELS = [chirp_common.PowerLevel("Low", watts=1.0),
                chirp_common.PowerLevel("Mid", watts=5.0),
                chirp_common.PowerLevel("High", watts=10.0)]


def _xor(data: bytes, seed: int) -> bytes:
    return bytes(b ^ seed for b in data)


def _recv(radio, amount):
    data = radio.pipe.read(amount)
    if len(data) != amount:
        raise errors.RadioError("Postaja se ne odziva (5RH Pro).")
    return data


def _expect_ack(radio, seed):
    if _xor(_recv(radio, 1), seed) != b"A":
        raise errors.RadioError("Postaja ni potrdila ukaza (5RH Pro).")


def _handshake(radio, direction: bytes, password=b"\xff" * 8):
    seed = random.randint(1, 254)
    radio.pipe.write(b"\x00" * 12 + b"\xff" * 4)
    first = radio.pipe.read(1)
    if first != b"A":
        LOG.debug("T_Info odgovor %r, nadaljujem", first)
    radio.pipe.write(_xor(b"PROGRAM", seed) + bytes([seed]))
    _expect_ack(radio, seed)
    radio.pipe.write(_xor(password.ljust(8, b"\xff")[:8], seed))
    if _xor(_recv(radio, 1), seed) != b"A":
        raise errors.RadioError("Postaja zahteva geslo za programiranje.")
    radio.pipe.write(_xor(b"INFORMATION", seed))
    info = _xor(_recv(radio, 16), seed)
    model = info.split(b"\xff")[0].decode("ascii", "replace")
    LOG.info("5RH Pro: model %r, pas %d", model, info[8])
    radio.pipe.write(_xor(direction, seed))
    _expect_ack(radio, seed)
    return seed, model


def _finish(radio, seed):
    radio.pipe.write(_xor(b"END\x00", seed))
    _expect_ack(radio, seed)


def _status(radio, done, msg):
    status = chirp_common.Status()
    status.cur, status.max, status.msg = done, MEM_SIZE // PAGE, msg
    radio.status_fn(status)


def do_download(radio) -> bytes:
    seed, _model = _handshake(radio, b"R")
    data = b""
    for addr in range(0, MEM_SIZE, PAGE):
        radio.pipe.write(_xor(bytes([0x52, addr >> 8, addr & 0xFF, 0]), seed))
        page = _recv(radio, 4 + PAGE)
        data += _xor(page[4:], seed)
        _status(radio, addr // PAGE + 1, "Berem postajo …")
    _finish(radio, seed)
    return data


def do_upload(radio):
    seed, _model = _handshake(radio, b"W")
    image = radio.get_mmap().get_packed()
    for addr in range(0, MEM_SIZE, PAGE):
        frame = bytes([0x57, addr >> 8, addr & 0xFF, 0]) + image[addr:addr + PAGE]
        radio.pipe.write(_xor(frame, seed))
        _expect_ack(radio, seed)
        _status(radio, addr // PAGE + 1, "Pišem v postajo …")
    _finish(radio, seed)


def _decode_tone(high, low):
    """(način, vrednost, polariteta) iz dveh bajtov (big-endian)."""
    if high & 0x80 == 0:
        if high == 0:
            return "", None, "N"
        value = int(f"{(high << 8) | low:x}")
        return "Tone", value / 10, "N"
    if high == 0xFF:
        return "", None, "N"
    code = int(f"{((high & 0x07) << 8) | low:x}")
    return "DTCS", code, "R" if high & 0xC0 == 0xC0 else "N"


def _encode_tone(mode, value, polarity):
    if mode == "Tone":
        bcd = int(str(int(round(value * 10))), 16)
        return bcd >> 8, bcd & 0xFF
    if mode == "DTCS":
        code = int(f"{value:03d}", 16)
        return (0xC0 if polarity == "R" else 0x80) | (code >> 8), code & 0xFF
    return 0, 0


@directory.register
class BF5RHPro(chirp_common.CloneModeRadio):
    VENDOR = "Baofeng"
    MODEL = "5RH Pro"
    BAUD_RATE = 115200
    NEEDS_COMPAT_SERIAL = False
    _memsize = MEM_SIZE

    @classmethod
    def get_prompts(cls):
        rp = chirp_common.RadioPrompts()
        rp.experimental = ("Gonilnik je nov (narejen iz uradnega programa) in še ni preizkušen s to postajo. "
                           "Najprej samo preberi postajo in preveri kanale. Pred zapisom aplikacija vedno "
                           "shrani varnostno kopijo.")
        return rp

    def get_features(self):
        rf = chirp_common.RadioFeatures()
        rf.has_bank = False
        rf.has_ctone = True
        rf.has_cross = True
        rf.has_rx_dtcs = True
        rf.has_tuning_step = False
        rf.valid_tuning_steps = [2.5, 5.0, 6.25, 10.0, 12.5, 20.0, 25.0, 50.0]
        rf.has_settings = False
        rf.has_name = True
        rf.has_offset = True
        rf.has_dtcs_polarity = True
        rf.valid_name_length = 16
        rf.valid_characters = chirp_common.CHARSET_ASCII
        rf.valid_modes = ["FM", "NFM"]
        rf.valid_tmodes = ["", "Tone", "TSQL", "DTCS", "Cross"]
        rf.valid_cross_modes = ["Tone->Tone", "DTCS->", "->DTCS", "Tone->DTCS", "DTCS->Tone",
                                "->Tone", "DTCS->DTCS", "Tone->"]
        rf.valid_duplexes = ["", "-", "+", "split", "off"]
        rf.valid_power_levels = POWER_LEVELS
        rf.valid_skips = []
        rf.valid_bands = [(108000000, 136000000), (136000000, 174000000), (200000000, 260000000),
                          (350000000, 390000000), (400000000, 520000000)]
        rf.memory_bounds = (1, CHANNELS)
        return rf

    def sync_in(self):
        try:
            data = do_download(self)
        except errors.RadioError:
            raise
        except Exception as error:
            LOG.exception("5RH Pro branje")
            raise errors.RadioError(f"Napaka pri branju: {error}")
        self._mmap = memmap.MemoryMapBytes(data)
        self.process_mmap()

    def sync_out(self):
        try:
            do_upload(self)
        except errors.RadioError:
            raise
        except Exception as error:
            LOG.exception("5RH Pro zapis")
            raise errors.RadioError(f"Napaka pri zapisu: {error}")

    def process_mmap(self):
        self._memobj = bitwise.parse(MEM_FORMAT, self._mmap)

    @classmethod
    def match_model(cls, filedata, filename):
        return False  # slike prepoznamo po metapodatkih CHIRP

    def _used(self, index):
        return not (self._memobj.unused[index // 8] >> (index % 8)) & 1

    def _set_used(self, index, used):
        byte = int(self._memobj.unused[index // 8])
        bit = 1 << (index % 8)
        self._memobj.unused[index // 8] = (byte & ~bit) if used else (byte | bit)

    def get_raw_memory(self, number):
        return repr(self._memobj.memory[number - 1])

    def get_memory(self, number):
        mem = chirp_common.Memory()
        mem.number = number
        index = number - 1
        raw = self._memobj.memory[index]
        if not self._used(index) or raw.rxfreq.get_raw() in (b"\xff" * 4, b"\x00" * 4):
            mem.empty = True
            return mem
        mem.freq = int(raw.rxfreq) * 10
        tx = int(raw.txfreq) * 10
        if raw.txdisable:
            mem.duplex = "off"
        elif tx == mem.freq:
            mem.duplex = ""
        elif abs(tx - mem.freq) > 70000000:
            mem.duplex, mem.offset = "split", tx
        else:
            mem.duplex = "+" if tx > mem.freq else "-"
            mem.offset = abs(tx - mem.freq)
        mem.name = "".join(chr(c) for c in raw.name.get_raw() if 32 <= c < 127).rstrip()
        mem.mode = "FM" if raw.wide else "NFM"
        mem.power = POWER_LEVELS[min(int(raw.power), 2)]
        rx = _decode_tone(int(raw.rxtone_h), int(raw.rxtone_l))
        tx_tone = _decode_tone(int(raw.txtone_h), int(raw.txtone_l))
        chirp_common.split_tone_decode(mem, tx_tone, rx)
        return mem

    def set_memory(self, mem):
        index = mem.number - 1
        raw = self._memobj.memory[index]
        if mem.empty:
            raw.set_raw(b"\x00" * 48)
            self._set_used(index, False)
            return
        if not self._used(index):
            raw.set_raw(b"\x00" * 48)
        raw.rxfreq = mem.freq // 10
        if mem.duplex == "split":
            raw.txfreq = mem.offset // 10
        elif mem.duplex in ("+", "-"):
            raw.txfreq = (mem.freq + (mem.offset if mem.duplex == "+" else -mem.offset)) // 10
        else:
            raw.txfreq = mem.freq // 10
        raw.txdisable = mem.duplex == "off"
        tx_value = int(raw.txfreq) * 10
        raw.offsetdir = 0 if tx_value == mem.freq else (1 if tx_value > mem.freq else 2)
        raw.wide = 2 if mem.mode == "FM" else 0
        raw.power = POWER_LEVELS.index(mem.power) if mem.power in POWER_LEVELS else 2
        name = mem.name.encode("ascii", "replace")[:16]
        raw.name.set_raw(name.ljust(16, b"\x00"))
        tx_tone, rx_tone = chirp_common.split_tone_encode(mem)
        raw.txtone_h, raw.txtone_l = _encode_tone(*tx_tone)
        raw.rxtone_h, raw.rxtone_l = _encode_tone(*rx_tone)
        self._set_used(index, True)

    def get_settings(self):
        return RadioSettings()
