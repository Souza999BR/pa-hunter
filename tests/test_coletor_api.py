import unittest
from unittest.mock import Mock

from coletor_api import GameResultCollector, IMAGE_NUMBER_BY_CODE


class CollectorTests(unittest.TestCase):
    def test_all_image_codes_from_supplied_strategy_are_mapped(self):
        self.assertEqual(len(IMAGE_NUMBER_BY_CODE), 48)
        for code, number in IMAGE_NUMBER_BY_CODE.items():
            self.assertEqual(len(code), 32)
            self.assertIn(number, range(1, 13))

    def test_number_can_be_read_from_number_field_or_image_code(self):
        self.assertEqual(GameResultCollector._number_from_record({"number": 6}), 6)
        code = next(code for code, number in IMAGE_NUMBER_BY_CODE.items() if number == 11)
        self.assertEqual(
            GameResultCollector._number_from_record({"last_image_name": code}),
            11,
        )

    def test_array_data_is_read_in_api_order(self):
        records = GameResultCollector._records(
            {"data": [{"number": 1}, {"number": 2}]}
        )
        self.assertEqual([record["number"] for record in records], [1, 2])

    def test_same_number_in_different_rounds_is_not_treated_as_duplicate(self):
        class FakeDatabase:
            def __init__(self):
                self.keys = set()

            def add_game_result(self, external_key, number, timestamp):
                if external_key in self.keys:
                    return None
                self.keys.add(external_key)
                return len(self.keys)

        database = FakeDatabase()
        collector = GameResultCollector(database, "https://example.invalid/api")
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "data": [
                {"id": "round-101", "number": 7, "created_at": "2026-12-15T12:10:15Z"},
                {"id": "round-102", "number": 7, "created_at": "2026-12-15T12:11:15Z"},
            ]
        }
        collector._session.get = Mock(return_value=response)

        self.assertEqual(collector.collect_once(), 2)
        self.assertEqual(collector.last_inserted, 2)
        self.assertEqual(collector.last_duplicates, 0)

    def test_same_api_record_is_reported_as_already_registered(self):
        class FakeDatabase:
            def __init__(self):
                self.keys = set()

            def add_game_result(self, external_key, number, timestamp):
                if external_key in self.keys:
                    return None
                self.keys.add(external_key)
                return len(self.keys)

        database = FakeDatabase()
        collector = GameResultCollector(database, "https://example.invalid/api")
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"data": [{"id": "round-101", "number": 7}]}
        collector._session.get = Mock(return_value=response)

        self.assertEqual(collector.collect_once(), 1)
        self.assertEqual(collector.collect_once(), 0)
        self.assertEqual(collector.last_duplicates, 1)


if __name__ == "__main__":
    unittest.main()
