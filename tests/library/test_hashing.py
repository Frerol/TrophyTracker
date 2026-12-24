from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zlib

from trophytracker.jobs import Cancellation
from trophytracker.library import HashResult, RomHasher
from trophytracker.library.disc import DamagedDisc, SECTOR
from trophytracker.library.formats import detect
from trophytracker.paths import AppPaths

from .test_library import md5


def _record(sector, length, name, directory=False):
    record = bytearray(33 + len(name) + (len(name) % 2 == 0))
    record[0] = len(record)
    struct.pack_into("<I", record, 2, sector)
    struct.pack_into("<I", record, 10, length)
    record[25] = 2 if directory else 0
    record[32] = len(name)
    record[33:33 + len(name)] = name
    return record


def _iso():
    data = bytearray(25 * SECTOR)
    for position, content in (
        (16 * SECTOR, b"\x01CD001\x01"),
        (16 * SECTOR + 156, _record(18, SECTOR * 2, b"\0", True)),
        (19 * SECTOR, _record(20, SECTOR, b"PSP_GAME", True)),
        (20 * SECTOR, _record(23, 5, b"param.sfo;1") + _record(21, SECTOR, b"sysdir", True)),
        (21 * SECTOR, _record(24, 4, b"eboot.bin;1")),
        (23 * SECTOR, b"PARAM"),
        (24 * SECTOR, b"BOOT"),
    ):
        data[position:position + len(content)] = content
    return data


def _cso(iso):
    offsets = []
    body = bytearray()
    length = len(iso) // SECTOR
    start = 32
    base = start + (length + 1) * 4
    for number in range(length):
        block = iso[number * SECTOR:(number + 1) * SECTOR]
        offset = (base + len(body)) // 2
        if number % 2:
            offsets.append(offset | (1 << 31))
            body.extend(block)
        else:
            offsets.append(offset)
            compressor = zlib.compressobj(wbits=-15)
            body.extend(compressor.compress(block) + compressor.flush())
            if len(body) % 2:
                body.append(0)
    offsets.append((base + len(body)) // 2)
    header = struct.pack("<4sIQIBB10x", b"CISO", start, len(iso), SECTOR, 1, 1)
    return header + struct.pack(f"<{len(offsets)}I", *offsets) + body


class HashingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = AppPaths(self.root)
        self.token = Cancellation()
        self.env = {"PATH": ""}
        self.hasher = RomHasher(self.paths, lambda: self.env)

    def file(self, name, contents):
        path = self.root / name
        path.write_bytes(contents)
        return path

    def test_psp_iso_cso_and_console_precedence(self):
        """LIB-08 LIB-10 LIB-15 LIB-16 LIB-17."""
        iso = self.file("Quarry.iso", _iso())
        cso = self.file("Quarry.cso", _cso(_iso()))
        gba = self.file("Spruce.GBA", b"other")
        transit = self.file("Transit.iso", b"other")
        self.assertEqual([detect(path, 21, self.token)[0] for path in (gba, iso, transit)],
                         [5, 41, 21])
        for path in (iso, cso):
            self.assertEqual(self.hasher.hash(path, 41, self.token),
                             HashResult(md5(b"PARAMBOOT"), "psp-disc"))
        no_boot = _iso()
        no_boot[21 * SECTOR] = 0
        path = self.file("NoBoot.iso", no_boot)
        self.assertEqual(detect(path, 21, self.token), (41, False))
        self.assertEqual(self.hasher.hash(path, 41, self.token).method, "whole-file")

    def test_cso_damaged_header_and_index_and_unsupported_version(self):
        """LIB-15 LIB-17."""
        path = self.file("Bad.cso", b"CISO")
        with self.assertRaises(DamagedDisc):
            self.hasher.hash(path, 41, self.token)
        for blocks, block_size in ((25, 0), (8_388_609, SECTOR), (25, SECTOR)):
            path.write_bytes(struct.pack("<4sIQIBB2x", b"CISO", 24, blocks * SECTOR,
                                         block_size, 1, 0))
            with self.assertRaises(DamagedDisc):
                self.hasher.hash(path, 41, self.token)
        path.write_bytes(struct.pack("<4sIQIBB2x", b"CISO", 24, 4096, SECTOR, 2, 0))
        self.assertEqual(self.hasher.hash(path, 41, self.token).method, "whole-file")

    def test_helper_late_availability_override_and_exact_output(self):
        """LIB-13 LIB-14 LIB-15."""
        path = self.file("Path With Spaces.pbp", b"backup")
        digest = md5(b"special")
        available = set()

        def which(name, **kwargs):
            return name if Path(name).parent.name in available or name in available else None

        with patch("trophytracker.library.hashing.shutil.which", side_effect=which):
            self.assertEqual(self.hasher.hash(path, 41, self.token),
                             HashResult(md5(b"backup"), "whole-file"))
            available.add("rahasher")
            with patch("trophytracker.library.hashing._run", return_value=b" " + digest.encode() + b"\n") as run:
                self.assertEqual(self.hasher.hash(path, 41, self.token), HashResult(digest, "rahasher"))
                command, env, token, timeout = run.call_args.args
                self.assertEqual(Path(command[0]).parent, self.root / "tools" / "rahasher")
                self.assertEqual(command[1:], ["41", str(path)])
                self.assertEqual((env, token, timeout), (self.env, self.token, 600))
            self.env["RETROCHEEVOS_RAHASHER"] = "custom"
            available.add("custom")
            for output in (None, b"noise " + digest.encode(), digest.upper().encode()):
                with patch("trophytracker.library.hashing._run", return_value=output) as run:
                    self.assertEqual(self.hasher.hash(path, 41, self.token).method, "whole-file")
                    self.assertEqual(run.call_args.args[0][0], "custom")

    def test_helper_process_failures(self):
        """LIB-14 falls back after startup, status, or timeout failures."""
        path = self.file("One.gba", b"backup")
        with patch.object(RomHasher, "_helper", return_value="fake"):
            with patch("trophytracker.child_process.spawn_child", side_effect=OSError):
                self.assertEqual(self.hasher.hash(path, 5, self.token).method, "whole-file")
            with (patch("trophytracker.child_process.spawn_child") as popen,
                  patch("trophytracker.library.hashing.os.killpg", create=True)):
                child = popen.return_value
                child.communicate.return_value = (md5(b"fake").encode(), None)
                child.returncode = 1
                self.assertEqual(self.hasher.hash(path, 5, self.token).method, "whole-file")
                child.communicate.side_effect = subprocess.TimeoutExpired("fake", 0.1)
                with patch("trophytracker.library.hashing.time.monotonic", side_effect=[0, 1, 601]):
                    self.assertEqual(self.hasher.hash(path, 5, self.token).method, "whole-file")
                self.assertTrue(child.wait.called)

    def test_dolphin_native_and_flatpak_conversion_and_cleanup(self):
        """LIB-18 LIB-19 LIB-49 passes the injected host environment to helpers."""
        path = self.file("Compressed Wii.rvz", b"RVZ")
        digest = md5(b"converted")
        for tool in ("dolphin-tool", "flatpak"):
            with self.subTest(tool=tool):
                calls, outputs = [], []

                def run(command, env, token, timeout, **kwargs):
                    calls.append((command, env, timeout))
                    if command[1] == "info":
                        return b""
                    if "convert" in command:
                        output = Path(command[command.index("-o") + 1])
                        outputs.append(output)
                        output.write_bytes(b"converted")
                        return b""
                    if command[-1].endswith(".iso"):
                        return digest.encode()
                    return None

                with (patch.object(RomHasher, "_helper", return_value="RAHasher"),
                      patch("trophytracker.library.hashing._which",
                            side_effect=lambda name, env: name if name == tool else None),
                      patch("trophytracker.library.hashing._run", side_effect=run)):
                    self.assertEqual(self.hasher.hash(path, 19, self.token),
                                     HashResult(digest, "converted-disc"))
                self.assertFalse(outputs[0].exists())
                conversion, env, timeout = next(call for call in calls if "convert" in call[0])
                self.assertEqual((env, timeout), (self.env, 180))
                self.assertEqual(conversion[-7:], [
                    "convert", "-i", str(path), "-o", str(outputs[0]), "-f", "iso",
                ])
                if tool == "flatpak":
                    self.assertEqual(calls[1][2], 5)
                    self.assertIn(f"--filesystem={path.parent}:ro", conversion)
                    self.assertIn(f"--filesystem={outputs[0].parent}:rw", conversion)
                    self.assertIn("--die-with-parent", conversion)

    def test_dolphin_containers_never_fall_back_to_whole_file_md5(self):
        """LIB-15: unsupported consoles and missing helpers leave the digest unknown."""
        for extension in ("rvz", "wia", "gcz"):
            path = self.file(f"Compressed.{extension}", b"Compressed disc")
            for console_id in (5, 16, 19, 41):
                with self.subTest(extension=extension, console_id=console_id):
                    with patch.object(RomHasher, "_helper", return_value=None):
                        result = self.hasher.hash(path, console_id, self.token)
                    self.assertEqual(result, HashResult(None, "unavailable"))
            with patch.object(RomHasher, "_helper", return_value="RAHasher"), patch.object(
                RomHasher, "_rahash", return_value=md5(path.read_bytes())
            ) as rahash:
                self.assertEqual(self.hasher.hash(path, 5, self.token), HashResult(None, "unavailable"))
                rahash.assert_not_called()

    def test_failed_or_incomplete_dolphin_conversion_has_no_fallback_digest(self):
        """LIB-18 LIB-19."""
        path = self.file("Compressed.gcz", b"GCZ")
        with (patch.object(RomHasher, "_helper", return_value="RAHasher"),
              patch("trophytracker.library.hashing._which", return_value="dolphin-tool"),
              patch("trophytracker.library.hashing._run", side_effect=[None, b""]) as run):
            self.assertEqual(self.hasher.hash(path, 16, self.token), HashResult(None, "unavailable"))
            self.assertEqual(run.call_count, 2)
        self.assertEqual(list(self.paths.cache("trophytracker-disc-hash").iterdir()), [])
