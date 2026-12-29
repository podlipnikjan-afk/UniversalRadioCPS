"""Priprava overjenih paketov za uradna orodja Baofeng."""
import tempfile
import uuid
from pathlib import Path

from . import dm1701_firmware, paths, warehouse


DM1701_STOCK_MODEL = "DM-1701 (Baofeng V02.06 CSV)"
DM32_IMAGE = "DM32_L01_048_20250821.bin"
DM32_HEADER = b"BFUV32-V2" + b"\xff" * 244 + b"END"

PACKAGES = {
    "DM-32UV": (
        ("dm32uv-fw-1.01.048", (DM32_IMAGE, "Baofeng_DM-32UV_Firmware_Update_Guide.pdf")),
        ("dm32uv-cps-1.60", ("BAOFENG_DM-32UV_CPS_v1.60_20260608.exe",)),
    ),
    "UV-25 Plus z GPS": (
        ("uv25plus-fw-0.23", ("UV25Pro_NRF_401+_V0.23_250522.kdhx",
                             "Baofeng UV-25 plus firmware update guide.pdf", "Baofeng Bootloader Pro.exe")),
    ),
    DM1701_STOCK_MODEL: (
        ("dm1701-radioddity-fw-02.03", ("DMR Firmware Download(User English) Setup v3.06.exe",)),
    ),
    "DM-1701 (Radioddity)": (
        ("dm1701-radioddity-fw-02.03", ("DM-1701-V02.03 Only for Radioddity.bin",
                                       "DMR Firmware Download(User English) Setup v3.06.exe",
                                       "Firmware Update Daily.docx")),
    ),
}

INSTRUCTIONS = {
    "DM-32UV": "V uradnem CPS najprej shrani kopijo nastavitev in omogoči Allow Reset. "
               "Različica 1.01.048 podpira do 150.000 kontaktov in odstrani snemanje. "
               "Paket vsebuje sliko L01. Pred zapisom preveri združljivost s svojo postajo. "
               "Za zapis v DM-32UV CPS izberi Tools > Firmware Upgrade in vrata programskega kabla. "
               "Sledi pozivu CPS za vklop s PTT + SK1 in priloženim navodilom za ponastavitev.",
    "UV-25 Plus z GPS": "S CPS najprej shrani kopijo kanalov. Paket je samo za UV-25 Plus z GPS. "
                        "Za posodobitev uporabi Baofeng Bootloader Pro, priloženo datoteko .kdhx in navodila.",
    DM1701_STOCK_MODEL: "Shrani kopijo nastavitev v CPS. Preveri, da imaš Baofeng DM-1701 z izvedbo CSV. "
                        "V nalagalniku DMR Firmware Download (User) v3.06 izberi sliko V02.06 v pripravljeni mapi. "
                        "Po ponovnem zagonu preveri različico na zaslonu postaje.",
    "DM-1701 (Radioddity)": "S CPS najprej shrani kopijo kanalov. Ta paket je za izdajo Radioddity "
                            "s tovarniškim firmwarom. Uporabi priloženo uradno orodje za posodobitev.",
}


def prepare(model, entries=None, root=None):
    """Preveri arhive in v novo mapo shrani samo datoteke izbranega modela."""
    catalog = {item["id"]: item for item in (warehouse.entries() if entries is None else entries)}
    root = paths.app_data_dir() / "Firmware" if root is None else root
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{model} - {uuid.uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        stage = Path(temporary)
        files = stage / "paket"
        files.mkdir()
        for package, names in PACKAGES[model]:
            archive = stage / f"{package}.zip"
            warehouse.acquire(catalog[package], archive)
            for name in names:
                warehouse.extract_member(archive, name, files / name, limit=warehouse.LIMIT)
        if model == "DM-32UV":
            image = files / DM32_IMAGE
            with image.open("rb") as stream:
                header = stream.read(len(DM32_HEADER))
            if header != DM32_HEADER or not len(DM32_HEADER) < image.stat().st_size <= 1024 * 1024:
                raise ValueError("Slika firmwara DM-32UV nima veljavne glave BFUV32-V2 ali velikosti.")
        if model == DM1701_STOCK_MODEL:
            image = dm1701_firmware.STOCK_RECOVERY
            warehouse.acquire(image, files / Path(image["datoteka"]).name)
        files.rename(target)
    return target
