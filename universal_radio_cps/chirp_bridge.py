"""Povezava s CHIRP: modeli, odpiranje datotek, kanali, nastavitve, branje in pisanje postaje.

CHIRP (GPLv3, https://github.com/kk7ds/chirp) pozna protokole za ~580 modelov postaj.
Ta modul uporablja njegove gonilnike neposredno, brez CHIRP-ovega okna.
"""
import builtins
import copy
import datetime
import logging
import shutil
import threading
import time
import uuid
from pathlib import Path

if not hasattr(builtins, "_"):
    builtins._ = lambda s: s  # CHIRP gonilniki pričakujejo gettext

import serial  # noqa: E402
from serial.tools import list_ports as _serial_ports  # noqa: E402

from chirp import chirp_common, directory, errors, import_logic, serialtrace, settings  # noqa: E402

from . import paths  # noqa: E402

LOG = logging.getLogger(__name__)

_INIT_LOCK = threading.Lock()
_INITIALIZED = False
_FAKE_PORTS: dict = {}


def init():
    global _INITIALIZED
    with _INIT_LOCK:
        if not _INITIALIZED:
            directory.import_drivers()
            from . import gonilniki
            gonilniki.register()
            _INITIALIZED = True


def register_fake_port(name: str, factory):
    """Za preizkuse: navidezna vrata, ki se obnašajo kot postaja."""
    _FAKE_PORTS[name] = factory


# ---------------------------------------------------------------- modeli

def model_label(cls) -> str:
    parts = [cls.VENDOR, cls.MODEL]
    if getattr(cls, "VARIANT", ""):
        parts.append(cls.VARIANT)
    return " ".join(p for p in parts if p)


def list_models() -> list[dict]:
    init()
    out = []
    for drv_id, cls in directory.DRV_TO_RADIO.items():
        if getattr(cls, "_DETECTED_BY", None):
            continue
        if not issubclass(cls, chirp_common.CloneModeRadio):
            continue
        out.append({
            "id": drv_id,
            "vendor": cls.VENDOR,
            "model": cls.MODEL,
            "variant": getattr(cls, "VARIANT", "") or "",
            "label": model_label(cls),
        })
    out.sort(key=lambda m: m["label"].lower())
    return out


def get_model_class(drv_id: str):
    init()
    try:
        return directory.get_radio(drv_id)
    except Exception:
        raise ValueError(f"Neznan model postaje: {drv_id}")


def model_prompts(drv_id: str) -> dict:
    cls = get_model_class(drv_id)
    p = cls.get_prompts()
    return {
        "experimental": _clean(p.experimental),
        "info": _clean(p.info),
        "pre_download": _clean(p.pre_download),
        "pre_upload": _clean(p.pre_upload),
    }


def _clean(text):
    if not text:
        return ""
    return str(text).strip()


# ---------------------------------------------------------------- vrata

CABLES = {
    0x067B: "Prolific kabel (Baofeng/Kenwood)",
    0x1A86: "CH340 kabel (Baofeng/Quansheng)",
    0x10C4: "CP210x kabel",
    0x0403: "FTDI kabel",
    0x28E9: "Anytone postaja (USB)",
    0x0483: "DMR postaja (STM)",
}


def list_ports() -> list[dict]:
    ports = []
    for p in _serial_ports.comports():
        vid = p.vid or 0
        desc = p.description or p.device
        cable = CABLES.get(vid)
        likely = cable is not None or any(
            k in desc.lower() for k in ("usb", "serial", "prolific", "ch34", "uart"))
        if "active management" in desc.lower() or "sol (" in desc.lower():
            likely = False  # Intel AMT, ni kabel
        ports.append({
            "device": p.device,
            "description": desc,
            "usb_id": f"{p.vid:04x}:{p.pid:04x}" if p.vid is not None and p.pid is not None else "",
            "cable": cable or ("USB kabel" if likely else "Ni kabel za postajo"),
            "likely": likely,
            "location": p.location or "",
        })
    for name in _FAKE_PORTS:
        ports.append({"device": name, "description": "Preizkusna postaja",
                      "cable": "Preizkus", "likely": True})
    ports.sort(key=lambda x: (not x["likely"], _port_num(x["device"])))
    return ports


def _port_num(dev: str) -> int:
    digits = "".join(c for c in dev if c.isdigit())
    return int(digits) if digits else 999


def open_serial(port: str, rclass):
    if port in _FAKE_PORTS:
        return _FAKE_PORTS[port]()
    # SerialTrace (kot CHIRP): nekateri gonilniki (UV-K5) kličejo pipe.log(); sled zadnjih 10 povezav ostane
    # v začasni mapi za lokalno diagnostiko.
    pipe = serialtrace.SerialTrace(baudrate=rclass.BAUD_RATE, rtscts=rclass.HARDWARE_FLOW,
                                   timeout=0.25, write_timeout=2)
    pipe.rts = rclass.WANTS_RTS
    pipe.dtr = rclass.WANTS_DTR
    pipe.port = port
    pipe.open()
    return pipe


# ---------------------------------------------------------------- seje (odprte datoteke)

class Session:
    def __init__(self, radio, path: Path | None, origin: str):
        self.id = uuid.uuid4().hex[:12]
        self.radio = radio
        self.path = Path(path) if path else None
        self.origin = origin  # "file" | "radio"
        self.dirty = False
        self.lock = threading.RLock()
        self.opened = time.time()

    @property
    def features(self):
        return self.radio.get_features()


_SESSIONS: dict[str, Session] = {}


def get_session(sid: str) -> Session:
    s = _SESSIONS.get(sid)
    if not s:
        raise ValueError("Ta datoteka ni več odprta. Odpri jo znova.")
    return s


def close_session(sid: str):
    _SESSIONS.pop(sid, None)


def open_file(path: str) -> Session:
    init()
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"Datoteke ni: {p}")
    try:
        radio = directory.get_radio_by_image(str(p))
    except errors.ImageDetectFailed:
        raise ValueError("Te datoteke ne prepoznam kot datoteke za postajo (CHIRP).")
    except Exception as e:
        raise ValueError(f"Datoteke ni mogoče odpreti: {e}")
    if isinstance(radio, chirp_common.LiveRadio):
        raise ValueError("Ta vrsta postaje ne podpira dela z datotekami.")
    s = Session(radio, p, "file")
    _SESSIONS[s.id] = s
    return s


def _new_session(radio, origin: str) -> Session:
    s = Session(radio, None, origin)
    _SESSIONS[s.id] = s
    return s


# ---------------------------------------------------------------- opis postaje in kanalov

def features_dict(radio) -> dict:
    rf = radio.get_features()
    lo, hi = rf.memory_bounds
    return {
        "memory_min": lo,
        "memory_max": hi,
        "has_name": bool(rf.has_name),
        "name_length": rf.valid_name_length,
        "valid_characters": rf.valid_characters,
        "modes": list(rf.valid_modes),
        "duplexes": [d for d in rf.valid_duplexes],
        "tmodes": list(rf.valid_tmodes),
        "cross_modes": list(rf.valid_cross_modes),
        "power_levels": [str(p) for p in (rf.valid_power_levels or [])],
        "skips": list(rf.valid_skips),
        "tones": [float(t) for t in (rf.valid_tones or chirp_common.TONES)],
        "dtcs_codes": [int(c) for c in (rf.valid_dtcs_codes or chirp_common.DTCS_CODES)],
        "has_ctone": bool(rf.has_ctone),
        "has_dtcs": bool(rf.has_dtcs),
        "has_rx_dtcs": bool(rf.has_rx_dtcs),
        "has_dtcs_polarity": bool(rf.has_dtcs_polarity),
        "has_cross": bool(rf.has_cross),
        "has_offset": bool(rf.has_offset),
        "has_tuning_step": bool(rf.has_tuning_step),
        "tuning_steps": [float(t) for t in rf.valid_tuning_steps],
        "has_comment": bool(getattr(rf, "has_comment", False)),
        "bands": [[int(a), int(b)] for a, b in (rf.valid_bands or [])],
        "has_settings": bool(rf.has_settings),
        "has_bank": bool(rf.has_bank),
    }


def mem_to_dict(mem) -> dict:
    return {
        "number": mem.number,
        "extd": mem.extd_number or "",
        "empty": bool(mem.empty),
        "name": (mem.name or "").rstrip(),
        "freq": int(mem.freq or 0),
        "duplex": mem.duplex or "",
        "offset": int(mem.offset or 0),
        "tmode": mem.tmode or "",
        "rtone": float(mem.rtone),
        "ctone": float(mem.ctone),
        "dtcs": int(mem.dtcs),
        "rx_dtcs": int(mem.rx_dtcs),
        "dtcs_polarity": mem.dtcs_polarity,
        "cross_mode": mem.cross_mode,
        "mode": mem.mode,
        "power": str(mem.power) if mem.power else "",
        "skip": mem.skip or "",
        "tuning_step": float(mem.tuning_step or 0),
        "comment": getattr(mem, "comment", "") or "",
        "immutable": list(mem.immutable or []),
    }


def list_memories(radio) -> list[dict]:
    rf = radio.get_features()
    lo, hi = rf.memory_bounds
    out = []
    for n in range(lo, hi + 1):
        try:
            m = radio.get_memory(n)
        except Exception as e:  # noqa: BLE001 - pokvarjen kanal ne sme ustaviti vsega
            LOG.warning("Kanala %s ni mogoče prebrati: %s", n, e)
            out.append({"number": n, "empty": True, "broken": True, "name": "",
                        "freq": 0})
            continue
        out.append(mem_to_dict(m))
    return out


def session_dict(s: Session, with_memories=True) -> dict:
    r = s.radio
    d = {
        "id": s.id,
        "model": model_label(r.__class__),
        "model_id": directory.radio_class_id(_selectable_class(r.__class__)),
        "path": str(s.path) if s.path else "",
        "name": s.path.stem if s.path else "",
        "origin": s.origin,
        "dirty": s.dirty,
        "features": features_dict(r),
    }
    if with_memories:
        d["memories"] = list_memories(r)
    return d


def _selectable_class(cls):
    return getattr(cls, "_DETECTED_BY", None) or cls


# ---------------------------------------------------------------- urejanje kanalov

_STR_FIELDS = ("name", "duplex", "tmode", "mode", "skip", "cross_mode",
               "dtcs_polarity", "comment")


def _apply_fields(radio, mem, fields: dict):
    rf = radio.get_features()
    for key, val in fields.items():
        if key in ("number", "extd", "empty", "immutable", "broken"):
            continue
        if key in mem.immutable:
            if str(getattr(mem, key)) != str(val):
                raise ValueError(f"Polja »{key}« pri tem kanalu ni mogoče spreminjati.")
            continue
        if key == "freq":
            mem.freq = int(round(float(val)))
        elif key == "offset":
            mem.offset = int(round(float(val)))
        elif key in ("rtone", "ctone"):
            setattr(mem, key, float(val))
        elif key in ("dtcs", "rx_dtcs"):
            setattr(mem, key, int(val))
        elif key == "tuning_step":
            mem.tuning_step = float(val)
        elif key == "power":
            levels = rf.valid_power_levels or []
            match = [p for p in levels if str(p) == str(val)]
            if val and not match:
                raise ValueError(f"Moč »{val}« ni na voljo.")
            if match:
                mem.power = match[0]
        elif key == "name":
            mem.name = str(val)
        elif key in _STR_FIELDS:
            setattr(mem, key, str(val))
    mem.empty = False


def set_memory(sid: str, number: int, fields: dict) -> dict:
    s = get_session(sid)
    with s.lock:
        r = s.radio
        mem = r.get_memory(int(number))
        was_empty = mem.empty
        mem = copy.deepcopy(mem)
        if was_empty:
            _fill_defaults(r, mem)
        _apply_fields(r, mem, fields)
        if "name" in fields and r.get_features().has_name:
            mem.name = r.filter_name(mem.name) if hasattr(r, "filter_name") else mem.name
        msgs = r.validate_memory(mem)
        warnings, errs = chirp_common.split_validation_msgs(msgs)
        if errs:
            raise ValueError(_sl_validation("; ".join(str(e) for e in errs)))
        r.set_memory(mem)
        s.dirty = True
        return {"memory": mem_to_dict(r.get_memory(int(number))),
                "warnings": [_sl_validation(str(w)) for w in warnings]}


def _fill_defaults(radio, mem):
    rf = radio.get_features()
    if "FM" in rf.valid_modes:
        mem.mode = "FM"
    elif rf.valid_modes:
        mem.mode = rf.valid_modes[0]
    if rf.valid_power_levels:
        mem.power = rf.valid_power_levels[0]
    mem.duplex = ""
    mem.tmode = ""
    mem.skip = ""


def _sl_validation(text: str) -> str:
    repl = [
        ("Frequency", "Frekvenca"), ("is out of supported range", "je izven območja postaje"),
        ("out of range", "izven območja"), ("Name", "Ime"), ("is too long", "je predolgo"),
        ("not supported", "ni podprto"), ("Tone", "Ton"), ("Mode", "Način"),
    ]
    for a, b in repl:
        text = text.replace(a, b)
    return text


def erase_memory(sid: str, number: int) -> dict:
    s = get_session(sid)
    with s.lock:
        r = s.radio
        try:
            r.erase_memory(int(number))
        except NotImplementedError:
            mem = r.get_memory(int(number))
            mem.empty = True
            r.set_memory(mem)
        s.dirty = True
        return mem_to_dict(r.get_memory(int(number)))


def swap_memories(sid: str, a: int, b: int) -> list[dict]:
    """Zamenja dva kanala (premik gor/dol)."""
    s = get_session(sid)
    with s.lock:
        r = s.radio
        ma = copy.deepcopy(r.get_memory(int(a)))
        mb = copy.deepcopy(r.get_memory(int(b)))
        rf = r.get_features()
        na = _moved(r, rf, mb, int(a))
        nb = _moved(r, rf, ma, int(b))
        for target, m in ((int(a), na), (int(b), nb)):
            if m is None:
                try:
                    r.erase_memory(target)
                except NotImplementedError:
                    e = r.get_memory(target)
                    e.empty = True
                    r.set_memory(e)
            else:
                r.set_memory(m)
        s.dirty = True
        return [mem_to_dict(r.get_memory(int(a))), mem_to_dict(r.get_memory(int(b)))]


def _moved(radio, rf, mem, number):
    if mem.empty:
        return None
    m = copy.deepcopy(mem)
    m.number = number
    return m


def import_channels(sid: str, src_path: str, numbers: list[int] | None = None,
                    replace: bool = False, keep_exact=False) -> dict:
    """Doda kanale iz druge datoteke (tudi drugega modela) v prva prosta mesta.

    replace=True: kanali gredo na iste številke kot v izvorni datoteki."""
    s = get_session(sid)
    init()
    src = directory.get_radio_by_image(src_path)
    srcrf = src.get_features()
    lo, hi = srcrf.memory_bounds
    wanted = set(int(n) for n in numbers) if numbers else None
    with s.lock:
        dst = s.radio
        drf = dst.get_features()
        dlo, dhi = drf.memory_bounds
        free = [n for n in range(dlo, dhi + 1) if dst.get_memory(n).empty]
        added, skipped = [], []
        for n in range(lo, hi + 1):
            if wanted is not None and n not in wanted:
                continue
            try:
                sm = src.get_memory(n)
            except Exception:  # noqa: BLE001
                continue
            if sm.empty:
                continue
            if replace:
                target = n
                if target < dlo or target > dhi:
                    skipped.append({"number": n, "name": sm.name.strip(),
                                    "reason": "te številke postaja nima"})
                    continue
            else:
                if not free:
                    skipped.append({"number": n, "name": sm.name.strip(),
                                    "reason": "ni več prostih mest"})
                    continue
                target = free[0]
            try:
                m = import_logic.import_mem(dst, srcrf, sm, overrides={"number": target})
                if keep_exact:
                    tx = {"off": None, "split": sm.offset, "+": sm.freq + sm.offset,
                          "-": sm.freq - sm.offset}.get(sm.duplex, sm.freq)
                    for frequency in (sm.freq, tx):
                        if frequency is not None and drf.valid_bands and not any(
                                low <= frequency < high for low, high in drf.valid_bands):
                            raise ValueError("frekvenca je izven podprtega pasu")
                    if sm.name.strip() != m.name.strip():
                        raise ValueError(f"ime ne ustreza podprtim znakom ali dolžini ({drf.valid_name_length})")
                    if sm.power is not None and sm.power != m.power:
                        raise ValueError("postaja ne podpira zahtevane oddajne moči")
                if src.__class__ is not dst.__class__:
                    m.extra = []  # posebnosti drugega modela niso združljive (kot v CHIRP)
                msgs = dst.validate_memory(m)
                _w, errs = chirp_common.split_validation_msgs(msgs)
                if errs:
                    raise ValueError("; ".join(str(e) for e in errs))
                dst.set_memory(m)
                if not replace:
                    free.pop(0)
                added.append(target)
            except Exception as e:  # noqa: BLE001
                skipped.append({"number": n, "name": sm.name.strip(),
                                "reason": _sl_validation(str(e))})
        if added:
            s.dirty = True
    return {"added": added, "skipped": skipped}


def export_csv(sid: str, path: str | None = None) -> dict:
    """Izvozi kanale v CHIRP CSV (odpre se v Excelu, uvoz v CHIRP in druge programe)."""
    from chirp.drivers import generic_csv
    s = get_session(sid)
    with s.lock:
        r = s.radio
        stem = s.path.stem if s.path else safe_filename(model_label(r.__class__))
        target = Path(path) if path else paths.library_dir() / "Tabele" / f"{stem}.csv"
        target.parent.mkdir(parents=True, exist_ok=True)
        csvr = generic_csv.CSVRadio(None)
        # Nova CHIRP tabela ima privzeti kanal 0 – odstrani ga, da izvoz vsebuje samo naše kanale.
        clo, chi = csvr.get_features().memory_bounds
        for i in range(clo, chi + 1):
            if not csvr.get_memory(i).empty:
                csvr.erase_memory(i)
        rf = r.get_features()
        lo, hi = rf.memory_bounds
        n = 0
        for i in range(lo, hi + 1):
            m = r.get_memory(i)
            if m.empty:
                continue
            nm = import_logic.import_mem(csvr, rf, m, overrides={"number": i})
            nm.extra = []
            csvr.set_memory(nm)
            n += 1
        csvr.save(str(target))
    return {"path": str(target), "count": n}


def preview_file(path: str) -> dict:
    """Seznam kanalov iz datoteke brez odpiranja seje (za izbiro pri uvozu)."""
    init()
    r = directory.get_radio_by_image(path)
    mems = [m for m in list_memories(r) if not m.get("empty")]
    return {"model": model_label(r.__class__), "memories": mems}


# ---------------------------------------------------------------- nastavitve postaje

def _value_json(v):
    d = {"mutable": bool(v.get_mutable()), "initialized": bool(v.initialized)}
    try:
        cur = v.get_value() if v.initialized else None
    except Exception:  # noqa: BLE001
        cur = None
    if isinstance(v, settings.RadioSettingValueBoolean):
        d.update(kind="bool", value=bool(cur))
    elif isinstance(v, settings.RadioSettingValueList):
        d.update(kind="list", value=cur, options=list(v.get_options()))
    elif isinstance(v, settings.RadioSettingValueInteger):
        d.update(kind="int", value=cur, min=v.get_min(), max=v.get_max(), step=v.get_step())
    elif isinstance(v, settings.RadioSettingValueFloat):
        d.update(kind="float", value=cur, min=v._min, max=v._max)
    elif isinstance(v, settings.RadioSettingValueString):
        d.update(kind="str", value=(cur or "").rstrip() if isinstance(cur, str) else cur,
                 minlen=v.minlength, maxlen=v.maxlength)
    else:
        d.update(kind="other", value=str(cur))
    return d


def _node_json(el, path):
    if isinstance(el, settings.RadioSetting):
        return {
            "type": "setting",
            "path": path,
            "name": el.get_shortname(),
            "doc": el.__doc__ if el.__doc__ and el.__doc__ != el.get_name() else "",
            "values": [_value_json(v) for v in el],
            "warning": getattr(el, "_warning_text", None),
        }
    return {
        "type": "group",
        "path": path,
        "name": el.get_shortname(),
        "children": [_node_json(c, path + [c.get_name()]) for c in el],
    }


def get_settings(sid: str) -> list[dict]:
    s = get_session(sid)
    with s.lock:
        if not s.radio.get_features().has_settings:
            return []
        try:
            groups = s.radio.get_settings()
        except NotImplementedError:
            return []
        return [_node_json(g, [g.get_name()]) for g in groups]


def _find(groups, path):
    cur = None
    for i, name in enumerate(path):
        if i == 0:
            cur = next((g for g in groups if g.get_name() == name), None)
        else:
            cur = cur[name] if cur is not None and name in cur else None
        if cur is None:
            raise ValueError("Nastavitve ni več. Odpri nastavitve znova.")
    return cur


def _remove_dead(root):
    for e in list(root.values()):
        if isinstance(e, settings.RadioSetting):
            for value in e:
                if not value.get_mutable() or not value.initialized:
                    del root[e]
                    break
        elif isinstance(e, settings.RadioSettingGroup):
            _remove_dead(e)


def set_settings(sid: str, changes: list[dict]) -> dict:
    """changes: [{path: [...], index: 0, value: x}]"""
    s = get_session(sid)
    with s.lock:
        r = s.radio
        groups = r.get_settings()
        for ch in changes:
            setting = _find(groups, ch["path"])
            idx = int(ch.get("index", 0))
            val = ch["value"]
            target = setting[idx]
            if isinstance(target, settings.RadioSettingValueString):
                val = str(val)
            try:
                setting[idx] = val
            except settings.InvalidValueError as e:
                raise ValueError(f"{setting.get_shortname()}: {e}")
        for g in groups:
            _remove_dead(g)
        r.set_settings(groups)
        s.dirty = True
    return {"settings": get_settings(sid)}


# ---------------------------------------------------------------- shranjevanje

def safe_filename(name: str) -> str:
    bad = '<>:"/\\|?*'
    name = "".join("_" if c in bad or ord(c) < 32 else c for c in name).strip(" .")
    return name or "postaja"


def save(sid: str, path: str | None = None) -> dict:
    s = get_session(sid)
    with s.lock:
        target = Path(path) if path else s.path
        if target is None:
            raise ValueError("Ni določeno, kam shraniti.")
        if target.suffix.lower() not in (".img", ".csv"):
            # npr. »Cener 12.2023« (brez končnice): ohrani celo ime, dodaj .img
            target = target.with_name(target.name + ".img")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            _keep_previous_version(target)
        # Začasno ime mora imeti isto končnico: CHIRP doda metapodatke samo .img datotekam.
        tmp = target.with_name(target.stem + ".~shranjujem" + target.suffix)
        s.radio.save(str(tmp))
        tmp.replace(target)
        s.path = target
        s.origin = "file"
        s.dirty = False
        return {"path": str(target), "name": target.stem}


def _keep_previous_version(target: Path):
    try:
        d = paths.backup_dir() / "Prejšnje različice"
        d.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H%M%S")
        shutil.copy2(target, d / f"{target.stem} ({stamp}){target.suffix}")
    except OSError as e:
        LOG.warning("Prejšnje različice ni bilo mogoče shraniti: %s", e)


def save_backup(radio, label: str) -> str:
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H%M%S")
    unique = uuid.uuid4().hex[:8]
    name = safe_filename(f"{stamp} {model_label(radio.__class__)} - {label} {unique}") + ".img"
    p = paths.backup_dir() / name
    stage = p.with_name(p.stem + ".~shranjujem.img")
    try:
        radio.save(str(stage))
        if not stage.stat().st_size:
            raise OSError("Varnostna kopija je prazna. Zapis je ustavljen.")
        stage.replace(p)
    finally:
        stage.unlink(missing_ok=True)
    return str(p)


# ---------------------------------------------------------------- branje / pisanje postaje

def _status_cb(job, base: float, span: float, verb: str):
    def cb(status):
        try:
            pct = (status.cur / float(status.max)) if status.max else 0
        except (TypeError, ZeroDivisionError):
            pct = 0
        job.set_progress(base + span * pct, f"{verb} ... {int(pct * 100)} %")
    return cb


NO_CONTACT_WAITS = (6, 10, 15)  # Baofeng po prenosu ~20 s ne odgovori na nov klic


def _no_contact(error) -> bool:
    return isinstance(error, errors.RadioNoContactLikelyK1) or "No response from radio" in str(error)


def _patient(job, what, call):
    """Ponovi klic, ko postaja sploh ne odgovori (rokovanje, pred prenosom podatkov)."""
    for wait in (*NO_CONTACT_WAITS, None):
        try:
            return call()
        except Exception as error:  # noqa: BLE001
            if wait is None or not _no_contact(error):
                raise
            for left in range(wait, 0, -1):
                job.set_progress(job.progress, f"Postaja še ne odgovarja, {what} znova čez {left} s …")
                time.sleep(1)


def _read_radio(job, rclass, port: str, base: float, span: float):
    return _patient(job, "berem", lambda: _read_radio_once(job, rclass, port, base, span))


def _read_radio_once(job, rclass, port: str, base: float, span: float):
    pipe = open_serial(port, rclass)
    try:
        try:
            rclass = rclass.detect_from_serial(pipe)
        except NotImplementedError:
            pass
        radio = rclass(pipe)
        if isinstance(radio, chirp_common.LiveRadio):
            raise ValueError("Ta postaja dela v živo in je ta program (še) ne podpira. "
                             "Uporabi CHIRP.")
        radio.status_fn = _status_cb(job, base, span, "Berem postajo")
        radio.sync_in()
        return radio
    finally:
        try:
            pipe.close()
        except Exception:  # noqa: BLE001
            pass


# Modeli z enakim protokolom, a z več možnostmi (npr. tri stopnje moči). Če gonilnik javi neznane
# vrednosti, je postaja verjetno sestrski model.
SIBLINGS = {"Baofeng_UV-82": "Baofeng_UV-82HP", "Baofeng_UV-5R": "Baofeng_UV-5RH"}


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.messages = []
        self.thread = threading.get_ident()  # hkrati se lahko bere več postaj

    def emit(self, record):
        if record.thread == self.thread:
            self.messages.append(record.getMessage())


def model_hint(drv_id: str, radio) -> str | None:
    """Predlog boljšega modela, če gonilnik ne pozna vrednosti v postaji."""
    if drv_id not in SIBLINGS:
        return None
    collect = _Collect()
    logging.getLogger("chirp").addHandler(collect)
    try:
        list_memories(radio)
    finally:
        logging.getLogger("chirp").removeHandler(collect)
    if drv_id in SIBLINGS and any("invalid power level" in m for m in collect.messages):
        return SIBLINGS[drv_id]
    return None


def job_download(job, drv_id: str, port: str) -> dict:
    """Prebere postajo, naredi varnostno kopijo in odpre sejo."""
    rclass = get_model_class(drv_id)
    job.set_progress(1, "Povezujem se s postajo ...")
    radio = _read_radio(job, rclass, port, 2, 93)
    job.set_progress(96, "Shranjujem varnostno kopijo ...")
    if hasattr(job, "finish_read"):
        job.finish_read()
    backup = save_backup(radio, "prebrano iz postaje")
    if drv_id in SIBLINGS:
        job.set_progress(98, "Preverjam različico postaje ...")
    hint = model_hint(drv_id, radio)
    job.set_progress(100, "Postaja je prebrana.")
    s = _new_session(radio, "radio")
    return {"session": s.id, "backup": backup, "model": model_label(radio.__class__),
            "hint": hint}


def _same_family(a, b) -> bool:
    return _selectable_class(a) is _selectable_class(b) or a is b or \
        issubclass(a, _selectable_class(b)) or issubclass(b, _selectable_class(a))


def _upload_target(job, radio, port, span):
    current = _read_radio(job, _selectable_class(radio.__class__), port, 2, span)
    if not _same_family(current.__class__, radio.__class__):
        raise ValueError(f"V postaji je model {model_label(current.__class__)}, datoteka pa je za "
                         f"{model_label(radio.__class__)}. Izberi pravi model.")
    model = directory.radio_class_id(_selectable_class(type(radio)))
    if model in SIBLINGS and model_hint(model, current):
        raise ValueError("Postaja ima tri stopnje moči. Znova jo preberi kot model HP in uporabi njegovo kopijo.")
    return current


def _raw_image(radio):
    return radio.get_mmap().get_packed()


def job_preview_upload(job, sid: str, port: str) -> dict:
    session = get_session(sid)
    with session.lock:
        target = _upload_target(job, session.radio, port, 95)
        return {"old_image": _raw_image(target), "new_image": _raw_image(session.radio),
                "before": list_memories(target), "after": list_memories(session.radio)}


def job_upload(job, sid: str, port: str, backup_first: bool, verify_after=False, preview=None, test_verify=None) -> dict:
    if test_verify is not None and (not backup_first or not verify_after or not preview):
        raise ValueError("Preizkus zapisa zahteva kopijo, predogled in ponovno branje.")
    s = get_session(sid)
    with s.lock:
        radio = s.radio
        backup = None
        if backup_first:
            job.set_progress(1, "Najprej shranjujem, kar je zdaj v postaji ...")
            current = _upload_target(job, radio, port, 43)
            if preview and (_raw_image(current) != preview["old_image"] or
                            _raw_image(radio) != preview["new_image"]):
                raise ValueError("Vsebina se je po prikazu razlik spremenila. Ponovi pregled razlik pred zapisom.")
            backup = save_backup(current, "pred zapisom")
            job.set_progress(46, "Varnostna kopija shranjena. Pripravljam zapis ...")
            time.sleep(1.5)
            base, span = 47, (32 if verify_after else 52)
        else:
            base, span = 2, (77 if verify_after else 97)
        def write_once(source, start, length, message):
            pipe = open_serial(port, source)
            try:
                source.set_pipe(pipe)
                try:
                    pipe.baudrate = source.BAUD_RATE
                except Exception:  # noqa: BLE001
                    pass
                source.status_fn = _status_cb(job, start, length, message)
                job.set_progress(start, message)
                source.sync_out()
            finally:
                try:
                    pipe.close()
                except Exception:  # noqa: BLE001
                    pass

        def restore():
            time.sleep(1.5)
            _patient(job, "pišem", lambda: write_once(current, 90, 5, "Vračam kopijo …"))
            time.sleep(1.5)
            restored = _read_radio(job, _selectable_class(radio.__class__), port, 95, 4)
            if _raw_image(restored) != preview["old_image"]:
                raise ValueError("Ponovno prebrana vsebina se razlikuje od kopije.")
            return _raw_image(restored)

        try:
            _patient(job, "pišem", lambda: write_once(radio, base, span, "Zapisujem v postajo …"))
            if verify_after:
                time.sleep(1.5)
                job.set_progress(80, "Ponovno berem in preverjam kanale …")
                written = _read_radio(job, _selectable_class(radio.__class__), port, 81, 18)
                if list_memories(radio) != list_memories(written):
                    raise ValueError("Ponovno prebrani kanali se razlikujejo.")
                expected = preview["new_image"] if preview else _raw_image(radio)
                if _raw_image(written) != expected:
                    raise ValueError("Ponovno prebrane nastavitve se razlikujejo.")
                if test_verify is not None:
                    test_verify()
        except (Exception, KeyboardInterrupt) as error:
            if not preview or not backup:
                if verify_after:
                    raise ValueError(f"Zapisa ni bilo mogoče potrditi. "
                                     f"Varnostna kopija: {backup}. Podrobnosti: {error}") from error
                raise
            try:
                restore()
            except Exception as restore_error:
                raise ValueError(f"Zapis ni uspel. Vrnitve ni bilo mogoče potrditi. Ohrani kopijo {backup}. "
                                 f"Podrobnosti: {restore_error}") from error
            raise ValueError(f"Zapis ni uspel. Prejšnja vsebina postaje je vrnjena in preverjena. "
                             f"Podrobnosti: {error}") from error
        if test_verify is not None:
            try:
                restored = restore()
            except Exception as error:
                raise ValueError(f"Po preizkusu vrnitve ni bilo mogoče potrditi. Ohrani kopijo {backup}. "
                                 f"Podrobnosti: {error}") from error
            return {"backup": backup, "restored_image": restored, "model": model_label(radio.__class__)}
    job.set_progress(100, "Zapis preverjen." if verify_after else "Zapis končan brez ponovnega branja.")
    return {"backup": backup, "model": model_label(radio.__class__), "verified": bool(verify_after)}


# ---------------------------------------------------------------- samodejna prepoznava (programski kabel)
# En predstavnik na protokol (rokovanje), v privzetem vrstnem redu. Postaje z enakim rokovanjem
# (FAMILIES) se preberejo enako; točen model izbere uporabnik, če jih ima več.
PROBE_ORDER = ("Baofeng_UV-82HP", "Baofeng_BF-A58", "Baofeng_BF-888", "Baofeng_UV-17Pro",
               "Baofeng_UV-28Plus", "Quansheng_UV-K5", "Baofeng_5RH_Pro")
FAMILIES = {
    "Baofeng_UV-82HP": ("Baofeng_UV-82HP", "Baofeng_UV-82"),
    "Baofeng_UV-17Pro": ("Baofeng_UV-17Pro", "Baofeng_UV-21ProV2", "Baofeng_BF-H802"),
}


def probe_order(last: str | None = None) -> list[str]:
    """Vrstni red preizkusa: zadnja uporabljena postaja najprej (najhitreje, ko je ista)."""
    order = [last] if last else []
    family = next((head for head, members in FAMILIES.items() if last in members), None)
    order += [drv for drv in PROBE_ORDER if drv not in order and drv != family]
    known = set()
    result = []
    for drv in order:
        try:
            get_model_class(drv)
        except Exception:  # noqa: BLE001 – model ni na voljo v tej gradnji
            continue
        if drv not in known:
            known.add(drv)
            result.append(drv)
    return result


def job_detect(job, port: str, last: str | None = None, rounds: int = 2) -> dict:
    """Prepozna postajo na programskem kablu: zaporedno preizkusi rokovanja (samo branje), prva uspešna
    se prebere do konca, shrani kopijo in odpre sejo kot pri job_download."""
    order = probe_order(last)
    tried = []
    for attempt in range(rounds):
        for index, drv in enumerate(order):
            rclass = get_model_class(drv)
            label = model_label(rclass)
            share = 60 / len(order)
            job.set_progress(2 + index * share, f"Preizkušam {label} …")
            try:
                radio = _read_radio_once(job, rclass, port, 2 + index * share, 90 - index * share)
            except Exception as error:  # noqa: BLE001 – druga postaja ne odgovori na to rokovanje
                LOG.info("Prepoznava %s na %s: %s", drv, port, error)
                tried.append(label)
                continue
            job.set_progress(96, "Shranjujem varnostno kopijo ...")
            backup = save_backup(radio, "prebrano iz postaje")
            s = _new_session(radio, "radio")
            family = next((members for head, members in FAMILIES.items() if drv in members), (drv,))
            if drv in SIBLINGS:
                job.set_progress(98, "Preverjam različico postaje ...")
            hint = model_hint(drv, radio)
            job.set_progress(100, f"Prepoznana postaja: {label}.")
            return {"session": s.id, "backup": backup, "model": model_label(radio.__class__), "model_id": drv,
                    "family": list(family), "hint": hint}
        if attempt + 1 < rounds:  # Baofeng po prejšnjem prenosu ~20 s ne odgovarja
            for left in range(30, 0, -1):
                job.set_progress(job.progress, f"Postaja ne odgovarja. Poskusim znova čez {left} s …")
                time.sleep(1)
    raise ValueError("Postaje ni bilo mogoče prepoznati.\n\nPreveri, da je postaja prižgana, da je kabel do konca "
                     "vtaknjen v postajo in da je glasnost odprta. Če še vedno ne gre, izberi model ročno "
                     "(»Vse postaje«).")
