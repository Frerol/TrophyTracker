from trophytracker.accounts import IMPORTED_VAULT_SERVICE, VAULT_SERVICE
from trophytracker.domain import Notification, RomCopy
from trophytracker.errors import NotFoundError

from .support import FoundationTest, NOW


class ImportStoreTests(FoundationTest):
    def test_atomic_normalized_merge_and_legacy_vault_isolation(self) -> None:
        """LEGACY-11, LEGACY-14 through LEGACY-17."""
        store = self.app.import_store
        self.vault.values[VAULT_SERVICE, "Nora"] = "old-vault-key"
        with self.assertRaisesRegex(RuntimeError, "rollback"), store.merge():
            doomed = store.account("Nora", "imported-key", True, NOW)
            raise RuntimeError("rollback")
        with self.assertRaises(NotFoundError):
            self.app.accounts.get(doomed)
        self.assertFalse(self.vault.calls)
        for _ in range(2):
            with store.merge():
                account = store.account("Nora", "imported-key", True, NOW)
                copy = store.rom(RomCopy(42, account, self.paths.root / "sample.gba", 5,
                                        "ABC", last_launch=NOW), present=frozenset({"digest"}))
                store.folder(None, self.paths.root, 5)
                store.preference(account, "window.width", "1111")
                store.notification(account, Notification("badge", None, "Sample", NOW))
        self.assertEqual(len(self.app.accounts.all()), 1)
        self.assertEqual(self.app.roms.copies(account), (copy,))
        self.assertEqual((copy.digest, copy.last_launch, copy.fingerprint), ("abc", NOW, None))
        self.assertEqual(len(self.app.progress.notices(account)), 1)
        self.assertEqual(self.app.preferences.integer("window.width", 800), 1111)
        self.assertEqual(self.app.accounts.reconcile(), 1)
        self.assertEqual(self.vault.values[IMPORTED_VAULT_SERVICE, "Nora"], "imported-key")
        self.app.accounts.remove(account)
        self.app.accounts.save("Nora", "replacement-key")
        self.assertEqual(self.vault.values[VAULT_SERVICE, "Nora"], "old-vault-key")

    def test_additive_profile_award_and_hash_merge(self) -> None:
        """LEGACY-15, LEGACY-16, LEGACY-18."""
        from trophytracker.domain import Award, Console, Game, ProfileStats

        store = self.app.import_store
        account = self.add_account()
        self.app.progress.save_profile(account, ProfileStats(true_points=12), [],
                                       [Award("Target only")])
        self.app.catalog.save_consoles([Console(5, "GBA")])
        self.app.catalog.save_games([Game(42, 5, "Example")])
        self.app.catalog.replace_hashes(42, ["existing"], NOW)
        for _ in range(2):
            with store.merge():
                store.hashes(42, ["NEW", "new"])
                store.profile(account, ProfileStats(points=99), present=frozenset({"points"}))
                store.award(account, Award("Source award"))
        self.assertEqual(self.app.catalog.hashes(42), ("existing", "new"))
        self.assertEqual(self.app.progress.profile(account).true_points, 12)
        self.assertEqual(self.app.progress.profile(account).points, 99)
        self.assertEqual([award.name for award in self.app.progress.awards(account)],
                         ["Target only", "Source award"])
