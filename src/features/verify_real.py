"""Проверка согласованности SQL-среза на дату с Python-модулем точек.

SQL-функции (sql/feature_store_real.sql) и режим среза на дату модуля
src/features/real_points.py должны давать одинаковые значения признаков.
Скрипт строит срезы на несколько дат обоими способами и сравнивает каждую
колонку; для дробных колонок допуск 1e-9.

Запуск: .venv/Scripts/python -I src/features/verify_real.py [дата ...]
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

from features.real_points import COLUMNS, build_snapshot  # noqa: E402
from utils.db import connect, engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TOLERANCE = 1e-9
# даты на разные фазы учебного года: конец зимней и летней сессий, середина семестра
DEFAULT_DATES = ("2024-01-31", "2024-06-30", "2025-07-15", "2026-02-10")
# observation_date в срезе равен дате среза, student_id ключ соединения
COMPARE_COLS = [c for c in COLUMNS if c not in ("student_id", "observation_date")]


def _n_diff(left: pd.Series, right: pd.Series) -> int:
    """Число расхождений колонки: два пропуска считаются совпадением."""
    both_na = left.isna() & right.isna()
    one_na = (left.isna() | right.isna()) & ~both_na
    try:
        diff = (pd.to_numeric(left, errors="raise").astype(float)
                - pd.to_numeric(right, errors="raise").astype(float)).abs()
        bad = one_na | (diff > TOLERANCE).fillna(True)
    except (TypeError, ValueError):
        bad = one_na | (left.astype(str).fillna("") != right.astype(str).fillna(""))
    return int(bad.sum())


def main() -> None:
    dates = [date.fromisoformat(d) for d in (sys.argv[1:] or DEFAULT_DATES)]
    eng = engine()
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute((ROOT / "sql" / "feature_store_real.sql").read_text(encoding="utf-8"))
            cur.execute("SELECT * FROM features.backfill_real(%s::date[])", (dates,))
            cols = [d.name for d in cur.description]
            rows = cur.fetchall()
        conn.commit()
    finally:
        conn.close()
    sql_points = pd.DataFrame(rows, columns=cols)
    sql_points["as_of"] = pd.to_datetime(sql_points["as_of"])

    py_parts = []
    for day in dates:
        part = build_snapshot(eng, day.isoformat())
        part["as_of"] = pd.Timestamp(day)
        py_parts.append(part)
    py_points = pd.concat(py_parts, ignore_index=True)
    py_points["observation_date"] = pd.to_datetime(py_points["observation_date"])

    print("даты срезов:", ", ".join(d.isoformat() for d in dates))
    print(f"точек в SQL: {len(sql_points)}, в Python: {len(py_points)}")
    merged = sql_points.merge(py_points, on=["as_of", "student_id"], how="outer",
                              suffixes=("_sql", "_py"), indicator=True)
    only_sql = int((merged["_merge"] == "left_only").sum())
    only_py = int((merged["_merge"] == "right_only").sum())
    print(f"точек только в SQL: {only_sql}, только в Python: {only_py}")

    worst = 0
    for col in COMPARE_COLS:
        n_bad = _n_diff(merged[f"{col}_sql"], merged[f"{col}_py"])
        worst = max(worst, n_bad)
        if n_bad:
            print(f"  расхождений {col}: {n_bad}")

    if worst == 0 and only_sql == 0 and only_py == 0:
        print("\nсогласованность подтверждена: значения совпадают на всех датах среза")
    else:
        print("\nесть расхождения, см. список выше")
        sys.exit(1)


if __name__ == "__main__":
    main()
