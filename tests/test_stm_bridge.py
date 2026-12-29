"""Host-side validation of STM reports; never open a physical radio in tests."""
import base64
import struct
import zlib

import pytest

from universal_radio_cps import stm_bridge
from universal_radio_cps.jobs import Job


def report():
    return [
        "matching_interfaces=1", "open_rc=0x12340000",
        "descriptor_rc=0x12340000", "descriptor_length=18",
        "descriptor_type=1", "vid=0483", "pid=DF11",
        "layout=@Internal Flash /0x08000000/03*016Kg",
        "model=DM-1701",
        *[f"segment{i}=" + base64.b64encode(bytes([i+1]) * length).decode("ascii")
          for i, (_, length) in enumerate(stm_bridge.SEGMENTS)],
        "codeplug_verified=1", "close_rc=0x12340000",
    ]


def test_stm_codeplug_container_layout_and_crc():
    data = stm_bridge._parse_read_report(report())
    assert data[:6] == b"DfuSe\x01"
    assert struct.unpack_from("<I", data, 6)[0] == len(data) - 16
    assert data[10] == 1
    assert data[11:17] == b"Target"
    assert struct.unpack_from("<I", data, 281)[0] == 2
    pos = 285
    for i, (address, length) in enumerate(stm_bridge.SEGMENTS):
        assert struct.unpack_from("<II", data, pos) == (address, length)
        assert data[pos+8:pos+8+length] == bytes([i+1]) * length
        pos += 8 + length
    assert pos == len(data) - 16
    assert data[-8:-5] == b"UFD"
    assert struct.unpack_from("<I", data, len(data)-4)[0] == zlib.crc32(data[:-4]) ^ 0xffffffff


@pytest.mark.parametrize("key,replacement", [
    ("model", "MD-UV380"), ("matching_interfaces", "2"),
    ("descriptor_rc", "0x12340001"), ("close_rc", "0x12340001"),
    ("layout", "@Internal Flash /0x0800C000/01*016Kg,01*064Kg,07*128Kg"),
    ("codeplug_verified", "0"), ("segment0", "AA=="),
    ("segment1", "not-base64"),
])
def test_stm_unverified_read_rejected(key, replacement):
    values = [key + "=" + replacement if item.startswith(key + "=") else item
              for item in report()]
    with pytest.raises(ValueError):
        stm_bridge._parse_read_report(values)


def test_stm_backup_saves_only_validated_container(monkeypatch, tmp_path):
    from universal_radio_cps import paths
    monkeypatch.setattr(paths, "backup_dir", lambda: tmp_path)
    monkeypatch.setattr(stm_bridge, "_run", lambda read=False: report() if read else pytest.fail("read required"))
    target, description = stm_bridge.backup_dm1701(Job("dmr", "read"))
    assert target.suffix == ".dfu"
    assert target.read_bytes() == stm_bridge._parse_read_report(report())
    assert "DM-1701" in description


def test_stm_csharp_compiles_in_x86_powershell(tmp_path):
    import os
    import subprocess
    from pathlib import Path
    if os.name != "nt":
        pytest.skip("Windows-only compiler test")
    powershell = Path(os.environ["SystemRoot"]) / "SysWOW64/WindowsPowerShell/v1.0/powershell.exe"
    if not powershell.is_file():
        pytest.skip("32-bit PowerShell unavailable")
    source = tmp_path / "RadioStmProbe.cs"
    source.write_text(stm_bridge.CS, encoding="utf-8")
    script = ("$ErrorActionPreference='Stop'; "
              "if ([IntPtr]::Size -ne 4) { throw 'Expected x86 host' }; "
              "Add-Type -Path '" + str(source).replace("'", "''") + "'")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            capture_output=True, text=True, timeout=60, errors="replace")
    assert result.returncode == 0, result.stderr


def test_worker_error_structured_message():
    import json
    message = "Codeplug segment 1: read block 1256 rc=0x000003E6"
    assert stm_bridge._worker_error(1, json.dumps({"error": message}), "#< CLIXML") == message


def test_worker_error_extracts_legacy_block_error():
    assert stm_bridge._worker_error(1, "", '<S S="Error">read block 1254 rc=0x000003E6</S>') == "read block 1254 rc=0x000003E6"


def test_worker_error_does_not_leak_unstructured_output():
    assert stm_bridge._worker_error(1, "private data", "<xml>private data</xml>") == "Komunikacijski modul se je končal s kodo 1."
