from __future__ import annotations

from pathlib import Path
import sys
import unittest

REPOSITORY = Path(__file__).resolve().parents[2]
PACKAGING = REPOSITORY / "packaging"
if str(PACKAGING) not in sys.path:
    sys.path.insert(0, str(PACKAGING))

import tt_manifest  # noqa: E402


class ManifestTests(unittest.TestCase):
    def test_runtime_assets_are_approved_and_repository_relative(self) -> None:
        """DATA-95 and PLAN-LOOK-7: approved icons and their notice ship offline."""
        entries = tt_manifest.runtime_assets()
        destinations = {destination for _, destination in entries}
        self.assertIn("assets/branding/icon.png", destinations)
        self.assertIn("assets/branding/logo.png", destinations)
        for size in (16, 24, 32, 48, 64, 128, 256):
            self.assertIn(f"assets/branding/trophytracker-{size}.png", destinations)
        self.assertIn("assets/fonts/Inter-OFL.txt", destinations)
        self.assertIn("assets/fonts/SpaceGrotesk-OFL.txt", destinations)
        self.assertEqual({item for item in destinations if item.startswith("assets/consoles/")},
                         {"assets/consoles/mega-drive.svg", "assets/consoles/super-nintendo.svg",
                          "assets/consoles/game-boy-advance.svg", "assets/consoles/playstation.svg",
                          "assets/consoles/NOTICE.txt"})
        self.assertNotIn("assets/branding/illustration-c-512.png", destinations)
        self.assertNotIn("assets/branding/wordmark-800.png", destinations)
        self.assertNotIn("database/trophytracker.db", destinations)
        self.assertNotIn("logs/trophytracker.log", destinations)
        for source, _ in entries:
            self.assertTrue(source.is_file(), source)
            self.assertTrue(source.is_relative_to(REPOSITORY))

    def test_manifest_ignores_unapproved_design_artwork_and_local_data(self) -> None:
        """DATA-95 / DATA-101: exclude extra design files and source-run data."""
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for relative in [destination for _, destination in tt_manifest.runtime_assets()]:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"asset")
            (root / "assets" / "branding" / "illustration-c-512.png").write_bytes(b"art")
            (root / "assets" / "branding" / "wordmark-800.png").write_bytes(b"art")
            data = root / ".local-data"
            (data / "database").mkdir(parents=True)
            (data / "database" / "trophytracker.db").write_bytes(b"db")
            (data / "logs").mkdir()
            (data / "logs" / "trophytracker.log").write_bytes(b"log")
            entries = tt_manifest.runtime_assets(root)
            sources = {source.name for source, _ in entries}
            self.assertNotIn("illustration-c-512.png", sources)
            self.assertNotIn("wordmark-800.png", sources)
            self.assertNotIn("trophytracker.db", sources)
            self.assertNotIn("trophytracker.log", sources)

    def test_missing_runtime_asset_is_rejected(self) -> None:
        """DATA-95: required runtime assets must exist before bundling."""
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaises(tt_manifest.PackagingError):
                tt_manifest.runtime_assets(root)

    def test_repository_root_is_independent_of_working_directory(self) -> None:
        """DATA-95: repository paths do not depend on the caller's directory."""
        import contextlib
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            with contextlib.chdir(temporary):
                self.assertEqual(tt_manifest.repository_root(), REPOSITORY)
                self.assertTrue(tt_manifest.runtime_assets()[0][0].is_relative_to(REPOSITORY))

    def test_version_comes_from_package_constant(self) -> None:
        """DATA-94: artifact names use trophytracker.__version__."""
        import trophytracker

        self.assertEqual(tt_manifest.application_version(), trophytracker.__version__)
        version = "1.2.3"
        dist = Path("/tmp/dist")
        self.assertEqual(tt_manifest.linux_executable_path(dist),
                         dist / "TrophyTracker" / "TrophyTracker")
        self.assertEqual(tt_manifest.appimage_path(dist, version),
                         dist / f"TrophyTracker-{version}-x86_64.AppImage")
        self.assertEqual(tt_manifest.windows_executable_path(dist),
                         dist / "windows" / "TrophyTracker" / "TrophyTracker.exe")
        self.assertEqual(
            tt_manifest.windows_zip_path(dist, version),
            dist / f"TrophyTracker-{version}-windows-x86_64-portable.zip")

    def test_rahasher_without_executable_is_optional(self) -> None:
        """DATA-96: a missing helper executable is allowed."""
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "tools" / "rahasher").mkdir(parents=True)
            self.assertEqual(tt_manifest.rahasher_inputs(root, "linux"), ())

    def test_rahasher_requires_both_notice_files(self) -> None:
        """DATA-96 / DATA-101: helper executable needs both notice files."""
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "tools" / "rahasher"
            folder.mkdir(parents=True)
            for target, executable in (("linux", "RAHasher"), ("windows", "RAHasher.exe")):
                for child in list(folder.iterdir()):
                    child.unlink()
                (folder / executable).write_bytes(b"binary")
                with self.assertRaises(tt_manifest.PackagingError) as caught:
                    tt_manifest.rahasher_inputs(root, target)
                self.assertIn("RAHasher-COPYING.txt", str(caught.exception))
                self.assertIn("RAHasher-SOURCE.txt", str(caught.exception))

                (folder / "RAHasher-COPYING.txt").write_text("license", encoding="utf-8")
                with self.assertRaises(tt_manifest.PackagingError) as caught:
                    tt_manifest.rahasher_inputs(root, target)
                self.assertIn("RAHasher-SOURCE.txt", str(caught.exception))

                (folder / "RAHasher-COPYING.txt").unlink()
                (folder / "RAHasher-SOURCE.txt").write_text("source", encoding="utf-8")
                with self.assertRaises(tt_manifest.PackagingError) as caught:
                    tt_manifest.rahasher_inputs(root, target)
                self.assertIn("RAHasher-COPYING.txt", str(caught.exception))

    def test_rahasher_bundles_complete_set(self) -> None:
        """DATA-96: executable, license and source notice ship as a set."""
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / "tools" / "rahasher"
            folder.mkdir(parents=True)
            for name in ("RAHasher.exe", "RAHasher-COPYING.txt", "RAHasher-SOURCE.txt"):
                (folder / name).write_bytes(b"x")
            entries = tt_manifest.rahasher_inputs(root, "windows")
            self.assertEqual(
                [destination for _, destination in entries],
                [
                    "tools/rahasher/RAHasher.exe",
                    "tools/rahasher/RAHasher-COPYING.txt",
                    "tools/rahasher/RAHasher-SOURCE.txt",
                ])

    def test_vault_backend_imports_are_explicit(self) -> None:
        """DATA-41 / DATA-97: platform vault backend modules are explicit."""
        linux = tt_manifest.vault_hidden_imports("linux")
        windows = tt_manifest.vault_hidden_imports("windows")
        self.assertIn("keyring.backends.SecretService", linux)
        self.assertIn("secretstorage", linux)
        self.assertIn("keyring.backends.Windows", windows)
        self.assertIn("win32ctypes.pywin32.win32cred", windows)
        self.assertIn("win32ctypes.pywin32.pywintypes", windows)
        manifest = tt_manifest.build_manifest(platform="linux")
        self.assertIn("keyring.backends.SecretService", manifest.hidden_imports)
        self.assertIn("keyring", manifest.metadata_packages)

    def test_spec_uses_manifest_and_platform_window_mode(self) -> None:
        """DATA-92 / DATA-93 / DATA-97: spec is driven by validated manifest."""
        spec = (PACKAGING / "TrophyTracker.spec").read_text(encoding="utf-8")
        self.assertIn("tt_manifest.build_manifest", spec)
        self.assertIn('console=(_platform != "windows")', spec)
        self.assertIn('contents_directory="_internal"', spec)
        self.assertIn("_manifest.hidden_imports", spec)
        self.assertIn('"__main__.py"', spec)
        self.assertIn("frozen_bootstrap.py", spec)

    def test_frozen_bootstrap_uses_packaged_paths(self) -> None:
        """DATA-20 / DATA-92: frozen bootstrap resolves packaged resources."""
        bootstrap = (PACKAGING / "frozen_bootstrap.py").read_text(encoding="utf-8")
        self.assertIn("_MEIPASS", bootstrap)
        self.assertIn("resolve_paths(packaged=True)", bootstrap)


if __name__ == "__main__":
    unittest.main()
