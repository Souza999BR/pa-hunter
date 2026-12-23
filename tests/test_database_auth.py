import tempfile
import unittest
from pathlib import Path

from cryptography.fernet import Fernet

from autenticacao import decrypt_value, encrypt_value, generate_access_code, hash_access_code
from database import Database


class DatabaseAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_dir.name) / "database" / "bot.db")
        self.database.initialize()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_registration_and_settings(self):
        created = self.database.register_pending(12345, "user", "Example User")
        self.assertTrue(created)
        self.assertFalse(self.database.register_pending(12345, "user", "Example User"))
        user = self.database.get_user(12345)
        self.assertEqual(user["status"], "pending")
        self.database.update_user(12345, status="approved", stop_win_percent="12")
        self.assertEqual(self.database.get_user(12345)["stop_win_percent"], "12")

    def test_credentials_are_encrypted_before_storage(self):
        key = Fernet.generate_key().decode("ascii")
        plaintext = "my-platform-password"
        encrypted = encrypt_value(plaintext, key)
        self.assertNotEqual(encrypted, plaintext)
        self.assertEqual(decrypt_value(encrypted, key), plaintext)

    def test_one_time_code_hash_is_normalized(self):
        code = generate_access_code()
        self.assertEqual(hash_access_code(code), hash_access_code(code.lower()))
        self.assertEqual(len(code), 12)

    def test_result_deduplication_and_operation_history(self):
        self.database.register_pending(12345, None, "Test")
        self.database.update_user(12345, status="active")
        result_id = self.database.add_game_result(
            "round-1",
            2,
            "2026-11-28T12:00:00+00:00",
        )
        self.assertIsNotNone(result_id)
        self.assertIsNone(
            self.database.add_game_result(
                "round-1",
                2,
                "2026-11-28T12:00:00+00:00",
            )
        )
        inserted = self.database.add_operation(
            user_id=12345,
            source_result_id=result_id,
            signal_origin=2,
            predicted_numbers=[4],
            predicted_color="AZUL",
            confidence=100,
            stake="3",
            mode="simulation",
        )
        self.assertTrue(inserted)
        self.assertFalse(
            self.database.add_operation(
                user_id=12345,
                source_result_id=result_id,
                signal_origin=2,
                predicted_numbers=[4],
                predicted_color="AZUL",
                confidence=100,
                stake="3",
                mode="simulation",
            )
        )
        self.database.resolve_operation(1, "win", "2.76")
        self.assertEqual(self.database.get_pending_operations(12345), [])
        stats = self.database.get_global_statistics(
            "2026-11-28T00:00:00+00:00", "2026-11-23T00:00:00+00:00"
        )
        self.assertEqual(stats["weekly"]["wins"], 1)
        self.assertEqual(stats["weekly"]["total"], 1)

    def test_analysis_window_can_start_after_result_without_deleting_history(self):
        first = self.database.add_game_result(
            "round-1", 2, "2026-11-28T12:00:00+00:00"
        )
        second = self.database.add_game_result(
            "round-2", 4, "2026-11-28T12:01:00+00:00"
        )
        third = self.database.add_game_result(
            "round-3", 6, "2026-11-28T12:02:00+00:00"
        )

        after_reset = self.database.get_recent_results(
            60, after_result_id=int(first)
        )
        self.assertEqual(
            [row["result_id"] for row in after_reset],
            [second, third],
        )

        # O reset é apenas da janela da estratégia; os registros antigos ficam.
        complete_history = self.database.get_recent_results(60)
        self.assertEqual(len(complete_history), 3)
        self.assertEqual(complete_history[0]["result_id"], first)

    def test_removing_user_cascades_private_history(self):
        self.database.register_pending(54321, None, "Delete Me")
        self.database.update_user(54321, status="active")
        result_id = self.database.add_game_result(
            "round-delete",
            4,
            "2026-11-28T12:00:00+00:00",
        )
        self.database.add_operation(
            user_id=54321,
            source_result_id=result_id,
            signal_origin=2,
            predicted_numbers=[4],
            predicted_color="AZUL",
            confidence=100,
            stake="1",
            mode="simulation",
        )
        self.assertTrue(self.database.remove_user(54321))
        self.assertIsNone(self.database.get_user(54321))
        self.assertEqual(self.database.get_pending_operations(54321), [])



    def test_two_hour_period_result_resets_without_deleting_history(self):
        user_id = 991122
        self.database.register_pending(user_id, None, "Period Test")
        first = self.database.add_period_result(user_id, "2026-12-22T20:00:00-03:00", "5.50")
        second = self.database.add_period_result(user_id, "2026-12-22T20:00:00-03:00", "-2.00")
        self.assertEqual(first, "5.50")
        self.assertEqual(second, "3.50")
        self.assertEqual(
            self.database.get_period_result(user_id, "2026-12-22T22:00:00-03:00"),
            "0",
        )
        self.assertEqual(
            self.database.add_period_result(user_id, "2026-12-22T22:00:00-03:00", "1.25"),
            "1.25",
        )


if __name__ == "__main__":
    unittest.main()
