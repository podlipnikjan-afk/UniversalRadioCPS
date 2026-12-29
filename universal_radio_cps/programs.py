"""Zunanji programi (uradni CPS, OpenGD77, CHIRP ...): iskanje, zagon, namestitev iz skladišča."""
import ctypes
import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

from . import paths

LOG = logging.getLogger(__name__)

# Vsak program: kje je običajno nameščen, kako ga najdemo v registru, uradni vir.
PROGRAMS = [
    {
        "id": "chirp",
        "name": "CHIRP",
        "about": "Izvirni CHIRP (za napredne stvari, ki jih ta program nima).",
        "exe": [r"C:\Program Files (x86)\CHIRP\chirpwx.exe", r"C:\Program Files\CHIRP\chirpwx.exe"],
        "reg": r"^CHIRP$",
        "exe_names": ["chirpwx.exe"],
        "accepts_file": True,
    },
    {
        "id": "dm1701_cps",
        "name": "Baofeng DM-1701 CPS (uradni)",
        "about": "Uradni program za DM-1701 s tovarniškim firmwarom.",
        "exe": [r"C:\BAOFENG\CPS DM-1701 V1.05\CPS-DMR.exe"],
        "reg": r"CPS DM-1701",
        "exe_names": ["CPS-DMR.exe"],
    },
    {
        "id": "opengd77_cps",
        "name": "OpenGD77 CPS",
        "about": "Program za DM-1701 z OpenGD77 firmwarom: nalaganje firmwara in kanalov.",
        "exe": [r"C:\Program Files (x86)\OpenGD77CPS\OpenGD77CPS.exe",
                r"C:\Program Files\OpenGD77CPS\OpenGD77CPS.exe"],
        "reg": r"OpenGD77",
        "exe_names": ["OpenGD77CPS.exe"],
    },
    {
        "id": "dmr32_cps",
        "name": "Baofeng DM-32UV CPS",
        "about": "Uradni program za DM-32UV (DMR kanali, kontakti, slika ob vklopu).",
        "exe": [r"C:\DMR CPS\CPS DMR Radio V1.45\DMR CPS.exe"],
        "reg": r"CPS DMR Radio|DM-32",
        "exe_names": ["DMR CPS.exe"],
        "latest": "1.60",
    },
    {
        "id": "anytone_d878",
        "name": "Anytone AT-D878UVII CPS",
        "about": "Uradni program za Anytone AT-D878UVII.",
        "exe": [r"C:\Program Files (x86)\D878UVII_3.08\D878UVII.exe"],
        "reg": r"^D878UV",
        "exe_names": ["D878UVII.exe", "D878UV.exe"],
    },
    {
        "id": "anytone_d168",
        "name": "Anytone AT-D168UV CPS",
        "about": "Uradni program za Anytone AT-D168UV.",
        "exe": [r"C:\Program Files (x86)\D168UV_1.07\D168UV.exe"],
        "reg": r"^D168UV",
        "exe_names": ["D168UV.exe"],
    },
    {
        "id": "abbree_cpsd",
        "name": "Abbree CPS-D (880)",
        "about": "Program za Abbree postajo 880.",
        "exe": [r"C:\Program Files\CPS-D-Abbree-880\CPS-D.exe"],
        "reg": r"^CPS-D$",
        "exe_names": ["CPS-D.exe"],
    },
    {
        "id": "bf5rhpro_cps",
        "name": "Baofeng 5RH PRO CPS",
        "about": "Uradni program za Baofeng 5RH Pro.",
        "exe": [r"C:\Program Files (x86)\5RH PRO\CPS.exe"],
        "reg": r"5RH PRO",
        "exe_names": ["CPS.exe"],
    },
    {
        "id": "bfh802_cps",
        "name": "Baofeng T6UV / BF-H802 CPS",
        "about": "Uradni program za Baofeng BF-H802 (T6UV serija).",
        "exe": [r"C:\Program Files (x86)\T6UV Series EN CPS\T6UV Series EN CPS.exe"],
        "reg": r"T6UV",
        "exe_names": ["T6UV Series EN CPS.exe"],
    },
]

# Namestitveni paketi v skladišču: program -> (id v katalogu, ime namestitvenega programa v arhivu).
INSTALLERS = {
    "dm1701_cps": ("dm1701-cps-1.05", "CPS DM-1701 Setup(English) v1.05.exe"),
    "opengd77_cps": ("opengd77-cps", None),
    "dmr32_cps": ("dm32uv-cps-1.60", "BAOFENG_DM-32UV_CPS_v1.60_20260608.exe"),
    "anytone_d878": ("d878uvplus-cps-3.06", "D878UV_Setup_3.06.exe"),
    "anytone_d168": ("d168uv-cps-1.05", "D168UV_Setup_1.05.exe"),
}


# ---------------------------------------------------------------- iskanje nameščenih

def _uninstall_entries():
    if sys.platform != "win32":
        return []
    import winreg
    out = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, key in roots:
        try:
            k = winreg.OpenKey(hive, key)
        except OSError:
            continue
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(k, i)
            except OSError:
                break
            i += 1
            try:
                sk = winreg.OpenKey(k, sub)
            except OSError:
                continue
            entry = {}
            for name in ("DisplayName", "DisplayVersion", "InstallLocation", "UninstallString",
                         "DisplayIcon"):
                try:
                    entry[name] = str(winreg.QueryValueEx(sk, name)[0])
                except OSError:
                    entry[name] = ""
            if entry["DisplayName"]:
                out.append(entry)
    return out


def _dir_from_entry(e) -> list[Path]:
    dirs = []
    if e.get("InstallLocation"):
        dirs.append(Path(e["InstallLocation"].strip('"')))
    for k in ("UninstallString", "DisplayIcon"):
        v = e.get(k, "")
        m = re.match(r'\s*"?([A-Za-z]:\\[^"]+?\.exe)', v)
        if m:
            dirs.append(Path(m.group(1)).parent)
    return dirs


_FOUND_CACHE: dict = {}
_FOUND_LOCK = threading.Lock()


def find_installed(refresh=False) -> dict:
    """id -> {path, version}"""
    with _FOUND_LOCK:
        if not refresh and _FOUND_CACHE:
            return dict(_FOUND_CACHE)
        entries = _uninstall_entries()
        found = {}
        for prog in PROGRAMS:
            hit = None
            version = ""
            for e in entries:
                if re.search(prog["reg"], e["DisplayName"], re.I):
                    version = e.get("DisplayVersion", "")
                    for d in _dir_from_entry(e):
                        for n in prog["exe_names"]:
                            cand = d / n
                            if cand.is_file():
                                hit = cand
                                break
                        if hit:
                            break
                    if not version:
                        m = re.search(r"V?(\d+\.\d+)", e["DisplayName"])
                        version = m.group(1) if m else ""
                if hit:
                    break
            if not hit:
                hit = next((Path(c) for c in prog["exe"] if Path(c).is_file()), None)
            if hit:
                found[prog["id"]] = {"path": str(hit), "version": version}
        _FOUND_CACHE.clear()
        _FOUND_CACHE.update(found)
        return dict(found)


def invalidate():
    with _FOUND_LOCK:
        _FOUND_CACHE.clear()


def list_programs(refresh=False) -> list[dict]:
    found = find_installed(refresh)
    out = []
    for p in PROGRAMS:
        f = found.get(p["id"])
        out.append({
            "id": p["id"],
            "name": p["name"],
            "about": p["about"],
            "installed": bool(f),
            "path": f["path"] if f else "",
            "version": f["version"] if f else "",
            "can_install": p["id"] in INSTALLERS,
            "hidden": p.get("hidden", False),
        })
    return out


# ---------------------------------------------------------------- zagon

def shell_open(target: str, params: str | None = None, cwd: str | None = None):
    if sys.platform == "win32":
        rc = ctypes.windll.shell32.ShellExecuteW(None, "open", target, params, cwd, 1)
        if rc <= 32:
            raise OSError(f"Programa ni bilo mogoče zagnati (koda {rc}).")
    else:  # razvoj na drugih sistemih
        subprocess.Popen(["xdg-open", target])


def launch(prog_id: str, file: str | None = None) -> dict:
    found = find_installed()
    f = found.get(prog_id)
    if not f:
        raise ValueError("Ta program ni nameščen.")
    prog = next(p for p in PROGRAMS if p["id"] == prog_id)
    exe = f["path"]
    params = None
    note = ""
    if file:
        if prog.get("accepts_file"):
            params = f'"{file}"'
        else:
            reveal(file)
            note = ("Program je odprt. Datoteko sem pokazal v mapi: v programu izberi "
                    "»File → Open« (Datoteka → Odpri) ali jo povleci v okno programa.")
    shell_open(exe, params, str(Path(exe).parent))
    return {"ok": True, "note": note}


def reveal(path: str):
    p = Path(path)
    if sys.platform == "win32":
        if p.is_file():
            subprocess.Popen(["explorer", "/select,", str(p)])
        else:
            subprocess.Popen(["explorer", str(p if p.is_dir() else p.parent)])
    else:
        subprocess.Popen(["xdg-open", str(p.parent)])


# ---------------------------------------------------------------- namestitev iz skladišča

def installer_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", paths.app_data_dir())) / "UniversalRadioCPS" / "Namestitve"
    base.mkdir(parents=True, exist_ok=True)
    return base


def prepare_installer(prog_id: str) -> Path:
    """Iz konfiguriranega skladišča vzame overjen paket in vrne pot do namestitvenega programa."""
    from . import warehouse
    if prog_id not in INSTALLERS:
        raise ValueError("Za ta program v skladišču ni namestitvenega paketa.")
    item_id, member = INSTALLERS[prog_id]
    item = next((e for e in warehouse.entries() if e["id"] == item_id), None)
    if item is None:
        raise ValueError(f"Paketa {item_id} ni v katalogu.")
    folder = installer_dir() / item_id
    folder.mkdir(parents=True, exist_ok=True)
    package = folder / Path(item["datoteka"]).name
    warehouse.acquire(item, package)
    if member is None:
        return package
    setup = folder / member
    if not setup.is_file():
        warehouse.extract_member(package, member, setup, limit=64 * 1024**2)
    return setup


def install(prog_id: str) -> dict:
    setup = prepare_installer(prog_id)
    shell_open(str(setup), None, str(setup.parent))
    invalidate()
    return {"setup": str(setup)}

