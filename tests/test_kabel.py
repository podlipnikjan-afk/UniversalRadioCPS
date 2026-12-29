"""Prepoznava priklopljenih naprav in pot namestitve WinUSB brez prave USB postaje."""

import pytest

from universal_radio_cps import kabel, warehouse


def device(usb, instance="X", service="WinUSB", problem="CM_PROB_NONE"):
    vid, pid = usb
    return {"id": f"USB\\VID_{vid}&PID_{pid}\\{instance}", "service": service, "problem": problem}


def test_offers_only_matching_devices_that_need_drivers(monkeypatch):
    monkeypatch.setattr(kabel, "_devices", lambda: [
        device(kabel.DM1701_DFU, service="STTub30"),
        device(kabel.ABBREE_USB),
        device(("0483", "0001"), service="STTub30"),
        device(("067B", "2303"), service="Ser2pl", problem="CM_PROB_FAILED_INSTALL"),
        device(("1A86", "7523"), service="CH341SER"),
    ])
    assert [(item["vid"], item.get("pid")) for item in kabel.cables_without_driver()] == [
        ("067B", None),
    ]
    assert kabel.missing_winusb(*kabel.ABBREE_USB) is None
    assert kabel.missing_winusb(*kabel.DM1701_DFU)["service"] == "STTub30"


def test_install_checks_instance_and_windows_service(monkeypatch, tmp_path):
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_HOME", str(tmp_path))
    usb = kabel.ABBREE_USB
    before, after = device(usb, service="STTub30"), device(usb)
    devices = [before]
    monkeypatch.setattr(kabel, "_devices", lambda: devices.copy())
    staged = []

    def stage(item, target):
        assert item["id"] == "wdi-simple-opengd77"
        target.write_bytes(b"mock executable")
        staged.append(target)

    def elevate(executable, args):
        assert executable == staged[0] and executable.is_file()
        assert args[:8] == ("--vid", "0xEFFF", "--pid", "0xFFFF", "--type", "0", "--name", "Abbree PD880UV")
        devices[:] = [after]
        return 0

    monkeypatch.setattr(warehouse, "acquire", stage)
    monkeypatch.setattr(kabel, "_elevated", elevate)
    with pytest.raises(ValueError, match="zamenjala"):
        kabel.install_winusb(*usb, device(usb, instance="Y")["id"])
    assert not staged
    devices.append(device(usb, instance="Y"))
    with pytest.raises(ValueError, match="samo ena"):
        kabel.install_winusb(*usb, before["id"])
    devices.pop()
    kabel.install_winusb(*usb, before["id"])
    assert not staged[0].exists()
    assert kabel.missing_winusb(*usb) is None


@pytest.mark.parametrize("problem", ["0", 0, "CM_PROB_NONE"])
def test_accepts_numeric_or_named_pnp_success(problem):
    assert kabel._winusb_ready(device(kabel.DM1701_DFU, problem=problem))
    assert not kabel._winusb_ready(device(kabel.DM1701_DFU, service="STTub30", problem=problem))


def test_install_waits_for_pnp_reenumeration(monkeypatch, tmp_path):
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_HOME", str(tmp_path))
    usb = kabel.ABBREE_USB
    before = device(usb, service="", problem="28")
    after = device(usb, problem="0")
    snapshots = iter([[before], [before], [], [before], [after]])
    monkeypatch.setattr(kabel, "_devices", lambda: next(snapshots))
    monkeypatch.setattr(warehouse, "acquire", lambda item, target: target.write_bytes(b"mock"))
    monkeypatch.setattr(kabel.time, "sleep", lambda seconds: None)

    def elevate(executable, args):
        assert "--silent" in args
        assert "--inf" in args and "universalradiocps_EFFF_FFFF.inf" in args
        return 0

    monkeypatch.setattr(kabel, "_elevated", elevate)
    kabel.install_winusb(*usb, before["id"])


def test_installer_success_is_not_driver_success(monkeypatch, tmp_path):
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_HOME", str(tmp_path))
    usb = kabel.ABBREE_USB
    before = device(usb, service="STTub30", problem="28")
    monkeypatch.setattr(kabel, "_devices", lambda: [before])
    monkeypatch.setattr(warehouse, "acquire", lambda item, target: target.write_bytes(b"mock"))
    monkeypatch.setattr(kabel, "_elevated", lambda executable, args: 0)
    clock = iter([0, 31])
    monkeypatch.setattr(kabel.time, "monotonic", lambda: next(clock, 31))
    with pytest.raises(RuntimeError, match="STTub30.*28"):
        kabel.install_winusb(*usb, before["id"])


def test_active_winusb_never_prompts_reinstall(monkeypatch):
    usb = kabel.DM1701_DFU
    healthy = {**device(usb, problem=""), "status": "OK"}
    monkeypatch.setattr(kabel, "_devices", lambda: [healthy])
    assert kabel.missing_winusb(*usb) is None
    assert kabel.cables_without_driver() == []
    monkeypatch.setattr(kabel, "_devices", lambda: [device(usb, problem="10")])
    assert kabel.cables_without_driver() == []
    with pytest.raises(RuntimeError, match="ne bom nameščal znova"):
        kabel.missing_winusb(*usb)


def test_installer_nonzero_but_windows_ready(monkeypatch, tmp_path):
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_HOME", str(tmp_path))
    usb = kabel.ABBREE_USB
    before, after = device(usb, service="", problem="28"), device(usb)
    snapshots = iter([[before], [before], [after]])
    monkeypatch.setattr(kabel, "_devices", lambda: next(snapshots))
    monkeypatch.setattr(warehouse, "acquire", lambda item, target: target.write_bytes(b"mock"))
    monkeypatch.setattr(kabel, "_elevated", lambda executable, args: 1)
    kabel.install_winusb(*usb, before["id"])


def test_dm1701_preserves_working_manufacturer_driver(monkeypatch):
    usb = kabel.DM1701_DFU
    current = device(usb, service="STTub30")
    monkeypatch.setattr(kabel, "_devices", lambda: [current])
    monkeypatch.setattr(warehouse, "acquire", lambda *args: pytest.fail("must not stage replacement"))
    monkeypatch.setattr(kabel, "_elevated", lambda *args: pytest.fail("must not change driver"))
    assert kabel.cables_without_driver() == []
    with pytest.raises(RuntimeError, match="ne bo zamenjal"):
        kabel.install_winusb(*usb, current["id"])


def test_competing_radio_apps_are_matched_exactly():
    result = kabel.competing_radio_apps(
        '"CPS-DMR.exe","123","Console","1","12 K"\n'
        '"OpenGD77CPS.exe","456","Console","1","12 K"\n'
        '"IntelCpHDCPSvc.exe","789","Services","0","12 K"')
    assert result == ["CPS-DMR.exe", "OpenGD77CPS.exe"]


def test_preflight_preserves_stm_without_starting_write(monkeypatch):
    current = device(kabel.DM1701_DFU, service="STTub30")
    monkeypatch.setattr(kabel, "_devices", lambda: [current])
    monkeypatch.setattr(kabel.sys, "platform", "linux")
    with pytest.raises(ValueError, match="STTub30"):
        kabel.dm1701_preflight()


def test_stm_preflight_runs_read_only_probe_and_blocks_unsupported_transfer(monkeypatch):
    from types import SimpleNamespace
    from universal_radio_cps import stm_bridge
    monkeypatch.setattr(kabel, "_devices", lambda: [device(kabel.DM1701_DFU, service="STTub30")])
    monkeypatch.setattr(kabel.sys, "platform", "win32")
    monkeypatch.setattr(kabel.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(kabel.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=""))
    calls = []
    def probe():
        calls.append("probe")
        return "matching_interfaces=1\nvid=0483\npid=DF11"
    monkeypatch.setattr(stm_bridge, "probe", probe)
    with pytest.raises(ValueError, match="STM x86 diagnostika"):
        kabel.dm1701_preflight()
    assert calls == ["probe"]
