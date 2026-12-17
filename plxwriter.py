# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
#
# This file is part of PendriveLinux Image Writer.
# It is free software: you can redistribute it and/or modify it under the terms of the GNU General Public
# License as published by the Free Software Foundation, either version 2 of the License, or any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the
# implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License
# for more details. You should have received a copy of it along with this program (LICENSE); if not, see
# <https://www.gnu.org/licenses/>.
"""plxwriter: the parts of PendriveLinux Image Writer that do the work (no GUI).

Images: .img, .img.xz, .img.gz (and raw .iso/.raw). Drives: removable / USB disks only, never the disk the
running system lives on. Writing: unmount (Linux), lock + dismount volumes (Windows), unmountDisk (macOS);
write in 4 MiB blocks; read everything back and compare (verify).

Everything that touches a drive runs with administrator rights: on Windows the whole program runs elevated;
on Linux and macOS the window asks the system for the password and starts this file's helper_main()."""
import bz2
import gzip
import hashlib
import json
import lzma
import os
import plistlib
import re
import struct
import subprocess
import sys
import time
import zipfile
import zlib

APP = "PendriveLinux Image Writer"
VERSION = "1.0"
BLOCK = 4 * 1024 * 1024        # write and verify in 4 MiB pieces
ALIGN = 4096                   # the last piece is padded with zeros to a multiple of this (raw devices need whole sectors)
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
# For automated tests only: also list loop devices (Linux) and virtual disks (macOS, Windows VHD).
# pkexec and osascript start the helper with a clean environment, so the window can never turn this on.
TEST_DRIVES = os.environ.get("PLX_TEST_DRIVES") == "1"


class WriteError(Exception):
    """Something the person can act on; the message is shown as it is."""


class Cancelled(WriteError):
    pass


def human(n):
    """Sizes the way drives are sold: 32 GB, 1.5 GB, 700 MB."""
    if n is None:
        return "?"
    n = float(n)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            if unit == "bytes":
                return "%d bytes" % n
            return ("%.0f %s" if n >= 10 else "%.1f %s") % (n, unit)
        n /= 1000.0


def run(cmd, timeout=60):
    kw = {}
    if IS_WIN:
        kw["creationflags"] = 0x08000000          # CREATE_NO_WINDOW: no console flashing up
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, **kw)


def _truthy(v):
    return v is True or str(v).strip().lower() in ("1", "true", "yes")


# ---------------------------------------------------------------------------------------------- images
def _zstd():
    try:
        from compression import zstd          # Python 3.14 and later
        return zstd
    except ImportError:
        return None


def image_kind(path):
    """How the file is packed, from its first bytes: xz, gz, bz2, zst, zip or raw (.img/.iso as they are).
    vtoy for the PendriveLinux Ventoy edition."""
    if path.lower().endswith(".vtoy"):
        return "vtoy"
    with open(path, "rb") as f:
        head = f.read(6)
    if head.startswith(b"\xfd7zXZ\x00"):
        return "xz"
    if head[:2] == b"\x1f\x8b":
        return "gz"
    if head[:3] == b"BZh" and head[3:4].isdigit():
        return "bz2"
    if head[:4] == b"\x28\xb5\x2f\xfd":
        return "zst"
    if head[:4] == b"PK\x03\x04":
        return "zip"
    return "raw"


IMAGE_EXTS = (".img", ".iso", ".raw", ".bin", ".dd", ".hddimg", ".wic", ".sdcard")


def zip_member(path):
    """The disk image inside a .zip: the only file, or the one disk image among other small files."""
    try:
        with zipfile.ZipFile(path) as z:
            files = [i for i in z.infolist() if not i.is_dir()]
    except (zipfile.BadZipFile, OSError) as e:
        raise WriteError("The .zip file is damaged or incomplete (%s). Download it again." % e)
    images = [i for i in files if i.filename.lower().endswith(IMAGE_EXTS)]
    pick = images if images else files
    if not pick:
        raise WriteError("The .zip file is empty.")
    if len(pick) > 1:
        raise WriteError("The .zip file holds more than one image. Unzip it first, then select the image itself.")
    return pick[0]


def _varint(b, i):
    v = s = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << s
        s += 7
        if not c & 0x80:
            return v, i
        if s > 63:
            raise ValueError("bad varint")


def xz_uncompressed_size(path):
    """The size of the data inside an .xz file, from its index (no decompressing); None if it can't be read."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            end = f.tell()
            total = 0
            while end > 0:
                while end >= 4:                     # stream padding between concatenated streams
                    f.seek(end - 4)
                    if f.read(4) != b"\0\0\0\0":
                        break
                    end -= 4
                if end < 24:
                    return None
                f.seek(end - 12)
                foot = f.read(12)
                if foot[10:12] != b"YZ":
                    return None
                bsize = (struct.unpack("<I", foot[4:8])[0] + 1) * 4
                idx_start = end - 12 - bsize
                if idx_start < 12:
                    return None
                f.seek(idx_start)
                idx = f.read(bsize)
                if idx[0] != 0:
                    return None
                n, i = _varint(idx, 1)
                blocks = 0
                for _ in range(n):
                    unpadded, i = _varint(idx, i)
                    uncompressed, i = _varint(idx, i)
                    total += uncompressed
                    blocks += (unpadded + 3) // 4 * 4
                end = idx_start - blocks - 12            # the start of this stream = the end of the one before
                if end < 0:
                    return None
            return total
    except (OSError, ValueError, IndexError, struct.error):
        return None


def image_info(path):
    """name, file_size, data_size (what ends up on the drive; None when the file doesn't say) and kind."""
    try:
        size = os.path.getsize(path)
        kind = image_kind(path)
    except OSError as e:
        raise WriteError("Can't open the image: %s" % (e.strerror or e))
    if kind == "vtoy":
        raise WriteError("This is the Ventoy edition (.vtoy). Copy it to your Ventoy drive instead; "
                         "pick the .img.xz file to write a drive here.")
    if size == 0:
        raise WriteError("The image file is empty. Download it again.")
    if kind == "zst" and not _zstd():
        raise WriteError("This version can't open .zst files. Unpack the file first, then select the .img or .iso.")
    if kind == "raw":
        data = size
    elif kind == "xz":
        data = xz_uncompressed_size(path)
    elif kind == "zip":
        data = zip_member(path).file_size
    else:
        data = None                           # .gz/.bz2/.zst don't record it reliably
    info = {"path": path, "name": os.path.basename(path), "file_size": size, "data_size": data, "kind": kind}
    info.update(boot_check(path, kind))
    return info


def boot_check(path, kind):
    """Look at the start of the image: is it an ISO, and can it start a computer from a USB drive?
    {"iso": bool, "label": str, "warning": str or None}"""
    try:
        stream, raw = open_image(path, kind)
        try:
            head = stream.read(0x9000)
        finally:
            raw.close()
    except Exception:
        return {"iso": False, "label": "", "warning": None}   # a damaged file is reported when writing
    iso = head[0x8001:0x8006] == b"CD001"
    label = head[0x8028:0x8048].decode("ascii", "replace").strip(" \x00") if iso else ""
    boot_record = head[510:512] == b"\x55\xaa" or head[512:520] == b"EFI PART"
    warning = None
    if iso and not boot_record:
        warning = ("This ISO isn't made to be written to a USB drive, so the drive probably won't start a computer. "
                   "Windows installer ISOs are like this: use Universal USB Installer or YUMI for those.")
    elif not iso and not boot_record and len(head) >= 0x9000:
        warning = "This file doesn't look like a bootable disk image. Check it's the right file."
    return {"iso": iso, "label": label, "warning": warning}


class _HashingReader:
    """Reads the image file and keeps a SHA-256 of it (compared with SHA256SUMS) and how far it got."""

    def __init__(self, path, algo="sha256"):
        self.f = open(path, "rb")
        self.h = new_hash(algo)
        self.pos = 0
        self.name = path
        self.mode = "rb"

    def read(self, n=-1):
        b = self.f.read(n)
        self.h.update(b)
        self.pos += len(b)
        return b

    def readable(self):
        return True

    def drain(self):                         # the rest of the file (xz padding etc.), for the checksum
        while self.read(BLOCK):
            pass

    def close(self):
        self.f.close()


class _ZipReader:
    """The image inside a .zip, read as a stream. (A zip can't be hashed front to back while it's read,
    so its published checksum is checked in a separate pass before writing.)"""

    def __init__(self, path):
        self.z = zipfile.ZipFile(path)
        self.f = self.z.open(zip_member(path))
        self.h = None
        self.pos = 0

    def read(self, n=-1):
        b = self.f.read(n)
        self.pos += len(b)
        return b

    def drain(self):
        pass

    def close(self):
        self.f.close()
        self.z.close()


def open_image(path, kind, algo="sha256"):
    if kind == "zip":
        r = _ZipReader(path)
        return r, r
    raw = _HashingReader(path, algo)
    if kind == "xz":
        return lzma.LZMAFile(raw), raw
    if kind == "gz":
        return gzip.GzipFile(fileobj=raw, mode="rb"), raw
    if kind == "bz2":
        return bz2.BZ2File(raw), raw
    if kind == "zst":
        return _zstd().ZstdFile(raw), raw
    return raw, raw


# ---------------------------------------------------------------------------------------------- checksums
ALGOS = ("sha256", "sha512", "sha1", "md5")
ALGO_NAMES = {"sha256": "SHA-256", "sha512": "SHA-512", "sha1": "SHA-1", "md5": "MD5"}
_BY_LENGTH = {64: "sha256", 128: "sha512", 40: "sha1", 32: "md5"}


def new_hash(algo):
    if algo == "md5":
        try:
            return hashlib.md5(usedforsecurity=False)      # still allowed on systems in FIPS mode
        except TypeError:
            return hashlib.md5()
    return hashlib.new(algo)


def parse_checksum(text):
    """A checksum pasted from a download page -> (algo, lowercase hex), or None.
    Takes a bare hash, "sha256:HASH", a "HASH  file.iso" line or "SHA256 (file.iso) = HASH"; the length says
    which kind it is (SHA-256, SHA-512, SHA-1 or MD5)."""
    text = (text or "").strip()
    for tok in re.findall(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,128}(?![0-9A-Fa-f])", text):
        if len(tok) in _BY_LENGTH:
            return _BY_LENGTH[len(tok)], tok.lower()
    return None


def file_hashes(path, algos=ALGOS, report=None, cancelled=None):
    """All the checksums of a file in one read. report("progress", "check", done, total); cancelled() -> stop.
    Returns {algo: hex}, or None if cancelled."""
    hs = {a: new_hash(a) for a in algos}
    done, size, last = 0, os.path.getsize(path), 0.0
    with open(path, "rb") as f:
        while True:
            if cancelled and cancelled():
                return None
            b = f.read(BLOCK)
            if not b:
                break
            for h in hs.values():
                h.update(b)
            done += len(b)
            if report and time.monotonic() - last > 0.2:
                report("progress", "check", done, size)
                last = time.monotonic()
    if report:
        report("progress", "check", size, size)
    return {a: h.hexdigest() for a, h in hs.items()}


def file_sha256(path, report=None):
    return file_hashes(path, ("sha256",), report)["sha256"]


def expected_checksum(path):
    """The checksum published next to the image -> (algo, hex, the file it came from), or (None, None, None).
    Looks for IMAGE.sha256 / .sha512 / .sha1 / .md5 and SHA256SUMS, SHA512SUMS, SHA1SUMS, MD5SUMS (also .txt,
    lowercase, and the BSD "SHA256 (file) = ..." form), SHA-256 first."""
    d, base = os.path.dirname(os.path.abspath(path)), os.path.basename(path)
    tags = {"sha256": "SHA256", "sha512": "SHA512", "sha1": "SHA1", "md5": "MD5"}
    for algo in ALGOS:
        n = {"sha256": 64, "sha512": 128, "sha1": 40, "md5": 32}[algo]
        own = [path + "." + algo]
        sums = [os.path.join(d, x) for x in (tags[algo] + "SUMS", tags[algo] + "SUMS.txt", algo + "sums.txt",
                                              algo + "sum.txt")]
        for cand in own + sums:
            try:
                with open(cand, encoding="utf-8", errors="replace") as f:
                    text = f.read(1 << 20)
            except OSError:
                continue
            for line in text.splitlines():
                m = re.match(r"\s*([0-9a-fA-F]{%d})(?:\s+\*?(.+?))?\s*$" % n, line)
                if m and (os.path.basename((m.group(2) or "").replace("\\", "/")) == base
                          or (m.group(2) is None and cand in own)):
                    return algo, m.group(1).lower(), cand
                m = re.match(r"\s*%s \((.+)\) = ([0-9a-fA-F]{%d})\s*$" % (tags[algo], n), line)
                if m and os.path.basename(m.group(1)) == base:
                    return algo, m.group(2).lower(), cand
    return None, None, None


def expected_sha256(path):
    """(hex, file) of a published SHA-256, or (None, None). Kept for the command line and the tests."""
    algo, h, src = expected_checksum(path)
    return (h, src) if algo == "sha256" else (None, None)


# ---------------------------------------------------------------------------------------------- drives
# A drive: {"id", "path" (what is opened), "name", "size", "where" (shown: /dev/sdb, E:, disk4), "mounts"}

# Mount points that mean "the running system lives on this disk" (installed or live systems)
SYSTEM_MOUNTS = {"/", "/boot", "/boot/efi", "/efi", "/usr", "/var", "/home", "[SWAP]", "/run/live/medium",
                 "/lib/live/mount/medium", "/cdrom", "/run/initramfs/live", "/run/archiso/bootmnt",
                 "/run/initramfs/isoscan"}


def _mounts_of(node):
    mounts = node.get("mountpoints")
    if mounts is None:
        mounts = [node.get("mountpoint")]
    out = [m for m in mounts if m]
    for child in node.get("children") or []:
        out += _mounts_of(child)
    return out


def parse_lsblk(data, test=False):
    out = []
    for d in data.get("blockdevices", []):
        loop = d.get("type") == "loop"
        if d.get("type") != "disk" and not (test and loop):
            continue
        size = int(d.get("size") or 0)
        if size <= 0:
            continue
        tran = (d.get("tran") or "").lower()
        # removable flag or a USB / SD bus. (Not "hotplug": internal SATA ports often report that too.)
        if not (_truthy(d.get("rm")) or tran in ("usb", "mmc", "sd", "sdio") or (test and loop)):
            continue
        mounts = _mounts_of(d)
        if any(m in SYSTEM_MOUNTS for m in mounts):
            continue
        name = " ".join(x.strip() for x in (d.get("vendor"), d.get("model")) if x and x.strip())
        path = d.get("path") or "/dev/" + d["name"]
        out.append({"id": path, "path": path, "name": name or ("USB drive" if tran == "usb" else "Removable drive"),
                    "size": size, "where": path, "mounts": mounts})
    return out


def _lsblk(dev=None):
    for col in ("MOUNTPOINTS", "MOUNTPOINT"):          # MOUNTPOINTS needs util-linux 2.37 or newer
        r = run(["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,TYPE,TRAN,RM,VENDOR,MODEL," + col] + ([dev] if dev else []))
        if r.returncode == 0:
            return json.loads(r.stdout.decode("utf-8", "replace"))
    raise WriteError("Can't list the drives (lsblk failed): %s" % r.stderr.decode("utf-8", "replace").strip())


def linux_drives():
    return parse_lsblk(_lsblk(), TEST_DRIVES)


# Windows: removable disks on a USB / SD bus that are neither the boot disk nor the system disk.
WIN_LIST_PS = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
$buses = @('USB', 'SD', 'MMC')
if ($env:PLX_TEST_DRIVES -eq '1') { $buses += 'File Backed Virtual' }
$out = @()
foreach ($d in Get-Disk) {
  if ($d.IsBoot -or $d.IsSystem) { continue }
  if ($buses -notcontains [string]$d.BusType) { continue }
  $parts = @(Get-Partition -DiskNumber $d.Number)
  $letters = @($parts | Where-Object { [int][char]$_.DriveLetter -ne 0 } | ForEach-Object { [string]$_.DriveLetter })
  $vols = @($parts | ForEach-Object { $_.AccessPaths } | Where-Object { $_ -like '\\?\Volume*' })
  $out += [pscustomobject]@{ Number = [int]$d.Number; Name = [string]$d.FriendlyName; Size = [int64]$d.Size;
                             Bus = [string]$d.BusType; Letters = $letters; Volumes = $vols }
}
ConvertTo-Json -InputObject @($out) -Depth 3 -Compress
"""


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def parse_windows(text):
    data = json.loads(text or "[]")
    out = []
    for d in _as_list(data):
        size = int(d.get("Size") or 0)
        if size <= 0:
            continue
        n = int(d["Number"])
        letters = [str(x).rstrip(":\\") + ":" for x in _as_list(d.get("Letters")) if x]
        out.append({"id": "PhysicalDrive%d" % n, "number": n, "path": r"\\.\PhysicalDrive%d" % n,
                    "name": (d.get("Name") or "USB drive").strip(), "size": size,
                    "where": ", ".join(letters) or "disk %d" % n, "mounts": letters,
                    "volumes": [str(v) for v in _as_list(d.get("Volumes")) if v]})
    return out


def _powershell(script, timeout=60):
    r = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script], timeout)
    if r.returncode != 0:
        raise WriteError("Can't list the drives (PowerShell): %s" % r.stderr.decode("utf-8", "replace").strip()[:300])
    return r.stdout.decode("utf-8", "replace").strip().lstrip("\ufeff")


def windows_drives():
    return parse_windows(_powershell(WIN_LIST_PS))


# macOS: physical disks that are external, an SD card, or removable + ejectable; never the startup disk.
def parse_mac(listing, infos, boot_whole=None, test=False):
    out = []
    for d in listing.get("AllDisksAndPartitions", []):
        ident = d.get("DeviceIdentifier")
        info = infos.get(ident) or {}
        if not ident or ident == boot_whole:
            continue
        virtual = info.get("VirtualOrPhysical") == "Virtual"
        external = not info.get("Internal", True)
        sd = "secure digital" in str(info.get("BusProtocol", "")).lower()
        removable = (info.get("RemovableMedia") or info.get("Removable")) and info.get("Ejectable")
        forced = test and ident == os.environ.get("PLX_TEST_DISK")      # CI: a RAM disk, named exactly
        if virtual and not test:
            continue
        if not (external or sd or removable or (test and virtual) or forced):
            continue
        mounts = [p.get("MountPoint") for p in (d.get("Partitions") or []) + (d.get("APFSVolumes") or []) if p.get("MountPoint")]
        if d.get("MountPoint"):
            mounts.append(d["MountPoint"])
        if "/" in mounts:
            continue
        size = int(d.get("Size") or info.get("TotalSize") or info.get("Size") or 0)
        if size <= 0:
            continue
        out.append({"id": ident, "path": "/dev/r" + ident, "node": "/dev/" + ident,
                    "name": (info.get("MediaName") or "External drive").strip(), "size": size,
                    "where": ident, "mounts": mounts})
    return out


def _plist(cmd):
    r = run(cmd)
    if r.returncode != 0:
        raise WriteError("Can't list the drives (%s): %s" % (" ".join(cmd[:2]), r.stderr.decode("utf-8", "replace").strip()))
    return plistlib.loads(r.stdout)


def mac_drives():
    listing = _plist(["diskutil", "list", "-plist", "physical"] if not TEST_DRIVES else ["diskutil", "list", "-plist"])
    infos = {}
    for d in listing.get("AllDisksAndPartitions", []):
        try:
            infos[d["DeviceIdentifier"]] = _plist(["diskutil", "info", "-plist", d["DeviceIdentifier"]])
        except (WriteError, KeyError):
            pass
    boot = None
    try:
        b = _plist(["diskutil", "info", "-plist", "/"])
        stores = b.get("APFSPhysicalStores") or []
        store = stores[0].get("APFSPhysicalStore") if stores else b.get("ParentWholeDisk")
        boot = re.sub(r"s\d+$", "", store) if store else None
    except WriteError:
        pass
    return parse_mac(listing, infos, boot, TEST_DRIVES)


def list_drives():
    if IS_WIN:
        drives = windows_drives()
    elif IS_MAC:
        drives = mac_drives()
    else:
        drives = linux_drives()
    return sorted(drives, key=lambda d: d["where"])


def find_drive(drive_id):
    """Looks the drive up again (the privileged side never trusts what it was told)."""
    for d in list_drives():
        if d["id"] == drive_id:
            return d
    return None


def image_on_drive(image, drive):
    """True when the image file sits on the drive that is about to be erased."""
    p = os.path.abspath(image)
    if IS_WIN:
        return any(p.upper().startswith(m.upper()) for m in drive.get("mounts", []))
    return any(m not in ("[SWAP]",) and (p == m or p.startswith(m.rstrip("/") + "/")) for m in drive.get("mounts", []))


# ---------------------------------------------------------------------------------------------- devices
class _PosixDevice:
    def __init__(self, path, exclusive):
        flags = os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0) | (os.O_EXCL if exclusive else 0)
        try:
            self.fd = os.open(path, flags)
        except OSError as e:
            if e.errno == 16:   # EBUSY
                raise WriteError("The drive is still in use. Close any windows or programs using it and try again.")
            raise WriteError("Can't open the drive: %s" % (e.strerror or e))

    def write(self, buf):
        mv = memoryview(buf)
        while mv:
            n = os.write(self.fd, mv)
            mv = mv[n:]

    def read(self, n):
        out = bytearray()
        while len(out) < n:
            b = os.read(self.fd, n - len(out))
            if not b:
                break
            out += b
        return bytes(out)

    def rewind(self):
        os.lseek(self.fd, 0, os.SEEK_SET)

    def sync(self):
        try:
            os.fsync(self.fd)
        except OSError:
            pass                                    # raw devices on macOS write straight through

    def drop_cache(self):                           # so the check reads the drive, not memory
        if IS_LINUX:
            try:
                import fcntl
                fcntl.ioctl(self.fd, 0x1261)        # BLKFLSBUF
            except OSError:
                pass
            try:
                os.posix_fadvise(self.fd, 0, 0, os.POSIX_FADV_DONTNEED)
            except (OSError, AttributeError):
                pass

    def close(self):
        if IS_LINUX:
            try:
                import fcntl
                fcntl.ioctl(self.fd, 0x125F)        # BLKRRPART: the system reads the new partition table
            except OSError:
                pass
        os.close(self.fd)


if IS_WIN:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                     wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    _k32.DeviceIoControl.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    _k32.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    _k32.WriteFile.restype = wintypes.BOOL
    _k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    _k32.ReadFile.restype = wintypes.BOOL
    _k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
    _k32.SetFilePointerEx.restype = wintypes.BOOL
    _INVALID = wintypes.HANDLE(-1).value
    GENERIC_RW = 0x80000000 | 0x40000000
    SHARE_RW = 0x1 | 0x2
    OPEN_EXISTING = 3
    FSCTL_LOCK_VOLUME = 0x00090018
    FSCTL_DISMOUNT_VOLUME = 0x00090020
    IOCTL_DISK_UPDATE_PROPERTIES = 0x00070140
    IOCTL_DISK_DELETE_DRIVE_LAYOUT = 0x0007C100
    WIN_CHUNK = 1 << 20                  # 1 MiB per WriteFile: what USB sticks handle best
    WIN_RETRIES = 4                      # a write that hiccups is tried again, like Rufus does

    def _win_open(path):
        h = _k32.CreateFileW(path, GENERIC_RW, SHARE_RW, None, OPEN_EXISTING, 0, None)
        return None if h in (None, _INVALID) else h

    def _win_ioctl(h, code):
        got = wintypes.DWORD()
        return bool(_k32.DeviceIoControl(h, code, None, 0, None, 0, ctypes.byref(got), None))

    _WIN_ERRORS = {
        5: "Windows wouldn't allow writing to the drive. Close any windows or programs using it and try again.",
        19: "The drive is write-protected. If it has a lock switch, slide it to unlocked.",
        21: "The drive isn't ready. Unplug it, plug it back in and try again.",
        87: "Windows refused the write (invalid parameter).",
        1117: "The drive stopped responding (I/O error). Unplug it, plug it into a USB port on the computer itself "
              "(not a hub or extension cable) and try again. If it keeps happening, the drive may be failing.",
        1167: "The drive was unplugged.",
    }

    def _win_fail(what):
        code = ctypes.get_last_error()
        text = _WIN_ERRORS.get(code, ctypes.FormatError(code).strip() or "unknown error")
        return OSError(22 if code == 87 else 5, "%s (Windows error %d while %s)" % (text, code, what))

    class _WinDevice:
        r"""\\.\PhysicalDriveN through the Windows API directly: no C runtime in between, so nothing
        is ever translated as text and every write is the exact, sector-sized block we hand over."""
        def __init__(self, path):
            self.h = _win_open(path)
            if self.h is None:
                raise WriteError("Can't open the drive (Windows error %d). Run the installer as administrator."
                                 % ctypes.get_last_error())
            self.pos = 0
            self.head = None                 # the image's first MiB (its partition table), written last

        def clear_layout(self):
            """Remove the old partition table first (as Rufus and Etcher do), so Windows has no volumes left on the
            drive to remount or protect while the new image goes over them. Returns True if it worked."""
            ok = _win_ioctl(self.h, IOCTL_DISK_DELETE_DRIVE_LAYOUT)
            _win_ioctl(self.h, IOCTL_DISK_UPDATE_PROPERTIES)
            time.sleep(1.0)                                       # let Windows finish removing the old volumes
            return ok

        def _seek(self, offset):
            if not _k32.SetFilePointerEx(self.h, offset, None, 0):
                raise _win_fail("moving to position %d" % offset)
            self.pos = offset

        def write(self, buf):
            data = bytes(buf)
            if self.pos == 0 and self.head is None:
                # Hold back the start of the image, where its partition table is, until everything else is written:
                # otherwise Windows can notice the new partitions halfway and mount them, and then blocks our writes.
                self.head = data[:WIN_CHUNK]
                data = data[WIN_CHUNK:]
                self._seek(len(self.head))
            self._write(data)

        def _write(self, data):
            done = 0
            while done < len(data):
                part = data[done:done + WIN_CHUNK]
                chunk = ctypes.create_string_buffer(part, len(part))
                for attempt in range(WIN_RETRIES + 1):
                    got = wintypes.DWORD()
                    if _k32.WriteFile(self.h, chunk, len(part), ctypes.byref(got), None) and got.value == len(part):
                        break
                    err = _win_fail("writing at %s" % human(self.pos))
                    if attempt == WIN_RETRIES or ctypes.get_last_error() in (19, 1167):   # write-protected / unplugged
                        raise err
                    time.sleep(1.0 + attempt)
                    self._seek(self.pos)                      # try the same piece again from the same place
                self.pos += len(part)
                done += len(part)

        def read(self, n):
            out = bytearray()
            while len(out) < n:
                want = min(n - len(out), 1 << 24)
                buf = ctypes.create_string_buffer(want)
                got = wintypes.DWORD()
                if not _k32.ReadFile(self.h, buf, want, ctypes.byref(got), None):
                    raise _win_fail("reading back")
                if got.value == 0:
                    break
                out += buf.raw[:got.value]
            return bytes(out)

        def rewind(self):
            self._seek(0)

        def sync(self):
            if self.head is not None:
                end = self.pos
                self._seek(0)
                self._write(self.head)               # the partition table goes on last
                self.head = b""
                self._seek(end)
            _k32.FlushFileBuffers(self.h)

        def drop_cache(self):
            pass                                                 # raw disk handles aren't cached by Windows

        def close(self):
            _win_ioctl(self.h, IOCTL_DISK_UPDATE_PROPERTIES)     # Windows reads the new partition table
            _k32.CloseHandle(self.h)


def _volumes_of_disk(number):
    """Windows: the volumes on disk NUMBER now (GUID paths, else drive letters)."""
    text = _powershell(
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $p=@(Get-Partition -DiskNumber %d -ErrorAction SilentlyContinue); "
        "ConvertTo-Json -Compress -InputObject @{V=@($p | ForEach-Object { $_.AccessPaths } | Where-Object { $_ -like '\\\\?\\Volume*' }); "
        "L=@($p | Where-Object { [int][char]$_.DriveLetter -ne 0 } | ForEach-Object { [string]$_.DriveLetter })}" % int(number))
    data = json.loads(text or "{}")
    vols = [str(v).rstrip("\\") for v in _as_list(data.get("V")) if v]
    if not vols:
        vols = [r"\\.\%s:" % str(x).rstrip(":") for x in _as_list(data.get("L")) if x]
    return vols


def _win_take_volumes(number):
    """Windows: open, lock (waiting up to 5 s for files to close) and dismount each volume on disk NUMBER.
    Returns [(handle, locked)]."""
    out = []
    for v in _volumes_of_disk(number):
        h = _win_open(v)
        if h is None:
            continue
        locked = False
        for _ in range(10):
            if _win_ioctl(h, FSCTL_LOCK_VOLUME):
                locked = True
                break
            time.sleep(0.5)
        _win_ioctl(h, FSCTL_DISMOUNT_VOLUME)
        out.append((h, locked))
    return out


def _diskpart_clean(number):
    """Windows: remove all partitions from disk NUMBER with diskpart (it zeroes the first and last MB).
    Only ever called for the drive the user confirmed, after it was checked again. Returns True if it worked."""
    import tempfile
    fd, script = tempfile.mkstemp(suffix=".txt", prefix="plx-diskpart-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("select disk %d\nclean\nexit\n" % int(number))
        for attempt in range(3):                     # diskpart sometimes needs a second try right after a dismount
            try:
                if run(["diskpart", "/s", script], timeout=120).returncode == 0:
                    time.sleep(1.0)                  # let Windows finish removing the old volumes
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
            time.sleep(2.0)
        return False
    finally:
        try:
            os.remove(script)
        except OSError:
            pass


def _prepare(drive, report):
    """Take the drive away from the system: nothing may be mounted while it is overwritten. Returns what to keep open."""
    if os.environ.get("PLX_TEST_FILE"):
        return []
    if IS_WIN:
        n = int(drive["number"])
        # 1. lock and dismount every volume: Windows writes out what it has cached and lets go
        for h, _locked in _win_take_volumes(n):
            _k32.CloseHandle(h)
        # 2. remove every partition (as balenaEtcher does), so Windows has no volume left on the drive
        #    to mount again or to protect from writes while the image goes over it
        report("stage", "Clearing the drive...")
        drive["cleaned"] = _diskpart_clean(n)
        # 3. anything still there (the clean didn't work): keep it locked until the end
        handles, stuck = [], False
        for h, locked in _win_take_volumes(n):
            handles.append(h)
            stuck = stuck or not locked
        if stuck and not drive["cleaned"]:
            for h in handles:
                _k32.CloseHandle(h)
            raise WriteError("Windows is still using the drive. Close File Explorer windows and any programs "
                             "showing it, then try again. (Unplugging it and plugging it back in also helps.)")
        return handles
    if IS_MAC:
        r = run(["diskutil", "unmountDisk", "force", drive["node"]])
        if r.returncode != 0:
            raise WriteError("macOS could not unmount the drive: %s" % r.stderr.decode("utf-8", "replace").strip())
        return []
    # Linux: unmount every partition (deepest first), switch off swap on it
    data = _lsblk(drive["path"])
    nodes = []

    def walk(n):
        nodes.append(n)
        for c in n.get("children") or []:
            walk(c)
    for d in data.get("blockdevices", []):
        walk(d)
    for n in nodes:
        for m in sorted(_mounts_of({"mountpoints": n.get("mountpoints"), "mountpoint": n.get("mountpoint")}), key=len, reverse=True):
            if m == "[SWAP]":
                run(["swapoff", n.get("path") or "/dev/" + n["name"]])
            else:
                r = run(["umount", m])
                if r.returncode != 0:
                    raise WriteError("The drive is in use (%s). Close any files or windows open on it and try again." % m)
    return []


def _finish(drive, kept):
    if IS_WIN:
        for h in kept:
            _k32.CloseHandle(h)


def _open(drive):
    test = os.environ.get("PLX_TEST_FILE")
    if test:
        return _PosixDevice(test, False)
    if IS_WIN:
        dev = _WinDevice(drive["path"])
        if not drive.get("cleaned"):
            dev.clear_layout()                       # diskpart didn't manage it: remove the partition table directly
        return dev
    return _PosixDevice(drive["path"], exclusive=IS_LINUX)


def _blocks(stream):
    """BLOCK-sized pieces; the last one padded with zeros to a multiple of ALIGN."""
    buf = bytearray()
    while True:
        chunk = stream.read(BLOCK)
        if not chunk:
            break
        buf += chunk
        while len(buf) >= BLOCK:
            yield bytes(buf[:BLOCK])
            del buf[:BLOCK]
    if buf:
        yield bytes(buf) + b"\0" * ((-len(buf)) % ALIGN)


# ---------------------------------------------------------------------------------------------- writing
def write_image(image, drive_id, verify=True, report=None, cancelled=lambda: False, expect=None):
    """Writes IMAGE to the drive DRIVE_ID. report(kind, ...): ("stage", text), ("progress", "write"|"verify", done, total).
    Returns {"written": bytes, "checksum": "matched" | None, "verified": bool}. Raises WriteError."""
    report = report or (lambda *a: None)
    if os.environ.get("PLX_TEST_FILE"):
        test = os.environ["PLX_TEST_FILE"]
        drive = {"id": drive_id, "path": test, "name": "test file", "size": int(os.environ.get("PLX_TEST_SIZE", 1 << 40)),
                 "where": test, "mounts": []}
    else:
        drive = find_drive(drive_id)
    if not drive:
        raise WriteError("That drive isn't connected any more, or it isn't a removable drive.")
    info = image_info(image)
    if info["data_size"] and info["data_size"] > drive["size"]:
        raise WriteError("The drive is too small: the image needs %s and the drive has %s."
                         % (human(info["data_size"]), human(drive["size"])))
    if image_on_drive(image, drive):
        raise WriteError("The image file is on the drive you picked. Copy it somewhere else first (it would be erased).")
    if expect:                                        # pasted by the user: (algo, hex) or "algo:hex"
        algo, expected = expect if isinstance(expect, tuple) else parse_checksum(expect) or (None, None)
        source = "the checksum you entered"
    else:
        algo, expected, source = expected_checksum(image)
        source = "its published checksum (%s)" % os.path.basename(source) if source else None
    algo = algo or "sha256"
    checksum = None
    if expected and info["kind"] == "zip":            # check a .zip before anything is erased
        report("stage", "Checking the download...")
        if file_hashes(image, (algo,), report)[algo] != expected:
            raise WriteError("The image file doesn't match %s, so it is damaged or not the file you meant. "
                             "Download it again. (Nothing was written.)" % source)
        expected, checksum = None, "matched"

    report("stage", "Preparing the drive...")
    kept = _prepare(drive, report)
    dev = None
    try:
        dev = _open(drive)
        stream, raw = open_image(image, info["kind"], algo)
        total = info["data_size"] or info["file_size"]
        written, whash, last = 0, hashlib.sha256(), 0.0
        report("stage", "Writing...")
        report("progress", "write", 0, total)
        try:
            for blk in _blocks(stream):
                if cancelled():
                    raise Cancelled("Stopped. The drive is unusable until you write it again.")
                dev.write(blk)
                whash.update(blk)
                written += len(blk)
                now = time.monotonic()
                if now - last > 0.25:
                    report("progress", "write", min(written, total) if info["data_size"] else raw.pos, total)
                    last = now
            raw.drain()
        except (lzma.LZMAError, EOFError, OSError, gzip.BadGzipFile, zipfile.BadZipFile, zlib.error, ValueError) as e:
            if isinstance(e, OSError) and not isinstance(e, (EOFError, gzip.BadGzipFile)) and getattr(e, "errno", None):
                why = e.strerror or str(e)
                if "Windows error" in why:
                    raise WriteError("Writing to the drive failed: %s" % why)
                raise WriteError("Writing to the drive failed: %s. Try another USB port or drive." % why)
            raise WriteError("The image file is damaged or incomplete (%s). Download it again." % e)
        finally:
            raw.close()
        if written == 0:
            raise WriteError("The image is empty. Download it again.")
        report("progress", "write", total, total)
        report("stage", "Finishing writing (this can take a minute)...")
        dev.sync()
        if expected and raw.h.hexdigest() != expected:
            raise WriteError("The image file doesn't match %s, so it is damaged or not the file you meant. "
                             "Download it again, then write the drive again." % source)
        if verify:
            report("stage", "Checking what was written...")
            dev.drop_cache()
            dev.rewind()
            vhash, done, last = hashlib.sha256(), 0, 0.0
            while done < written:
                if cancelled():
                    raise Cancelled("Stopped while checking. The drive was written but not checked.")
                n = min(BLOCK, written - done)
                try:
                    b = dev.read(n)
                except OSError as e:
                    raise WriteError("Could not read the drive back: %s" % (e.strerror or e))
                if len(b) != n:
                    raise WriteError("Could not read the drive back. It may be faulty.")
                vhash.update(b)
                done += n
                now = time.monotonic()
                if now - last > 0.25:
                    report("progress", "verify", done, written)
                    last = now
            report("progress", "verify", written, written)
            if vhash.digest() != whash.digest():
                raise WriteError("The drive didn't keep what was written. It may be faulty, or smaller than it claims. "
                                 "Try another drive.")
    finally:
        if dev:
            dev.close()
        _finish(drive, kept)
    return {"written": written, "checksum": "matched" if expected else checksum, "verified": bool(verify)}


# ---------------------------------------------------------------------------------------------- helper
def helper_main(argv):
    """The privileged part, started by the window through pkexec (Linux) or osascript (macOS), or by hand:
    plx_installer --helper --image FILE --drive ID [--progress FILE|-] [--cancel FILE] [--no-verify]
    Progress lines (tab separated): stage TEXT | progress PHASE DONE TOTAL | done JSON | error TEXT | cancelled TEXT"""
    import argparse
    p = argparse.ArgumentParser(prog="plx_installer --helper")
    p.add_argument("--helper", action="store_true")
    p.add_argument("--image", required=True)
    p.add_argument("--drive", required=True)
    p.add_argument("--progress", default="-")
    p.add_argument("--cancel")
    p.add_argument("--no-verify", action="store_true")
    p.add_argument("--expect", help="a checksum the image must match (ALGO:HEX or just HEX)")
    a = p.parse_args(argv)
    if a.progress == "-":
        out = sys.stdout
    else:
        # a file the window made in its own private folder; never follow a link (this runs as root)
        fd = os.open(a.progress, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        out = os.fdopen(fd, "a", encoding="utf-8")

    def rep(kind, *vals):
        out.write("\t".join([kind] + [str(v).replace("\t", " ").replace("\n", " ") for v in vals]) + "\n")
        out.flush()

    try:
        if a.expect and not parse_checksum(a.expect):
            raise WriteError("That doesn't look like a checksum (SHA-256, SHA-512, SHA-1 or MD5).")
        res = write_image(a.image, a.drive, not a.no_verify, rep,
                          lambda: bool(a.cancel) and os.path.exists(a.cancel), a.expect)
        rep("done", json.dumps(res))
        return 0
    except Cancelled as e:
        rep("cancelled", str(e))
        return 3
    except WriteError as e:
        rep("error", str(e))
        return 2
    except Exception as e:                       # anything unexpected: still a readable line for the window
        rep("error", "Unexpected error: %s: %s" % (type(e).__name__, e))
        return 2
