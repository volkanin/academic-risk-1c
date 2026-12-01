"""Тесты справедливости списков: разрыв полноты и доли мест по группам.

Данные синтетические, персональных значений нет.
"""

import numpy as np
import pandas as pd
import pytest

from models.fair_list import (UNKNOWN, gap_interval, gap_of, group_labels, group_table,
                              list_result, quota_flags, quotas_for, top_flags)


def make_frame():
    """Две даты; в каждой 40 студентов группы A (20 отчислений с высокими
    вероятностями), 40 группы B (20 отчислений с вероятностями ниже всех
    неотчисляемых A) и 5 группы C (2 отчисления, мало для разрыва)."""
    rows = []
    for half in (1, 2):
        for i in range(20):
            rows.append((half, f"A-pos-{half}-{i}", 1, 0.95 - i / 1000, "A"))
            rows.append((half, f"A-neg-{half}-{i}", 0, 0.70 - i / 1000, "A"))
            rows.append((half, f"B-pos-{half}-{i}", 1, 0.50 - i / 1000, "B"))
            rows.append((half, f"B-neg-{half}-{i}", 0, 0.30 - i / 1000, "B"))
        for i in range(2):
            rows.append((half, f"C-pos-{half}-{i}", 1, 0.10 - i / 1000, "C"))
        for i in range(3):
            rows.append((half, f"C-neg-{half}-{i}", 0, 0.05 - i / 1000, "C"))
    return pd.DataFrame(rows, columns=["half", "student_id", "target", "p", "g"])


def test_group_labels_words_and_unknown():
    part = pd.DataFrame({"is_non_local": [0.0, 1.0, np.nan], "hostel": [1.0, np.nan, 0.0],
                         "basis": ["бюджет", None, "платно"]})
    assert group_labels(part, "is_non_local").tolist() == ["местный", "иногородний", UNKNOWN]
    assert group_labels(part, "hostel").tolist() == ["общежитие", UNKNOWN, "своё жильё"]
    assert group_labels(part, "basis").tolist() == ["бюджет", UNKNOWN, "платно"]


def test_group_table_and_gap_ignore_small_groups():
    table = group_table(make_frame(), "p", "g", k=50)
    assert table.loc["A"].tolist() == [40, 40]      # все отчисления A в списках
    assert table.loc["B"].tolist() == [40, 20]      # в список попали по 10 из 20 за дату
    assert table.loc["C"].tolist() == [4, 0]
    gap, recall = gap_of(table)
    assert gap == pytest.approx(0.5)
    assert recall == {"A": 1.0, "B": 0.5}           # C меньше порога отчислений


def test_top_flags():
    part = pd.DataFrame({"p": [0.1, 0.9, 0.5], "target": [0, 1, 0]}, index=["x", "y", "z"])
    assert top_flags(part, "p", 2).tolist() == [False, True, True]


def test_quota_flags_floors_and_rest_by_probability():
    part = pd.DataFrame({"p": [0.9, 0.8, 0.7, 0.6, 0.5, 0.4], "g": ["A", "A", "A", "B", "B", "B"]},
                        index=list("abcdef"))
    labels = pd.Series(part["g"].to_numpy(), index=part.index)
    flags = quota_flags(part, "p", labels, {"A": 1.6, "B": 1.6})
    assert int(flags.sum()) == 3                    # длина round(3.2)
    assert flags["a"] and flags["d"]                # лучшие в своих группах
    assert flags["b"]                               # остаток по вероятности
    assert not flags["c"] and not flags["e"] and not flags["f"]


def test_quota_flags_when_group_smaller_than_share():
    part = pd.DataFrame({"p": [0.9, 0.8, 0.7, 0.6, 0.5], "g": ["A", "A", "B", "B", "B"]},
                        index=list("abcde"))
    labels = pd.Series(part["g"].to_numpy(), index=part.index)
    flags = quota_flags(part, "p", labels, {"A": 3, "B": 0})
    assert int(flags.sum()) == 3
    assert flags["a"] and flags["b"] and flags["c"]


def test_quotas_for_counts_places_to_reach_target():
    first = pd.DataFrame({"half": [1] * 4, "student_id": list("wxyz"), "target": [1, 0, 1, 0],
                          "p": [0.9, 0.8, 0.7, 0.6], "g": ["A"] * 4})
    second = pd.DataFrame({"half": [2] * 3, "student_id": list("ijk"), "target": [0, 1, 1],
                           "p": [0.9, 0.8, 0.7], "g": ["A"] * 3})
    alone = pd.DataFrame({"half": [1, 2], "student_id": ["m", "n"], "target": [0, 0],
                          "p": [0.5, 0.5], "g": ["B", "B"]})
    df = pd.concat([first, second, alone])
    assert quotas_for(df, "p", "g", 0.5) == {"A": (1 + 2) / 2, "B": 0.0}
    assert quotas_for(df, "p", "g", 1.0) == {"A": (3 + 3) / 2, "B": 0.0}


def test_list_result_top_list():
    result = list_result(make_frame(), "p", "g", lambda part: top_flags(part, "p", 50))
    assert result == {"gap": 0.5, "recall": pytest.approx(60 / 84), "size": 50.0}


def test_list_result_quota_list_closes_gap():
    frame = make_frame()
    # доли, дающие каждой большой группе по 20 мест: все отчисления в списке
    quotas = {"A": 20.0, "B": 20.0, "C": 0.0}
    result = list_result(frame, "p", "g",
                         lambda part: quota_flags(part, "p", group_labels(part, "g"), quotas))
    assert result == {"gap": 0.0, "recall": pytest.approx(80 / 84), "size": 40.0}


def test_functions_tolerate_duplicate_index_labels():
    """После объединения таблиц метки индекса повторяются: отбор позиционный."""
    first = pd.DataFrame({"half": [1, 1, 1], "student_id": ["a", "b", "c"], "target": [1, 0, 1],
                          "p": [0.9, 0.5, 0.7], "g": ["A", "B", "A"]})
    second = pd.DataFrame({"half": [2, 2], "student_id": ["d", "e"], "target": [0, 1],
                           "p": [0.8, 0.6], "g": ["A", "B"]})
    frame = pd.concat([first, second])
    assert frame.index.duplicated().any()
    # A: два места в первой дате и ноль во второй, B: ноль и одно
    assert quotas_for(frame, "p", "g", 1.0) == {"A": 1.0, "B": 0.5}
    half = frame[frame["half"] == 1]
    assert top_flags(half, "p", 2).tolist() == [True, False, True]
    labels = group_labels(half, "g")
    flags = quota_flags(half, "p", labels, {"A": 2, "B": 0})
    assert flags.tolist() == [True, False, True] and labels.tolist() == ["A", "B", "A"]


def test_gap_interval_degenerate_case():
    rows = [(1, f"s{i}", 1, 0.9 - i / 100, "A") for i in range(20)]
    frame = pd.DataFrame(rows, columns=["half", "student_id", "target", "p", "g"])
    low, high, within = gap_interval(frame, "p", "g", k=100, repeats=50, seed=1)
    assert (low, high, within) == (0.0, 0.0, 1.0)
