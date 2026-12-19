import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from automacao_jogo import GameBrowser, OperationManager, _is_safe_game_url
from autenticacao import encrypt_value
from config import Settings
from database import Database
from estrategia import Signal
from cryptography.fernet import Fernet


class AutomationSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings = Settings(
            telegram_token="",
            admin_ids=frozenset(),
            credentials_encryption_key="",
            data_dir=Path(self.temp_dir.name),
            timezone=ZoneInfo("America/Sao_Paulo"),
            real_operations_enabled=False,
            game_api_url="https://example.invalid/api",
            game_login_url="https://www.pa3333.com/pages/my/login",
            game_url="https://www.pa3333.com/?cur=game",
        )
        self.database = Database(self.settings.database_path)
        self.database.initialize()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_real_confirmation_is_blocked_by_default(self):
        browser = GameBrowser(self.settings)
        with self.assertRaises(PermissionError):
            browser.place_bet("AZUL", Decimal("1"))

    def test_browser_rejects_non_platform_hosts(self):
        self.assertTrue(
            _is_safe_game_url(
                "https://www.pa3333.com/?cur=game",
                self.settings.game_url,
            )
        )
        self.assertFalse(
            _is_safe_game_url(
                "https://example.com/?cur=game",
                self.settings.game_url,
            )
        )
        self.assertFalse(
            _is_safe_game_url(
                "http://www.pa3333.com/?cur=game",
                self.settings.game_url,
            )
        )

    def test_missing_chromium_fails_without_installing_during_operation(self):
        playwright = Mock()
        playwright.chromium.executable_path = "/missing/chromium"
        sync_api = ModuleType("playwright.sync_api")
        sync_api.sync_playwright = Mock(
            return_value=Mock(start=Mock(return_value=playwright))
        )
        playwright_module = ModuleType("playwright")
        playwright_module.__file__ = "playwright.py"

        with patch.dict(
            sys.modules,
            {
                "playwright": playwright_module,
                "playwright.sync_api": sync_api,
            },
        ):
            with patch("automacao_jogo.os.path.isfile", return_value=False):
                with self.assertRaisesRegex(
                    RuntimeError, "instalação durante a operação está desativada"
                ):
                    GameBrowser(self.settings).open_and_login("test", "test")

        playwright.stop.assert_called_once()

    def test_manual_start_runs_24_hours_across_midnight(self):
        manager = OperationManager(self.database, self.settings, lambda _user, _text: None)
        for moment in (
            datetime(2026, 11, 28, 0, 0),
            datetime(2026, 11, 28, 7, 59),
            datetime(2026, 11, 28, 23, 59),
            datetime(2026, 11, 29, 0, 0),
        ):
            self.assertTrue(manager._within_hours(moment))

    def test_automatic_start_is_per_user_and_keeps_23_59_close(self):
        user_id = 12345
        self.database.register_pending(user_id, None, "Schedule Test")
        self.database.update_user(
            user_id,
            status="active",
            auto_scheduled=1,
            auto_start_time="09:30",
        )
        user = self.database.get_user(user_id)
        manager = OperationManager(self.database, self.settings, lambda _user, _text: None)

        self.assertFalse(manager._within_hours(datetime(2026, 11, 28, 9, 29), user))
        self.assertTrue(manager._within_hours(datetime(2026, 11, 28, 9, 30), user))
        self.assertFalse(manager._within_hours(datetime(2026, 11, 28, 23, 59), user))
        self.assertTrue(manager._within_hours(datetime(2026, 11, 28, 23, 58), user))
        self.assertFalse(manager._within_hours(datetime(2026, 11, 29, 0, 0), user))

    def test_automatic_start_does_not_change_manual_start_window(self):
        user_id = 12345
        self.database.register_pending(user_id, None, "Manual Schedule Test")
        self.database.update_user(
            user_id,
            status="active",
            auto_scheduled=0,
            auto_start_time="10:00",
        )
        user = self.database.get_user(user_id)
        manager = OperationManager(self.database, self.settings, lambda _user, _text: None)

        self.assertTrue(manager._within_hours(datetime(2026, 11, 28, 8, 0), user))
        self.assertTrue(manager._within_hours(datetime(2026, 11, 28, 7, 59), user))
        self.assertTrue(manager._within_hours(datetime(2026, 11, 29, 0, 0), user))


    def test_global_two_hour_window_survives_manager_recreation(self):
        start_id = self.database.add_game_result(
            "window-baseline", 4, "2026-11-28T12:00:00+00:00"
        )
        reset_at = __import__("time").time() + 3600
        self.database.set_setting("strategy_analysis_start_result_id", str(start_id))
        self.database.set_setting("strategy_analysis_reset_at", str(reset_at))
        self.database.set_setting("strategy_analysis_schedule_version", "2")

        manager = OperationManager(self.database, self.settings, lambda _user, _text: None)

        self.assertEqual(manager._analysis_start_result_id, start_id)
        self.assertEqual(manager._analysis_reset_at, reset_at)

    def test_strategy_reset_uses_fixed_even_hour_boundaries(self):
        manager = OperationManager(self.database, self.settings, lambda _user, _text: None)
        tz = self.settings.timezone
        cases = [
            (datetime(2026, 12, 15, 0, 4, tzinfo=tz), datetime(2026, 12, 15, 2, 0, tzinfo=tz)),
            (datetime(2026, 12, 15, 1, 59, tzinfo=tz), datetime(2026, 12, 15, 2, 0, tzinfo=tz)),
            (datetime(2026, 12, 15, 2, 0, tzinfo=tz), datetime(2026, 12, 15, 4, 0, tzinfo=tz)),
            (datetime(2026, 12, 15, 22, 30, tzinfo=tz), datetime(2026, 12, 16, 0, 0, tzinfo=tz)),
            (datetime(2026, 12, 15, 23, 59, tzinfo=tz), datetime(2026, 12, 16, 0, 0, tzinfo=tz)),
        ]
        for current, expected in cases:
            with self.subTest(current=current):
                actual = datetime.fromtimestamp(
                    manager._next_even_hour_reset(current), tz
                )
                self.assertEqual(actual, expected)

    def test_shared_signal_is_analyzed_once_for_same_api_result(self):
        manager = OperationManager(self.database, self.settings, lambda _user, _text: None)
        results = [
            {"result_id": 10, "result_number": 2},
            {"result_id": 11, "result_number": 4},
        ]
        expected = Signal(
            origin=4,
            candidates=(6,),
            color="AZUL",
            confidence=80,
            transitions_used=2,
        )
        with patch("automacao_jogo.analyze_transitions", return_value=expected) as analyzer:
            first = manager._shared_signal_for_result(results, 11)
            second = manager._shared_signal_for_result(results, 11)

        self.assertIs(first, expected)
        self.assertIs(second, expected)
        analyzer.assert_called_once()

    def test_manual_session_continues_at_23_59(self):
        user_id = 12345
        self.database.register_pending(user_id, None, "End Time Test")
        self.database.update_user(
            user_id,
            status="active",
            starting_bank="100",
            auto_enabled=1,
            auto_scheduled=0,
        )
        manager = OperationManager(self.database, self.settings, lambda _user, _text: None)
        stop_event = Mock()
        stop_event.is_set = Mock(side_effect=[False, True])
        stop_event.wait = Mock(return_value=None)

        class EndClock:
            @staticmethod
            def now(tz=None):
                return datetime(2026, 11, 28, 23, 59, tzinfo=tz)

        with patch("automacao_jogo.datetime", EndClock):
            manager._run_user(user_id, stop_event)

        user = self.database.get_user(user_id)
        self.assertEqual(user["auto_enabled"], 1)
        self.assertEqual(user["auto_scheduled"], 0)

    def test_scheduled_login_waits_for_start_and_closes_outside_window(self):
        user_id = 12345
        key = Fernet.generate_key().decode("ascii")
        self.database.register_pending(user_id, None, "Delayed Login Test")
        self.database.update_user(
            user_id,
            status="active",
            starting_bank="100",
            auto_enabled=1,
            auto_scheduled=1,
            auto_start_time="22:00",
            platform_login_enc=encrypt_value("test-login", key),
            platform_password_enc=encrypt_value("test-password", key),
        )
        settings = replace(
            self.settings,
            credentials_encryption_key=key,
            real_operations_enabled=True,
        )
        manager = OperationManager(self.database, settings, lambda _user, _text: None)
        manager.database.get_recent_results = Mock(return_value=[])
        stop_event = Mock()
        stop_event.wait = Mock(side_effect=[None, None, None])
        stop_event.is_set = Mock(side_effect=[False, False, False, True])

        class ScheduledClock:
            calls = 0

            @classmethod
            def now(cls, tz=None):
                cls.calls += 1
                schedule = [
                    datetime(2026, 11, 28, 21, 59, tzinfo=tz),
                    datetime(2026, 11, 28, 22, 0, tzinfo=tz),
                    datetime(2026, 11, 29, 0, 0, tzinfo=tz),
                ]
                return schedule[min(cls.calls - 1, len(schedule) - 1)]

        browser = Mock(spec=GameBrowser)
        browser.open_and_login.side_effect = (
            lambda _username, _password: self.assertEqual(ScheduledClock.calls, 2)
        )
        with patch("automacao_jogo.datetime", ScheduledClock), patch(
            "automacao_jogo.GameBrowser", return_value=browser
        ) as browser_factory:
            manager._run_user(user_id, stop_event)

        browser_factory.assert_called_once_with(settings)
        browser.open_and_login.assert_called_once_with("test-login", "test-password")
        browser.close.assert_called_once()

    def test_manual_start_opens_login_during_allowed_window(self):
        user_id = 12345
        key = Fernet.generate_key().decode("ascii")
        self.database.register_pending(user_id, None, "Manual Login Test")
        self.database.update_user(
            user_id,
            status="active",
            starting_bank="100",
            auto_enabled=1,
            auto_scheduled=0,
            platform_login_enc=encrypt_value("test-login", key),
            platform_password_enc=encrypt_value("test-password", key),
        )
        settings = replace(
            self.settings,
            credentials_encryption_key=key,
            real_operations_enabled=True,
        )
        manager = OperationManager(self.database, settings, lambda _user, _text: None)
        manager.database.get_recent_results = Mock(return_value=[])
        stop_event = Mock()
        stop_event.wait = Mock(return_value=None)
        stop_event.is_set = Mock(side_effect=[False, True])

        class ManualClock:
            calls = 0

            @classmethod
            def now(cls, tz=None):
                cls.calls += 1
                return datetime(2026, 11, 28, 13, 0, tzinfo=tz)

        browser = Mock(spec=GameBrowser)
        browser.open_and_login.side_effect = (
            lambda _username, _password: self.assertEqual(ManualClock.calls, 1)
        )
        with patch("automacao_jogo.datetime", ManualClock), patch(
            "automacao_jogo.GameBrowser", return_value=browser
        ) as browser_factory:
            manager._run_user(user_id, stop_event)

        browser_factory.assert_called_once_with(settings)
        browser.open_and_login.assert_called_once_with("test-login", "test-password")
        browser.close.assert_called_once()

    def test_loss_schedules_one_recovery_and_recovery_loss_does_not_repeat(self):
        user_id = 12345
        self.database.register_pending(user_id, None, "Martingale Test")
        self.database.update_user(
            user_id,
            status="active",
            starting_bank="100",
            stop_win_percent="50",
            stop_loss_percent="50",
            martingale_enabled=1,
            martingale_multiplier="2.0",
        )
        source_id = self.database.add_game_result(
            "martingale-source",
            2,
            "2026-11-28T12:00:00+00:00",
        )
        self.database.add_operation(
            user_id=user_id,
            source_result_id=source_id,
            signal_origin=2,
            predicted_numbers=[4],
            predicted_color="AZUL",
            confidence=80,
            stake="10",
            mode="simulation",
            martingale_enabled=True,
            martingale_multiplier="2.0",
        )
        loss_result_id = self.database.add_game_result(
            "martingale-loss",
            3,
            "2026-11-28T12:01:00+00:00",
        )

        manager = OperationManager(self.database, self.settings, lambda _user, _text: None)
        user = self.database.get_user(user_id)
        recoveries = manager._resolve_pending(user_id, user, Decimal("100"))

        self.assertEqual(len(recoveries), 1)
        self.assertEqual(recoveries[0]["source_result_id"], loss_result_id)
        self.assertEqual(recoveries[0]["martingale_multiplier"], "2.0")

        original_operation = self.database.get_daily_operations(
            user_id,
            "2020-01-01T00:00:00+00:00",
        )[0]
        operation_date = datetime.fromisoformat(original_operation["created_at"])
        day_key = operation_date.astimezone(self.settings.timezone).date().isoformat()
        day_state = self.database.get_daily_state(user_id, day_key)
        manager._process_signal(
            user_id,
            self.database.get_user(user_id),
            day_state,
            day_key,
            Signal(
                origin=3,
                candidates=(4,),
                color="AZUL",
                confidence=80,
                transitions_used=0,
            ),
            loss_result_id,
            "simulation",
            None,
            martingale_multiplier=Decimal("2.0"),
            is_martingale=True,
        )

        operations = self.database.get_daily_operations(
            user_id,
            "2020-01-01T00:00:00+00:00",
        )
        recovery_operation = next(item for item in operations if item["source_result_id"] == loss_result_id)
        self.assertEqual(recovery_operation["stake"], "20")
        self.assertEqual(recovery_operation["is_martingale"], 1)

        self.database.add_game_result(
            "martingale-recovery-loss",
            3,
            "2026-11-28T12:02:00+00:00",
        )
        second_recoveries = manager._resolve_pending(
            user_id,
            self.database.get_user(user_id),
            Decimal("100"),
        )
        self.assertEqual(second_recoveries, [])


if __name__ == "__main__":
    unittest.main()
