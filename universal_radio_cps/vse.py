"""Hkratno branje VSEH priklopljenih postaj (samo branje, vsaka dobi svojo varnostno kopijo).

Cenene postaje nimajo serijske številke, zato jih loči vtičnica USB (vrata in mesto), vsebino pa
prstni odtis. Dve enako programirani postaji imata enak odtis in ju loči samo vtičnica.
"""
import hashlib
import logging
import threading
import time
import uuid
from pathlib import Path

from . import abbree, chirp_bridge as radio, dm1701_migration, dmr, kabel, paths
from .gonilniki import dm32uv
from .jobs import Job, friendly_error

LOG = logging.getLogger(__name__)


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:8].upper()


def _try_dm32(job, port: str, attempts: int) -> dict | None:
    """DM-32UV ima svoj protokol (115200, PSEARCH). Vrne vrstico postaje ali None, če na vratih ni DM-32UV."""
    if port in radio._FAKE_PORTS:
        return None
    job.set_progress(1, "Iščem DM-32UV …")
    try:
        info, blocks = dm32uv.read_radio(port, progress=lambda v: job.set_progress(2 + v * 95, "Berem DM-32UV …"),
                                         attempts=attempts)
    except dm32uv.DM32Absent:
        return None
    found = dm32uv.channels(blocks)
    return {"kind": "dm32", "model": "Baofeng DM-32UV", "channels": found, "port": port,
            "blocks": blocks, "info": info,
            "names": [c["name"] for c in found],
            "backup": dm32uv.save_backup(info, blocks, paths.backup_dir()),
            "fingerprint": fingerprint(b"".join(blocks[k][1] for k in sorted(blocks)))}


def detect(job, port: str, last: str | None, *, dm32_only=False, fast=False) -> dict:
    """Prepozna in prebere postajo na programskem kablu: najprej DM-32UV (kratko iskanje, nič ne zapiše),
    nato rokovanja CHIRP. Če nihče ne odgovori, še enkrat DM-32UV (morda je bila pravkar prižgana).

    Vrne vrstico DM-32UV (kind »dm32«) ali rezultat CHIRP s sejo (kind »chirp«).
    """
    found = _try_dm32(job, port, attempts=1 if fast and not dm32_only else 2)
    if found:
        return found
    if dm32_only:
        raise ValueError("DM-32UV ne odgovarja. Ugasni jo, potisni konektor do konca in jo znova prižgi.")
    try:
        if fast:
            return {**radio.job_detect(job, port, last, rounds=1), "kind": "chirp"}
        return {**radio.job_detect(job, port, last), "kind": "chirp"}
    except ValueError as error:
        if fast:
            raise
        time.sleep(1.0)  # DM-32UV po zaprtju vrat potrebuje premor, preden spet odgovori
        found = _try_dm32(job, port, attempts=2)
        if found:
            return found
        raise ValueError(f"{error}\n\nDM-32UV: ugasni postajo, potisni oba zatiča konektorja do konca (potreben je "
                         "močan pritisk), prižgi in poskusi znova. Ob branju se na zaslonu pokaže ikona PC.") from error


def _read_serial(job, port: str, last: str | None) -> dict:
    result = detect(job, port, last, fast=True)
    if result["kind"] == "dm32":
        return result
    sid = result.pop("session")
    try:
        memories = radio.list_memories(radio.get_session(sid).radio)
    finally:
        radio.close_session(sid)  # okno kanale odpre iz kopije
    names = [memory["name"] for memory in memories if memory.get("name")]
    return {**result, "names": names, "channel_count": sum(not memory["empty"] for memory in memories),
            "fingerprint": fingerprint(Path(result["backup"]).read_bytes())}


def _read_abbree(job, device) -> dict:
    link = abbree.Link(device=device)
    try:
        result = abbree.read_radio(link=link, progress=lambda v: job.set_progress(v, "Berem Abbree …"))
    finally:
        link.close()
    return {"kind": "abbree", "model": "Abbree 880", "result": result, "backup": result["backup"],
            "names": [], "fingerprint": fingerprint(Path(result["backup"]).read_bytes())}


def _targets() -> list:
    """[(oznaka vrat, mesto, opravilo)] za vse, kar znamo prebrati."""
    targets = []
    ports = radio.list_ports()
    open_ports = [port for port in ports if port.get("usb_id") == "1fc9:0094"]
    for port in ports:
        if port["likely"] and port.get("usb_id") != "1fc9:0094":
            targets.append((port["device"], port.get("location", ""),
                            lambda job, last, name=port["device"]: _read_serial(job, name, last)))
    if len(open_ports) == 1:
        port = open_ports[0]
        targets.append((port["device"], port.get("location", ""), _read_dm1701_open))
    try:
        devices = abbree.usb_devices()
    except Exception:  # noqa: BLE001 – brez libusb ostanejo kabli
        LOG.exception("Pregled USB Abbree")
        devices = []
    for number, device in enumerate(devices, 1):
        place = f"{device.bus}-{'.'.join(map(str, device.port_numbers or ()))}"
        targets.append((f"USB Abbree {number}", place, lambda job, _last, dev=device: _read_abbree(job, dev)))
    return targets


def _read_dm1701_open(job, _last):
    result = dm1701_migration.read_channels(progress=job.set_progress)
    plug = dmr.Codeplug(result)
    names = [str(body.get("name", "")) for _kind, body in plug.channels()]
    return {"kind": "dmr", "dmr": "openuv380", "model": "Baofeng DM-1701 z OpenGD77",
            "backup": str(result), "names": names, "fingerprint": fingerprint(result.read_bytes())}


def _usb_only() -> list:
    """Prikaže USB vmesnike DMR in modele, ki si delijo isti identifikator."""
    interfaces = {}
    for key in dmr.likely_radios():
        label, usb, _serial = dmr.RADIOS[key]
        interface = "AnyTone USB" if usb in dmr.ANYTONE_IDS else usb.upper()
        interfaces.setdefault(interface, []).append(label)
    dfu_id = ":".join(kabel.DM1701_DFU)
    missing_dfu = dfu_id in interfaces and any(
        (device["vid"], device.get("pid")) == kabel.DM1701_DFU
        for device in kabel.cables_without_driver()
    )
    rows = []
    for interface, models in interfaces.items():
        if len(models) == 1:
            model = models[0]
            note = "Preberi postajo posamično v »Vse postaje«."
        else:
            model = "DMR prek USB"
            note = f"Model še ni potrjen. V »Vse postaje« izberi priklopljeni model ({', '.join(models)})."
        if interface == dfu_id and missing_dfu:
            note = f"Windows potrebuje gonilnik WinUSB (gumb na strani Domov). {note}"
        rows.append({"port": "USB", "location": "", "model": model, "kind": "usb",
                     "error": f"{interface} · {note}"})
    return rows


def tag_backup(path: str, location: str, label: str = "") -> str:
    """V ime kopije doda vtičnico (in oznako), da se pri dveh enakih postajah ve, katera datoteka je čigava."""
    source = Path(path)
    if not location or not source.is_file():
        return path
    tag = "".join(c for c in f"USB {location} {label}".strip() if c.isalnum() or c in " .-_")
    target = source.with_name(f"{source.stem} [{tag}]{source.suffix}")
    if target.exists():
        return path
    source.rename(target)
    return str(target)


def set_label(location: str, label: str) -> None:
    """Oznaka vtičnice USB (npr. »Rumena vtičnica«); velja za postajo, priklopljeno v to vtičnico."""
    config = paths.load_config()
    names = dict(config.get("oznake", {}))
    names[location] = label.strip()
    config["oznake"] = {key: value for key, value in names.items() if value}
    paths.save_config(config)


def matching_device(devices, row, occurrences=1):
    models = [item for item in devices if item["model"] == row.get("model")]
    location = row.get("location")
    found = next((item for item in models if location and item["usb"] == location), None)
    if found is None and occurrences == 1 and row.get("fingerprint"):
        matching = [item for item in models if item["fingerprint"] == row["fingerprint"]]
        if len(matching) == 1:
            found = matching[0]
    return found


def save_device(row, name, color, owner):
    """Shrani fizično postajo in poveži njeno trenutno kopijo z vtičnico in odtisom."""
    name = name.strip()
    if not name or not row.get("fingerprint") or not row.get("location"):
        raise ValueError("Vnesi ime in izberi prebrano postajo z znano vtičnico USB.")
    config = paths.load_config()
    devices = list(config.get("postaje", []))
    existing = next((item for item in devices if item["id"] == row.get("device_id")), None)
    device = {"id": existing["id"] if existing else uuid.uuid4().hex,
              "ime": name, "barva": color, "lastnik": owner.strip(), "model": row["model"],
              "usb": row["location"], "fingerprint": row["fingerprint"], "kopija": row.get("backup", "")}
    config["postaje"] = [item for item in devices if item["id"] != device["id"]] + [device]
    config["oznake"] = {**config.get("oznake", {}), row["location"]: name}
    paths.save_config(config)
    return device


def places() -> list[tuple]:
    """[(vrata, vtičnica)] vsega, kar je zdaj priklopljeno; brez komunikacije s postajami."""
    return [(name, place) for name, place, _read in _targets()]


def job_read_all(job, last: str | None = None, targets=None) -> list:
    extra = []
    if targets is None:
        job.set_progress(1, "Iščem priklopljene postaje …")
        radio.init()
        targets, extra = _targets(), _usb_only()
        if any(read is _read_dm1701_open for _name, _place, read in targets):
            extra = [row for row in extra if not row["error"].startswith("1FC9:0094 ·")]
    if not targets and not extra:
        raise ValueError("Ni priklopljene nobene postaje. Priklopi kabel in postajo prižgi.")
    rows = [{"port": name, "location": place} for name, place, _read in targets]
    parts = [Job("del", name) for name, _place, _read in targets]
    saved_models = paths.load_config().get("modeli_usb", {})

    def work(index):
        try:
            hint = saved_models.get(rows[index]["location"], last)
            rows[index].update(targets[index][2](parts[index], hint))
        except Exception as error:  # noqa: BLE001 – napaka ene postaje ne ustavi drugih
            LOG.exception("Branje %s", rows[index]["port"])
            rows[index]["error"] = friendly_error(error)
        parts[index].progress = 100

    threads = [threading.Thread(target=work, args=(i,), daemon=True) for i in range(len(targets))]
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        job.set_progress(sum(p.progress for p in parts) / len(parts),
                         " · ".join(f"{p.title}: {p.progress:.0f} %" for p in parts))
        time.sleep(0.05)
    config = paths.load_config()
    learned_models = {row["location"]: row["model_id"] for row in rows
                      if row["location"] and row.get("model_id") and "error" not in row}
    if any(saved_models.get(place) != model for place, model in learned_models.items()):
        config["modeli_usb"] = {**config.get("modeli_usb", {}), **learned_models}
        try:
            paths.save_config(config)
        except OSError:
            LOG.exception("Shranjevanje zadnjih modelov po vtičnicah USB")
    names = config.get("oznake", {})
    devices = config.get("postaje", [])
    repeats = {}
    for row in rows:
        key = (row.get("model"), row.get("fingerprint"))
        repeats[key] = repeats.get(key, 0) + 1
    for row in rows:
        key = (row.get("model"), row.get("fingerprint"))
        device = matching_device(devices, row, repeats[key]) if row.get("fingerprint") else None
        if device:
            row.update(device_id=device["id"], color=device["barva"], owner=device["lastnik"])
        row["label"] = device["ime"] if device else names.get(row["location"], "")
        if row.get("backup"):
            row["backup"] = tag_backup(row["backup"], row["location"], row["label"])
            if row["kind"] == "abbree":
                row["result"]["backup"] = row["backup"]
    seen = {}
    for number, row in enumerate(rows, 1):
        if "fingerprint" in row:
            first = seen.setdefault((row["model"], row["fingerprint"]), number)
            row["same_as"] = first if first != number else None
    return rows + extra
