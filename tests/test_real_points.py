"""Тесты точек реального контура, соответствия Moodle и контуров Feature Store.

Данные фиктивные, персональных значений нет (номера книжек в тестах тестовые).
"""

import numpy as np
import pandas as pd

from features.real_points import (expanding_slope_std, half_bounds, half_index,
                                  worsening_streak)
from features.store import CONTOURS
from onec_client.measure_moodle import all_pairs


def test_half_index_and_bounds():
    assert half_index(pd.Timestamp("2025-07-01")) == 2 * 2025
    assert half_index(pd.Timestamp("2025-12-31")) == 2 * 2025
    assert half_index(pd.Timestamp("2026-01-31")) == 2 * 2025 + 1
    assert half_index(pd.Timestamp("2026-02-01")) == 2 * 2025 + 1
    assert half_index(pd.Timestamp("2026-06-30")) == 2 * 2025 + 1
    assert half_bounds(2 * 2025) == (pd.Timestamp("2025-07-01"), pd.Timestamp("2026-01-31"))
    assert half_bounds(2 * 2025 + 1) == (pd.Timestamp("2026-02-01"), pd.Timestamp("2026-06-30"))


def test_worsening_streak_skips_halves_without_grades():
    values = [5.0, 4.0, 3.0, 4.0, np.nan, 3.0, np.nan, 2.0]
    assert worsening_streak(values).tolist() == [0, 1, 2, 0, 0, 1, 0, 2]


def test_expanding_slope_std():
    frame = pd.DataFrame({"student_id": ["s1"] * 4 + ["s2"] * 2,
                          "gpa": [5.0, 4.0, np.nan, 3.0, 4.0, np.nan]})
    slope, std = expanding_slope_std(frame)
    assert np.isnan(slope.iloc[0]) and slope.tolist()[1:4] == [-1.0, -1.0, -1.0]
    assert np.isclose(std.iloc[3], 1.0)
    # второй студент: одно полугодие с оценками, одно без: наклона и разброса нет
    assert np.isnan(slope.iloc[4]) and np.isnan(slope.iloc[5])
    assert np.isnan(std.iloc[5])
    # одинаковые значения дают нулевую дисперсию: пропуск, а не ноль
    same = pd.DataFrame({"student_id": ["s"] * 3, "gpa": [4.0, 4.0, 4.0]})
    _, same_std = expanding_slope_std(same)
    assert same_std.isna().all()


def test_all_pairs_prefers_active_book():
    rows = [{"student_id": "s1", "book_number": "Тест-001", "student_state": "Отчислен"},
            {"student_id": "s1", "book_number": "Тест-002", "student_state": "Является студентом"},
            {"student_id": "s2", "book_number": "Тест-003", "student_state": "Является слушателем"},
            {"student_id": "s3", "book_number": "Тест-004", "student_state": "Является студентом"}]
    pairs = all_pairs(rows, {"s1", "s2"})
    assert pairs == {"s1": ["Тест-002", "Тест-001"], "s2": ["Тест-003"]}


def test_feature_store_contours():
    assert CONTOURS["synthetic"]["table"] == "features.fs_students"
    assert CONTOURS["real"]["build"] == "features.build_snapshot_real"
    assert CONTOURS["real"]["backfill"].endswith("::date[])")
    assert CONTOURS["real"]["schema_version"] == 2
