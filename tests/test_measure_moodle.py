"""Тесты замера соответствия Moodle: отбор активных пар и запрос пользователей.

Фиктивные данные без персональных значений; сырые номера книжек в тестах
заменены тестовыми строками.
"""

from onec_client.client import book_hash
from onec_client.measure_moodle import BATCH, active_pairs, moodle_users

SALT = "test-salt"


def test_active_pairs_keeps_only_active_states():
    rows = [
        {"student_id": "s1", "book_number": "Тест-001", "student_state": "Является студентом"},
        {"student_id": "s1", "book_number": "Тест-002", "student_state": "Задолжник"},
        {"student_id": "s2", "book_number": "Тест-003", "student_state": "Отчислен"},
        {"student_id": "s3", "book_number": "Тест-004", "student_state": "является выпускником"},
        {"student_id": "s4", "book_number": "", "student_state": "Является студентом"},
    ]
    pairs = active_pairs(rows)
    assert pairs == {"s1": ["Тест-001", "Тест-002"]}


def test_moodle_users_hashes_logins():
    class FakeMoodle:
        def __init__(self):
            self.calls = []

        def call(self, function, **params):
            self.calls.append((function, params))
            values = params["values"]
            return [{"id": 100 + i, "username": value} for i, value in enumerate(values)]

    fake = FakeMoodle()
    books = [f"Тест-{i:03d}" for i in range(700)]  # два пакета
    users = moodle_users(fake, SALT, books)

    assert len(users) == 700
    assert len(fake.calls) == 2
    assert fake.calls[0][0] == "core_user_get_users_by_field"
    assert fake.calls[0][1]["field"] == "username"
    assert len(fake.calls[0][1]["values"]) == BATCH
    # хеши соответствуют book_hash тех же значений (регистр не важен)
    assert book_hash(SALT, "Тест-000") in users
    assert users[book_hash(SALT, "ТЕСТ-001")] == 101


def test_moodle_users_skips_empty_login():
    class FakeMoodle:
        def call(self, function, **params):
            return [{"id": 1, "username": "Тест-001"}, {"id": 2, "username": ""}]

    users = moodle_users(FakeMoodle(), SALT, ["Тест-001"])
    assert users == {book_hash(SALT, "Тест-001"): 1}
