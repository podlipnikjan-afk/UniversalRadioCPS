"""Mape in nastavitve programa."""
import ctypes
import json
import logging
import os
import shutil
import threading
import uuid
from pathlib import Path

_LOCK = threading.Lock()


def app_data_dir() -> Path:
    base = os.environ.get("UNIVERSAL_RADIO_CPS_HOME")
    if base:
        p = Path(base)
    else:
        p = Path(os.environ.get("APPDATA", Path.home())) / "UniversalRadioCPS"
    p.mkdir(parents=True, exist_ok=True)
    return p


def config_file() -> Path:
    return app_data_dir() / "nastavitve.json"


def log_file() -> Path:
    return app_data_dir() / "dnevnik.log"


def default_library_dir() -> Path:
    """Privzeta lokalna knjižnica."""
    return Path.home() / "Documents" / "Radio-Postaje"


def load_config() -> dict:
    with _LOCK:
        try:
            return json.loads(config_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}


def save_config(cfg: dict) -> None:
    with _LOCK:
        tmp = config_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, config_file())


def update_config(**changes) -> dict:
    cfg = load_config()
    cfg.update(changes)
    save_config(cfg)
    return cfg


def library_dir() -> Path:
    cfg = load_config()
    p = cfg.get("library_dir")
    if p:
        return Path(p)
    return default_library_dir()


BACKUP_SUFFIXES = {".img", ".dm1701", ".abbree", ".dm32", ".data", ".yaml"}


def _network_path(path):
    if path.drive.startswith("\\\\"):
        return True
    return os.name == "nt" and bool(path.anchor) and ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4


def _local_backup_dir():
    return app_data_dir() / "Varnostne kopije"


def backup_dir() -> Path:
    """Use a local library when configured, otherwise keep a durable local copy."""
    library = library_dir()
    if load_config().get("library_dir") and not _network_path(library):
        target = library / "Varnostne kopije"
        try:
            target.mkdir(parents=True, exist_ok=True)
            return target
        except OSError:
            pass
    local = _local_backup_dir()
    local.mkdir(parents=True, exist_ok=True)
    return local


def _is_backup(path):
    return path.suffix.casefold() in BACKUP_SUFFIXES or path.match("abbree_*.json")


def backup_files():
    local = backup_dir()
    yield from (path for path in local.rglob("*") if _is_backup(path))
    fallback = _local_backup_dir()
    if fallback != local:
        yield from (path for path in fallback.rglob("*") if _is_backup(path))
    library = library_dir() / "Varnostne kopije"
    if library == local:
        return
    machine = os.environ.get("COMPUTERNAME") or "Windows"
    mirror = library / machine
    for path in library.rglob("*"):
        if not _is_backup(path):
            continue
        if path.is_relative_to(mirror) and (local / path.relative_to(mirror)).is_file():
            continue
        yield path


def mirror_backups():
    """Publish complete local backups atomically into the configured library."""
    library = library_dir()
    local = _local_backup_dir()
    root = library / "Varnostne kopije"
    if not _network_path(library) or not library.is_dir():
        return
    destination = root / (os.environ.get("COMPUTERNAME") or "Windows")
    for path in local.rglob("*"):
        if not _is_backup(path):
            continue
        target = destination / path.relative_to(local)
        try:
            if target.is_file():
                original, copied = path.stat(), target.stat()
                if copied.st_size == original.st_size and abs(copied.st_mtime - original.st_mtime) < 1:
                    continue
            target.parent.mkdir(parents=True, exist_ok=True)
            stage = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            try:
                shutil.copy2(path, stage)
                stage.replace(target)
            finally:
                stage.unlink(missing_ok=True)
        except OSError as error:
            logging.getLogger(__name__).debug("Kopije trenutno ni mogoče prenesti v knjižnico: %s", error)
            return
