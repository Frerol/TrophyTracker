"""ROM folder editor dialog tests."""
from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QMessageBox

from trophytracker.ui_library import create_folders_dialog
from .support import LibraryGuiCase


class FolderDialogTests(LibraryGuiCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_console(5, "Game Boy Advance")
        self.add_console(3, "Super Nintendo")
        self.add_console(4, "Game Boy")
        self.offer = patch.object(QMessageBox, "question",
                                  return_value=QMessageBox.StandardButton.No)
        self.question = self.offer.start()
        self.addCleanup(self.offer.stop)
        self.folder_dir = self.root / "roms-folder"
        self.folder_dir.mkdir()
        self.rom_file = self.folder_dir / "Game.gba"
        self.rom_file.write_bytes(b"rom")
        self.dialog = None

    def open_dialog(self):
        dialog = create_folders_dialog(self.services, self.window, self.window)
        self.dialog = dialog
        self.addCleanup(dialog.close)
        dialog.open()
        self.poll(lambda: dialog.console.findData(16) >= 0)
        return dialog

    def add_folder(self, dialog) -> None:
        dialog.add_button.click()
        editor = dialog._folder_editor
        self.assertIsNotNone(editor)
        editor.browse.click()
        editor.save.click()

    def test_folders_dialog_layout_add_update_remove(self) -> None:
        """PLAN-SYS-4, GUI-LIB-2, GUI-DLG-1, GUI-DLG-2, GUI-DLG-4, LIB-02."""
        dialog = self.open_dialog()
        self.assertEqual(dialog.windowTitle(), "ROM folders")
        self.assertEqual((dialog.width(), dialog.height()), (590, 440))
        self.assertEqual(dialog.console.maxVisibleItems(), 10)
        self.assertEqual(dialog.console.itemText(dialog.console.findData(16)), "GameCube")
        self.assertEqual(dialog.console.currentData(), None)
        self.assertFalse(dialog.hint.isHidden())
        self.assertFalse(dialog.remove_button.isEnabled())
        self.assertFalse(dialog.scan_folder_button.isEnabled())
        self.assertTrue(dialog.scan_file_button.isEnabled())
        self.assertEqual(dialog.folder_list.accessibleName(), "ROM folders")
        from PySide6.QtWidgets import QLabel
        self.assertTrue(any("does not move" in item.text()
                            for item in dialog.findChildren(QLabel)))

        with patch.object(QMessageBox, "warning") as warning:
            dialog.add_button.click()
            self.poll(lambda: warning.called)
            self.assertIn("Select a console", warning.call_args.args[2])
        self.assertEqual(self.foundation.roms.folders(self.alice.id), ())

        dialog.console.setCurrentIndex(dialog.console.findData(5))
        with patch.object(QFileDialog, "getExistingDirectory",
                          return_value=str(self.folder_dir)):
            self.add_folder(dialog)
        self.poll(lambda: len(self.foundation.roms.folders(self.alice.id)) == 1)
        folder = self.foundation.roms.folders(self.alice.id)[0]
        self.assertEqual(folder.console_id, 5)
        self.assertEqual(folder.path, self.folder_dir)
        self.poll(lambda: dialog.folder_list.count() == 1)
        self.assertEqual(dialog.folder_list.item(0).text(),
                         f"Game Boy Advance: {self.folder_dir}")
        self.assertTrue(dialog.hint.isHidden())
        self.assertFalse(dialog.remove_button.isEnabled())
        dialog.folder_list.setCurrentRow(0)
        self.poll(lambda: dialog.remove_button.isEnabled()
                  and dialog.scan_folder_button.isEnabled())

        # A root assigned to another console requires resolving that assignment first.
        self.assertIn("Configure an emulator", self.question.call_args.args[2])
        dialog.console.setCurrentIndex(dialog.console.findData(3))
        with (patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.folder_dir)),
              patch.object(QMessageBox, "warning") as warning):
            self.add_folder(dialog)
            self.poll(lambda: warning.called)
            self.assertIn("already configured for Game Boy Advance", warning.call_args.args[2])
        self.assertEqual(self.foundation.roms.folders(self.alice.id), (folder,))
        self.assertEqual(dialog.folder_list.count(), 1)

        dialog.folder_list.setCurrentRow(0)
        dialog.remove_button.click()
        self.poll(lambda: len(self.foundation.roms.folders(self.alice.id)) == 0)
        self.assertTrue(self.rom_file.exists())
        self.poll(lambda: dialog.folder_list.count() == 0)
        self.assertFalse(dialog.hint.isHidden())
        self.assertFalse(dialog.remove_button.isEnabled())
        self.assertFalse(dialog.scan_folder_button.isEnabled())

    def test_folders_dialog_requires_console_and_captures_account(self) -> None:
        """PLAN-SYS-4, GUI-ACCT-7: an old dialog cannot add a folder after an account change."""
        dialog = self.open_dialog()
        with patch.object(QFileDialog, "getExistingDirectory") as picker:
            with patch.object(QMessageBox, "warning") as warning:
                dialog.add_button.click()
                self.assertTrue(warning.called)
            picker.assert_not_called()

        dialog.console.setCurrentIndex(dialog.console.findData(5))
        self.window._select_account(self.bob.id)
        self.poll(lambda: self.window.display().account is not None
                  and self.window.display().account.id == self.bob.id)
        with patch.object(QFileDialog, "getExistingDirectory",
                          return_value=str(self.folder_dir)) as picker:
            dialog.add_button.click()
            picker.assert_not_called()
            self.assertIsNone(dialog._folder_editor)
        self.poll(lambda: self.window._dispatcher.idle)
        self.assertEqual(self.foundation.roms.folders(self.alice.id), ())
        self.assertEqual(self.foundation.roms.folders(self.bob.id), ())

    def test_folders_dialog_scan_actions_require_selection_and_console(self) -> None:
        """GUI-LIB-2 errata, GUI-LIB-3, GUI-DLG-1."""
        dialog = self.open_dialog()
        dialog.console.setCurrentIndex(dialog.console.findData(5))
        with patch.object(QFileDialog, "getExistingDirectory",
                          return_value=str(self.folder_dir)):
            self.add_folder(dialog)
        self.poll(lambda: dialog.folder_list.count() == 1)
        calls = []
        display = self.window.display()
        dialog.set_scan_delegate(
            lambda folder_id, path, console_id, shown: calls.append(
                (folder_id, path, console_id, shown.account.id)))
        dialog.folder_list.setCurrentRow(0)
        self.poll(lambda: dialog.scan_folder_button.isEnabled())
        dialog.scan_folder_button.click()
        self.poll(lambda: len(calls) == 1)
        folder = self.foundation.roms.folders(self.alice.id)[0]
        self.assertEqual(calls[0], (folder.id, None, None, self.alice.id))
        self.assertFalse(dialog.isVisible())

        # A file scan is offered without a folder selection but requires a console.
        dialog2 = create_folders_dialog(self.services, self.window, self.window)
        self.addCleanup(dialog2.close)
        dialog2.open()
        self.poll(lambda: dialog2.console.findData(16) >= 0)
        dialog2.console.setCurrentIndex(0)
        with patch.object(QMessageBox, "warning") as warning:
            with patch.object(QFileDialog, "getOpenFileName") as picker:
                dialog2.scan_file_button.click()
                self.assertTrue(warning.called)
                self.assertIn("Select a console", warning.call_args.args[2])
            picker.assert_not_called()
        calls2 = []
        dialog2.set_scan_delegate(
            lambda folder_id, path, console_id, shown: calls2.append(
                (folder_id, path, console_id)))
        dialog2.console.setCurrentIndex(dialog2.console.findData(5))
        with patch.object(QFileDialog, "getOpenFileName",
                          return_value=(str(self.rom_file), "")):
            dialog2.scan_file_button.click()
        self.poll(lambda: len(calls2) == 1)
        self.assertEqual(calls2[0], (None, self.rom_file, 5))
        self.assertFalse(dialog2.isVisible())

    def test_folders_dialog_without_delegate_routes_scan_through_coordinator(self) -> None:
        """GUI-LIB-2, GUI-LIB-3, GUI-STATE-4: standalone dialog sets single-job work."""
        dialog = self.open_dialog()
        dialog.console.setCurrentIndex(dialog.console.findData(5))
        with patch.object(QFileDialog, "getExistingDirectory",
                          return_value=str(self.folder_dir)):
            self.add_folder(dialog)
        self.poll(lambda: dialog.folder_list.count() == 1)
        folder = self.foundation.roms.folders(self.alice.id)[0]
        dialog.folder_list.setCurrentRow(0)
        self.poll(lambda: dialog.scan_folder_button.isEnabled())
        dialog.scan_folder_button.click()
        self.poll(lambda: self.library.scan_calls == [folder.id])
        self.assertFalse(dialog.isVisible())

    def test_folders_dialog_warns_busy_without_starting_second_job(self) -> None:
        """GUI-STATE-4, GUI-LIB-3: busy warning names the running job."""
        from threading import Event
        release = Event()
        self.addCleanup(release.set)
        self.window.coordinate("Sync Everything", lambda ctx: release.wait(),
                               lambda _: None, lambda _: None,
                               display=self.window.display())
        dialog = self.open_dialog()
        dialog.console.setCurrentIndex(dialog.console.findData(5))
        with patch.object(QFileDialog, "getExistingDirectory",
                          return_value=str(self.folder_dir)):
            self.add_folder(dialog)
        self.poll(lambda: dialog.folder_list.count() == 1)
        dialog.folder_list.setCurrentRow(0)
        self.poll(lambda: dialog.scan_folder_button.isEnabled())
        with patch.object(QMessageBox, "warning") as warning:
            dialog.scan_folder_button.click()
            self.poll(lambda: warning.called)
            self.assertIn("Sync Everything", warning.call_args.args[2])
        self.assertEqual(self.library.scan_calls, [])
        release.set()
        self.poll(lambda: self.window._dispatcher.idle)
