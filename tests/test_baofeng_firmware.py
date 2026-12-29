import zipfile

import pytest

from universal_radio_cps import baofeng_firmware as firmware


def test_prepares_only_files_for_selected_baofeng(tmp_path, monkeypatch):
    def acquire(item, target):
        assert item["id"] == "uv25plus-fw-0.23"
        with zipfile.ZipFile(target, "w") as archive:
            for name in firmware.PACKAGES["UV-25 Plus z GPS"][0][1]:
                archive.writestr(f"vendor/{name}", b"verified")
            archive.writestr("vendor/other-model.bin", b"unrelated")

    monkeypatch.setattr(firmware.warehouse, "acquire", acquire)
    target = firmware.prepare("UV-25 Plus z GPS", [{"id": "uv25plus-fw-0.23"}], root=tmp_path)
    assert {path.name for path in target.iterdir()} == set(firmware.PACKAGES["UV-25 Plus z GPS"][0][1])


def test_invalid_package_leaves_no_ready_folder(tmp_path, monkeypatch):
    def acquire(_item, target):
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr("other-model.bin", b"incorrect")

    monkeypatch.setattr(firmware.warehouse, "acquire", acquire)
    with pytest.raises(ValueError, match="Arhiv"):
        firmware.prepare("UV-25 Plus z GPS", [{"id": "uv25plus-fw-0.23"}], root=tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("valid", [True, False])
def test_dm32_checks_firmware_header_before_exposing_package(tmp_path, monkeypatch, valid):
    def acquire(item, target):
        names = dict(firmware.PACKAGES["DM-32UV"])[item["id"]]
        with zipfile.ZipFile(target, "w") as archive:
            for name in names:
                data = firmware.DM32_HEADER + b"application" if valid and name == firmware.DM32_IMAGE else b"file"
                archive.writestr(name, data)

    monkeypatch.setattr(firmware.warehouse, "acquire", acquire)
    entries = [{"id": package} for package, _ in firmware.PACKAGES["DM-32UV"]]
    if valid:
        assert (firmware.prepare("DM-32UV", entries, root=tmp_path) / firmware.DM32_IMAGE).is_file()
    else:
        with pytest.raises(ValueError, match="BFUV32-V2"):
            firmware.prepare("DM-32UV", entries, root=tmp_path)
        assert not list(tmp_path.iterdir())


def test_dm1701_stock_package_has_206_and_loader_without_radioddity_image(tmp_path, monkeypatch):
    entries = [{"id": "dm1701-radioddity-fw-02.03"}]
    loader = firmware.PACKAGES[firmware.DM1701_STOCK_MODEL][0][1][0]

    def acquire(item, target):
        if item == firmware.dm1701_firmware.STOCK_RECOVERY:
            target.write_bytes(b"validated image")
            return
        assert item == entries[0]
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr(loader, b"installer")
            archive.writestr("DM-1701-V02.03 Only for Radioddity.bin", b"unrelated")

    monkeypatch.setattr(firmware.warehouse, "acquire", acquire)
    folder = firmware.prepare(firmware.DM1701_STOCK_MODEL, entries, root=tmp_path)
    assert {path.name for path in folder.iterdir()} == {loader, "DM-1701-CSV-V02.06.bin"}
