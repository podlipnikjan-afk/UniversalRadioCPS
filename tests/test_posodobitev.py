"""Namestitev in posodobitev: kopija s preverjanjem SHA-256, najnovejša različica, bližnjice."""
import json
import sys
from pathlib import Path

import pytest

from universal_radio_cps import posodobitev


def make_release(folder, version, extra=b"x"):
    folder.mkdir(parents=True)
    (folder / posodobitev.EXE).write_bytes(b"MZ" + version.encode())
    (folder / "_internal").mkdir()
    (folder / "_internal" / "lib.dll").write_bytes(extra * 1000)
    (folder / "Izvorna koda").mkdir()
    (folder / "Izvorna koda" / "src.zip").write_bytes(b"velik vir")
    posodobitev.write_manifest(folder)
    return folder


@pytest.fixture
def setup(tmp_path, monkeypatch):
    nas = tmp_path / "nas"
    monkeypatch.setenv("UNIVERSAL_RADIO_CPS_INSTALL", str(tmp_path / "namesceno"))
    monkeypatch.setattr(posodobitev, "SOURCES", (nas,))
    monkeypatch.setattr(posodobitev, "make_shortcuts", lambda exe: [str(exe)])
    monkeypatch.setattr(posodobitev, "frozen", lambda: True)
    return tmp_path, nas


def publish(nas, version):
    make_release(nas / "Aplikacija" / f"Universal Radio CPS {version}", version)
    (nas / "katalog.json").write_text(json.dumps({"aplikacija": {"verzija": version}}), encoding="utf-8")


def test_update_installs_verified_newer_version_and_redirects(setup, monkeypatch):
    tmp_path, nas = setup
    running = make_release(tmp_path / "zagon" / "Universal Radio CPS 1.0.0", "1.0.0")
    monkeypatch.setattr(posodobitev, "VERSION", "1.0.0")
    monkeypatch.setattr(sys, "executable", str(running / posodobitev.EXE))
    publish(nas, "9.9.9")
    result = posodobitev.check()
    assert result["stanje"] == "posodobljeno" and result["verzija"] == "9.9.9"
    folder = posodobitev.installed()[0][1]
    assert folder.name == "Universal Radio CPS 9.9.9" and not (folder / "Izvorna koda").exists()
    assert (folder / "_internal" / "lib.dll").stat().st_size == 1000
    started = []
    monkeypatch.setattr(posodobitev.subprocess, "Popen", lambda args, **kw: started.append(args))
    assert posodobitev.redirect_to_newest(["--x"]) and Path(started[0][0]) == folder / posodobitev.EXE
    assert started[0][1:] == ["--x"]


def test_corrupt_copy_is_rejected_and_nothing_installed(setup, monkeypatch):
    tmp_path, nas = setup
    monkeypatch.setattr(posodobitev, "VERSION", "1.0.0")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "x" / posodobitev.EXE))
    publish(nas, "2.0.0")
    (nas / "Aplikacija" / "Universal Radio CPS 2.0.0" / "_internal" / "lib.dll").write_bytes(b"pokvarjeno")
    with pytest.raises(OSError):
        posodobitev.check()
    assert posodobitev.installed() == []
    assert not list(posodobitev.install_root().glob(".novo-*"))


def test_running_from_nas_installs_itself_once(setup, monkeypatch):
    tmp_path, nas = setup
    running = make_release(tmp_path / "Y" / "Universal Radio CPS 3.1.0", "3.1.0")
    monkeypatch.setattr(posodobitev, "VERSION", "3.1.0")
    monkeypatch.setattr(sys, "executable", str(running / posodobitev.EXE))
    publish(nas, "3.1.0")
    assert posodobitev.check()["stanje"] == "namesceno"
    assert posodobitev.check()["stanje"] == "zadnja"
    assert not posodobitev.redirect_to_newest([])  # nameščena je ista različica


def test_old_versions_are_cleaned(setup, monkeypatch):
    tmp_path, nas = setup
    monkeypatch.setattr(sys, "executable", str(tmp_path / "drugje" / posodobitev.EXE))
    for version in ("1.0.0", "1.1.0", "1.2.0"):
        posodobitev.install_from(make_release(tmp_path / "v" / version, version), version)
    assert [folder.name for _v, folder in posodobitev.installed()] == ["Universal Radio CPS 1.2.0", "Universal Radio CPS 1.1.0"]
    assert posodobitev.version_key("3.10.0") > posodobitev.version_key("3.9.9")


def test_selects_newest_accessible_source(setup, monkeypatch):
    tmp_path, nas = setup
    second = tmp_path / "second"
    publish(nas, "3.2.3")
    publish(second, "3.2.6")
    monkeypatch.setattr(posodobitev, "SOURCES", (nas, second))
    assert posodobitev.find_source()[1] == "3.2.6"


def test_update_reuses_verified_local_bytes(setup, monkeypatch):
    tmp_path, nas = setup
    first = make_release(tmp_path / "source" / "1", "3.2.7")
    installed = posodobitev.install_from(first, "3.2.7")
    second = make_release(tmp_path / "source" / "2", "3.2.8")
    calls = []
    real_copy = posodobitev._copy_verified

    def track(source, destination, size, digest):
        calls.append(source)
        return real_copy(source, destination, size, digest)

    monkeypatch.setattr(posodobitev, "_copy_verified", track)
    result = posodobitev.install_from(second, "3.2.8")
    assert installed / "_internal/lib.dll" in calls
    assert second / "_internal/lib.dll" not in calls
    assert second / posodobitev.EXE in calls
    assert (result / "_internal/lib.dll").read_bytes() == b"x" * 1000


def test_update_replaces_corrupted_local_file_from_source(setup, monkeypatch):
    tmp_path, nas = setup
    first = make_release(tmp_path / "source" / "1", "3.2.7")
    installed = posodobitev.install_from(first, "3.2.7")
    (installed / "_internal/lib.dll").write_bytes(b"z" * 1000)
    second = make_release(tmp_path / "source" / "2", "3.2.8")
    result = posodobitev.install_from(second, "3.2.8")
    assert (result / "_internal/lib.dll").read_bytes() == b"x" * 1000


@pytest.mark.parametrize("relative", ["../outside", "C:/outside", "/outside", "a/../outside", "a\\outside"])
def test_update_rejects_unsafe_manifest_path(setup, relative):
    tmp_path, nas = setup
    release = make_release(tmp_path / "source", "3.2.8")
    manifest = release / posodobitev.MANIFEST
    data = json.loads(manifest.read_text())
    data["datoteke"][relative] = [1, "0" * 64]
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="neveljavno pot"):
        posodobitev.install_from(release, "3.2.8")
    assert not posodobitev.installed()


@pytest.mark.parametrize("relative", ["CON.txt", "a/NUL.dll", "folder./file", "folder /file", ".PREVERJENO", "a?b", "COM1.dat"])
def test_windows_aliases_are_rejected(relative):
    assert not posodobitev._valid_relative(relative)


def test_duplicate_case_insensitive_paths_are_rejected(setup):
    tmp_path, nas = setup
    release = make_release(tmp_path / "source", "3.2.8")
    manifest = release / posodobitev.MANIFEST
    data = json.loads(manifest.read_text())
    data["datoteke"]["universalradiocps.EXE"] = data["datoteke"][posodobitev.EXE]
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="neveljavno pot"):
        posodobitev.install_from(release, "3.2.8")
    assert not posodobitev.installed()


def test_recover_installed_update_when_shortcut_creation_fails(setup, monkeypatch):
    tmp_path, nas = setup
    monkeypatch.setattr(posodobitev, "VERSION", "1.0.0")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "running" / posodobitev.EXE))
    publish(nas, "2.0.0")

    def fail(_exe):
        raise OSError("temporary shortcut failure")

    monkeypatch.setattr(posodobitev, "make_shortcuts", fail)
    with pytest.raises(OSError):
        posodobitev.check()
    assert posodobitev.installed()[0][0] == (2, 0, 0)
    monkeypatch.setattr(posodobitev, "make_shortcuts", lambda exe: [str(exe)])
    result = posodobitev.check()
    assert result["stanje"] == "posodobljeno" and result["verzija"] == "2.0.0"
