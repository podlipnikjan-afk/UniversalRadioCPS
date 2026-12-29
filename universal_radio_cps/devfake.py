"""Preizkusna postaja za razvoj in teste (brez prave postaje in kabla).

Navidezna vrata »PREIZKUS« se obnašajo kot postaja: branje vrne vnaprej pripravljeno
sliko, pisanje jo shrani. Uporablja se samo z --fake ali v testih.
"""
import time

from chirp import chirp_common, directory, errors, memmap

from . import chirp_bridge

STORE = {"image": None, "writes": 0, "fail": None}


class FakePipe:
    baudrate = 9600

    def close(self):
        pass


@directory.register
class PreizkusRadio(chirp_common.CloneModeRadio):
    VENDOR = "UniversalRadioCPS"
    MODEL = "Preizkus"
    BAUD_RATE = 9600
    _memsize = 16 * 32

    def get_features(self):
        rf = chirp_common.RadioFeatures()
        rf.memory_bounds = (1, 16)
        rf.has_bank = False
        rf.has_settings = False
        rf.valid_modes = ["FM", "NFM"]
        rf.valid_tmodes = ["", "Tone", "TSQL", "DTCS", "Cross"]
        rf.valid_cross_modes = ["Tone->Tone", "DTCS->", "->DTCS", "Tone->DTCS",
                                "DTCS->Tone", "->Tone", "DTCS->DTCS"]
        rf.valid_duplexes = ["", "-", "+", "split", "off"]
        rf.valid_power_levels = [chirp_common.PowerLevel("Visoka", watts=5),
                                 chirp_common.PowerLevel("Nizka", watts=1)]
        rf.valid_name_length = 7
        rf.valid_bands = [(136000000, 174000000), (400000000, 520000000)]
        rf.has_ctone = True
        rf.has_cross = True
        rf.has_rx_dtcs = True
        rf.has_tuning_step = False
        return rf

    def process_mmap(self):
        if self._mmap is None:
            self._mmap = memmap.MemoryMapBytes(b"\x00" * self._memsize)
        if not hasattr(self, "_mems"):
            self._mems = {}
            raw = self._mmap.get_packed()
            for i in range(16):
                chunk = raw[i * 32:(i + 1) * 32]
                if chunk[0] == 1:
                    m = chirp_common.Memory()
                    m.number = i + 1
                    m.freq = int.from_bytes(chunk[1:5], "big") * 10
                    m.name = chunk[5:12].decode("ascii", "replace").rstrip("\x00 ")
                    m.mode = "FM" if chunk[12] == 0 else "NFM"
                    m.power = self.get_features().valid_power_levels[chunk[13] & 1]
                    self._mems[i + 1] = m

    def _pack(self):
        raw = bytearray(self._memsize)
        for n, m in self._mems.items():
            off = (n - 1) * 32
            raw[off] = 1
            raw[off + 1:off + 5] = (m.freq // 10).to_bytes(4, "big")
            raw[off + 5:off + 12] = m.name.encode("ascii", "replace")[:7].ljust(7, b"\x00")
            raw[off + 12] = 0 if m.mode == "FM" else 1
            levels = [str(p) for p in self.get_features().valid_power_levels]
            raw[off + 13] = levels.index(str(m.power)) if m.power else 0
        self._mmap = memmap.MemoryMapBytes(bytes(raw))

    def get_memory(self, number):
        if number in self._mems:
            m = self._mems[number].dupe()
            return m
        m = chirp_common.Memory()
        m.number = number
        m.empty = True
        return m

    def set_memory(self, mem):
        if mem.empty:
            self._mems.pop(mem.number, None)
        else:
            self._mems[mem.number] = mem.dupe()
        self._pack()

    def erase_memory(self, number):
        self._mems.pop(number, None)
        self._pack()

    def sync_in(self):
        if STORE["fail"]:
            raise errors.RadioError(STORE["fail"])
        for i in range(10):
            time.sleep(0.05)
            self.status_fn(_status(i + 1, 10))
        self._mmap = memmap.MemoryMapBytes(STORE["image"] or _sample_image())
        if hasattr(self, "_mems"):
            del self._mems
        self.process_mmap()

    def sync_out(self):
        if STORE["fail"]:
            raise errors.RadioError(STORE["fail"])
        self._pack()
        for i in range(10):
            time.sleep(0.05)
            self.status_fn(_status(i + 1, 10))
        STORE["image"] = self._mmap.get_packed()
        STORE["writes"] += 1

    @classmethod
    def match_model(cls, filedata, filename):
        return False


def _status(cur, mx):
    s = chirp_common.Status()
    s.cur, s.max, s.msg = cur, mx, "Kloniram"
    return s


def _sample_image() -> bytes:
    raw = bytearray(PreizkusRadio._memsize)
    chans = [(1, 145500000, "KLIC"), (2, 433500000, "UHF"), (3, 173512500, "ZARE 1")]
    for n, f, name in chans:
        off = (n - 1) * 32
        raw[off] = 1
        raw[off + 1:off + 5] = (f // 10).to_bytes(4, "big")
        raw[off + 5:off + 12] = name.encode()[:7].ljust(7, b"\x00")
    return bytes(raw)


def install():
    chirp_bridge.init()
    chirp_bridge.register_fake_port("PREIZKUS", FakePipe)
