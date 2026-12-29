"""Overjeno skladišče za namizno aplikacijo z lokalno nastavljivimi potmi."""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

LOCAL = Path(os.environ.get("UNIVERSAL_RADIO_CPS_WAREHOUSE") or (Path.home() / ".universal-radio-cps" / "packages"))
NAS = Path(os.environ.get("UNIVERSAL_RADIO_CPS_PACKAGE_SOURCE") or LOCAL)
CATALOG = Path(__file__).with_name("katalog.json")
LIMIT = 150 * 1024**2
OPEN_CPS = "https://www.opengd77.com/downloads/PC_CPS/Latest/"
OPEN_FW = "https://www.opengd77.com/downloads/MDUV380_DM1701/Firmware/"


def entries():
    return [item for item in json.loads(CATALOG.read_text(encoding="utf-8-sig"))["postavke"]
            if item.get("datoteka") and re.fullmatch(r"[a-f0-9]{64}", item.get("sha256", ""))]


def within(root, relative):
    parts = PurePosixPath(relative).parts
    if not parts or any(part in (".", "..", "/") or re.search(r'[<>:"\\|?*]', part)
                        for part in parts):
        raise ValueError("Neveljavna pot v skladišču.")
    base = root.resolve()
    destination = base.joinpath(*parts).resolve()
    if not destination.is_relative_to(base):
        raise ValueError("Datoteka je zunaj skladišča.")
    return destination


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified(path, item):
    try:
        return path.stat().st_size == item["velikost"] and digest(path) == item["sha256"]
    except OSError:
        return False


def stream_to_target(stream, destination, item):
    limit = item["velikost"]
    if not 0 < limit <= LIMIT:
        raise ValueError("Velikost paketa ni dovoljena.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            size = 0
            checksum = hashlib.sha256()
            with out:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError("Paket je večji od pričakovane velikosti.")
                    checksum.update(chunk)
                    out.write(chunk)
            if size != limit or checksum.hexdigest() != item["sha256"]:
                raise ValueError("Velikost ali SHA-256 paketa se ne ujema.")
            temp.replace(destination)
        finally:
            temp.unlink(missing_ok=True)


def download(item, destination):
    url = item.get("vir", "")
    if urlsplit(url).scheme != "https":
        raise ValueError("Za ta paket ni overjenega vira HTTPS.")
    headers = {"User-Agent": "UniversalRadioCPS/2.0"}
    if urlsplit(url).hostname == "opengd77.eu":
        headers["Referer"] = "https://opengd77.eu/index.php?dir=OpenGD77-Installer/"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=25) as response:
        if urlsplit(response.geturl()).scheme != "https":
            raise ValueError("Vir je preusmeril na nezaščiten naslov.")
        stream_to_target(response, destination, item)


def acquire(item, destination, roots=None):
    if verified(destination, item):
        return
    for root in (LOCAL, NAS) if roots is None else roots:
        source = within(root, item["datoteka"])
        if source.is_file():
            with source.open("rb") as stream:
                stream_to_target(stream, destination, item)
            return
    download(item, destination)


def extract_member(archive, expected_name, destination, limit=8 * 1024**2):
    """Iz ZIP-a preberi eno točno določeno datoteko brez razširjanja poti."""
    with zipfile.ZipFile(archive) as bundle:
        matches = [member for member in bundle.infolist()
                   if PurePosixPath(member.filename).name == expected_name and not member.is_dir()]
        if len(matches) != 1 or not 0 < matches[0].file_size < limit:
            raise ValueError(f"Arhiv ne vsebuje enolične datoteke {expected_name}.")
        with bundle.open(matches[0]) as source, destination.open("xb") as target:
            shutil.copyfileobj(source, target)


def _new_egzumer():
    """Samo izdaje uradnega repozitorija z objavljenim SHA-256 sredstva."""
    request = urllib.request.Request(
        "https://api.github.com/repos/egzumer/uv-k5-firmware-custom/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "UniversalRadioCPS/2.0"})
    with urllib.request.urlopen(request, timeout=12) as result:
        release = json.loads(result.read(1024 * 1024))
    tag = release["tag_name"]
    if not re.fullmatch(r"v\d+\.\d+(?:\.\d+)?", tag):
        return None
    version = tag[1:]
    current = tuple(map(int, "0.22".split(".")))
    if tuple(map(int, version.split("."))) <= current:
        return None
    name = f"egzumer_{tag}.packed.bin"
    url = f"https://github.com/egzumer/uv-k5-firmware-custom/releases/download/{tag}/{name}"
    for asset in release.get("assets", []):
        checksum = re.fullmatch(r"sha256:([a-f0-9]{64})", asset.get("digest") or "")
        if asset["name"] == name and asset["browser_download_url"] == url and checksum:
            return {"id": f"uvk5-egzumer-{version}", "naslov": f"Quansheng UV-K5 – egzumer {version}",
                    "vrsta": "firmware", "postaje": ["uvk5"], "verzija": version,
                    "datoteka": f"Quansheng/UV-K5/{name}", "vir": url, "sha256": checksum[1],
                    "velikost": asset["size"]}
    return None


def _official_response(url):
    request = urllib.request.Request(url, headers={"User-Agent": "UniversalRadioCPS/2.0"})
    response = urllib.request.urlopen(request, timeout=20)
    redirected = urlsplit(response.geturl())
    if redirected.scheme != "https" or redirected.hostname != "www.opengd77.com":
        response.close()
        raise ValueError("OpenGD77 je zahteval preusmeritev na drug izvor.")
    return response


def _stage_candidate(url, target, archive):
    if target.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        temp = Path(directory) / "paket"
        size = 0
        with _official_response(url) as source, temp.open("xb") as output:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > 35 * 1024**2:
                    raise ValueError("Nova izdaja presega dovoljeno velikost.")
                output.write(chunk)
        if archive:
            with zipfile.ZipFile(temp) as bundle:
                options = [member for member in bundle.infolist()
                           if Path(member.filename).name == "OpenDM1701.bin"]
                if len(options) != 1 or not 0 < options[0].file_size < 2 * 1024**2:
                    raise ValueError("Arhiv ne vsebuje pričakovanega firmwara DM-1701.")
        else:
            with temp.open("rb") as binary:
                if binary.read(2) != b"MZ":
                    raise ValueError("Vir ni vrnil namestitvenega programa Windows.")
        checksum = digest(temp)
        temp.replace(target)
        target.with_name(target.name + ".txt").write_text(
            f"Vir: {url}\nPreračunan SHA-256: {checksum}\nČaka na neodvisno preverjanje.\n",
            encoding="utf-8")


def _check_opengd77(root):
    review = root / "Za-pregled" / "OpenGD77"
    with _official_response(OPEN_CPS) as response:
        page = response.read(400_000).decode("utf-8", "replace")
    names = re.findall(r'OpenGD77CPSInstaller_(E\d{4}\.\d{2}\.\d{2}\.\d{2})\.exe', page)
    if names and max(names) > "E2026.05.26.01":
        name = f"OpenGD77CPSInstaller_{max(names)}.exe"
        _stage_candidate(OPEN_CPS + name, review / (name + ".pending"), False)
    with _official_response(OPEN_FW + "Latest/") as response:
        page = response.read(120_000).decode("utf-8", "replace")
        page += response.geturl()
    release = re.search(r"/Firmware/(\d{8})_([a-f0-9]{40})(?![a-f0-9])", page)
    if release and release[1] > "20260504":
        url = f"{OPEN_FW}{release[1]}_{release[2]}/OpenDM1701.zip"
        _stage_candidate(url, review / f"OpenDM1701-{release[1]}.zip.pending", True)


def sync_local(root=LOCAL, discover=True):
    """Dopolni lokalno skladišče z manjkajočimi fiksiranimi paketi. Nikoli jih ne zaganjaj."""
    from datetime import datetime

    if not root.is_dir():
        raise ValueError(f"Skladišče ni dosegljivo: {root}")
    errors = []
    items = entries()
    if discover:
        try:
            new_item = _new_egzumer()
            if new_item:
                items.append(new_item)
        except (OSError, ValueError, KeyError) as error:
            errors.append(f"Preverjanje novih izdaj egzumer: {error}")
        try:
            _check_opengd77(root)
        except (OSError, ValueError, zipfile.BadZipFile) as error:
            errors.append(f"Preverjanje novih izdaj OpenGD77: {error}")
    for item in items:
        target = within(root, item["datoteka"])
        if verified(target, item):
            continue
        if not item.get("vir", "").startswith("https://"):
            continue
        try:
            download(item, target)
        except (OSError, ValueError) as error:
            errors.append(f'{item["naslov"]}: {error}')
    log = root / "_namizno-vzdrzevanje.log"
    log.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S}\n"
                   + ("\n".join(errors) if errors else "Preverjanje končano."), encoding="utf-8")
    return errors


def idle_seconds():
    import ctypes
    from ctypes import wintypes

    class LastInput(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]

    data = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(data)):
        return 0
    return ((ctypes.windll.kernel32.GetTickCount() - data.tick) & 0xFFFFFFFF) // 1000


def maintenance_main():
    if "--idle" in sys.argv and idle_seconds() < 600:
        return 0
    return int(bool(sync_local()))
