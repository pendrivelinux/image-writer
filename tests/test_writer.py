# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Pendrive Linux. Developed with AI assistance (Claude); see README.md.
"""Tests for plxwriter (no GUI). python3 -m unittest discover -s tests -v
The loop-device test needs Linux, root and losetup; it is skipped otherwise."""
import gzip
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import plxwriter as W  # noqa: E402
import plx_installer as P  # noqa: E402

MAIN = os.path.join(os.path.dirname(HERE), "plx_installer.py")


def make_image(path, size, seed=1):
    import random
    r = random.Random(seed)
    with open(path, "wb") as f:
        left = size
        while left:
            n = min(left, 1 << 20)
            # half random, half zeros: compresses a bit, like a real image
            f.write(bytes(r.getrandbits(8) for _ in range(n // 2)) + b"\0" * (n - n // 2))
            left -= n


def padded(data):
    return data + b"\0" * ((-len(data)) % W.ALIGN)


class Images(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        cls.raw = os.path.join(cls.d, "pendrivelinux-os-1.1.img")
        make_image(cls.raw, 3 * 1024 * 1024 + 1234)          # not a multiple of 4096 on purpose
        cls.data = open(cls.raw, "rb").read()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d)

    def xz(self, name, *opts):
        out = os.path.join(self.d, name)
        if opts:                                     # options only the xz program has (several blocks)
            with open(out, "wb") as o:
                subprocess.run(["xz", "-c", "-1"] + list(opts) + [self.raw], stdout=o, check=True)
        else:
            import lzma
            with open(out, "wb") as o:
                o.write(lzma.compress(self.data, format=lzma.FORMAT_XZ, preset=1))
        return out

    def test_xz_size_single(self):
        self.assertEqual(W.xz_uncompressed_size(self.xz("a.img.xz")), len(self.data))

    @unittest.skipUnless(shutil.which("xz"), "needs the xz program")
    def test_xz_size_many_blocks(self):
        self.assertEqual(W.xz_uncompressed_size(self.xz("b.img.xz", "-T2", "--block-size=262144")), len(self.data))

    def test_xz_size_two_streams(self):
        a = self.xz("c1.xz")
        two = os.path.join(self.d, "c.img.xz")
        with open(two, "wb") as o:
            o.write(open(a, "rb").read() + b"\0" * 8 + open(a, "rb").read())
        self.assertEqual(W.xz_uncompressed_size(two), 2 * len(self.data))

    def test_xz_size_not_xz(self):
        self.assertIsNone(W.xz_uncompressed_size(self.raw))

    def test_info_and_vtoy(self):
        i = W.image_info(self.xz("d.img.xz"))
        self.assertEqual((i["kind"], i["data_size"]), ("xz", len(self.data)))
        v = os.path.join(self.d, "x.img.vtoy")
        shutil.copy(self.raw, v)
        with self.assertRaises(W.WriteError):
            W.image_info(v)
        e = os.path.join(self.d, "empty.img")
        open(e, "wb").close()
        with self.assertRaises(W.WriteError):
            W.image_info(e)

    def test_sha256sums(self):
        sub = os.path.join(self.d, "sums")
        os.makedirs(sub, exist_ok=True)
        img = os.path.join(sub, "pendrivelinux-os-1.1.img.xz")
        open(img, "wb").write(b"x")
        h = hashlib.sha256(b"x").hexdigest()
        open(os.path.join(sub, "SHA256SUMS"), "w").write("%s  other.iso\n%s  release-1.1/pendrivelinux-os-1.1.img.xz\n" % ("0" * 64, h))
        self.assertEqual(W.expected_sha256(img)[0], h)
        os.remove(os.path.join(sub, "SHA256SUMS"))
        open(img + ".sha256", "w").write(h.upper() + "\n")
        self.assertEqual(W.expected_sha256(img)[0], h)
        os.remove(img + ".sha256")
        self.assertEqual(W.expected_sha256(img), (None, None))

    def write(self, image, verify=True, **env):
        target = os.path.join(self.d, "target.bin")
        open(target, "wb").close()
        old = dict(os.environ)
        os.environ.update({"PLX_TEST_FILE": target, **env})
        events = []
        try:
            res = W.write_image(image, "test", verify, lambda *a: events.append(a))
        finally:
            os.environ.clear()
            os.environ.update(old)
        return res, open(target, "rb").read(), events

    def test_write_raw_xz_gz(self):
        gz = os.path.join(self.d, "e.img.gz")
        with gzip.open(gz, "wb") as g:
            g.write(self.data)
        for img in (self.raw, self.xz("e.img.xz"), gz):
            res, out, ev = self.write(img)
            self.assertEqual(out, padded(self.data), img)
            self.assertTrue(res["verified"])
            self.assertEqual(res["written"], len(padded(self.data)))
            phases = {e[1] for e in ev if e[0] == "progress"}
            self.assertEqual(phases, {"write", "verify"})

    def test_bz2_zip(self):
        import bz2, zipfile
        b = os.path.join(self.d, "x.img.bz2")
        open(b, "wb").write(bz2.compress(self.data))
        z = os.path.join(self.d, "x.zip")
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("README.txt", "hello")
            zf.write(self.raw, "disk.img")
        self.assertEqual(W.image_info(z)["data_size"], len(self.data))
        for img in (b, z):
            res, out, _ = self.write(img)
            self.assertEqual(out, padded(self.data), img)
            self.assertTrue(res["verified"])
        two = os.path.join(self.d, "two.zip")
        with zipfile.ZipFile(two, "w") as zf:
            zf.writestr("a.img", b"1" * 4096)
            zf.writestr("b.iso", b"2" * 4096)
        with self.assertRaises(W.WriteError):
            W.image_info(two)

    def test_zip_checksum_checked_first(self):
        import zipfile
        sub = tempfile.mkdtemp(dir=self.d)
        z = os.path.join(sub, "os.zip")
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(self.raw, "os.img")
        good = hashlib.sha256(open(z, "rb").read()).hexdigest()
        open(os.path.join(sub, "SHA256SUMS"), "w").write("%s  os.zip\n" % good)
        self.assertEqual(self.write(z)[0]["checksum"], "matched")
        open(os.path.join(sub, "SHA256SUMS"), "w").write("%s  os.zip\n" % ("2" * 64))
        with self.assertRaises(W.WriteError) as c:
            self.write(z)
        self.assertIn("Nothing was written", str(c.exception))

    def test_boot_check(self):
        def disk(name, head):
            p = os.path.join(self.d, name)
            data = bytearray(0x10000)
            for off, b in head:
                data[off:off + len(b)] = b
            open(p, "wb").write(bytes(data))
            return W.image_info(p)
        hybrid = disk("hybrid.iso", [(0x8001, b"CD001"), (0x8028, b"DEBIAN_13"), (510, b"\x55\xaa")])
        self.assertTrue(hybrid["iso"]) ; self.assertIsNone(hybrid["warning"]); self.assertEqual(hybrid["label"], "DEBIAN_13")
        windows = disk("win.iso", [(0x8001, b"CD001"), (0x8028, b"CCCOMA_X64FRE_EN-US_DV9")])
        self.assertIn("Universal USB Installer", windows["warning"])
        gpt = disk("gpt.img", [(512, b"EFI PART")])
        self.assertFalse(gpt["iso"]); self.assertIsNone(gpt["warning"])
        self.assertIn("doesn't look like", disk("junk.bin", [])["warning"])
        # an ISO inside .xz is looked at too
        import lzma
        x = os.path.join(self.d, "win.iso.xz")
        open(x, "wb").write(lzma.compress(open(os.path.join(self.d, "win.iso"), "rb").read()))
        self.assertTrue(W.image_info(x)["warning"])

    def test_parse_checksum(self):
        h256 = hashlib.sha256(b"x").hexdigest()
        h512 = hashlib.sha512(b"x").hexdigest()
        self.assertEqual(W.parse_checksum(h256.upper()), ("sha256", h256))
        self.assertEqual(W.parse_checksum("sha256:" + h256), ("sha256", h256))
        self.assertEqual(W.parse_checksum("  %s *debian-13.iso\n" % h512), ("sha512", h512))
        self.assertEqual(W.parse_checksum("SHA256 (a.iso) = " + h256), ("sha256", h256))
        self.assertEqual(W.parse_checksum(hashlib.md5(b"x").hexdigest())[0], "md5")
        self.assertEqual(W.parse_checksum(hashlib.sha1(b"x").hexdigest())[0], "sha1")
        self.assertIsNone(W.parse_checksum("hello"))
        self.assertIsNone(W.parse_checksum("abc123"))
        self.assertIsNone(W.parse_checksum(h256 + "0"))           # 65 digits: not a checksum

    def test_file_hashes_and_published(self):
        got = W.file_hashes(self.raw)
        for a in W.ALGOS:
            self.assertEqual(got[a], hashlib.new(a, self.data).hexdigest())
        sub = tempfile.mkdtemp(dir=self.d)
        img = os.path.join(sub, "debian-13.iso")
        shutil.copy(self.raw, img)
        open(os.path.join(sub, "SHA512SUMS"), "w").write("%s  debian-13.iso\n" % got["sha512"])
        self.assertEqual(W.expected_checksum(img), ("sha512", got["sha512"], os.path.join(sub, "SHA512SUMS")))
        open(img + ".md5", "w").write(got["md5"] + "\n")
        self.assertEqual(W.expected_checksum(img)[0], "sha512")         # SUMS of a stronger kind comes first
        os.remove(os.path.join(sub, "SHA512SUMS"))
        self.assertEqual(W.expected_checksum(img)[:2], ("md5", got["md5"]))
        open(os.path.join(sub, "SHA256SUMS"), "w").write("SHA256 (debian-13.iso) = %s\n" % got["sha256"])
        self.assertEqual(W.expected_checksum(img)[:2], ("sha256", got["sha256"]))

    def test_expect_when_writing(self):
        good = W.file_hashes(self.raw)
        res, out, _ = self.write_expect(self.raw, "md5:" + good["md5"])
        self.assertEqual(res["checksum"], "matched")
        with self.assertRaises(W.WriteError) as c:
            self.write_expect(self.raw, "0" * 64)
        self.assertIn("the checksum you entered", str(c.exception))
        x = self.xz("k.img.xz")                                       # compressed: the .xz file's own checksum
        self.assertEqual(self.write_expect(x, W.file_hashes(x)["sha256"])[0]["checksum"], "matched")

    def write_expect(self, image, expect):
        target = os.path.join(self.d, "target.bin")
        open(target, "wb").close()
        old = dict(os.environ)
        os.environ["PLX_TEST_FILE"] = target
        try:
            return W.write_image(image, "test", True, None, lambda: False, expect), None, None
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_cli_checksum(self):
        h = W.file_hashes(self.raw)
        r = subprocess.run([sys.executable, MAIN, "--checksum", self.raw], capture_output=True, text=True, check=True)
        self.assertIn(h["sha256"], r.stdout)
        self.assertIn(h["md5"], r.stdout)
        r = subprocess.run([sys.executable, MAIN, "--checksum", self.raw, h["sha1"]], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "SHA-1 matches"))
        r = subprocess.run([sys.executable, MAIN, "--checksum", self.raw, "f" * 64], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        target = os.path.join(self.d, "h2.bin")
        open(target, "wb").close()
        r = subprocess.run([sys.executable, MAIN, "--helper", "--image", self.raw, "--drive", "x", "--progress", "-",
                            "--expect", "sha256:" + "e" * 64], env=dict(os.environ, PLX_TEST_FILE=target),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("checksum you entered", r.stdout)

    def test_too_small(self):
        with self.assertRaises(W.WriteError) as c:
            self.write(self.raw, PLX_TEST_SIZE="1000")
        self.assertIn("too small", str(c.exception))

    def test_checksum(self):
        sub = tempfile.mkdtemp(dir=self.d)
        img = os.path.join(sub, "pendrivelinux-os-1.1.img.xz")
        shutil.copy(self.xz("f.img.xz"), img)
        good = hashlib.sha256(open(img, "rb").read()).hexdigest()
        open(os.path.join(sub, "SHA256SUMS"), "w").write("%s  pendrivelinux-os-1.1.img.xz\n" % good)
        self.assertEqual(self.write(img)[0]["checksum"], "matched")
        open(os.path.join(sub, "SHA256SUMS"), "w").write("%s  pendrivelinux-os-1.1.img.xz\n" % ("1" * 64))
        with self.assertRaises(W.WriteError) as c:
            self.write(img)
        self.assertIn("checksum", str(c.exception))

    def test_damaged_xz(self):
        bad = os.path.join(self.d, "bad.img.xz")
        b = bytearray(open(self.xz("g.img.xz"), "rb").read())
        bad_bytes = b[: len(b) // 2]
        open(bad, "wb").write(bad_bytes)
        with self.assertRaises(W.WriteError) as c:
            self.write(bad)
        self.assertIn("damaged", str(c.exception))

    def test_helper_and_cancel(self):
        target = os.path.join(self.d, "h.bin")
        open(target, "wb").close()
        prog = os.path.join(self.d, "progress")
        env = dict(os.environ, PLX_TEST_FILE=target)
        r = subprocess.run([sys.executable, MAIN, "--helper", "--image", self.raw, "--drive", "x", "--progress", prog], env=env)
        lines = [l.split("\t") for l in open(prog).read().splitlines()]
        self.assertEqual(r.returncode, 0)
        self.assertEqual(lines[-1][0], "done")
        self.assertTrue(json.loads(lines[-1][1])["verified"])
        self.assertIn("stage", [l[0] for l in lines])
        cancel = os.path.join(self.d, "cancel")
        open(cancel, "w").close()
        r = subprocess.run([sys.executable, MAIN, "--helper", "--image", self.raw, "--drive", "x", "--progress", "-",
                            "--cancel", cancel], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 3)
        self.assertTrue(r.stdout.splitlines()[-1].startswith("cancelled\t"))

    @unittest.skipIf(sys.platform == "win32", "symlinks need extra rights on Windows; the helper never runs from a file there")
    def test_progress_file_link_refused(self):
        link = os.path.join(self.d, "plink")
        os.symlink(os.path.join(self.d, "elsewhere"), link)
        r = subprocess.run([sys.executable, MAIN, "--helper", "--image", self.raw, "--drive", "x", "--progress", link],
                           env=dict(os.environ, PLX_TEST_FILE=os.path.join(self.d, "t2")), capture_output=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.d, "elsewhere")))

    def test_cli_info(self):
        r = subprocess.run([sys.executable, MAIN, "--info", self.xz("h.img.xz")], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(r.stdout)["data_size"], len(self.data))


class Drives(unittest.TestCase):
    def test_lsblk(self):
        data = {"blockdevices": [
            {"name": "sda", "path": "/dev/sda", "size": 500107862016, "type": "disk", "tran": "sata", "rm": False,
             "vendor": "ATA", "model": "Samsung SSD", "mountpoints": [None],
             "children": [{"name": "sda2", "path": "/dev/sda2", "type": "part", "mountpoints": ["/"]}]},
            {"name": "sdb", "path": "/dev/sdb", "size": 32015679488, "type": "disk", "tran": "usb", "rm": True,
             "vendor": "Kingston", "model": "DataTraveler 3.0 ", "mountpoints": [None],
             "children": [{"name": "sdb1", "path": "/dev/sdb1", "type": "part", "mountpoints": ["/media/u/STICK"]}]},
            {"name": "sdc", "path": "/dev/sdc", "size": 64000000000, "type": "disk", "tran": "usb", "rm": "1",
             "vendor": None, "model": "Running stick", "mountpoint": None,
             "children": [{"name": "sdc3", "type": "part", "mountpoint": "/run/live/medium"}]},
            {"name": "sdd", "path": "/dev/sdd", "size": 2000000000000, "type": "disk", "tran": "sata", "rm": False,
             "hotplug": True, "mountpoints": [None]},
            {"name": "mmcblk0", "path": "/dev/mmcblk0", "size": 15931539456, "type": "disk", "tran": None, "rm": True,
             "mountpoints": [None]},
            {"name": "sde", "path": "/dev/sde", "size": 0, "type": "disk", "tran": "usb", "rm": True},
            {"name": "loop0", "path": "/dev/loop0", "size": 1000, "type": "loop"},
            {"name": "nvme0n1", "path": "/dev/nvme0n1", "size": 1000, "type": "disk", "tran": "nvme", "rm": False}]}
        got = W.parse_lsblk(data)
        self.assertEqual([d["path"] for d in got], ["/dev/sdb", "/dev/mmcblk0"])
        self.assertEqual(got[0]["name"], "Kingston DataTraveler 3.0")
        self.assertEqual(got[0]["mounts"], ["/media/u/STICK"])
        self.assertIn("/dev/loop0", [d["path"] for d in W.parse_lsblk(data, test=True)])

    def test_windows(self):
        one = json.dumps({"Number": 2, "Name": "SanDisk Ultra", "Size": 30752636928, "Bus": "USB",
                          "Letters": "E", "Volumes": "\\\\?\\Volume{abc}\\"})
        d = W.parse_windows(one)
        self.assertEqual((d[0]["id"], d[0]["path"], d[0]["where"]), ("PhysicalDrive2", "\\\\.\\PhysicalDrive2", "E:"))
        self.assertEqual(d[0]["volumes"], ["\\\\?\\Volume{abc}\\"])
        many = json.dumps([{"Number": 3, "Name": "Card", "Size": 0, "Letters": []},
                           {"Number": 4, "Name": "Stick", "Size": 8e9, "Letters": ["F", "G"], "Volumes": []}])
        d = W.parse_windows(many)
        self.assertEqual([(x["id"], x["where"]) for x in d], [("PhysicalDrive4", "F:, G:")])
        self.assertEqual(W.parse_windows("[]"), [])

    def test_mac(self):
        listing = {"AllDisksAndPartitions": [
            {"DeviceIdentifier": "disk0", "Size": 500e9, "Partitions": [{"DeviceIdentifier": "disk0s2"}]},
            {"DeviceIdentifier": "disk4", "Size": 32e9, "Partitions": [{"DeviceIdentifier": "disk4s1", "MountPoint": "/Volumes/STICK"}]},
            {"DeviceIdentifier": "disk5", "Size": 16e9, "Partitions": []},
            {"DeviceIdentifier": "disk6", "Size": 1e9, "Partitions": []},
            {"DeviceIdentifier": "disk7", "Size": 2e12, "Partitions": []}]}
        infos = {"disk0": {"Internal": True},
                 "disk4": {"Internal": False, "MediaName": "SanDisk Cruzer"},
                 "disk5": {"Internal": True, "BusProtocol": "Secure Digital", "MediaName": "SD Card Reader"},
                 "disk6": {"Internal": False, "VirtualOrPhysical": "Virtual"},
                 "disk7": {"Internal": False, "MediaName": "Boot disk"}}
        got = W.parse_mac(listing, infos, boot_whole="disk7")
        self.assertEqual([(d["id"], d["path"], d["node"]) for d in got],
                         [("disk4", "/dev/rdisk4", "/dev/disk4"), ("disk5", "/dev/rdisk5", "/dev/disk5")])
        self.assertEqual(got[0]["mounts"], ["/Volumes/STICK"])
        self.assertIn("disk6", [d["id"] for d in W.parse_mac(listing, infos, "disk7", test=True)])
        # plist round trip (what diskutil prints)
        self.assertEqual(plistlib.loads(plistlib.dumps(listing))["AllDisksAndPartitions"][1]["DeviceIdentifier"], "disk4")

    @unittest.skipIf(sys.platform == "win32", "POSIX paths")
    def test_image_on_drive(self):
        d = {"mounts": ["/media/u/STICK"]}
        self.assertTrue(W.image_on_drive("/media/u/STICK/os.img.xz", d))
        self.assertFalse(W.image_on_drive("/media/u/STICK2/os.img.xz", d))

    def test_applescript(self):
        s = P.applescript_admin(["/Applications/PendriveLinux Image Writer.app/Contents/MacOS/x", "--image",
                                 '/Users/a/My "odd" file\\.img.xz'])
        self.assertTrue(s.startswith('do shell script "'))
        self.assertTrue(s.endswith("with administrator privileges"))
        inner = s[len('do shell script "'):s.index('" with prompt')]
        unescaped = inner.replace('\\"', '"').replace("\\\\", "\\")
        import shlex
        self.assertEqual(shlex.split(unescaped)[2], '/Users/a/My "odd" file\\.img.xz')

    def test_settings_and_names(self):
        d = tempfile.mkdtemp()
        old = os.environ.get("XDG_CONFIG_HOME"), os.environ.get("LOCALAPPDATA")
        os.environ["XDG_CONFIG_HOME"] = os.environ["LOCALAPPDATA"] = d
        try:
            self.assertEqual(P.load_settings(), {})
            P.save_settings({"disclaimer_dont_show_again": True})
            self.assertTrue(P.load_settings()["disclaimer_dont_show_again"])
            open(P.settings_path(), "w").write("not json")
            self.assertEqual(P.load_settings(), {})
        finally:
            for k, v in zip(("XDG_CONFIG_HOME", "LOCALAPPDATA"), old):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            shutil.rmtree(d)
        long = "pendrivelinux-os-1.1-aurora-amd64-persistent-2026-12-09.img.xz"
        self.assertEqual(len(P.short_name(long)), 46)
        self.assertTrue(P.short_name(long).endswith("2026-12-09.img.xz"))
        self.assertEqual(P.short_name("os.img"), "os.img")

    def test_breathing_dot(self):
        frames = P.breath_frames(14)
        self.assertEqual(len(frames), P.BREATH_FRAMES)
        peak = max(max(max(r) for r in f) for f in frames)
        self.assertGreater(peak, 0.9)
        rows = P.blend_rows(frames[7], "#fbb01a", "#ffffff")
        self.assertEqual(len(rows), 14)
        self.assertTrue(all(len(r.split()) == 14 for r in rows))

    def test_human(self):
        self.assertEqual(W.human(32015679488), "32 GB")
        self.assertEqual(W.human(1500000000), "1.5 GB")
        self.assertEqual(W.human(512), "512 bytes")


class Theme(unittest.TestCase):
    """The light and dark palettes, and the light/dark choice."""

    @staticmethod
    def ratio(a, b):
        def lum(h):
            c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        hi, lo = sorted((lum(a), lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    def test_same_keys(self):
        self.assertEqual(set(P.LIGHT), set(P.DARK))
        self.assertTrue(set(P.REMAP) <= set(P.LIGHT))

    def test_remap_colours_unique(self):
        # switching themes recognises a plain widget's role by its colour, so these must differ in each palette
        for pal in (P.LIGHT, P.DARK):
            values = [pal[k].lower() for k in P.REMAP]
            self.assertEqual(len(values), len(set(values)), pal)

    def test_contrast(self):
        # text: WCAG AA, 4.5:1
        text = [("text", "bg"), ("text", "soft"), ("text", "field"), ("text", "sel"), ("muted", "bg"),
                ("amber_text", "bg"), ("red", "bg"), ("green", "bg"), ("link", "bg"), ("on_amber", "amber"),
                ("on_amber", "amber_hover"), ("on_amber", "amber_down"), ("on_danger", "danger"),
                ("on_danger", "danger_hover"), ("on_danger", "danger_down"), ("text", "red_soft"),
                ("card_muted", "red_soft"), ("text", "line")]
        for name, pal in (("light", P.LIGHT), ("dark", P.DARK)):
            for fg, bg in text:
                self.assertGreaterEqual(self.ratio(pal[fg], pal[bg]), 4.5, "%s: %s on %s" % (name, fg, bg))
        # dark only (light keeps its original look): the progress bar against its track, and disabled buttons
        self.assertGreaterEqual(self.ratio(P.DARK["amber"], P.DARK["track"]), 3)
        self.assertGreaterEqual(self.ratio(P.DARK["off_text"], P.DARK["off"]), 3)

    def test_choice(self):
        self.assertEqual(P.theme_choice({}), "system")
        self.assertEqual(P.theme_choice({"theme": "dark"}), "dark")
        self.assertEqual(P.theme_choice({"theme": "purple"}), "system")
        self.assertEqual(P.resolve_theme("light", "dark"), "light")
        self.assertEqual(P.resolve_theme("dark", "light"), "dark")
        self.assertEqual(P.resolve_theme("system", "dark"), "dark")
        self.assertIn(P.system_theme(), ("light", "dark"))

    def test_kde_colours(self):
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "kdeglobals")
            with open(path, "w") as f:
                f.write("[General]\nColorScheme=BreezeDark\n\n[Colors:Window]\nBackgroundNormal=32,35,38\n")
            self.assertTrue(P._kde_dark(path))
            with open(path, "w") as f:
                f.write("[Colors:Window]\nBackgroundNormal=239,240,241\n")
            self.assertFalse(P._kde_dark(path))
            self.assertIsNone(P._kde_dark(os.path.join(d, "missing")))
        finally:
            shutil.rmtree(d)

    def test_dark_badges(self):
        assets = os.path.join(os.path.dirname(HERE), "assets")
        for n in ["badge-done"] + ["badge%d%s" % (i, s) for i in (1, 2, 3) for s in ("", "-dim")]:
            for sfx in ("", "@2x"):
                self.assertTrue(os.path.exists(os.path.join(assets, "%s-dark%s.png" % (n, sfx))), n)


@unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0 and shutil.which("losetup"), "needs Linux, root, losetup")
class LoopDevice(unittest.TestCase):
    """A real block device, mounted when writing starts: the writer must unmount it, write, and verify."""

    def test_write_to_mounted_loop(self):
        d = tempfile.mkdtemp()
        back = os.path.join(d, "disk.bin")
        with open(back, "wb") as f:
            f.truncate(64 * 1024 * 1024)
        dev = subprocess.run(["losetup", "-f", "--show", back], capture_output=True, text=True, check=True).stdout.strip()
        mnt = os.path.join(d, "mnt")
        os.makedirs(mnt)
        try:
            subprocess.run(["mkfs.ext4", "-q", "-F", dev], check=True)
            subprocess.run(["mount", dev, mnt], check=True)
            img = os.path.join(d, "pendrivelinux-os-1.1.img")
            make_image(img, 5 * 1024 * 1024 + 7, seed=3)
            xz = img + ".xz"
            with open(xz, "wb") as o:
                subprocess.run(["xz", "-c", "-1", img], stdout=o, check=True)
            env = dict(os.environ, PLX_TEST_DRIVES="1")
            listed = json.loads(subprocess.run([sys.executable, MAIN, "--list"], env=env, capture_output=True, text=True, check=True).stdout)
            mine = [x for x in listed if x["path"] == dev]
            self.assertTrue(mine, listed)
            self.assertIn(mnt, mine[0]["mounts"])
            r = subprocess.run([sys.executable, MAIN, "--helper", "--image", xz, "--drive", dev], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(r.stdout.splitlines()[-1].startswith("done\t"))
            self.assertNotIn(mnt, open("/proc/mounts").read())
            data = open(img, "rb").read()
            with open(dev, "rb") as f:
                self.assertEqual(f.read(len(padded(data))), padded(data))
            # image on the drive itself is refused
            subprocess.run(["mkfs.ext4", "-q", "-F", dev], check=True)
            subprocess.run(["mount", dev, mnt], check=True)
            shutil.copy(xz, os.path.join(mnt, "os.img.xz"))
            r = subprocess.run([sys.executable, MAIN, "--helper", "--image", os.path.join(mnt, "os.img.xz"), "--drive", dev],
                               env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("on the drive you picked", r.stdout)
        finally:
            subprocess.run(["umount", mnt], capture_output=True)
            subprocess.run(["losetup", "-d", dev], capture_output=True)
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
