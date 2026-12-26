import errno
from itertools import count
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zlib

from trophytracker.errors import Cancelled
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
        self.paths = AppPaths(self.root / "data")
        self.checkout = self.root / "checkout"
        self.enterContext(patch("trophytracker.paths.checkout_root",
                                return_value=self.checkout))
        self.token = Cancellation()
        self.env = {"PATH": ""}
        self.hasher = RomHasher(self.paths, lambda: self.env)

    def file(self, name, contents):
        path = self.root / name
        path.write_bytes(contents)
        return path

    def fake_helper(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        name = "RAHasher.exe" if os.name == "nt" else "RAHasher"
        path = folder / name
        path.write_bytes(b"fake helper")
        if os.name != "nt":
            path.chmod(0o755)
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
                self.assertEqual(Path(command[0]).parent, self.checkout / "tools" / "rahasher")
                self.assertEqual(command[1:], ["41", str(path)])
                self.assertEqual((env, token, timeout), (self.env, self.token, 600))
            self.env["RETROCHEEVOS_RAHASHER"] = "custom"
            available.add("custom")
            for output in (None, b"noise " + digest.encode(), digest.upper().encode()):
                with patch("trophytracker.library.hashing._run", return_value=output) as run:
                    self.assertEqual(self.hasher.hash(path, 41, self.token).method, "whole-file")
                    self.assertEqual(run.call_args.args[0][0], "custom")

    def test_checkout_helper_locations_ignore_data_root(self):
        """LIB-13: a source checkout searches tools/rahasher then tools."""
        self.assertNotEqual(self.paths.root, self.checkout)
        self.fake_helper(self.paths.root / "tools" / "rahasher")
        current = self.fake_helper(self.checkout / "tools" / "rahasher")
        legacy = self.fake_helper(self.checkout / "tools")
        self.assertEqual(Path(self.hasher._helper({"PATH": ""})).resolve(),
                         current.resolve())
        current.unlink()
        self.assertEqual(Path(self.hasher._helper({"PATH": ""})).resolve(),
                         legacy.resolve())

    def test_helper_override_wins_over_checkout(self):
        """LIB-13: RETROCHEEVOS_RAHASHER takes precedence over the checkout."""
        checkout_helper = self.fake_helper(self.checkout / "tools" / "rahasher")
        override = self.fake_helper(self.root / "override")
        found = self.hasher._helper({
            "PATH": "", "RETROCHEEVOS_RAHASHER": str(override),
        })
        self.assertEqual(Path(found).resolve(), override.resolve())
        self.assertNotEqual(Path(found).resolve(), checkout_helper.resolve())

    def test_path_helper_used_when_checkout_has_no_helper(self):
        """LIB-13: missing checkout tools are skipped before PATH is searched."""
        self.checkout.mkdir()
        self.fake_helper(self.paths.root / "tools" / "rahasher")
        path_helper = self.fake_helper(self.root / "bin")
        found = self.hasher._helper({"PATH": str(self.root / "bin")})
        self.assertEqual(Path(found).resolve(), path_helper.resolve())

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
                with patch("trophytracker.library.hashing.time.monotonic", side_effect=count()):
                    self.assertEqual(self.hasher.hash(path, 5, self.token).method, "whole-file")
                self.assertTrue(child.wait.called)

    def test_sleep_during_hashing_does_not_use_up_the_time_limit(self):
        """LIB-14: W-06, a long gap between polls is not helper running time."""
        path = self.file("One.gba", b"backup")
        with (patch.object(RomHasher, "_helper", return_value="fake"),
              patch("trophytracker.child_process.spawn_child") as popen,
              patch("trophytracker.library.hashing.os.killpg", create=True),
              patch("trophytracker.library.hashing.time.monotonic", side_effect=[0, 1, 1051])):
            child = popen.return_value
            child.returncode = 0
            child.communicate.side_effect = [
                subprocess.TimeoutExpired("fake", 0.1), (md5(b"special").encode(), None)]
            self.assertEqual(self.hasher.hash(path, 5, self.token),
                             HashResult(md5(b"special"), "rahasher"))

    @unittest.skipUnless(os.name == "nt", "Windows code pages")
    def test_names_outside_the_code_page_reach_the_helper(self):
        """LIB-14 LIB-15: W-04, the helper gets a path it can open, with or without 8.3 names."""
        folder = self.root / "\u30dd\u30b1"
        folder.mkdir()
        path = folder / "\u0141 Quest.sfc"
        path.write_bytes(b"rom")
        for short_names in (True, False):
            seen = []

            def run(command, env, token, timeout, **kwargs):
                command[2].encode("mbcs")
                seen.append(Path(command[2]))
                self.assertEqual(seen[0].read_bytes(), b"rom")
                self.assertEqual(seen[0].suffix.casefold(), ".sfc")
                return md5(b"special").encode()

            no_short = patch("trophytracker.library.hashing._short_path", return_value=None)
            with (self.subTest(short_names=short_names), patch.object(RomHasher, "_helper", return_value="fake"),
                  patch("trophytracker.library.hashing._run", side_effect=run)):
                if not short_names:
                    self.enterContext(no_short)
                self.assertEqual(self.hasher.hash(path, 3, self.token), HashResult(md5(b"special"), "rahasher"))
                self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0].exists())
        self.assertEqual(path.read_bytes(), b"rom")

    def test_failed_helper_copy_keeps_the_other_hashing_paths(self):
        """LIB-15 LIB-16 LIB-19: W-04, only files with no other way to be hashed report the failure."""
        error = OSError(errno.ENOSPC, "No space left")
        with (patch.object(RomHasher, "_helper", return_value="fake"),
              patch.object(RomHasher, "_helper_path", side_effect=error),
              patch.object(RomHasher, "_convert", return_value=None) as convert,
              patch("trophytracker.library.hashing.psp_disc", return_value="a" * 32) as psp):
            rvz = self.file("Disc.rvz", b"RVZ")
            self.assertEqual(self.hasher.hash(rvz, 16, self.token), HashResult(None, "unavailable"))
            convert.return_value = "b" * 32
            self.assertEqual(self.hasher.hash(rvz, 16, self.token), HashResult("b" * 32, "converted-disc"))
            iso = self.file("Disc.iso", b"iso")
            self.assertEqual(self.hasher.hash(iso, 41, self.token), HashResult("a" * 32, "psp-disc"))
            psp.return_value = None
            for path, console_id in ((iso, 41), (self.file("One.sfc", b"rom"), 3)):
                with self.subTest(path=path.name), self.assertRaises(OSError):
                    self.hasher.hash(path, console_id, self.token)

    @unittest.skipUnless(os.name == "nt", "Windows tool name")
    def test_windows_dolphin_tool_is_found_beside_the_configured_dolphin(self):
        """LIB-18: W-07, DolphinTool.exe is used from PATH or the configured Dolphin folder."""
        folder = self.root / "Dolphin-x64"
        folder.mkdir()
        tool = folder / "DolphinTool.exe"
        tool.write_bytes(b"fake")
        self.assertIsNone(self.hasher._dolphin_tool(self.env))
        self.assertEqual(Path(self.hasher._dolphin_tool({"PATH": str(folder)})), tool)
        hasher = RomHasher(self.paths, lambda: self.env, lambda: (self.root, folder))
        self.assertEqual(Path(hasher._dolphin_tool(self.env)), tool)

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
              patch("trophytracker.library.hashing._run", side_effect=[None, b""]) as run,
              self.assertLogs("trophytracker.library.hashing", level="WARNING") as logs):
            self.assertEqual(self.hasher.hash(path, 16, self.token), HashResult(None, "unavailable"))
            self.assertEqual(run.call_count, 2)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("conversion failed or timed out", logs.output[0])
        self.assertEqual(list(self.paths.cache("trophytracker-disc-hash").iterdir()), [])

    def test_conversion_ignores_writable_large_runtime_folder(self):
        """LIB-19: temporary ISOs use application cache space, never XDG_RUNTIME_DIR."""
        runtime = self.root / "runtime"
        runtime.mkdir()
        env = {"PATH": "", "XDG_RUNTIME_DIR": str(runtime)}
        hasher = RomHasher(self.paths, lambda: env)
        path = self.file("Compressed Wii.rvz", b"RVZ")
        digest = md5(b"converted")
        outputs = []

        def run(command, env, token, timeout, **kwargs):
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
                    side_effect=lambda name, env: name if name == "dolphin-tool" else None),
              patch("trophytracker.library.hashing._run", side_effect=run),
              patch("trophytracker.library.hashing.shutil.disk_usage",
                    return_value=SimpleNamespace(total=2 * 1024**3, used=0,
                                                 free=2 * 1024**3))):
            self.assertEqual(hasher.hash(path, 19, self.token),
                             HashResult(digest, "converted-disc"))
        self.assertEqual(len(outputs), 1)
        self.assertTrue(outputs[0].is_relative_to(
            self.paths.cache("trophytracker-disc-hash")))
        self.assertFalse(outputs[0].is_relative_to(runtime))
        self.assertFalse(outputs[0].exists())
        self.assertEqual(list(runtime.iterdir()), [])

    def test_conversion_failures_log_one_warning_with_cause_and_no_full_path(self):
        """LIB-18 LIB-19: failure causes are logged once without the user's full ROM path."""
        folder = self.root / "private"
        folder.mkdir()
        path = self.file("private/Secret Disc.rvz", b"RVZ")

        with self.subTest(reason="helper missing"):
            with (patch.object(RomHasher, "_helper", return_value=None),
                  self.assertLogs("trophytracker.library.hashing", level="WARNING") as logs):
                self.assertEqual(self.hasher.hash(path, 19, self.token),
                                 HashResult(None, "unavailable"))
            self.assertEqual(len(logs.records), 1)
            self.assertIn("required tool is missing", logs.output[0])
            self.assertIn("RAHasher is not available", logs.output[0])
            self.assertNotIn(str(path), logs.output[0])

        with self.subTest(reason="dolphin tool missing"):
            with (patch.object(RomHasher, "_helper", return_value="RAHasher"),
                  patch("trophytracker.library.hashing._which", return_value=None),
                  patch("trophytracker.library.hashing._run", return_value=None),
                  self.assertLogs("trophytracker.library.hashing", level="WARNING") as logs):
                self.assertEqual(self.hasher.hash(path, 19, self.token),
                                 HashResult(None, "unavailable"))
            self.assertEqual(len(logs.records), 1)
            self.assertIn("required tool is missing", logs.output[0])
            self.assertIn("dolphin-tool", logs.output[0])
            self.assertIn("Flatpak", logs.output[0])
            self.assertNotIn(str(path), logs.output[0])

        with self.subTest(reason="conversion failed or timed out"):
            outputs = []

            def failed_run(command, env, token, timeout, **kwargs):
                if "convert" in command:
                    output = Path(command[command.index("-o") + 1])
                    outputs.append(output)
                    output.write_bytes(b"partial")
                return None

            with (patch.object(RomHasher, "_helper", return_value="RAHasher"),
                  patch("trophytracker.library.hashing._which",
                        side_effect=lambda name, env: name if name == "dolphin-tool" else None),
                  patch("trophytracker.library.hashing._run", side_effect=failed_run),
                  self.assertLogs("trophytracker.library.hashing", level="WARNING") as logs):
                self.assertEqual(self.hasher.hash(path, 19, self.token),
                                 HashResult(None, "unavailable"))
            self.assertEqual(len(logs.records), 1)
            self.assertIn("conversion failed or timed out", logs.output[0])
            self.assertNotIn(str(path), logs.output[0])
            self.assertTrue(outputs)
            self.assertFalse(outputs[0].exists())
            self.assertEqual(list(self.paths.cache("trophytracker-disc-hash").iterdir()), [])

        with self.subTest(reason="not enough space"):
            with (patch.object(RomHasher, "_helper", return_value="RAHasher"),
                  patch("trophytracker.library.hashing._which",
                        side_effect=lambda name, env: name if name == "dolphin-tool" else None),
                  patch.object(RomHasher, "_scratch",
                               side_effect=OSError(errno.ENOSPC, "No space left")),
                  patch("trophytracker.library.hashing._run", return_value=None),
                  self.assertLogs("trophytracker.library.hashing", level="WARNING") as logs):
                self.assertEqual(self.hasher.hash(path, 19, self.token),
                                 HashResult(None, "unavailable"))
            self.assertEqual(len(logs.records), 1)
            self.assertIn("not enough space", logs.output[0])
            self.assertNotIn(str(path), logs.output[0])

        with self.subTest(reason="scratch exhausted during failed conversion"):
            with (patch.object(RomHasher, "_helper", return_value="RAHasher"),
                  patch("trophytracker.library.hashing._which",
                        side_effect=lambda name, env: name if name == "dolphin-tool" else None),
                  patch("trophytracker.library.hashing._run", return_value=None),
                  patch("trophytracker.library.hashing.shutil.disk_usage",
                        return_value=SimpleNamespace(total=1024, used=1024, free=0)),
                  self.assertLogs("trophytracker.library.hashing", level="WARNING") as logs):
                self.assertEqual(self.hasher.hash(path, 19, self.token),
                                 HashResult(None, "unavailable"))
            self.assertEqual(len(logs.records), 1)
            self.assertIn("not enough space", logs.output[0])
            self.assertNotIn(str(path), logs.output[0])
            self.assertEqual(list(self.paths.cache("trophytracker-disc-hash").iterdir()), [])

        with self.subTest(reason="hashing converted disc failed"):
            outputs = []

            def hash_failed_run(command, env, token, timeout, **kwargs):
                if "convert" in command:
                    output = Path(command[command.index("-o") + 1])
                    outputs.append(output)
                    output.write_bytes(b"converted")
                    return b""
                return None

            with (patch.object(RomHasher, "_helper", return_value="RAHasher"),
                  patch("trophytracker.library.hashing._which",
                        side_effect=lambda name, env: name if name == "dolphin-tool" else None),
                  patch("trophytracker.library.hashing._run", side_effect=hash_failed_run),
                  self.assertLogs("trophytracker.library.hashing", level="WARNING") as logs):
                self.assertEqual(self.hasher.hash(path, 19, self.token),
                                 HashResult(None, "unavailable"))
            self.assertEqual(len(logs.records), 1)
            self.assertIn("hashing the converted disc failed", logs.output[0])
            self.assertNotIn(str(path), logs.output[0])
            self.assertTrue(outputs)
            self.assertFalse(outputs[0].exists())
            self.assertEqual(list(self.paths.cache("trophytracker-disc-hash").iterdir()), [])

    def test_cancelled_conversion_stops_process_and_removes_iso(self):
        """LIB-19: cancellation kills the conversion process and cleans temporary files."""
        path = self.file("Cancel.rvz", b"RVZ")
        token = Cancellation()
        outputs = []
        process = MagicMock()
        process.pid = 4321
        process.stdout = None
        process.poll.return_value = None

        def spawn(command, **kwargs):
            output = Path(command[command.index("-o") + 1])
            outputs.append(output)
            output.write_bytes(b"partial")
            return process

        def communicate(timeout=None):
            token.cancel()
            raise subprocess.TimeoutExpired("dolphin-tool", timeout)

        process.communicate.side_effect = communicate
        with (patch("trophytracker.library.hashing._which",
                    side_effect=lambda name, env: name if name == "dolphin-tool" else None),
              patch("trophytracker.child_process.spawn_child", side_effect=spawn),
              patch("trophytracker.library.hashing.os.killpg", create=True) as killpg,
              self.assertRaises(Cancelled)):
            self.hasher._convert("RAHasher", path, 19, token, self.env)
        self.assertTrue(killpg.called or process.kill.called)
        process.wait.assert_called_once()
        self.assertTrue(outputs)
        self.assertFalse(outputs[0].exists())
        self.assertEqual(list(self.paths.cache("trophytracker-disc-hash").iterdir()), [])
