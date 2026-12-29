"""Prepare a verified, non-destructive service bundle for the stock DM-1701.

A codeplug backup does not include calibration, bootloader or complete firmware.
The bundle is local to the selected destination. It never writes to the radio.
"""
import hashlib
import json
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

from . import VERSION, dmr, dmr_usb


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(job, destination):
    destination = Path(destination)
    if not destination.is_dir():
        raise ValueError("Izbrana ciljna mapa ni dostopna.")
    raw, _report = dmr_usb.backup_with_active_driver(job)
    raw = Path(raw)
    if not raw.is_file() or raw.stat().st_size < 50:
        raise ValueError("Branje ni ustvarilo popolne datoteke.")
    decoded = dmr.decode_file(raw, "dm1701")
    dmr.verify(decoded, "dm1701")
    plug = dmr.Codeplug(decoded)
    channels = plug.channels()
    if not channels:
        raise ValueError("Preverjeni kodni načrt je prazen.")
    job.set_progress(94, "Preverjam in shranjujem servisni paket …")
    name = "DM-1701-servis-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    target = destination / name
    with tempfile.TemporaryDirectory(prefix=".dm1701-", dir=destination) as folder:
        stage = Path(folder) / "paket"
        stage.mkdir()
        entries = {}
        for source, filename in ((raw, "izvirna-kopija" + raw.suffix.lower()),
                                 (Path(decoded), "kanali.yaml")):
            copied = stage / filename
            expected = _digest(source)
            shutil.copyfile(source, copied)
            if _digest(copied) != expected:
                raise ValueError("Kontrolna vsota kopije se ne ujema.")
            entries[filename] = {"sha256": expected, "bytes": copied.stat().st_size}
        manifest = {
            "model": "Baofeng DM-1701", "application_version": VERSION,
            "kind": "codeplug-only", "channels": len(channels),
            "complete_firmware_backup": False, "files": entries,
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (stage / "PREBERI.txt").write_text(
            "Preverjena kopija kodnega načrta, ne celotnega firmwara.\n"
            "Ne vsebuje potrjene kopije kalibracijskih podatkov ali bootloaderja.\n"
            "Izvorna konfiguracija je ohranjena; dovoljenja za oddajo niso preverjena.\n"
            "Ne uporabljaj datotek iz te mape kot firmware.\n"
            "Pred servisom naj pooblaščena oseba preveri točen model, uradno združljivost in celotno varnostno kopijo.\n",
            encoding="utf-8")
        stage.rename(target)
    job.set_progress(99, "Servisni paket je pripravljen.")
    return {"path": str(target), "channels": len(channels)}
