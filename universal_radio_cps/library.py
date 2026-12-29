"""Knjižnica shranjenih postaj: pregled mape, prepoznava vrste datotek."""
import base64
import json
import logging
import os
import re
import threading
from pathlib import Path

from . import abbree, anytone_rdt, chirp_bridge, dmr, paths
from .gonilniki import dm32uv

LOG = logging.getLogger(__name__)

CHIRP_MAGIC = b"\x00\xffchirp\xeeimg\x00\x01"
EXTS = {".img", ".csv", ".rdt", ".data", ".dat", ".bin", ".bmp", ".ldt", ".g77", ".yaml", ".abbree", ".dm32", ".json", ""}
SKIP_DIRS = {"varnostne kopije", "prejšnje različice", "$recycle.bin", ".git", "__pycache__"}
_CACHE_LOCK = threading.Lock()
CLASSIFY_VERSION = 4
ABBREE_MODEL = "Abbree 880 (PD880UV)"


def _is_abbree(path: Path) -> bool:
    return path.suffix.casefold() == ".abbree" or (
        path.suffix.casefold() == ".json" and path.stem.casefold().startswith("abbree_"))

# Velikosti CHIRP "surovih" slik brez metapodatkov (UV-5R družina ipd.)
RAW_CHIRP_SIZES = {6152, 6472, 6664, 6665, 6669, 6673, 8192, 8256, 8393, 8401}


def _cache_path() -> Path:
    return paths.app_data_dir() / "knjiznica-predpomnilnik.json"


def _load_cache() -> dict:
    try:
        return json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict):
    try:
        _cache_path().write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def classify(path: Path, head: bytes | None = None, size: int | None = None) -> dict:
    """Ugotovi, kaj je datoteka in s katerim programom se odpre."""
    ext = path.suffix.lower()
    if _is_abbree(path):
        return {"kind": "abbree", "model": ABBREE_MODEL, "program": "universalradiocps", "editable": True}
    if ext == ".dm32":
        return {"kind": "dm32-backup", "model": "Baofeng DM-32UV", "program": "universalradiocps", "editable": True}
    if size is None:
        size = path.stat().st_size
    if head is None:
        with open(path, "rb") as f:
            head = f.read(4096)
    if ext == ".dat" and head.startswith(abbree.CPS_DAT_MAGIC):
        return {"kind": "abbree", "model": ABBREE_MODEL, "program": "universalradiocps", "editable": True}
    info = {"kind": "other", "model": "", "program": "", "editable": False}

    if ext == ".img" or ext == "":
        meta = _chirp_metadata(path, size)
        if meta is not None:
            info.update(kind="chirp", editable=True, program="universalradiocps",
                        model=" ".join(x for x in (meta.get("vendor"), meta.get("model"),
                                                   meta.get("variant")) if x))
            return info
        if ext == ".img" or size in RAW_CHIRP_SIZES:
            info.update(kind="chirp", editable=True, program="universalradiocps", model="")
            return info
    if ext == ".csv":
        first = head.split(b"\n", 1)[0].decode("utf-8", "replace").lstrip("﻿")
        if first.startswith("Location,Name,Frequency"):
            info.update(kind="chirp-csv", editable=True, program="universalradiocps",
                        model="Seznam kanalov (CSV)")
        elif first.startswith("No.,Channel Name,Channel Type"):
            info.update(kind="dm32-csv", program="dmr32_cps", model="Baofeng DM-32 (CSV)")
        elif '"No."' in first or "Receive Frequency" in first:
            info.update(kind="anytone-csv", program="anytone_d878",
                        model="Anytone (CSV za uvoz)")
        else:
            info.update(kind="csv", model="Tabela (CSV)")
        return info
    if ext == ".rdt":
        if head.startswith(b"DfuSe"):
            info.update(kind="tyt-rdt", program="dm1701_cps", model="Baofeng DM-1701")
            return info
        m = re.search(rb"(D\d{3}UV[A-Z]*)", head[:64])
        if m:
            model = m.group(1).decode()
            prog = "anytone_d168" if model.startswith("D168") else "anytone_d878"
            pretty = {"D878UVII": "Anytone AT-D878UVII", "D878UV": "Anytone AT-D878UV",
                      "D168UV": "Anytone AT-D168UV"}.get(model, "Anytone " + model)
            info.update(kind="anytone-rdt", program=prog, model=pretty)
            native = anytone_rdt.model(head)
            if native:
                info.update(dmr=native, editable=True)
            return info
        info.update(kind="rdt", model="Datoteka CPS")
        return info
    if ext in (".data", ".dat") and b"DM32" in head[:256]:
        info.update(kind="dm32", program="dmr32_cps", model="Baofeng DM-32UV", editable=size == dm32uv.CPS_SIZE)
        return info
    if ext == ".bmp":
        info.update(kind="image", model="Slika za zaslon postaje")
        return info
    if ext == ".g77":
        info.update(kind="opengd77", program="opengd77_cps", model="OpenGD77")
        return info
    if ext == ".yaml":
        info.update(kind="qdmr", program="qdmr", model="qdmr")
        return info
    return info


def _chirp_metadata(path: Path, size: int) -> dict | None:
    if size > 2_000_000:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    idx = data.find(CHIRP_MAGIC)
    if idx < 0:
        return None
    try:
        return json.loads(base64.b64decode(data[idx + len(CHIRP_MAGIC):]).decode())
    except (ValueError, UnicodeDecodeError):
        return {}


def guess_person(stem: str, model: str) -> str:
    """Iz imena datoteke poskusi razbrati, čigava je postaja (npr. »Primer«)."""
    s = stem
    for token in (model or "").split():
        s = re.sub(re.escape(token), " ", s, flags=re.I)
    s = re.sub(r"(?i)baofeng|quansheng|anytone|retevis|_|-", " ", s)
    s = re.sub(r"\b(19|20)\d{6}[a-z0-9]*\b", " ", s)  # 20260504
    s = re.sub(r"\b\d{1,2}[ .-]?(19|20)\d{2}\b", " ", s)  # 07-2026
    s = re.sub(r"(?i)\b(uv|bf|dm|at|v)?\d+[a-z]*\b", " ", s)
    words = [w for w in s.split() if w.lower().strip(".") not in _NOT_NAMES
             and not re.fullmatch(r"(?i)(firmware|fw|v)\d*|[a-z]?\d+[a-z]?|xxx|a\d?", w)]
    return " ".join(words).strip(" .")


def last_radio_reads(models: list[dict]) -> dict[str, tuple[float, int]]:
    """Vrne čas in število kanalov iz zadnje berljive kopije za vsak prikazani model."""
    chirp_models = {row["label"]: row["id"] for row in models if row["kind"] == "chirp"}
    dmr_models = {row["dmr"]: row["id"] for row in models if row["kind"] == "dmr"}
    visible = {row["id"] for row in models}
    candidates = []
    for path in paths.backup_files():
        suffix = path.suffix.casefold()
        if suffix == ".img":
            match = re.match(r"^\d{4}-\d{2}-\d{2} \d{6} (.+?) - prebrano iz postaje ", path.stem)
            model = chirp_models.get(match[1]) if match else None
        elif suffix == ".dm32" and " - prebrano iz postaje " in path.stem:
            model = dmr_models.get("dm32uv")
        elif suffix == ".abbree" and path.stem.startswith("abbree_"):
            model = "abbree:abbree880"
        elif suffix == ".yaml":
            model = dmr_models.get(path.stem.partition("_prebrano_")[0]) if "_prebrano_" in path.stem else None
        else:
            continue
        if model in visible:
            try:
                candidates.append((path.stat().st_mtime, path, model))
            except OSError:
                continue
    result = {}
    for stamp, path, model in sorted(candidates, reverse=True):
        if model in result:
            continue
        try:
            if model == "dmr:dm32uv":
                _, blocks, _ = dm32uv.load_backup(path)
                count = len(dm32uv.channels(blocks))
            elif model == "abbree:abbree880":
                count = len(abbree.open_profile(path)["channels"])
            elif model in dmr_models.values():
                count = len(dmr.Codeplug(path).channels())
            else:
                session = chirp_bridge.open_file(str(path))
                try:
                    if chirp_bridge.model_label(type(session.radio)) != chirp_bridge.model_label(
                            chirp_bridge.get_model_class(model)) or (
                            model in chirp_bridge.SIBLINGS and chirp_bridge.model_hint(model, session.radio)):
                        continue
                    count = sum(not memory["empty"] for memory in chirp_bridge.list_memories(session.radio))
                finally:
                    chirp_bridge.close_session(session.id)
            result[model] = (stamp, count)
        except Exception as error:
            LOG.debug("Kopije %s ni mogoče prikazati na Domov: %s", path, error)
    return result


_NOT_NAMES = {
    "firmware", "original", "originalna", "programirana", "prazna", "zadnji", "zadnja", "novo", "nove", "nova",
    "z", "s", "in", "repetitorji", "dodatki", "frekvence", "oddaja", "sprejem", "kopija", "za", "postajo",
    "postaja", "test", "copy", "new", "old", "stara", "staro", "hp", "pro", "plus", "uv", "bf", "dm", "at",
}


def scan(root: Path | None = None, include_backups=False) -> dict:
    root = Path(root) if root else paths.library_dir()
    result = {"root": str(root), "exists": root.is_dir(), "items": []}
    if not root.is_dir():
        return result
    with _CACHE_LOCK:
        cache = _load_cache()
        new_cache = {}
        for dirpath, dirnames, filenames in os.walk(root):
            rel_depth = len(Path(dirpath).relative_to(root).parts)
            dirnames[:] = [d for d in dirnames
                           if (include_backups or d.lower() not in SKIP_DIRS)
                           and not d.startswith(".") and rel_depth < 4]
            for fn in filenames:
                p = Path(dirpath) / fn
                ext = p.suffix.lower()
                if ext not in EXTS or ".~shranjujem" in fn.lower() or (ext == ".json" and not _is_abbree(p)):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if ext == "" and st.st_size not in RAW_CHIRP_SIZES:
                    continue
                key = str(p)
                c = cache.get(key)
                if (c and c.get("version") == CLASSIFY_VERSION
                        and c.get("mtime") == st.st_mtime and c.get("size") == st.st_size):
                    info = c["info"]
                else:
                    try:
                        info = classify(p, size=st.st_size)
                    except OSError:
                        continue
                new_cache[key] = {"version": CLASSIFY_VERSION, "mtime": st.st_mtime, "size": st.st_size, "info": info}
                if info["kind"] == "other":
                    continue
                result["items"].append({
                    "path": key,
                    "name": p.stem if ext else p.name,
                    "folder": str(Path(dirpath).relative_to(root)) if dirpath != str(root) else "",
                    "ext": ext,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "person": guess_person(p.stem, info.get("model", "")),
                    **info,
                })
        _save_cache({**cache, **new_cache} if len(cache) < 5000 else new_cache)
    result["items"].sort(key=lambda i: i["mtime"], reverse=True)
    return result


def list_backups() -> list[dict]:
    out = []
    candidates = []
    for path in paths.backup_files():
        try:
            candidates.append((path.stat().st_mtime, path))
        except OSError:
            continue
    for _, p in sorted(candidates, reverse=True)[:300]:
        try:
            st = p.stat()
        except OSError:
            continue
        if _is_abbree(p) or p.suffix.casefold() in (".dm32", ".data", ".yaml"):
            info = classify(p)
            if info["kind"] != "other":
                out.append({"path": str(p), "name": p.stem, "folder": p.parent.name, "mtime": st.st_mtime,
                            "size": st.st_size, **info})
            continue
        if p.suffix.casefold() == ".dm1701":
            out.append({"path": str(p), "name": p.stem, "folder": p.parent.name, "mtime": st.st_mtime,
                        "size": st.st_size, "model": "Baofeng DM-1701", "kind": "dm1701-backup",
                        "program": "", "editable": False})
            continue
        meta = _chirp_metadata(p, st.st_size) or {}
        out.append({
            "path": str(p),
            "name": p.stem,
            "folder": p.parent.name,
            "mtime": st.st_mtime,
            "size": st.st_size,
            "model": " ".join(x for x in (meta.get("vendor"), meta.get("model")) if x),
            "kind": "chirp",
            "program": "universalradiocps",
            "editable": True,
        })
    return out
