"""Vgrajeni adapter Rust radio_tool za branje Baofeng DM-1701."""
import datetime
import logging
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import dmr, paths, warehouse

TOOL = Path(__file__).with_name("radio_tool.exe")
TOOL_HASH = "a5de8c9920a8612e840b68622b42388426af58e006ba6829bc4cca757167858d"


LOG = logging.getLogger(__name__)
_USB_LOCK = threading.RLock()


def _read_only(command, *args, timeout=30):
    with _USB_LOCK:
        return _run_tool(command, *args, timeout=timeout)


def _run_tool(command, *args, timeout=30):
    executable = TOOL
    started = time.monotonic()
    LOG.info("radio_tool command=%s timeout=%ss", command, timeout)
    if not executable.is_file() or warehouse.digest(executable) != TOOL_HASH:
        raise ValueError("Vgrajeni pomočnik DMR je poškodovan ali manjka.")
    try:
        result = subprocess.run([str(executable), command, *args], capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        LOG.warning("radio_tool command=%s timed out after %.2fs", command, time.monotonic() - started)
        raise ValueError("USB opravilo se ni odzvalo pravočasno.") from error
    LOG.info("radio_tool command=%s rc=%s elapsed=%.2fs stdout_chars=%d stderr_chars=%d",
             command, result.returncode, time.monotonic() - started, len(result.stdout), len(result.stderr))
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip()[-1000:]
                         or f"Pomočnik DMR se je končal s kodo {result.returncode}.")
    return result.stdout.strip(), result.stderr.strip()


def inspect_rdt(path):
    if path.stat().st_size > 4 * 1024**2:
        raise ValueError("Datoteka RDT je za predogled prevelika.")
    report, _ = _read_only("codeplug-info", str(path.resolve()))
    if not _is_dm1701_report(report):
        raise ValueError("Datoteka se ni prepoznala kot Baofeng DM-1701.")
    return report


def _is_dm1701_report(report):
    return bool(re.search(r"^\s*radio:\s*dm[ -]?1701\s*$", report, re.I | re.M))


def usb_status():
    if "0483:df11" in dmr.usb_devices():
        from . import kabel, stm_bridge

        device = kabel.dm1701_preflight(allow_stm_read=True)
        if str(device.get("service", "")).casefold() == "sttub30":
            layout = stm_bridge.usb_layout()
            normalized = "".join(layout.split()).casefold()
            if normalized == "@internalflash/0x08000000/03*016kg":
                mode = "Običajni način za branje kanalov."
            elif normalized == "@internalflash/0x0800c000/01*016kg,01*064kg,07*128kg":
                model = stm_bridge.confirm_boot_model()
                mode = f"{model} je v načinu za posodobitev firmwara."
            else:
                mode = "Neznan način USB."
            return f"Gonilnik STTub30. {mode}\n{layout}"
    status, note = _read_only("usb-list", timeout=10)
    return status or note or "V načinu DFU ni zaznane postaje."


def backup_dm1701(job):
    with _USB_LOCK:
        for attempt in range(3):
            try:
                return _backup_once(job)
            except ValueError as error:
                message = str(error).casefold()
                busy = any(marker in message for marker in
                           ("cannot claim interface", "error 5", "access is denied", "access denied", "device busy"))
                if not busy:
                    raise
                if attempt == 2:
                    raise ValueError("USB-vmesnik je zaseden ali je dostop zavrnjen. "
                                     "Zapri druge CPS programe, počakaj, ponovno priklopi postajo in ponovi. "
                                     "Ponovna namestitev WinUSB ni potrebna, če je gonilnik aktiven. "
                                     f"Podrobnosti: {error}") from error
                job.set_progress(10, "USB je začasno zaseden. Ponovno preverjam povezavo …")
                time.sleep(1.5 * (attempt + 1))


def confirm_stock_mode(report):
    models = re.findall(r"^\s*model:\s*([^\r\n]+)$", report, re.I | re.M)
    if len(models) != 1 or not re.fullmatch(r"DM[ -]?1701", models[0].strip(), re.I):
        raise ValueError("Priklopi samo eno postajo Baofeng DM-1701. Model ni potrjen.")
    layout = re.findall(r"^\s*alt\s+0:\s*Internal Flash at (0x[0-9a-f]+),\s*(\d+)\s*KB\b",
                        report, re.I | re.M)
    if len(layout) != 1:
        raise ValueError("Načina USB DM-1701 ni mogoče potrditi. Branje je prekinjeno.")
    address, size = layout[0]
    LOG.info("DM1701 USB model confirmed, layout=%s size_kb=%s", address, size)
    if int(address, 16) != 0x08000000 or int(size) != 48:
        raise ValueError("Postaja je v zagonskem načinu za firmware ali neznanem načinu. "
                         "Za varnostno kopijo jo izklopi in običajno prižgi brez pritisnjenih tipk.")


def _backup_once(job):
    job.set_progress(6, "Preverjam model in običajni način USB …")
    report, _ = _read_only("usb-info", timeout=25)
    confirm_stock_mode(report)
    time.sleep(0.5)
    root = paths.backup_dir()
    date = datetime.datetime.now().strftime("%Y-%m-%d %H%M%S")
    target = root / f"{date} DM-1701 USB {uuid.uuid4().hex[:8]}.dm1701"
    with tempfile.TemporaryDirectory(dir=root) as directory:
        stage = Path(directory) / "backup.img"
        job.set_progress(25, "Berem kanale in nastavitve …")
        result, _ = _read_only("usb-read-codeplug", "--output", str(stage), timeout=180)
        if not stage.is_file() or stage.stat().st_size < 50 or not _is_dm1701_report(result):
            raise ValueError("USB kopije ni bilo mogoče potrditi kot veljavno kopijo DM-1701.")
        stage.replace(target)
    LOG.info("DM1701 codeplug read completed bytes=%d", target.stat().st_size)
    return target, result


def backup_with_active_driver(job):
    """Select the verified read transport without replacing any USB driver."""
    from . import kabel
    device = kabel.dm1701_preflight(allow_stm_read=True)
    if str(device.get("service", "")).casefold() == "sttub30":
        from . import stm_bridge
        return stm_bridge.backup_dm1701(job)
    return backup_dm1701(job)
