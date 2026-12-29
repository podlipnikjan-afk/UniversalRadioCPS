"""Podprti modeli in vrstni red izbire radijskih postaj."""
import configparser
import os
from pathlib import Path

# kind: analog = ta program jo bere/piše sam (CHIRP gonilnik)
#       dmr    = DMR postaja; ta program odpre pravi uradni program
RADIOS = [
    # --- analogne, CHIRP ---
    {"key": "uv82hp", "title": "Baofeng UV-82HP", "kind": "analog", "chirp": "Baofeng_UV-82HP"},
    {"key": "uv82", "title": "Baofeng UV-82", "kind": "analog", "chirp": "Baofeng_UV-82"},
    {"key": "uv5r", "title": "Baofeng UV-5R", "kind": "analog", "chirp": "Baofeng_UV-5R"},
    {"key": "uv21prov2", "title": "Baofeng UV-21Pro V2", "kind": "analog", "chirp": "Baofeng_UV-21ProV2"},
    {"key": "uv17pro", "title": "Baofeng UV-17Pro", "kind": "analog", "chirp": "Baofeng_UV-17Pro"},
    {"key": "uv28", "title": "Baofeng UV-28Pro / UV-28Plus", "kind": "analog",
     "chirp": "Baofeng_UV-28Plus",
     "note": "Starejše UV-28Pro so se v CHIRP brale kot UV-21Pro V2. Če branje ne uspe, izberi UV-21Pro V2."},
    {"key": "bf888", "title": "Baofeng BF-888", "kind": "analog", "chirp": "Baofeng_BF-888"},
    {"key": "bfa58", "title": "Baofeng BF-A58", "kind": "analog", "chirp": "Baofeng_BF-A58"},
    {"key": "uvk5", "title": "Quansheng UV-K5", "kind": "analog",
     "chirp": "Quansheng_UV-K5", "guide": "uvk5_firmware",
     "note": "Različico firmwara (tovarniški, egzumer ...) program prepozna sam."},
    {"key": "w31e", "title": "Baofeng W31E", "kind": "analog", "chirp": "Baofeng_W31E"},
    {"key": "uv9r", "title": "Baofeng UV-9R", "kind": "analog", "chirp": "Baofeng_UV-9R"},
    {"key": "f11", "title": "Baofeng F-11", "kind": "analog", "chirp": "Baofeng_F-11"},
    {"key": "bft20", "title": "Baofeng BF-T20", "kind": "analog", "chirp": "Baofeng_BF-T20"},
    {"key": "bf1901", "title": "Baofeng BF-1901", "kind": "analog", "chirp": "Baofeng_BF-1901"},
    {"key": "bft8", "title": "Baofeng BF-T8", "kind": "analog", "chirp": "Baofeng_BF-T8"},
    {"key": "5rx", "title": "Baofeng 5RX", "kind": "analog", "chirp": "Baofeng_5RX"},
    {"key": "5rm", "title": "Baofeng 5RM", "kind": "analog", "chirp": "Baofeng_5RM"},
    {"key": "uv5rh", "title": "Baofeng UV-5RH", "kind": "analog", "chirp": "Baofeng_UV-5RH"},
    {"key": "uv17", "title": "Baofeng UV-17", "kind": "analog", "chirp": "Baofeng_UV-17"},
    {"key": "uv17rplus", "title": "Baofeng UV-17R Plus", "kind": "analog", "chirp": "Baofeng_UV-17R-Plus"},
    {"key": "uv17progps", "title": "Baofeng UV-17Pro GPS", "kind": "analog", "chirp": "Baofeng_UV-17ProGPS"},
    {"key": "uv21progps", "title": "Baofeng UV-21Pro GPS", "kind": "analog", "chirp": "Baofeng_UV-21ProGPS"},
    {"key": "uv25", "title": "Baofeng UV-25", "kind": "analog", "chirp": "Baofeng_UV-25"},
    {"key": "uv32", "title": "Baofeng UV-32", "kind": "analog", "chirp": "Baofeng_UV-32"},
    {"key": "k6", "title": "Baofeng K6", "kind": "analog", "chirp": "Baofeng_K6"},
    {"key": "k5plus", "title": "Baofeng K5-Plus", "kind": "analog", "chirp": "Baofeng_K5-Plus"},
    {"key": "uv3r", "title": "Baofeng UV-3R", "kind": "analog", "chirp": "Baofeng_UV-3R"},
    # --- DMR in posebne ---
    {"key": "dm32uv", "title": "Baofeng DM-32UV", "kind": "dmr", "chirp": None, "dmr": "dm32uv",
     "programs": ["dmr32_cps"],
     "note": "Ta program DM-32UV za zdaj samo bere (kanali in kopija). Zapis, kontakte, skupine in sliko "
             "ob vklopu urejaš v uradnem programu DM-32UV CPS."},
    {"key": "dm1701", "title": "Baofeng DM-1701", "kind": "dmr", "chirp": None,
     "dmr": "dm1701",
     "programs": ["dm1701_cps", "opengd77_cps"], "guide": "dm1701_opengd77",
     "note": "S tovarniškim firmwarom: uradni CPS DM-1701. Z OpenGD77: OpenGD77 CPS."},
    {"key": "d878uvii", "title": "Anytone AT-D878UVII", "kind": "dmr", "chirp": None, "dmr": "d878uv2",
     "programs": ["anytone_d878"], "guide": "anytone"},
    {"key": "dm1701ogd", "title": "DM-1701 z OpenGD77", "kind": "dmr", "chirp": None,
     "dmr": "openuv380", "programs": ["opengd77_cps"]},
    {"key": "d168uv", "title": "Anytone AT-D168UV", "kind": "dmr", "chirp": None, "dmr": "d168uv",
     "programs": ["anytone_d168"], "guide": "anytone"},
    {"key": "abbree880", "title": "Abbree 880 (PD880UV)", "kind": "dmr", "chirp": None, "abbree": True,
     "programs": ["abbree_cpsd"],
     "note": "Branje kanalov in tonov, varnostna kopija ter urejanje osnutka v Universal Radio CPS."},
    {"key": "5rhpro", "title": "Baofeng 5RH Pro", "kind": "analog", "chirp": "Baofeng_5RH_Pro",
     "note": "Lasten gonilnik Universal Radio CPS (protokol iz uradnega 5RH PRO CPS). Starejše 5RH brez "
             "»Pro« izberi kot Baofeng UV-5RH."},
    {"key": "bfh802", "title": "Baofeng BF-H802 (T6UV)", "kind": "analog", "chirp": "Baofeng_BF-H802",
     "note": "Lasten gonilnik Universal Radio CPS (protokol iz uradnega T6UV CPS, enak UV-17Pro)."},
]


# Uveljavljeni modeli za začetni prikaz; zadnji uporabljeni modeli se dodajo samodejno.
MINE = {"uv5r", "uv82", "uvk5", "dm1701", "dm32uv", "d878uvii"}


def chirp_recent_models() -> list[str]:
    """Modeli, ki jih je uporabnik nazadnje uporabljal v CHIRP (iz chirp.config)."""
    cfg_path = Path(os.environ.get("APPDATA", "")) / "CHIRP" / "chirp.config"
    out = []
    try:
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(cfg_path, encoding="utf-8")
        recent = cp.get("state", "recent_models", fallback="")
        for item in recent.split(";"):
            if ":" in item:
                vendor, model = item.split(":", 1)
                out.append(f"{vendor}_{model}".replace(" ", "_"))
    except (configparser.Error, OSError):
        pass
    return out


def model_rows(chirp_models: list[dict], last: str | None = None) -> list[dict]:
    """Vrstice za izbiro postaje: zadnja uporabljena, priljubljene, ostale znane, nato vsi gonilniki CHIRP.

    chirp_models: [{"id", "label"}] iz chirp_bridge.list_models().
    Vrstica: {"id", "label", "kind" ("chirp" ali "cps"), "mine", "note", "programs"}.
    """
    known = {row["id"]: row for row in chirp_models}
    recent = set(chirp_recent_models())
    rows, seen = [], set()
    for radio in RADIOS:
        driver = radio.get("chirp")
        if radio.get("abbree"):
            row = {"id": "abbree:" + radio["key"], "label": radio["title"], "kind": "abbree"}
        elif radio.get("dmr"):
            row = {"id": "dmr:" + radio["dmr"], "label": radio["title"], "kind": "dmr", "dmr": radio["dmr"]}
        elif driver and driver in known:
            row = {"id": driver, "label": known[driver]["label"], "kind": "chirp"}
        elif radio.get("programs"):
            row = {"id": "cps:" + radio["key"], "label": radio["title"], "kind": "cps"}
        else:
            continue
        if row["id"] in seen:
            continue
        row.update(mine=radio["key"] in MINE or driver in recent, note=radio.get("note", ""),
                   programs=radio.get("programs", []))
        rows.append(row)
        seen.add(row["id"])
    for model in chirp_models:
        if model["id"] not in seen:
            rows.append({"id": model["id"], "label": model["label"], "kind": "chirp",
                         "mine": model["id"] in recent, "note": "", "programs": []})
    order = {row["id"]: index for index, row in enumerate(rows)}
    rows.sort(key=lambda row: (row["id"] != last, not row["mine"], order[row["id"]]))
    return rows
