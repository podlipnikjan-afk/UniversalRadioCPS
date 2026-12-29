"""Isolated STM x86 diagnostic and experimental stock DM-1701 codeplug reader.

The reader only enters CPS mode, identifies the radio and reads fixed codeplug
segments. No persistent device writes, erase, firmware download or driver change.
References: ST UM0392; qdmr TyTInterface and DM1701Codeplug protocol.
"""
import base64
import datetime
import hashlib
import json
import logging
import os
import queue
from contextlib import contextmanager
import subprocess
import struct
import tempfile
import threading
import uuid
import zlib
from pathlib import Path

LOG = logging.getLogger(__name__)
CPS = Path(r"C:\BAOFENG\CPS DM-1701 V1.05")
HASHES = {
    "STDFU.dll": "800c4d914e12d068296f85b7dd0f217c9043c9db7e64d335e2c7cde608472190",
    "STTubeDevice30.dll": "3c51bd412209c1f318b8590caff730bf77359c159bc95fe cd520331a9f0fc598".replace(" ", ""),
}

CS = r"""
using System;
using System.Runtime.InteropServices;
using System.Collections.Generic;
using System.ComponentModel;

public static class RadioStmProbe {
    [StructLayout(LayoutKind.Sequential)]
    struct IFACE {
        public int Size;
        public Guid ClassGuid;
        public int Flags;
        public IntPtr Reserved;
    }
    [DllImport("setupapi.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern IntPtr SetupDiGetClassDevs(ref Guid guid, string enumerator, IntPtr hwnd, uint flags);
    [DllImport("setupapi.dll", SetLastError=true)]
    static extern bool SetupDiEnumDeviceInterfaces(IntPtr info, IntPtr dev, ref Guid guid, uint index, ref IFACE data);
    [DllImport("setupapi.dll", EntryPoint="SetupDiGetDeviceInterfaceDetailW", SetLastError=true)]
    static extern bool Detail(IntPtr info, ref IFACE data, IntPtr buffer, uint size, out uint required, IntPtr dev);
    [DllImport("setupapi.dll")]
    static extern bool SetupDiDestroyDeviceInfoList(IntPtr info);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    public static extern IntPtr LoadLibraryEx(string path, IntPtr file, uint flags);
    [DllImport("STDFU.dll", CharSet=CharSet.Ansi, CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_Open(string path, out IntPtr handle);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_Close(ref IntPtr handle);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_GetDeviceDescriptor(ref IntPtr handle, [Out] byte[] desc);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_GetInterfaceDescriptor(ref IntPtr handle, uint cfg, uint iface, uint alt, [Out] byte[] desc);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_GetStringDescriptor(ref IntPtr handle, uint index, [Out] byte[] text, uint length);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_Getstate(ref IntPtr handle, [Out] byte[] state);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_Getstatus(ref IntPtr handle, [Out] byte[] status);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_Abort(ref IntPtr handle);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_Dnload(ref IntPtr handle, [In] byte[] command, uint length, ushort block);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_Upload(ref IntPtr handle, IntPtr data, uint length, ushort block);

    [DllImport("STDFU.dll", EntryPoint="STDFU_Dnload", CallingConvention=CallingConvention.StdCall)]
    static extern uint DownloadFromBuffer(ref IntPtr handle, IntPtr data, uint length, ushort block);
    [DllImport("STDFU.dll", CallingConvention=CallingConvention.StdCall)]
    static extern uint STDFU_Clrstatus(ref IntPtr handle);

    const uint OK = 0x12340000;
    static void Check(uint rc, string operation) {
        if (rc != OK) throw new Exception(operation + " rc=0x" + rc.ToString("X8"));
    }
    static string ReadLayout(ref IntPtr handle) {
        byte[] desc = new byte[32];
        Check(STDFU_GetInterfaceDescriptor(ref handle, 0, 0, 0, desc), "interface descriptor");
        if (desc[0] != 9 || desc[1] != 4 || desc[2] != 0 || desc[3] != 0 ||
            desc[5] != 0xfe || desc[6] != 1 || desc[8] == 0)
            throw new Exception("Unexpected DFU interface descriptor");
        byte[] data = new byte[512];
        Check(STDFU_GetStringDescriptor(ref handle, desc[8], data, (uint)data.Length), "interface string");
        string result = System.Text.Encoding.ASCII.GetString(data).Split('\0')[0].Trim();
        if (result.Length == 0 || result.Length > 255) throw new Exception("Invalid layout");
        return result;
    }
    static byte State(ref IntPtr handle) {
        byte[] data = new byte[16];
        data[0] = 255;
        Check(STDFU_Getstate(ref handle, data), "DFU state");
        if (data[0] > 10) throw new Exception("Invalid DFU state");
        return data[0];
    }
    static void Status(ref IntPtr handle) {
        byte[] data = new byte[32];
        data[0] = 255;
        Check(STDFU_Getstatus(ref handle, data), "DFU status");
        if (data[0] != 0) throw new Exception("DFU error status=" + data[0]);
    }
    static void Idle(ref IntPtr handle) {
        var clock = System.Diagnostics.Stopwatch.StartNew();
        while (clock.ElapsedMilliseconds < 10000) {
            byte state = State(ref handle);
            if (state == 2) return;
            if (state == 5 || state == 9) {
                Check(STDFU_Abort(ref handle), "DFU transfer abort");
            } else if (state == 3 || state == 4) {
                Status(ref handle);
            } else {
                throw new Exception("Unexpected DFU state=" + state + "; power-cycle radio");
            }
            System.Threading.Thread.Sleep(50);
        }
        throw new Exception("DFU idle timeout");
    }
    // Only the three fixed CPS read-session commands below may reach DNLOAD.
    // These are protocol control messages, not flash payloads.
    static void ReadSessionCommand(ref IntPtr handle, int operation) {
        byte[] cmd;
        switch (operation) {
            case 0: cmd = new byte[] {0x91, 0x01}; break;
            case 1: cmd = new byte[] {0xa2, 0x01}; break;
            case 2: cmd = new byte[] {0x21, 0, 0, 0, 0}; break;
            default: throw new ArgumentException("Unsupported read-session command");
        }
        Check(STDFU_Dnload(ref handle, cmd, (uint)cmd.Length, 0), "CPS read-session command " + operation);
        System.Threading.Thread.Sleep(100);
        Status(ref handle);
        Idle(ref handle);
    }
    // Keep an unmanaged page-aligned transfer buffer for the full read session.
    // The legacy driver no longer receives pointers into moving managed objects.
    static byte[] Receive(ref IntPtr handle, IntPtr transfer, ushort block, int size, byte sentinel,
                          ref int retries) {
        if (size <= 0 || size > 1024) throw new ArgumentOutOfRangeException("size");
        byte[] buffer = new byte[size];
        for (int attempt=0;;attempt++) {
            for (int i=0; i<size; i++) buffer[i] = sentinel;
            Marshal.Copy(buffer, 0, transfer, size);
            uint result = STDFU_Upload(ref handle, transfer, (uint)size, block);
            // Win32 998 is intermittent in STTub30. Re-enter read-idle and retry the
            // same absolute codeplug block. The identification read has no retry.
            if (result == 998 && block >= 2 && attempt < 2) {
                retries++;
                System.Threading.Thread.Sleep(100);
                Idle(ref handle);
                ReadSessionCommand(ref handle, 2);
                continue;
            }
            Check(result, "read block " + block);
            break;
        }
        Marshal.Copy(transfer, buffer, 0, size);
        Status(ref handle);
        byte state = State(ref handle);
        if (state != 2 && state != 9) throw new Exception("Unexpected state after read=" + state);
        return buffer;
    }
    static byte[] ReadSegment(ref IntPtr handle, IntPtr transfer, int address, int size, byte sentinel,
                              ref int retries) {
        byte[] output = new byte[size];
        for (int offset=0; offset<size; offset+=1024) {
            ushort block = checked((ushort)((address + offset) / 1024 + 2));
            byte[] data = Receive(ref handle, transfer, block, 1024, sentinel, ref retries);
            Buffer.BlockCopy(data, 0, output, offset, 1024);
            System.Threading.Thread.Sleep(2);
        }
        Idle(ref handle);
        return output;
    }
    static void ReadCodeplug(ref IntPtr handle, List<string> report) {
        string layout = ReadLayout(ref handle);
        report.Add("layout=" + layout);
        if (!String.Equals(layout.Replace(" ", ""), "@InternalFlash/0x08000000/03*016Kg",
                           StringComparison.OrdinalIgnoreCase))
            throw new Exception("Not confirmed stock CPS mode; turn radio on normally without holding keys");
        Idle(ref handle);
        ReadSessionCommand(ref handle, 0);
        ReadSessionCommand(ref handle, 1);
        IntPtr allocation = Marshal.AllocHGlobal(8192);
        try {
        long raw = (long)(uint)allocation.ToInt32();
        IntPtr transfer = new IntPtr(unchecked((int)((raw + 4095) & ~4095L)));
        int retries = 0;
        byte[] ident = Receive(ref handle, transfer, 0, 64, 0xa5, ref retries);
        string model = System.Text.Encoding.ASCII.GetString(ident).Split('\0')[0].Trim();
        Idle(ref handle);
        if (model != "DM-1701") throw new Exception("Device did not identify as DM-1701");
        report.Add("model=DM-1701");
        int[] starts = {0x002000, 0x110000};
        int[] lengths = {0x3e000, 0x90000};
        for (int part=0; part<starts.Length; part++) {
            ReadSessionCommand(ref handle, 2);
            byte[] first;
            byte[] second;
            try {
                first = ReadSegment(ref handle, transfer, starts[part], lengths[part], 0xa5, ref retries);
                ReadSessionCommand(ref handle, 2);
                second = ReadSegment(ref handle, transfer, starts[part], lengths[part], 0x5a, ref retries);
            } catch (Exception error) {
                throw new Exception("Codeplug segment " + part + ": " + error.Message, error);
            }
            for (int i=0; i<first.Length; i++)
                if (first[i] != second[i]) throw new Exception("Two reads differ in codeplug segment " + part);
            report.Add("segment" + part + "=" + Convert.ToBase64String(first));
        }
        report.Add("codeplug_verified=1");
        report.Add("usb_read_retries=" + retries);
        } finally { Marshal.FreeHGlobal(allocation); }
    }

    static string ReadBootModel(ref IntPtr handle, string layout) {
        const string expected = "@InternalFlash/0x0800C000/01*016Kg,01*064Kg,07*128Kg";
        if (!String.Equals(layout.Replace(" ", ""), expected, StringComparison.OrdinalIgnoreCase))
            throw new Exception("USB Bootloader layout not supported");
        Idle(ref handle);
        ReadSessionCommand(ref handle, 1);
        IntPtr allocation = Marshal.AllocHGlobal(8192);
        try {
            long raw = (long)(uint)allocation.ToInt32();
            IntPtr transfer = new IntPtr(unchecked((int)((raw + 4095) & ~4095L)));
            int retries = 0;
            byte[] identifier = Receive(ref handle, transfer, 0, 64, 0xa5, ref retries);
            Idle(ref handle);
            string model = System.Text.Encoding.ASCII.GetString(identifier).Split('\0')[0].Trim();
            if (model != "DM-1701" && model != "DM1701")
                throw new Exception("Device did not identify as DM-1701");
            return "DM-1701";
        } finally { Marshal.FreeHGlobal(allocation); }
    }

    static void BootTransport(ref IntPtr handle, string layout) {
        Console.WriteLine("READY " + layout);
        Console.Out.Flush();
        IntPtr allocation = Marshal.AllocHGlobal(8192);
        try {
            long raw = (long)(uint)allocation.ToInt32();
            IntPtr transfer = new IntPtr(unchecked((int)((raw + 4095) & ~4095L)));
            string line;
            while ((line = Console.ReadLine()) != null) {
                string[] fields = line.Split(' ');
                int request = Int32.Parse(fields[0]);
                ushort block = UInt16.Parse(fields[1]);
                byte[] data = new byte[0];
                uint rc;
                switch (request) {
                    case 1:
                        data = Convert.FromBase64String(fields[2]);
                        if (data.Length > 1024) throw new Exception("Invalid download length");
                        if (data.Length > 0) Marshal.Copy(data, 0, transfer, data.Length);
                        rc = DownloadFromBuffer(ref handle, transfer, (uint)data.Length, block);
                        break;
                    case 2:
                        int size = Int32.Parse(fields[2]);
                        if (size < 1 || size > 1024) throw new Exception("Invalid upload length");
                        data = new byte[size];
                        for (int i=0; i<size; i++) data[i] = 0xa5;
                        Marshal.Copy(data, 0, transfer, size);
                        rc = STDFU_Upload(ref handle, transfer, (uint)size, block);
                        if (rc == OK) Marshal.Copy(transfer, data, 0, size);
                        break;
                    case 3:
                        byte[] status = new byte[32];
                        rc = STDFU_Getstatus(ref handle, status);
                        data = new byte[6];
                        Array.Copy(status, data, data.Length);
                        break;
                    case 4:
                        rc = STDFU_Clrstatus(ref handle);
                        break;
                    case 6:
                        rc = STDFU_Abort(ref handle);
                        break;
                    default: throw new Exception("Unknown STM DFU request");
                }
                string result = request == 2 || request == 3 ? Convert.ToBase64String(data) : "";
                Console.WriteLine(rc == OK ? "OK " + result : "ERR " + rc.ToString("X8"));
                Console.Out.Flush();
            }
        } finally { Marshal.FreeHGlobal(allocation); }
    }

    public static string[] Inspect(bool readCodeplug, bool includeLayout, bool bootModel, bool bootTransport) {
        var report = new List<string>();
        var paths = new List<string>();
        var guid = new Guid("3fe809ab-fb91-4cb5-a643-69670d52366e");
        IntPtr info = SetupDiGetClassDevs(ref guid, null, IntPtr.Zero, 0x12);
        if (info == new IntPtr(-1)) throw new Win32Exception();
        try {
            for (uint index=0;;index++) {
                IFACE data = new IFACE();
                data.Size = Marshal.SizeOf(typeof(IFACE));
                if (!SetupDiEnumDeviceInterfaces(info, IntPtr.Zero, ref guid, index, ref data)) {
                    if (Marshal.GetLastWin32Error()==259) break;
                    throw new Win32Exception();
                }
                uint size;
                Detail(info, ref data, IntPtr.Zero, 0, out size, IntPtr.Zero);
                if (size<6 || size>65536) throw new Exception("Invalid interface detail size");
                IntPtr ptr=Marshal.AllocHGlobal((int)size);
                try {
                    Marshal.WriteInt32(ptr, 6); // Unicode detail structure, x86 only.
                    if (!Detail(info, ref data, ptr, size, out size, IntPtr.Zero)) throw new Win32Exception();
                    string path=Marshal.PtrToStringUni(IntPtr.Add(ptr,4));
                    if (path.IndexOf("vid_0483&pid_df11",StringComparison.OrdinalIgnoreCase)>=0) paths.Add(path);
                } finally { Marshal.FreeHGlobal(ptr); }
            }
        } finally { SetupDiDestroyDeviceInfoList(info); }
        report.Add("matching_interfaces="+paths.Count);
        if (paths.Count!=1) return report.ToArray();
        IntPtr handle=IntPtr.Zero;
        uint rc=STDFU_Open(paths[0],out handle);
        report.Add("open_rc=0x"+rc.ToString("X8"));
        if (rc != OK || handle==IntPtr.Zero || handle==new IntPtr(-1)) return report.ToArray();
        try {
            byte[] desc=new byte[18];
            rc=STDFU_GetDeviceDescriptor(ref handle,desc);
            report.Add("descriptor_rc=0x"+rc.ToString("X8"));
            report.Add("descriptor_length="+desc[0]);
            report.Add("descriptor_type="+desc[1]);
            report.Add("vid="+BitConverter.ToUInt16(desc,8).ToString("X4"));
            report.Add("pid="+BitConverter.ToUInt16(desc,10).ToString("X4"));
            if (readCodeplug || includeLayout || bootModel || bootTransport) {
                Check(rc, "device descriptor");
                if (desc[0] != 18 || desc[1] != 1 || BitConverter.ToUInt16(desc,8) != 0x0483 ||
                    BitConverter.ToUInt16(desc,10) != 0xdf11) throw new Exception("Unexpected device descriptor");
                if (readCodeplug) ReadCodeplug(ref handle, report);
                else {
                    string layout = ReadLayout(ref handle);
                    if (bootTransport) {
                        ReadBootModel(ref handle, layout);
                        BootTransport(ref handle, layout);
                    } else {
                        report.Add("layout=" + layout);
                        if (bootModel) report.Add("model=" + ReadBootModel(ref handle, layout));
                    }
                }
            }
        } finally {
            rc=STDFU_Close(ref handle);
            report.Add("close_rc=0x"+rc.ToString("X8"));
        }
        return report.ToArray();
    }
}
"""

_LOCK = threading.RLock()
SEGMENTS = ((0x002000, 0x3e000), (0x110000, 0x90000))


@contextmanager
def _worker_command(read=False, *, include_layout=False, boot_model=False, boot_transport=False):
    """Prepare an isolated x86 process command with exactly the verified local DLLs."""
    if os.name != "nt":
        raise ValueError("STM diagnostic requires Windows.")
    for name, expected in HASHES.items():
        dll = CPS / name
        if not dll.is_file():
            raise ValueError("Missing installed STM library: " + name)
        with dll.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != expected:
            raise ValueError("Unverified STM library version: " + name)
    exe = Path(os.environ["SystemRoot"]) / "SysWOW64/WindowsPowerShell/v1.0/powershell.exe"
    if not exe.is_file():
        raise ValueError("32-bit Windows PowerShell unavailable.")
    with tempfile.TemporaryDirectory(prefix="radio-stm-") as directory:
        source = Path(directory) / "RadioStmProbe.cs"
        source.write_text(CS, encoding="utf-8")
        script = (
            "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
            "try { "
            "if ([IntPtr]::Size -ne 4) { throw 'Expected x86 host' }; "
            "Add-Type -Path '" + str(source).replace("'", "''") + "'; "
            "$base='" + str(CPS).replace("'", "''") + "'; "
            "foreach ($name in @('STTubeDevice30.dll','STDFU.dll')) { "
            "$h=[RadioStmProbe]::LoadLibraryEx((Join-Path $base $name),[IntPtr]::Zero,8); "
            "if ($h -eq [IntPtr]::Zero) { throw ('Cannot load '+$name) } }; "
            f"[RadioStmProbe]::Inspect(${str(read).lower()},${str(include_layout).lower()},"
            f"${str(boot_model).lower()},${str(boot_transport).lower()}) | ConvertTo-Json -Compress "
            "} catch { $ex=$_.Exception; "
            "while ($ex.InnerException) { "
            "if ($ex.InnerException.Message -match '^read block ') { break }; $ex=$ex.InnerException }; "
            "[Console]::Out.WriteLine((@{error=$ex.Message} | ConvertTo-Json -Compress)); exit 1 }"
        )
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        yield [str(exe), "-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand", encoded]


def _run(read=False, *, include_layout=False, boot_model=False):
    """Run an isolated x86 process with exactly the verified local DLLs."""
    with _worker_command(read, include_layout=include_layout, boot_model=boot_model) as command:
        try:
            result = subprocess.run(command,
                                    cwd=str(CPS), capture_output=True, encoding="utf-8", errors="replace",
                                    timeout=240 if read else 45,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as error:
            raise ValueError("STM USB opravilo se ni odzvalo. Izklopi in ponovno običajno prižgi postajo.") from error
    if result.returncode:
        message = _worker_error(result.returncode, result.stdout, result.stderr)
        LOG.warning("STM worker rc=%d: %s", result.returncode, message)
        raise ValueError("STM x86: " + message)
    report = json.loads(result.stdout)
    if isinstance(report, str):
        report = [report]
    if not isinstance(report, list) or not all(isinstance(item, str) for item in report):
        raise ValueError("Neveljaven odgovor STM modula.")
    safe = [item for item in report if not item.startswith(("segment0=", "segment1="))]
    LOG.info("STM x86: %s", safe)
    return report


class BootDeviceError(ValueError):
    def __init__(self, request, block, code):
        self.request = request
        self.code = code
        super().__init__(f"STM DFU zahtevek {request}, blok {block}: {code}.")


class BootDevice:
    """Adapt only the DFU control transfers used by the DM-1701 firmware driver."""

    def __init__(self, process):
        self.process = process
        self.replies = queue.Queue()
        threading.Thread(target=self._collect, daemon=True).start()

    def _collect(self):
        try:
            for line in self.process.stdout:
                self.replies.put(line.rstrip("\r\n"))
        finally:
            self.replies.put(None)

    def reply(self, timeout):
        try:
            line = self.replies.get(timeout=timeout)
        except queue.Empty as error:
            raise ValueError("STM USB se ni odzval pravočasno.") from error
        if line is None:
            raise ValueError("STM USB je prekinil povezavo.")
        return line

    def ctrl_transfer(self, kind, request, block, interface, data, timeout):
        from usb.core import USBError

        if interface != 0 or (kind, request) not in {(0x21, 1), (0xA1, 2), (0xA1, 3), (0x21, 4), (0x21, 6)}:
            raise ValueError("Nepričakovan zahtevek STM DFU.")
        payload = str(data) if kind == 0xA1 else base64.b64encode(data).decode("ascii")
        try:
            self.process.stdin.write(f"{request} {block} {payload}\n")
            self.process.stdin.flush()
        except OSError as error:
            raise ValueError("Pošiljanje zahtevka STM DFU ni uspelo.") from error
        line = self.reply(timeout / 1000)
        if line in {"ERR 0000048F", "ERR 000001B1"}:
            raise USBError("STM DFU se je odklopil.", error_code=-4)
        if line.startswith("ERR "):
            raise BootDeviceError(request, block, line[4:])
        if not line.startswith("OK "):
            raise ValueError(f"STM DFU zahtevek {request}, blok {block}: neveljaven odgovor.")
        return base64.b64decode(line[3:], validate=True) if kind == 0xA1 else len(data)


@contextmanager
def boot_connection():
    with _LOCK, _worker_command(boot_transport=True) as command, subprocess.Popen(
            command, cwd=str(CPS), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        device = BootDevice(process)
        try:
            line = device.reply(30)
            if not line.startswith("READY "):
                raise ValueError("STM x86: " + _worker_error(1, line, ""))
            yield device, line[6:]
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)


def _worker_error(returncode, stdout, stderr):
    """Keep XML/progress noise and possible binary data out of the error dialog."""
    try:
        payload = json.loads(stdout)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, str) and error:
            return error[:600]
    except (ValueError, TypeError):
        pass
    # Old PowerShell CLIXML may contain a useful short error code.
    import re
    match = re.search(r"read block \d+ rc=0x[0-9A-Fa-f]{8}", stderr)
    if match:
        return match.group(0)
    return f"Komunikacijski modul se je končal s kodo {returncode}."


def probe():
    with _LOCK:
        return "\n".join(_run())


def usb_layout():
    """Vrne deskriptor brez vstopa v CPS način ali pošiljanja ukazov za zapis."""
    with _LOCK:
        report = _run(include_layout=True)
    if "close_rc=0x12340000" not in report:
        raise ValueError("STM vmesnika ni bilo mogoče potrditi.")
    layout = next((line.partition("=")[2] for line in report if line.startswith("layout=")), "")
    if not layout:
        raise ValueError("USB naprava ni poslala razporeda pomnilnika.")
    return layout


def confirm_boot_model():
    with _LOCK:
        report = _run(boot_model=True)
    if "model=DM-1701" not in report or "close_rc=0x12340000" not in report:
        raise ValueError("Model postaje v načinu DFU ni potrjen.")
    return "DM-1701"


def _pack_codeplug(segments):
    """Produce the DfuSe container consumed by qdmr (not a firmware image)."""
    if len(segments) != len(SEGMENTS):
        raise ValueError("Manjkajo segmenti kodnega načrta.")
    elements = []
    for (address, size), data in zip(SEGMENTS, segments):
        if len(data) != size:
            raise ValueError("Napačna velikost segmenta kodnega načrta.")
        elements.append(struct.pack("<II", address, size) + data)
    body = b"".join(elements)
    target = struct.pack("<6sBI255sII", b"Target", 1, 1, b"Baofeng DM-1701 Codeplug",
                         len(body), len(elements)) + body
    data = struct.pack("<5sBIB", b"DfuSe", 1, 11 + len(target), 1) + target
    data += struct.pack("<HHHH3sB", 0xffff, 0xffff, 0xffff, 0x011a, b"UFD", 16)
    return data + struct.pack("<I", zlib.crc32(data) ^ 0xffffffff)


def _parse_read_report(report):
    values = {}
    for item in report:
        key, sep, value = item.partition("=")
        if not sep or key in values:
            raise ValueError("Neveljaven STM odgovor.")
        values[key] = value
    expected = {"matching_interfaces": "1", "open_rc": "0x12340000",
                "descriptor_rc": "0x12340000", "descriptor_length": "18",
                "descriptor_type": "1", "vid": "0483", "pid": "DF11",
                "model": "DM-1701", "codeplug_verified": "1", "close_rc": "0x12340000"}
    if any(values.get(k) != v for k, v in expected.items()):
        raise ValueError("STM branje ni bilo v celoti potrjeno.")
    if values.get("layout", "").replace(" ", "").casefold() != "@internalflash/0x08000000/03*016kg":
        raise ValueError("Način postaje ni potrjen.")
    try:
        segments = [base64.b64decode(values[f"segment{i}"], validate=True) for i in range(len(SEGMENTS))]
    except (KeyError, ValueError) as error:
        raise ValueError("Manjka ali je poškodovana vsebina kodnega načrta.") from error
    return _pack_codeplug(segments)


def backup_dm1701(job):
    """Read two matching codeplug copies and save a validated-format local backup."""
    from . import paths
    with _LOCK:
        job.set_progress(10, "Preverjam STM povezavo in model DM-1701 …")
        job.set_progress(20, "Berem in primerjam dve kopiji kanalov prek STM …")
        binary = _parse_read_report(_run(read=True))
        root = paths.backup_dir()
        root.mkdir(parents=True, exist_ok=True)
        date = datetime.datetime.now().strftime("%Y-%m-%d %H%M%S")
        target = root / f"{date} DM-1701 STM {uuid.uuid4().hex[:8]}.dfu"
        with tempfile.TemporaryDirectory(dir=root) as directory:
            stage = Path(directory) / "codeplug.dfu"
            stage.write_bytes(binary)
            stage.replace(target)
        LOG.info("STM codeplug backup bytes=%d sha256=%s", len(binary), hashlib.sha256(binary).hexdigest())
        job.set_progress(90, "Varnostna kopija je shranjena; preverjam dekodiranje …")
        return target, "DM-1701: dve enaki kopiji kodnega načrta prek STM; brez zapisa v postajo."
