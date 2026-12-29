import threading

from universal_radio_cps import vse
from universal_radio_cps.jobs import Job


def test_two_identical_radios_and_one_dead_port():
    together = threading.Barrier(2, timeout=5)

    def same(_job, _last):
        together.wait()  # dokaz, da se bereta hkrati
        return {"model": "UV-82HP", "fingerprint": "ABCD1234", "kind": "chirp", "names": []}

    def dead(_job, _last):
        raise ValueError("Postaja ne odgovarja.")

    rows = vse.job_read_all(Job("x", "x"), targets=[("COM3", "1-1", same), ("COM4", "1-2", same),
                                                    ("COM5", "1-3", dead)])
    assert [row["port"] for row in rows] == ["COM3", "COM4", "COM5"]
    assert [row.get("same_as") for row in rows[:2]] == [None, 1]
    assert "ne odgovarja" in rows[2]["error"]


def test_dm32_backup_never_overwrites(tmp_path):
    from universal_radio_cps.gonilniki import dm32uv

    blocks = {0x12: (0x1000, bytes(4096))}
    first, second = (dm32uv.save_backup({1: b"x"}, blocks, tmp_path) for _ in range(2))
    assert first != second and len(list(tmp_path.glob("*.dm32"))) == 2


def test_read_all_remembers_only_successful_models_by_socket(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_HOME", str(tmp_path))
    hints = []

    def read(_job, hint):
        hints.append(hint)
        return {"model_id": "Baofeng_UV82HP"}

    def unplugged(_job, hint):
        raise ValueError("Kabel je odklopljen.")

    for action in (read, unplugged, read):
        vse.job_read_all(Job("x", "x"), "zadnji", [("COM3", "1-10", action)])
    assert hints == ["zadnji", "Baofeng_UV82HP"]


def test_serial_read_counts_unnamed_channels(tmp_path, monkeypatch):
    from types import SimpleNamespace

    backup = tmp_path / "postaja.img"
    backup.write_bytes(b"kopija")
    closed = []
    monkeypatch.setattr(vse, "detect", lambda *_, **_options: {
        "kind": "chirp", "session": "sid", "backup": str(backup)})
    monkeypatch.setattr(vse.radio, "get_session", lambda _: SimpleNamespace(radio=object()))
    monkeypatch.setattr(vse.radio, "close_session", closed.append)
    monkeypatch.setattr(vse.radio, "list_memories", lambda _: [
        {"name": "Kanal", "empty": False}, {"name": "", "empty": False}, {"name": "", "empty": True},
    ])
    row = vse._read_serial(Job("x", "x"), "COM3", None)
    assert row["channel_count"] == 2
    assert row["names"] == ["Kanal"]
    assert closed == ["sid"]


def test_two_named_radios_with_same_fingerprint_remain_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_HOME", str(tmp_path))
    first = {"location": "1-1", "model": "UV-82HP", "fingerprint": "ABCD1234"}
    second = {**first, "location": "1-2"}
    car = vse.save_device(first, "Avto", "Rumena", "Janez")
    home = vse.save_device(second, "Dom", "Črna", "Janez")
    assert car["id"] != home["id"]
    devices = vse.paths.load_config()["postaje"]
    assert vse.matching_device(devices, second, occurrences=2)["ime"] == "Dom"
    assert vse.matching_device(devices, {**first, "location": "1-3"}) is None


def test_detect_tries_dm32_before_and_after_chirp(monkeypatch):
    """Glavni gumb »Prepoznaj« mora najti tudi DM-32UV (CHIRP je ne pozna)."""
    from universal_radio_cps import vse
    from universal_radio_cps.jobs import Job

    calls = []

    def fake_dm32(job, port, attempts):
        calls.append(("dm32", attempts))
        return {"kind": "dm32", "port": port} if len(calls) > 2 else None

    def fake_chirp(job, port, last):
        calls.append(("chirp",))
        raise ValueError("Postaje ni bilo mogoče prepoznati.")

    monkeypatch.setattr(vse, "_try_dm32", fake_dm32)
    monkeypatch.setattr(vse.radio, "job_detect", fake_chirp)
    monkeypatch.setattr(vse.time, "sleep", lambda _s: None)
    assert vse.detect(Job("t", "t"), "COM3", None)["kind"] == "dm32"
    assert calls == [("dm32", 2), ("chirp",), ("dm32", 2)]


def test_dmr_serial_port_for_anytone():
    """Anytone/OpenGD77 so na USB serijska vrata; dmrconf dobi --device, DFU postaje ne."""
    from types import SimpleNamespace

    from universal_radio_cps import dmr

    ports = [SimpleNamespace(vid=0x067B, pid=0x2303, device="COM3"),
             SimpleNamespace(vid=0x28E9, pid=0x018A, device="COM7")]
    assert dmr.serial_port("d878uv2", ports) == "COM7"
    assert dmr.serial_port("openuv380", ports) is None
    assert dmr.serial_port("dm1701", ports) is None


def test_shared_dfu_id_is_reported_as_one_interface(monkeypatch):
    monkeypatch.setattr(vse.dmr, "usb_devices", lambda: {"0483:df11"})
    monkeypatch.setattr(vse.kabel, "cables_without_driver", lambda: [{"vid": "0483", "pid": "DF11"}])
    row, = vse._usb_only()
    assert row["model"] == "DMR prek USB"
    assert "DM-1701" in row["error"] and "RT84" in row["error"] and "MD-UV380" in row["error"]
    assert "WinUSB" in row["error"]

    monkeypatch.setattr(vse.kabel, "cables_without_driver", lambda: [])
    row, = vse._usb_only()
    assert "WinUSB" not in row["error"]
