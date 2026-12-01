"""Тесты преобразований приемника витрин: типы, ПДн, разбор полей.

Данные фиктивные, персональных значений нет.
"""

from datetime import date

import pytest

from onec_client.load import (_csv, region_bucket, transform_debts, transform_disciplines,
                              transform_grades, transform_load, year_windows)


def test_year_windows_covers_years():
    windows = year_windows(2012, date(2026, 11, 28))
    assert len(windows) == 15
    assert windows[0] == ("2012-01-01", "2012-12-31")
    assert windows[-1] == ("2026-01-01", "2026-12-31")


def test_region_bucket_local_variants():
    for value in ("РОССИЯ Свердловская область", "г. Екатеринбург", "г. Екатеринбург Свердловской обл.",
                  "гор.Екатеринбург", "г. Свердловск", "Свердловская область г. Свердловск",
                  "0 Екатеринбург", "г. Нижний Тагил", "г. Новоуральск, Свердловская область"):
        assert region_bucket(value) == ("Свердловская область", False), value


def test_region_bucket_other_groups():
    assert region_bucket("РОССИЯ Челябинская область")[0] == "Урал и Западная Сибирь"
    assert region_bucket("Тюменская область Ханты-Мансийский автон. округ") == ("Урал и Западная Сибирь", True)
    assert region_bucket("г. Пермь")[0] == "Урал и Западная Сибирь"
    assert region_bucket("РОССИЯ Красноярский край") == ("другие регионы России", True)
    assert region_bucket("г. Москва") == ("другие регионы России", True)
    assert region_bucket("Казахстан, г. Алматы") == ("другие страны", True)
    assert region_bucket("г. Ташкент")[0] == "другие страны"
    assert region_bucket("") == ("не указан", None)
    assert region_bucket(None) == ("не указан", None)


def test_transform_disciplines_parses_semester():
    row = {"program_id": "p1", "discipline_id": "d1", "discipline_title": "Дисциплина",
           "row_id": "r1", "semester": "Третий семестр", "load_type": "Экзамен",
           "unit": "Часы", "amount": 36, "credits": 4}
    values = transform_disciplines([row])[0]
    assert values[5] == 3  # semester_num
    assert values[6] == "Экзамен"
    assert values[9] == 4


def test_transform_grades_pseudonymizes_and_keeps_scale():
    row = {"student_id": "s1", "book_number": "Тест-001", "program_id": "p1",
           "discipline_id": "d1", "discipline_title": "Дисциплина",
           "semester": "Первый семестр", "control_type": "Экзамен",
           "attempt_no": 2, "grade": "Хорошо", "absent": False,
           "exam_date": "2026-02-01", "entered_at": None, "event_id": "grade:u:1"}
    from onec_client.client import book_hash
    values = transform_grades([row], "test-salt")[0]
    assert values[1] == book_hash("test-salt", "Тест-001")
    assert values[6] == 1  # semester_num
    assert values[8] == 2  # attempt_no
    assert values[9] == "Хорошо"
    assert values[12] == "grade:u:1"
    assert "Тест-001" not in repr(values)


def test_transform_debts_maps_semester():
    row = {"student_id": "s1", "book_number": "Тест-002", "program_id": "p1",
           "discipline_id": "d1", "discipline_title": "Дисциплина",
           "semester": "Второй семестр", "arose_date": "2026-01-16",
           "closed_date": "2026-02-12", "event_id_open": "debt-open:u:1"}
    values = transform_debts([row], "test-salt")[0]
    assert values[6] == 2
    assert values[9] == "debt-open:u:1"


def test_transform_load_adds_semester_num():
    row = {"program_id": "p1", "semester": "Двенадцатый семестр", "n_disciplines": 9,
           "hours": 576, "n_exams": 1, "n_tests": 8, "n_course_works": 2,
           "hours_per_credit": 36, "credits": 31, "credits_source": "plan"}
    values = transform_load([row])[0]
    assert values[2] == 12
    assert values[8] == 36
    assert values[10] == "plan"


def test_csv_none_and_bool_rendering():
    buffer = _csv([(None, True, False, "текст, с запятой")], ("a", "b", "c", "d"))
    text = buffer.getvalue().strip()
    assert text == ',true,false,"текст, с запятой"'


def test_unknown_field_stops_each_table():
    from onec_client.load import _check_keys
    for table in ("students", "programs", "disciplines", "movements", "grades", "debts", "load"):
        with pytest.raises(ValueError, match="персональные данные"):
            _check_keys([{"unexpected_personal": "значение"}], table)
