from trophytracker.accounts import VAULT_SERVICE
from trophytracker.domain import Console, Fingerprint, Game
from trophytracker.errors import NotFoundError, StorageError, ValidationError

from .support import FoundationTest, NOW


class AccountTests(FoundationTest):
    def test_selection_replacement_and_sign_out(self) -> None:
        """DATA-2, DATA-3, DATA-29 through DATA-33."""
        accounts = self.app.accounts
        alice = accounts.save(" Alice ", " old-credential ")
        bob = self.add_account("Bob")
        self.assertIsNone(accounts.active())
        accounts.activate(alice.id)
        with self.app.database.transaction(write=True) as db:
            db.execute("UPDATE account SET last_sync=? WHERE id=?", (NOW.isoformat(), alice.id))
        saved = accounts.save("Alice", " new-credential ")
        self.assertEqual((saved.id, saved.active, saved.last_sync), (alice.id, True, NOW))
        self.assertEqual(accounts.credentials(saved.id).key, "new-credential")
        self.assertNotIn("new-credential", repr(accounts.credentials(saved.id)))
        with self.assertRaises(NotFoundError):
            accounts.activate(99999)
        self.assertEqual(accounts.active(), saved)
        accounts.save("Bob", " replacement-credential ")
        self.assertEqual(accounts.active(), saved)
        self.assertFalse(accounts.get(bob).active)
        accounts.sign_out()
        self.assertIsNone(accounts.active())
        self.assertEqual(len(accounts.all()), 2)
        with self.assertRaises(ValidationError):
            accounts.save("   ", "key")

    def test_failed_account_commit_does_not_touch_vault(self) -> None:
        """DATA-34."""
        alice = self.add_account()
        self.app.accounts.activate(alice)
        self.vault.calls.clear()
        with self.app.database.transaction(write=True) as db:
            db.execute("""CREATE TABLE commit_guard(owner INTEGER REFERENCES account(id)
                          DEFERRABLE INITIALLY DEFERRED)""")
            db.execute("""CREATE TRIGGER reject_account AFTER INSERT ON account BEGIN
                          INSERT INTO commit_guard VALUES (-1); END""")
        with self.assertRaises(StorageError):
            self.app.accounts.save("Bob", "other-credential", activate=True)
        self.assertEqual(self.vault.calls, [])
        self.assertEqual(self.app.accounts.active().id, alice)

    def test_fallback_precedence_and_reconcile(self) -> None:
        """DATA-41 through DATA-48."""
        alice = self.add_account()
        self.vault.fail = True
        with self.assertLogs("trophytracker.accounts", "WARNING") as log:
            self.app.accounts.save("Alice", "replacement-secret")
        self.assertNotIn("secret", "\n".join(log.output))
        self.assertEqual(self.app.accounts.credentials(alice).key, "replacement-secret")
        self.vault.fail = False
        self.assertEqual(self.app.accounts.reconcile(), 1)
        self.assertEqual(self.app.accounts.reconcile(), 0)
        self.assertEqual(self.vault.values[VAULT_SERVICE, "Alice"], "replacement-secret")
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("SELECT fallback FROM account").fetchone()[0], "")
        self.assertNotIn(b"replacement-secret", self.paths.database.read_bytes())

    def test_successful_vault_write_failed_clear_retains_fallback(self) -> None:
        """DATA-47."""
        with self.app.database.transaction(write=True) as db:
            db.execute("""CREATE TRIGGER reject_clear BEFORE UPDATE OF fallback ON account
                          WHEN NEW.fallback='' BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        with self.assertLogs("trophytracker.accounts", "WARNING"):
            alice = self.add_account()
        self.assertEqual(self.vault.values[VAULT_SERVICE, "Alice"], "test-key-12345")
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("SELECT fallback FROM account WHERE id=?", (alice,)).fetchone()[0],
                             "test-key-12345")

    def test_removal_is_scoped_and_retry_does_not_delete_readded_key(self) -> None:
        """DATA-4, DATA-5, DATA-12, DATA-18, DATA-35 through DATA-40."""
        alice, bob = self.add_account(), self.add_account("Bob")
        self.app.accounts.activate(alice)
        self.app.catalog.save_consoles([Console(5, "GBA")])
        self.app.catalog.save_games([Game(42, 5, "Test")])
        path = self.paths.root / "game.gba"
        path.touch()
        copies = [self.app.roms.save_scan(account, path, 5, "test", Fingerprint(0, 0), NOW, 42)
                  for account in (alice, bob)]
        self.app.import_store.folder(None, self.paths.root, None)
        cover = self.paths.local_cover(copies[0].id)
        cover.parent.mkdir(parents=True)
        cover.touch()
        listed = self.app.lists.create(alice, "Favorites")
        self.app.lists.add(alice, listed.id, 42)
        counts = self.app.accounts.removal_counts(alice)
        self.assertEqual(counts["list entries"], 1)
        self.assertEqual(counts["installed ROMs"], 1)
        self.vault.fail = True
        with self.assertLogs("trophytracker.accounts", "WARNING") as log:
            self.app.accounts.remove(alice)
        self.assertNotIn("backend secret", "\n".join(log.output))
        self.assertIsNone(self.app.accounts.active())
        self.assertTrue(path.exists())
        self.assertFalse(cover.exists())
        self.assertEqual(self.app.roms.copy(bob, copies[1].id), copies[1])
        self.assertIsNotNone(self.app.catalog.game(42))
        with self.app.database.transaction() as db:
            self.assertEqual(db.execute("SELECT username FROM credential_deletion").fetchone()[0], "Alice")
            self.assertEqual(db.execute("SELECT count(*) FROM folder").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM membership").fetchone()[0], 0)
        self.vault.fail = False
        new = self.app.accounts.save("Alice", "readded-credential")
        self.assertNotEqual(new.id, alice)
        self.app.accounts.reconcile()
        self.assertEqual(self.vault.values[VAULT_SERVICE, "Alice"], "readded-credential")

    def test_preferences_obey_scope_and_type(self) -> None:
        """DATA-61 through DATA-66, README interface overrides."""
        prefs = self.app.preferences
        prefs.set("library.cover_size", 20)
        alice, bob = self.add_account(), self.add_account("Bob")
        self.app.accounts.activate(alice)
        self.assertEqual(prefs.integer("library.cover_size", 128), 128)
        prefs.set("library.cover_size", 99)
        prefs.set("window.width", 1377)
        prefs.set("update.dismissed_version", "0.1.2")
        prefs.set("test.boolean", "yes")
        self.assertFalse(prefs.boolean("test.boolean", True))
        prefs.set("test.boolean", True)
        self.assertTrue(prefs.boolean("test.boolean", False))
        prefs.set("bad", "1_00")
        with self.assertLogs("trophytracker.preferences", "WARNING"):
            self.assertEqual(prefs.integer("bad", 10), 10)
        self.app.accounts.activate(bob)
        self.assertEqual(prefs.integer("library.cover_size", 128), 128)
        self.assertEqual(prefs.integer("window.width", 1200), 1377)
        self.app.accounts.sign_out()
        self.assertEqual(prefs.text("update.dismissed_version", ""), "0.1.2")
        self.assertEqual(prefs.integer("library.cover_size", 128), 128)
