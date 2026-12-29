"""Namestitev na računalnik in samodejne posodobitve z NAS-a.

Potek (samo zgrajena izdaja, ne pri razvoju):
1. Ob zagonu ``redirect_to_newest`` zažene najnovejšo preverjeno nameščeno različico, če ta ni že tekoča.
2. Po zagonu okna ``check`` v ozadju pogleda katalog na NAS-u. Če je tam novejša različica, jo skopira v
   ``%LOCALAPPDATA%\\Universal Radio CPS\\Universal Radio CPS X``, preveri vsako datoteko (SHA-256 iz ``datoteke.json``)
   in posodobi bližnjici (namizje, Start). Naslednji zagon (ali gumb »Znova zaženi«) odpre novo različico.
3. Če program teče iz konfiguriranega vira in na računalniku še ni nameščen, se namesti
   sam iz mape, iz katere teče, in naredi bližnjico na namizju.
Nedokončana kopija ostane v mapi ``.novo-*`` in se ob naslednjem poskusu zbriše; stare različice (razen dveh
najnovejših) se pobrišejo.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import APP_NAME, VERSION

LOG = logging.getLogger(__name__)
MANIFEST = "datoteke.json"
DONE = ".preverjeno"
EXE = "UniversalRadioCPS.exe"
PREFIX = f"{APP_NAME} "
SKIP = ("Izvorna koda/",)  # ni potrebno za delovanje, samo za GPL na NAS-u
SOURCES = ()  # Opt-in: use UNIVERSAL_RADIO_CPS_SOURCE for a trusted update source.


def install_root() -> Path:
    return Path(os.environ.get("UNIVERSAL_RADIO_CPS_INSTALL")
                or Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP_NAME)


def version_key(text: str) -> tuple:
    try:
        return tuple(int(part) for part in str(text).split("."))
    except ValueError:
        return (0,)


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def running_dir() -> Path:
    return Path(sys.executable).resolve().parent


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_manifest(folder: Path) -> Path:
    """Seznam vseh datotek izdaje z velikostjo in SHA-256 (release.py ga doda vsaki izdaji)."""
    files = {}
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if path.is_file() and relative not in (MANIFEST, DONE) and not relative.startswith(SKIP):
            files[relative] = [path.stat().st_size, _digest(path)]
    target = folder / MANIFEST
    target.write_text(json.dumps({"verzija": VERSION, "datoteke": files}, ensure_ascii=False, indent=1),
                      encoding="utf-8")
    return target


def installed() -> list[tuple[tuple, Path]]:
    """Preverjene nameščene različice, najnovejša prva."""
    root = install_root()
    found = []
    if root.is_dir():
        for folder in root.iterdir():
            if folder.name.startswith(PREFIX) and (folder / DONE).is_file() and (folder / EXE).is_file():
                found.append((version_key(folder.name[len(PREFIX):]), folder))
    return sorted(found, reverse=True)


def is_installed_copy(folder: Path | None = None) -> bool:
    folder = (folder or running_dir()).resolve()
    try:
        folder.relative_to(install_root().resolve())
        return True
    except ValueError:
        return False


def find_source() -> tuple[Path, str] | None:
    """Mapa na NAS-u z najnovejšo izdajo: (mapa izdaje, različica)."""
    extra = os.environ.get("UNIVERSAL_RADIO_CPS_SOURCE")  # preizkus: drug vir namesto NAS-a
    candidates = []
    for root in ((Path(extra),) if extra else ()) + tuple(SOURCES):
        try:
            catalog = json.loads((root / "katalog.json").read_text(encoding="utf-8-sig"))
            version = catalog["aplikacija"]["verzija"]
            if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
                continue
            folder = root / "Aplikacija" / f"{PREFIX}{version}"
            if (folder / EXE).is_file():
                LOG.debug("Update source=%s version=%s", root, version)
                candidates.append((folder, version))
            else:
                LOG.warning("Update source=%s missing executable version=%s", root, version)
        except (OSError, KeyError, ValueError, TypeError):
            LOG.warning("Vir posodobitev ni dosegljiv ali veljaven: %s", root)
            continue
    return max(candidates, key=lambda item: version_key(item[1]), default=None)


def _valid_relative(relative):
    if not isinstance(relative, str) or not relative or "\\" in relative:
        return False
    parts = relative.split("/")
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in "123456789¹²³"),
                *(f"LPT{i}" for i in "123456789¹²³")}
    return (not any(part in ("", ".", "..") or part.endswith((" ", "."))
                    or any(ch in '<>:"|?*' or ord(ch) < 32 for ch in part)
                    or part.split(".", 1)[0].upper() in reserved for part in parts)
            and not PurePosixPath(relative).is_absolute()
            and not PureWindowsPath(relative).drive
            and relative.casefold() not in (MANIFEST.casefold(), DONE.casefold())
            and not relative.casefold().startswith(tuple(p.casefold() for p in SKIP)))


def _copy_verified(source, destination, size, digest):
    hasher = hashlib.sha256()
    with source.open("rb") as reader, destination.open("wb") as writer:
        while chunk := reader.read(1024 * 1024):
            hasher.update(chunk)
            writer.write(chunk)
    return hasher.hexdigest() == digest and destination.stat().st_size == size


def install_from(folder: Path, version: str, progress=lambda pct, text: None) -> Path:
    """Kopira izdajo v LocalAppData in preveri vsako datoteko. Vrne mapo nameščene različice."""
    root = install_root()
    target = root / f"{PREFIX}{version}"
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Neveljavna različica.")
    if (target / DONE).is_file() and (target / EXE).is_file():
        return target
    manifest_path = folder / MANIFEST
    if manifest_path.is_file():
        files = json.loads(manifest_path.read_text(encoding="utf-8"))["datoteke"]
    else:  # starejša izdaja brez seznama: izračunaj iz vira (vir je NAS ali mapa, iz katere teče program)
        files = {path.relative_to(folder).as_posix(): [path.stat().st_size, _digest(path)]
                 for path in folder.rglob("*")
                 if path.is_file() and _valid_relative(path.relative_to(folder).as_posix())}
    if (not isinstance(files, dict) or EXE not in files
            or any(not _valid_relative(relative) for relative in files)
            or len({relative.casefold() for relative in files}) != len(files)):
        raise ValueError("Seznam datotek izdaje vsebuje neveljavno pot ali manjka EXE.")
    for entry in files.values():
        if not isinstance(entry, list) or len(entry) != 2:
            raise ValueError("Neveljaven zapis v seznamu datotek izdaje.")
        size, digest = entry
        if type(size) is not int or size < 0 or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Seznam datotek vsebuje neveljavno kontrolno vsoto.")
    # Reuse only independently verified local bytes. Never hard-link mutable
    # installed files into a new release. Changed or corrupted files use NAS.
    previous = []
    for _key, candidate in installed()[:2]:
        if candidate == target:
            continue
        try:
            old = json.loads((candidate / MANIFEST).read_text(encoding="utf-8"))["datoteke"]
            if isinstance(old, dict):
                previous.append((candidate, old))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    stage = root / f".novo-{version}"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    total = sum(size for size, _sum in files.values()) or 1
    done = 0
    reused = downloaded = 0
    try:
        for index, (relative, (size, digest)) in enumerate(sorted(files.items())):
            source, destination = folder / relative, stage / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            copied = False
            for candidate, old in previous:
                if old.get(relative) != [size, digest]:
                    continue
                try:
                    if _copy_verified(candidate / relative, destination, size, digest):
                        copied = True
                        reused += size
                        break
                except OSError:
                    pass
            if not copied:
                if not _copy_verified(source, destination, size, digest):
                    raise OSError(f"Datoteka se pri prenosu ni ujemala: {relative}")
                downloaded += size
            done += size
            if index % 25 == 0:
                progress(100 * done / total, f"Nameščam {version} … {100 * done // total} %")
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    LOG.info("Posodobitev %s: lokalno %d B, iz vira %d B", version, reused, downloaded)
    (stage / MANIFEST).write_text(json.dumps({"verzija": version, "datoteke": files}, indent=1), encoding="utf-8")
    (stage / DONE).write_text(version, encoding="utf-8")
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    stage.rename(target)
    cleanup()
    return target


def cleanup(keep: int = 2):
    """Pobriše nedokončane kopije in stare različice (razen najnovejših ``keep`` in tekoče)."""
    root = install_root()
    if not root.is_dir():
        return
    current = running_dir().resolve() if frozen() else None
    for folder in root.glob(".novo-*"):
        shutil.rmtree(folder, ignore_errors=True)
    for _version, folder in installed()[keep:]:
        if folder.resolve() != current:
            shutil.rmtree(folder, ignore_errors=True)


def _powershell(script: str) -> str:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                            capture_output=True, text=True, timeout=60, creationflags=flags)
    if result.returncode:
        raise OSError(result.stderr.strip() or "PowerShell ni uspel")
    return result.stdout


def make_shortcuts(exe: Path) -> list[str]:
    """Bližnjici »Universal Radio CPS« na namizju in v meniju Start (obstoječi se preusmerita na novo različico)."""
    target = str(exe).replace("'", "''")
    folder = str(exe.parent).replace("'", "''")
    override = os.environ.get("UNIVERSAL_RADIO_CPS_SHORTCUT_DIR", "").replace("'", "''")  # preizkus
    folders = (f"@('{override}')" if override else
               "@([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))")
    script = (
        "$shell = New-Object -ComObject WScript.Shell; $out = @(); "
        f"foreach ($dir in {folders}) {{ "
        f"$path = Join-Path $dir '{APP_NAME}.lnk'; $link = $shell.CreateShortcut($path); "
        f"$link.TargetPath = '{target}'; $link.WorkingDirectory = '{folder}'; "
        f"$link.IconLocation = '{target},0'; $link.Description = 'Programiranje radijskih postaj'; "
        "$link.Save(); $out += $path }; $out -join [Environment]::NewLine")
    return [line for line in _powershell(script).splitlines() if line.strip()]


def redirect_to_newest(argv: list[str]) -> bool:
    """Ob zagonu: če je nameščena novejša preverjena različica, jo zaženi (vrne True = ta proces naj konča)."""
    if not frozen():
        return False
    versions = installed()
    if not versions or versions[0][0] <= version_key(VERSION):
        return False
    exe = versions[0][1] / EXE
    if exe.resolve() == Path(sys.executable).resolve():
        return False
    subprocess.Popen([str(exe), *argv], cwd=str(exe.parent), close_fds=True)
    return True


def check(progress=lambda pct, text: None) -> dict:
    """Namesti/posodobi v ozadju. Vrne {"stanje": "posodobljeno"|"namesceno"|"zadnja"|"ni-vira", ...}."""
    if not frozen():
        return {"stanje": "razvoj"}
    versions = installed()
    newest_installed = versions[0][0] if versions else (0,)
    source = find_source()
    LOG.debug("Update check running=%s installed=%s source_version=%s", VERSION, newest_installed, source[1] if source else None)
    if newest_installed > version_key(VERSION) and (not source or newest_installed >= version_key(source[1])):
        exe = versions[0][1] / EXE
        shortcuts = make_shortcuts(exe)
        return {"stanje": "posodobljeno", "verzija": ".".join(map(str, newest_installed)),
                "exe": str(exe), "bliznjice": shortcuts}
    if source and version_key(source[1]) > max(version_key(VERSION), newest_installed):
        folder = install_from(source[0], source[1], progress)
        shortcuts = make_shortcuts(folder / EXE)
        return {"stanje": "posodobljeno", "verzija": source[1], "exe": str(folder / EXE), "bliznjice": shortcuts}
    if not is_installed_copy() and version_key(VERSION) > newest_installed:
        # program teče z NAS-a ali iz razširjenega ZIP-a: namesti ga na ta računalnik
        folder = install_from(running_dir(), VERSION, progress)
        shortcuts = make_shortcuts(folder / EXE)
        return {"stanje": "namesceno", "verzija": VERSION, "exe": str(folder / EXE), "bliznjice": shortcuts}
    if is_installed_copy():
        cleanup()
    return {"stanje": "zadnja" if source else "ni-vira", "verzija": VERSION}
