from universal_radio_cps import paths


def test_network_backups_remain_local_and_retry_when_library_returns(tmp_path, monkeypatch):
    library = tmp_path / "nas"
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_HOME", str(tmp_path / "app"))
    monkeypatch.setenv("COMPUTERNAME", "HP-I5")
    monkeypatch.setattr(paths, "library_dir", lambda: library)
    monkeypatch.setattr(paths, "_network_path", lambda path: path == library)
    local = paths.backup_dir() / "DM-32UV" / "copy.dm32"
    local.parent.mkdir()
    local.write_bytes(b"backup")
    paths.mirror_backups()
    assert not library.exists()

    library.mkdir()
    paths.mirror_backups()
    mirror = library / "Varnostne kopije" / "HP-I5" / "DM-32UV" / "copy.dm32"
    assert mirror.read_bytes() == local.read_bytes()
    assert list(paths.backup_files()) == [local]
    local.unlink()
    assert list(paths.backup_files()) == [mirror]
