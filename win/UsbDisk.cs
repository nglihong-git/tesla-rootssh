using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;

namespace TeslaRootSSH;

public sealed class DiskInfo
{
    public int Index { get; set; }
    public string Model { get; set; } = "";
    public long Size { get; set; }
    public string Interface { get; set; } = "";
    public string Media { get; set; } = "";
    public long Sectors => Size / 512;
    public long Lba => Sectors - 2;
    public bool Removable => Media.Contains("Removable", StringComparison.OrdinalIgnoreCase)
                             || Interface.Contains("USB", StringComparison.OrdinalIgnoreCase);
    public string Label => $"PhysicalDrive{Index} | {Model} | {Size / 1e9:F1} GB | {Sectors} sectors";
}

public static class UsbDisk
{
    private const string Sig = "Intel Raid ISM Cfg Sig. ";
    public const int PayloadLen = 512;

    public static byte[] BuildPayload(string cmd)
    {
        var payload = Encoding.UTF8.GetBytes(Sig + "\nE:REMOVE_CMD=" + cmd + "\n");
        if (payload.Length > PayloadLen) throw new ArgumentException("Command too long");
        var buf = new byte[PayloadLen];
        Array.Copy(payload, buf, payload.Length);
        return buf;
    }

    // Enumerate physical disks (PowerShell Win32_DiskDrive -> JSON)
    public static List<DiskInfo> List()
    {
        var list = new List<DiskInfo>();
        string ps = "Get-CimInstance Win32_DiskDrive | Select-Object Index,Model,Size,InterfaceType,MediaType | ConvertTo-Json -Compress";
        string o;
        try
        {
            var psi = new System.Diagnostics.ProcessStartInfo
            {
                FileName = "powershell.exe",
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8
            };
            psi.ArgumentList.Add("-NoProfile");
            psi.ArgumentList.Add("-Command");
            psi.ArgumentList.Add(ps);
            using var p = System.Diagnostics.Process.Start(psi)!;
            o = p.StandardOutput.ReadToEnd();
            p.StandardError.ReadToEnd();
            if (!p.WaitForExit(20000)) { try { p.Kill(true); } catch { } return list; }
        }
        catch { return list; }
        if (string.IsNullOrWhiteSpace(o)) return list;
        o = o.Trim();
        try
        {
            if (o.StartsWith("["))
            {
                using var doc = JsonDocument.Parse(o);
                foreach (var e in doc.RootElement.EnumerateArray()) list.Add(Parse(e));
            }
            else
            {
                using var doc = JsonDocument.Parse(o);
                list.Add(Parse(doc.RootElement));
            }
        }
        catch { }
        return list;
    }

    private static DiskInfo Parse(JsonElement e)
    {
        long size = 0;
        if (e.TryGetProperty("Size", out var s))
        {
            if (s.ValueKind == JsonValueKind.Number) size = s.GetInt64();
            else long.TryParse(s.ToString(), out size);
        }
        return new DiskInfo
        {
            Index = e.TryGetProperty("Index", out var i) ? i.GetInt32() : 0,
            Model = e.TryGetProperty("Model", out var m) ? (m.GetString() ?? "").Trim() : "",
            Size = size,
            Interface = e.TryGetProperty("InterfaceType", out var it) ? (it.GetString() ?? "") : "",
            Media = e.TryGetProperty("MediaType", out var mt) ? (mt.GetString() ?? "") : ""
        };
    }

    // ── Win32 ──
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    internal static extern IntPtr CreateFileW(string name, uint access, uint share, IntPtr sec, uint disp, uint flags, IntPtr tmpl);
    [DllImport("kernel32.dll", SetLastError = true)]
    internal static extern bool ReadFile(IntPtr h, byte[] buf, uint n, out uint read, IntPtr ov);
    [DllImport("kernel32.dll", SetLastError = true)]
    internal static extern bool WriteFile(IntPtr h, byte[] buf, uint n, out uint written, IntPtr ov);
    [DllImport("kernel32.dll", SetLastError = true)]
    internal static extern bool SetFilePointerEx(IntPtr h, long dist, out long newptr, uint method);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool DeviceIoControl(IntPtr h, uint code, IntPtr inb, uint inl, out long outb, uint outl, out uint ret, IntPtr ov);
    [DllImport("kernel32.dll", SetLastError = true, EntryPoint = "DeviceIoControl")]
    private static extern bool DeviceIoControlRaw(IntPtr h, uint code, IntPtr inb, uint inl, IntPtr outb, uint outl, out uint ret, IntPtr ov);
    [DllImport("kernel32.dll", SetLastError = true)]
    internal static extern bool FlushFileBuffers(IntPtr h);
    [DllImport("kernel32.dll", SetLastError = true)]
    internal static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr FindFirstVolumeW(StringBuilder name, uint len);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool FindNextVolumeW(IntPtr h, StringBuilder name, uint len);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool FindVolumeClose(IntPtr h);
    [DllImport("kernel32.dll", SetLastError = true, EntryPoint = "DeviceIoControl")]
    private static extern bool DeviceIoControlBytes(IntPtr h, uint code, IntPtr inb, uint inl, byte[] outb, uint outl, out uint ret, IntPtr ov);

    internal const uint GENERIC_READ = 0x80000000, GENERIC_WRITE = 0x40000000;
    internal const uint FILE_SHARE_READ = 1, FILE_SHARE_WRITE = 2;
    internal const uint OPEN_EXISTING = 3;
    internal const uint FILE_FLAG_WRITE_THROUGH = 0x80000000;
    private const uint IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C;
    private const uint IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x000700A0;
    private const uint FILE_BEGIN = 0;
    private const uint FSCTL_LOCK_VOLUME = 0x00090018;
    private const uint FSCTL_UNLOCK_VOLUME = 0x0009001C;
    private const uint FSCTL_DISMOUNT_VOLUME = 0x00090020;
    private const uint IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x00560000;

    internal static string Dev(int index) => @"\\.\PhysicalDrive" + index;

    internal static long DiskLength(IntPtr h)
    {
        if (DeviceIoControl(h, IOCTL_DISK_GET_LENGTH_INFO, IntPtr.Zero, 0, out long len, 8, out _, IntPtr.Zero))
            return len;
        return 0;
    }

    // Real logical sector size (512 / 4096 ...). Reading/writing 512-byte units on a 4Kn drive gives ERROR_INVALID_PARAMETER directly
    internal static long QueryBytesPerSector(IntPtr h)
    {
        IntPtr buf = Marshal.AllocHGlobal(1024);
        try
        {
            if (DeviceIoControlRaw(h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, IntPtr.Zero, 0, buf, 1024, out _, IntPtr.Zero))
            {
                // DISK_GEOMETRY_EX: LARGE_INTEGER Cylinders(0..7) / uint MediaType(8) /
                // uint TracksPerCylinder(12) / uint SectorsPerTrack(16) / uint BytesPerSector(20)
                uint bps = (uint)Marshal.ReadInt32(buf, 20);
                if (bps >= 512 && bps <= 65536 && (bps & (bps - 1)) == 0) return bps;
            }
        }
        finally { Marshal.FreeHGlobal(buf); }
        return 512;
    }

    // Payload location: keep the original semantics (the 512-byte region at total-sectors(512) - 2), then align to the real sector boundary
    private static long PayloadOffset(long len) => (len / 512 - 2) * 512;

    internal static string Win32Text(int e) => e switch
    {
        5 => "Access denied (writing the drive needs administrator rights; if already admin, usually the target sector is inside a mounted volume that was not dismounted)",
        19 => "USB drive is write-protected (physical lock switch on, or volume mounted read-only)",
        21 => "Device not ready (USB drive removed or not recognized)",
        23 => "Data checksum error (USB drive has bad blocks)",
        32 => "Device in use (close the Explorer window for this USB drive or the antivirus, then retry)",
        87 => "Invalid parameter (sector size mismatch, most likely a 4Kn drive)",
        1117 => "Device I/O error (USB drive may be damaged)",
        121 => "Semaphore timeout (device not responding)",
        _ => "Win32 error code " + e
    };

    public sealed class OpResult
    {
        public bool Ok;
        public string Msg = "";
        public long Lba;
        public string Backup = "";
        public byte[]? Sector;          // the 512 bytes holding the payload
        public long BytesPerSector = 512;
        public long DiskLength;
        public int Win32;
    }

    internal static bool ReadAt(IntPtr h, long off, long bs, byte[] buf, out int err)
    {
        if (!SetFilePointerEx(h, off, out _, FILE_BEGIN)) { err = Marshal.GetLastWin32Error(); return false; }
        if (!ReadFile(h, buf, (uint)bs, out uint rd, IntPtr.Zero) || rd != bs)
        {
            err = Marshal.GetLastWin32Error();
            if (err == 0) err = -1;
            return false;
        }
        err = 0; return true;
    }

    internal static bool WriteAt(IntPtr h, long off, long bs, byte[] buf, out int err)
    {
        if (!SetFilePointerEx(h, off, out _, FILE_BEGIN)) { err = Marshal.GetLastWin32Error(); return false; }
        if (!WriteFile(h, buf, (uint)bs, out uint wr, IntPtr.Zero) || wr != bs)
        {
            err = Marshal.GetLastWin32Error();
            if (err == 0) err = -1;
            return false;
        }
        if (!FlushFileBuffers(h)) { err = Marshal.GetLastWin32Error(); return false; }
        err = 0; return true;
    }

    // -- Volume lock / dismount --
    // Windows rule: a raw write to a physical disk must not land in any mounted
    // volume's sectors, or WriteFile returns ERROR_ACCESS_DENIED(5), even for an
    // admin process. Before writing, enumerate the disk's volumes and run
    // FSCTL_LOCK_VOLUME → FSCTL_DISMOUNT_VOLUME on each, unlocking afterwards.
    // This is the same approach Win32DiskImager uses.
    internal sealed class VolLock
    {
        public readonly List<IntPtr> Handles = new();
        public readonly List<string> Names = new();
        public string Err = "";
        public int CountOnDisk = 0;
        // If volume enumeration fails, CountOnDisk is still 0 and a Count < CountOnDisk check would miss Err; this is the fallback.
        public bool Failed => Err.Length > 0 && Handles.Count < Math.Max(CountOnDisk, 1);
    }

    private static bool VolumeOnDisk(IntPtr vol, int diskIndex)
    {
        // VOLUME_DISK_EXTENTS: ULONG NumberOfDiskExtents + 4 pad, then each DISK_EXTENT is 24 bytes
        // DISK_EXTENT: DWORD DiskNumber + 4 pad + LARGE_INTEGER StartingOffset + LARGE_INTEGER ExtentLength
        var buf = new byte[8 + 24 * 64];
        if (!DeviceIoControlBytes(vol, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, IntPtr.Zero, 0,
                                  buf, (uint)buf.Length, out _, IntPtr.Zero))
            return false;
        int n = BitConverter.ToInt32(buf, 0);
        if (n < 0 || n > 64) return false;
        for (int i = 0; i < n; i++)
        {
            if (BitConverter.ToInt32(buf, 8 + i * 24) == diskIndex) return true;
        }
        return false;
    }

    internal static VolLock LockVolumesOnDisk(int diskIndex)
    {
        var res = new VolLock();
        var sb = new StringBuilder(260);
        IntPtr find = FindFirstVolumeW(sb, (uint)sb.Capacity);
        if (find == new IntPtr(-1)) { res.Err = "Volume enumeration failed: " + Win32Text(Marshal.GetLastWin32Error()); return res; }
        try
        {
            do
            {
                string vpath = sb.ToString().TrimEnd('\\');
                var hv = CreateFileW(vpath, GENERIC_READ | GENERIC_WRITE,
                                     FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING, 0, IntPtr.Zero);
                if (hv == new IntPtr(-1)) continue;
                if (!VolumeOnDisk(hv, diskIndex)) { CloseHandle(hv); continue; }
                res.CountOnDisk++;

                bool locked = false;
                for (int t = 0; t < 15; t++)
                {
                    if (DeviceIoControlRaw(hv, FSCTL_LOCK_VOLUME, IntPtr.Zero, 0, IntPtr.Zero, 0, out _, IntPtr.Zero))
                    { locked = true; break; }
                    System.Threading.Thread.Sleep(200);
                }
                if (!locked)
                {
                    res.Err = "Volume " + vpath + " cannot be locked (" + Win32Text(Marshal.GetLastWin32Error()) + ")";
                    CloseHandle(hv); continue;
                }
                // Flush the volume's dirty pages before dismounting; after dismount the volume is gone and FlushFileBuffers is meaningless
                FlushFileBuffers(hv);
                if (!DeviceIoControlRaw(hv, FSCTL_DISMOUNT_VOLUME, IntPtr.Zero, 0, IntPtr.Zero, 0, out _, IntPtr.Zero))
                {
                    res.Err = "Volume " + vpath + " dismount failed (" + Win32Text(Marshal.GetLastWin32Error()) + ")";
                    DeviceIoControlRaw(hv, FSCTL_UNLOCK_VOLUME, IntPtr.Zero, 0, IntPtr.Zero, 0, out _, IntPtr.Zero);
                    CloseHandle(hv); continue;
                }
                res.Handles.Add(hv);
                res.Names.Add(vpath);
            } while (FindNextVolumeW(find, sb, (uint)sb.Capacity));
        }
        finally { FindVolumeClose(find); }
        return res;
    }

    internal static void ReleaseVolumes(VolLock v)
    {
        if (v == null) return;
        foreach (var h in v.Handles)
        {
            DeviceIoControlRaw(h, FSCTL_UNLOCK_VOLUME, IntPtr.Zero, 0, IntPtr.Zero, 0, out _, IntPtr.Zero);
            CloseHandle(h);
        }
        v.Handles.Clear();
    }

    internal static string WriteFailText(int e) => e switch
    {
        5 => "Sector write denied (ERROR_ACCESS_DENIED): the target sector is inside a mounted volume that could not be dismounted, or is held by another program. "
             + "Close anything holding the drive (Explorer/antivirus) and retry (this app already tried to lock and dismount the volumes automatically).",
        32 => "Device in use (a stale handle has not been released); close the program holding the drive and retry",
        _ => Win32Text(e)
    };

    // Read the whole logical sector holding the payload and return its 512-byte payload region
    private static bool ReadPayloadRegion(IntPtr h, long sectorOff, long bs, int inSector, out byte[] payload, out int err)
    {
        var buf = new byte[bs];
        if (!ReadAt(h, sectorOff, bs, buf, out err)) { payload = Array.Empty<byte>(); return false; }
        payload = new byte[PayloadLen];
        Array.Copy(buf, inSector, payload, 0, PayloadLen);
        return true;
    }

    // Lightweight geometry probe: read only the device length and logical sector size, for showing the real LBA in the UI (WMI Size is not always accurate)
    public static bool TryGeometry(int index, out long diskLength, out long bytesPerSector, out long lba, out string err)
    {
        diskLength = 0; bytesPerSector = 0; lba = 0; err = "";
        var h = CreateFileW(Dev(index), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING, 0, IntPtr.Zero);
        if (h == new IntPtr(-1)) { err = Win32Text(Marshal.GetLastWin32Error()); return false; }
        try
        {
            long len = DiskLength(h);
            if (len <= 0) { err = "Cannot read disk size"; return false; }
            long bs = QueryBytesPerSector(h);
            diskLength = len; bytesPerSector = bs;
            lba = PayloadOffset(len) / bs;
            return true;
        }
        finally { CloseHandle(h); }
    }

    public static OpResult Inspect(int index)
    {
        var r = new OpResult();
        var h = CreateFileW(Dev(index), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING, 0, IntPtr.Zero);
        if (h == new IntPtr(-1)) { r.Win32 = Marshal.GetLastWin32Error(); r.Msg = "Cannot open disk: " + Win32Text(r.Win32); return r; }
        try
        {
            long len = DiskLength(h);
            if (len <= 0) { r.Msg = "Cannot read disk size"; return r; }
            long bs = QueryBytesPerSector(h);
            long off = PayloadOffset(len);
            long sectorOff = off / bs * bs;
            int inSector = (int)(off - sectorOff);

            r.Lba = sectorOff / bs; r.BytesPerSector = bs; r.DiskLength = len;
            if (!ReadPayloadRegion(h, sectorOff, bs, inSector, out var sector, out int e))
            {
                r.Win32 = e;
                r.Msg = "Sector read failed: " + Win32Text(e);
                return r;
            }
            r.Sector = sector;
            var txt = Encoding.UTF8.GetString(sector);
            r.Ok = true;
            r.Msg = txt.Contains("E:REMOVE_CMD=") ? "This drive already contains a trigger command" : "This drive's tail region is empty / not a trigger drive";
            return r;
        }
        finally { CloseHandle(h); }
    }

    public static OpResult Write(int index, string cmd, bool allowSystem = false)
    {
        var r = new OpResult();
        if (index == 0 && !allowSystem) { r.Msg = "Refusing to write disk 0 (system disk). Insert a USB drive and reselect."; return r; }

        long sectorOff, bs;
        int inSector;
        string bname;

        var h = CreateFileW(Dev(index), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                            IntPtr.Zero, OPEN_EXISTING, FILE_FLAG_WRITE_THROUGH, IntPtr.Zero);
        if (h == new IntPtr(-1)) { r.Win32 = Marshal.GetLastWin32Error(); r.Msg = "Cannot open disk: " + Win32Text(r.Win32); return r; }
        VolLock? vl = null;
        try
        {
            long len = DiskLength(h);
            if (len <= 0) { r.Msg = "Cannot read disk size"; return r; }
            bs = QueryBytesPerSector(h);
            long off = PayloadOffset(len);
            sectorOff = off / bs * bs;
            inSector = (int)(off - sectorOff);
            r.Lba = sectorOff / bs; r.BytesPerSector = bs; r.DiskLength = len;

            // 0) Lock and dismount every volume on the disk (a raw write landing in a mounted volume's sectors is rejected with ERROR_ACCESS_DENIED)
            vl = LockVolumesOnDisk(index);
            if (vl.Handles.Count < vl.CountOnDisk || vl.Failed)
            {
                r.Win32 = 5;
                r.Msg = "Cannot dismount the volumes on this disk before writing: " + (vl.Err.Length > 0 ? vl.Err : "unknown error")
                        + ". Close anything holding the drive (Explorer/antivirus), or right-click and eject the USB drive, then retry.";
                return r;
            }

            // 1) Read back the whole sector (4Kn drives must also be read/written as whole blocks)
            var buf = new byte[bs];
            if (!ReadAt(h, sectorOff, bs, buf, out int e))
            {
                r.Win32 = e;
                r.Msg = "Failed to read the original sector: " + Win32Text(e);
                return r;
            }

            // 2) Back up the original sector
            var bdir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "TeslaRootSSH", "backups");
            Directory.CreateDirectory(bdir);
            bname = $"PhysicalDrive{index}_LBA{r.Lba}_{DateTime.Now:yyyyMMdd_HHmmss}.bak";
            try { File.WriteAllBytes(Path.Combine(bdir, bname), buf); } catch { bname = ""; }

            // 3) Modify the trailing 512 bytes and write the whole block back
            var payload = BuildPayload(cmd);
            Array.Copy(payload, 0, buf, inSector, PayloadLen);
            if (!WriteAt(h, sectorOff, bs, buf, out e))
            {
                r.Win32 = e;
                r.Msg = "Sector write failed: " + WriteFailText(e);
                return r;
            }
        }
        finally { ReleaseVolumes(vl!); CloseHandle(h); }

        // 4) Close the handle and reopen to verify, bypassing the write cache
        var hv = CreateFileW(Dev(index), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, IntPtr.Zero, OPEN_EXISTING, 0, IntPtr.Zero);
        if (hv == new IntPtr(-1))
        {
            r.Win32 = Marshal.GetLastWin32Error();
            r.Msg = "Write committed, but reopening for verification failed: " + Win32Text(r.Win32);
            return r;
        }
        try
        {
            if (!ReadPayloadRegion(hv, sectorOff, bs, inSector, out var back, out int e))
            {
                r.Win32 = e;
                r.Msg = "Write committed, but readback failed: " + Win32Text(e);
                return r;
            }
            var expected = BuildPayload(cmd);
            int diff = -1;
            for (int i = 0; i < PayloadLen; i++) if (back[i] != expected[i]) { diff = i; break; }
            if (diff >= 0)
            {
                r.Msg = $"Readback verification failed: byte {diff} differs (read 0x{back[diff]:X2}, expected 0x{expected[diff]:X2}). " +
                        "Usually the USB drive's capacity is faked or its tail blocks are not writable; try another USB drive.";
                return r;
            }
            r.Ok = true; r.Backup = bname;
            r.Msg = $"Success: wrote only the last 512 bytes (LBA {r.Lba}, {bs}-byte sectors); the USB drive was not wiped.";
            return r;
        }
        finally { CloseHandle(hv); }
    }

    public static OpResult Restore(int index)
    {
        var r = new OpResult();
        var bdir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "TeslaRootSSH", "backups");
        var files = Directory.Exists(bdir) ? Directory.GetFiles(bdir, $"PhysicalDrive{index}_LBA*.bak") : Array.Empty<string>();
        if (files.Length == 0) { r.Msg = "No sector backup for this drive"; return r; }
        Array.Sort(files);
        var data = File.ReadAllBytes(files[^1]);

        var h = CreateFileW(Dev(index), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                            IntPtr.Zero, OPEN_EXISTING, FILE_FLAG_WRITE_THROUGH, IntPtr.Zero);
        if (h == new IntPtr(-1)) { r.Win32 = Marshal.GetLastWin32Error(); r.Msg = "Cannot open disk: " + Win32Text(r.Win32); return r; }
        VolLock? vl = null;
        try
        {
            long len = DiskLength(h);
            if (len <= 0) { r.Msg = "Cannot read disk size"; return r; }
            long bs = QueryBytesPerSector(h);
            long off = PayloadOffset(len);
            long sectorOff = off / bs * bs;
            int inSector = (int)(off - sectorOff);
            r.Lba = sectorOff / bs; r.BytesPerSector = bs; r.DiskLength = len;

            // Lock and dismount every volume on the disk, or the raw write is rejected with ERROR_ACCESS_DENIED
            vl = LockVolumesOnDisk(index);
            if (vl.Handles.Count < vl.CountOnDisk || vl.Failed)
            {
                r.Win32 = 5;
                r.Msg = "Cannot dismount the volumes on this disk before restoring: " + (vl.Err.Length > 0 ? vl.Err : "unknown error")
                        + ". Close anything holding the drive (Explorer/antivirus), or right-click and eject the USB drive, then retry.";
                return r;
            }

            // An old backup may be only 512 bytes (early versions) or a whole sector
            var buf = new byte[bs];
            if (data.Length == bs) Array.Copy(data, buf, (int)bs);
            else if (data.Length == PayloadLen)
            {
                if (!ReadAt(h, sectorOff, bs, buf, out int e0)) { r.Win32 = e0; r.Msg = "Sector read failed: " + Win32Text(e0); return r; }
                Array.Copy(data, 0, buf, inSector, PayloadLen);
            }
            else { r.Msg = $"Unexpected backup file length ({data.Length} bytes)"; return r; }

            if (!WriteAt(h, sectorOff, bs, buf, out int e))
            {
                r.Win32 = e;
                r.Msg = "Restore failed: " + WriteFailText(e);
                return r;
            }
            r.Ok = true;
            r.Msg = "Original sector restored: " + Path.GetFileName(files[^1]);
            return r;
        }
        finally { ReleaseVolumes(vl!); CloseHandle(h); }
    }
}
