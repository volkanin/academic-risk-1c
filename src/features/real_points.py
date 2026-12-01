"""Признаки со срезом на дату на реальных витринах: точки «студент, семестр».

Контур реальных данных (корректировка 3 журнала отклонений,
docs/experiment_plan.md). Единица наблюдения: студент и учебное полугодие,
в котором у студента есть учебные отметки. Наблюдение ставится на конец
полугодия студента: дату его последней ведомости в этом полугодии,
но не позже конца полугодия.

Правила среза (docs/experiment_plan.md, раздел 1):
1. Учебный год делится на осеннее полугодие (1 июля - 31 января) и весеннее
   (1 февраля - 30 июня). Индекс полугодия: 2 * год для осеннего, 2 * год + 1
   для весеннего. Номер семестра студента считается от зачисления.
2. Признак на дату наблюдения D использует только события с датой не позже D.
3. Целевое событие: приказ об отчислении по академическому или финансовому
   основанию с датой вступления в силу в интервале (D, конец следующего
   полугодия]. Нейтральные отчисления дают target 0 (решение заказчика
   30.11.2026: таких студентов не исключать).
4. Точка не создаётся, если на дату D студент выбыл (отчисление, выпуск,
   перевод, академический отпуск) и ещё не восстановился.

Решения по данным:
- в выборке только студенты вуза (пять состояний, флаг is_student витрины);
- учебные отметки: именованные шкалы. Числа стобалльной шкалы в ведомостях
  это вступительные испытания без периода контроля, в учебные признаки не
  входят; задолженности, открытые такими ведомостями, тоже отбрасываются;
- средний балл считается по отметкам 2-5, «Зачтено» и «Неявка» в средний
  балл не входят (неявка учитывается счетчиком);
- общежитие и академический отпуск восстанавливаются по приказам на дату D;
- групповой контекст: средний балл когорты плана (учебный план и год
  зачисления) за предыдущее полугодие.

Запуск: .venv/Scripts/python -I src/features/real_points.py  (таблица features.real_points)
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from utils.db import connect, engine  # noqa: E402

STUDY_MARKS = ("Отлично", "Хорошо", "Удовлетворительно", "Неудовлетворительно",
               "Зачтено", "Не зачтено", "Неявка")
GRADE_POINTS = {"Отлично": 5, "Хорошо": 4, "Удовлетворительно": 3, "Неудовлетворительно": 2}
FAIL_MARKS = ("Неудовлетворительно", "Не зачтено", "Неявка")
# окно свежих задолженностей: открытых за год до даты наблюдения
RECENT_DAYS = 365
EXIT_TYPES = ("Отчисление", "Выпуск", "Перевод в другой вуз", "Уход в академический отпуск")
ENTRY_TYPES = ("Восстановление", "Восстановление из академического отпуска", "Зачисление в вуз",
               "Зачисление в вуз вне приемной кампании", "Перевод из другого вуза")
TARGET_CLASSES = ("академическое", "финансовое")
HOSTEL_TYPES = {"Заселение в общежитие": True, "Переселение в общежитии": True,
                "Выселение из общежития": False}
LEAVE_TYPES = ("Уход в академический отпуск", "Восстановление из академического отпуска")
# приказы по общежитиям ведутся с сентября 2016 года; раньше состояние неизвестно
HOSTEL_ORDERS_SINCE = np.datetime64("2016-09-01")

COLUMNS = [
    "student_id", "program_id", "faculty", "admission_year", "observation_date", "half",
    "semester_no", "period_end", "age", "gender", "region", "is_non_local", "hostel",
    "privilege", "study_form", "basis", "exam_score", "semesters_done", "gpa_mean", "gpa_last",
    "gpa_prev", "gpa_delta", "gpa_slope", "gpa_std", "worsening_streak", "first_attempt_share",
    "n_retries", "n_no_shows", "n_fails", "n_fails_last", "fail_rate_last", "debts_open", "debts_open_recent",
    "stale_debts", "debts_closed", "debts_days_open", "group_gpa_prev", "credits_planned", "n_exams_planned", "on_leave",
    "leaves_taken", "target",
]


def half_index(day) -> int:
    """Индекс учебного полугодия даты: 2 * год (осень, с июля), 2 * год + 1 (весна)."""
    return 2 * day.year + (0 if day.month >= 7 else -1)


def half_bounds(half: int) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Начало и конец учебного полугодия по индексу."""
    year, spring = divmod(half, 2)
    if spring == 0:
        return pd.Timestamp(year, 7, 1), pd.Timestamp(year + 1, 1, 31)
    return pd.Timestamp(year + 1, 2, 1), pd.Timestamp(year + 1, 6, 30)


def worsening_streak(values) -> np.ndarray:
    """Серия падений среднего балла к текущему полугодию (по полугодиям с оценками)."""
    result = np.zeros(len(values), dtype=int)
    streak, previous = 0, np.nan
    for i, value in enumerate(np.asarray(values, dtype=float)):
        if np.isnan(value):
            result[i] = 0
            continue
        streak = streak + 1 if not np.isnan(previous) and value < previous else 0
        result[i] = streak
        previous = value
    return result


def expanding_slope_std(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Накопленный наклон и разброс (смещённая оценка, ddof=1) среднего балла
    по полугодиям с оценками; полугодия без оценок пропускаются."""
    sid, y = df["student_id"], df["gpa"]
    known = y.notna()
    n = known.groupby(sid).cumsum()
    x = n - 1
    y0 = y.fillna(0.0)
    sum_y = y0.groupby(sid).cumsum()
    sum_xy = (y0 * x).groupby(sid).cumsum()
    sum_x = (x * known).groupby(sid).cumsum()
    sum_xx = (x * x * known).groupby(sid).cumsum()
    sum_yy = (y0 * y0).groupby(sid).cumsum()
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = (n * sum_xy - sum_x * sum_y) / (n * sum_xx - sum_x ** 2)
        var = (n * sum_yy - sum_y ** 2) / (n * (n - 1))
    slope = slope.where(n >= 2)
    std = np.sqrt(var.where(var > 1e-12))
    return slope, std


def load_frames(eng) -> dict:
    """Витрины cleaned, нужные для точек реального контура."""
    students = pd.read_sql("""
        SELECT student_id, program_id, faculty, gender, region, is_non_local, privilege,
               study_form, basis, age, admission_date, admission_year, exam_score
        FROM cleaned.vs_students WHERE is_student
    """, eng, parse_dates=["admission_date"])
    grades = pd.read_sql("""
        SELECT student_id, program_id, discipline_id, semester, attempt_no, grade, exam_date, event_id
        FROM cleaned.vs_grades
    """, eng, parse_dates=["exam_date"])
    debts = pd.read_sql("""
        SELECT student_id, discipline_id, program_id, semester, arose_date, closed_date, days_open,
               event_id_open
        FROM cleaned.vs_debts
    """, eng, parse_dates=["arose_date", "closed_date"])
    movements = pd.read_sql("""
        SELECT student_id, order_type, order_class, effective_date
        FROM cleaned.vs_movements
    """, eng, parse_dates=["effective_date"])
    load = pd.read_sql("SELECT program_id, semester, credits, n_exams FROM cleaned.vs_load", eng)
    return {"students": students, "grades": grades, "debts": debts,
            "movements": movements, "load": load}


def _timeline(points: pd.DataFrame, debts: pd.DataFrame, movements: pd.DataFrame) -> pd.DataFrame:
    """Признаки по датам на каждую точку: долги, общежитие, отпуск, выбытие, целевое."""
    debt_by = {sid: part for sid, part in debts.groupby("student_id")}
    move_by = {sid: part for sid, part in movements.groupby("student_id")}
    columns = ["debts_open", "debts_open_recent", "debts_closed", "debts_days_open", "hostel_at",
               "on_leave", "leaves_taken", "is_out", "target"]
    result = {name: [] for name in columns}

    def sorted_dates(frame, column):
        return np.sort(frame[column].values.astype("datetime64[ns]"))

    for sid, part in points.groupby("student_id", sort=False):
        dates = part["observation_date"].values.astype("datetime64[ns]")
        window = part["window_end"].values.astype("datetime64[ns]")
        count = len(part)

        dg = debt_by.get(sid)
        if dg is None or dg.empty:
            n_open = np.zeros(count, dtype=int)
            n_recent = np.zeros(count, dtype=int)
            n_closed = np.zeros(count, dtype=int)
            days = np.full(count, np.nan)
        else:
            arose = sorted_dates(dg, "arose_date")
            closed_rows = dg[dg["closed_date"].notna()].sort_values("closed_date")
            closed = closed_rows["closed_date"].values.astype("datetime64[ns]")
            cum_days = np.concatenate([[0.0], np.cumsum(closed_rows["days_open"].to_numpy(float))])
            n_arose = np.searchsorted(arose, dates, side="right")
            n_closed = np.searchsorted(closed, dates, side="right")
            n_open, days = n_arose - n_closed, cum_days[n_closed]
            # свежие: открыты не раньше чем за год до D и ещё не закрыты
            opened_at = dg["arose_date"].values.astype("datetime64[ns]")
            closed_at = dg["closed_date"].values.astype("datetime64[ns]")
            still = np.isnat(closed_at)[:, None] | (closed_at[:, None] > dates[None, :])
            n_recent = ((opened_at[:, None] > dates[None, :] - np.timedelta64(RECENT_DAYS, "D"))
                        & (opened_at[:, None] <= dates[None, :]) & still).sum(axis=0)
        result["debts_open"].append(n_open)
        result["debts_open_recent"].append(n_recent)
        result["debts_closed"].append(n_closed)
        result["debts_days_open"].append(days)

        mv = move_by.get(sid)
        if mv is None or mv.empty:
            hostel = np.where(dates < HOSTEL_ORDERS_SINCE, None, False)
            on_leave = np.zeros(count, dtype=bool)
            leaves = np.zeros(count, dtype=int)
            is_out = np.zeros(count, dtype=bool)
            target = np.zeros(count, dtype=int)
        else:
            ho = mv[mv["order_type"].isin(HOSTEL_TYPES)].sort_values(["effective_date", "order_type"], kind="stable")
            if ho.empty:
                hostel = np.where(dates < HOSTEL_ORDERS_SINCE, None, False)
            else:
                idx = np.searchsorted(ho["effective_date"].values.astype("datetime64[ns]"),
                                      dates, side="right") - 1
                flags = ho["order_type"].map(HOSTEL_TYPES).to_numpy()
                hostel = np.array([False if i < 0 else flags[i] for i in idx], dtype=object)
                unknown = (idx < 0) & (dates < HOSTEL_ORDERS_SINCE)
                hostel = np.where(unknown, None, hostel)
            leave = sorted_dates(mv[mv["order_type"] == LEAVE_TYPES[0]], "effective_date")
            restore = sorted_dates(mv[mv["order_type"] == LEAVE_TYPES[1]], "effective_date")
            n_leave = np.searchsorted(leave, dates, side="right")
            on_leave = n_leave > np.searchsorted(restore, dates, side="right")
            leaves = n_leave

            events = mv[mv["order_type"].isin(EXIT_TYPES + ENTRY_TYPES)]
            events = events.sort_values(["effective_date", "order_type"], kind="stable")
            idx = np.searchsorted(events["effective_date"].values.astype("datetime64[ns]"),
                                  dates, side="right") - 1
            exits = events["order_type"].isin(EXIT_TYPES).to_numpy()
            is_out = (idx >= 0) & np.where(idx >= 0, exits[idx.clip(0)], False)

            fired = mv[(mv["order_type"] == "Отчисление") & mv["order_class"].isin(TARGET_CLASSES)]
            fired_at = sorted_dates(fired, "effective_date")
            target = (np.searchsorted(fired_at, window, side="right")
                      > np.searchsorted(fired_at, dates, side="right")).astype(int)
        result["hostel_at"].append(hostel)
        result["on_leave"].append(on_leave)
        result["leaves_taken"].append(leaves)
        result["is_out"].append(is_out)
        result["target"].append(target)

    out = pd.DataFrame({name: np.concatenate(result[name]) for name in columns}, index=points.index)
    return out


def build_points(eng=None, as_of=None) -> pd.DataFrame:
    """Точки «студент, полугодие» с признаками и целевой переменной.

    Без даты возвращаются все полугодия студента (история для обучения).
    С датой as_of возвращается срез на эту дату: каждому студенту его
    последнее полугодие с учебными отметками не позже даты, наблюдение на
    саму дату, выбывшие на дату студенты исключаются.
    """
    eng = eng or engine()
    frames = load_frames(eng)
    students, grades, debts, movements, load = (frames[k] for k in
                                                ("students", "grades", "debts", "movements", "load"))
    ids = set(students["student_id"])

    # Учебные отметки студентов вуза и полугодие ведомости
    g = grades[grades["grade"].isin(STUDY_MARKS) & grades["student_id"].isin(ids)].copy()
    if as_of is not None:
        g = g[g["exam_date"] <= pd.Timestamp(as_of)]
    g["num"] = g["grade"].map(GRADE_POINTS)
    g["half"] = 2 * g["exam_date"].dt.year + np.where(g["exam_date"].dt.month >= 7, 0, -1)
    g = g.sort_values(["student_id", "exam_date", "attempt_no", "program_id"], kind="stable")
    g["key"] = (g["student_id"] + "|" + g["program_id"].fillna("") + "|"
                + g["discipline_id"].fillna("") + "|" + g["semester"].fillna(0).astype(int).astype(str))
    g["no_show"] = g["grade"] == "Неявка"
    g["retry"] = g["attempt_no"] >= 2
    g["fail"] = g["grade"].isin(FAIL_MARKS)

    # Задолженности, открытые учебными ведомостями (не вступительными испытаниями)
    opening = set(g["event_id"].str.split(":", n=2).str[1:].str.join(":"))
    debt_key = debts["event_id_open"].str.split(":", n=2).str[1:].str.join(":")
    debts = debts[debt_key.isin(opening)]

    # Полугодия студента: дата наблюдения, средний балл, счётчики
    agg = g.groupby(["student_id", "half"]).agg(
        observation_date=("exam_date", "max"), gpa=("num", "mean"),
        retries=("retry", "sum"), no_shows=("no_show", "sum"), fails=("fail", "sum"),
        marks=("grade", "size"), program=("program_id", "last"))
    agg = agg.reset_index().sort_values(["student_id", "half"], kind="stable").reset_index(drop=True)
    # первое полугодие студента: отсчет номера семестра, считается до среза на дату
    agg["first_half"] = agg.groupby("student_id")["half"].transform("min")
    sid = agg["student_id"]
    grp = agg.groupby("student_id", sort=False)
    agg["semesters_done"] = grp.cumcount()
    prev_half = grp["half"].shift(1)
    agg["gpa_prev"] = grp["gpa"].shift(1).where(prev_half == agg["half"] - 1)
    agg["gpa_slope"], agg["gpa_std"] = expanding_slope_std(agg)
    known = agg["gpa"].notna()
    agg["gpa_mean"] = (agg["gpa"].fillna(0.0).groupby(sid).cumsum()
                       / known.groupby(sid).cumsum()).where(known)
    agg["worsening_streak"] = (agg.groupby("student_id", sort=False)["gpa"]
                               .transform(worsening_streak))
    agg["gpa_last"] = agg["gpa"]

    # Дисциплины с первой попытки: доля затронутых дисциплин без пересдач
    key_first = g.groupby(["student_id", "key"], as_index=False)["half"].min()
    retake_first = g[g["retry"]].groupby(["student_id", "key"], as_index=False)["half"].min()
    for frame, name in ((key_first, "new_keys"), (retake_first, "new_retaken")):
        counts = frame.groupby(["student_id", "half"]).size().rename(name)
        agg = agg.merge(counts, left_on=["student_id", "half"], right_index=True, how="left")
        agg[name] = agg[name].fillna(0)
    grp = agg.groupby("student_id", sort=False)
    touched, retaken = grp["new_keys"].cumsum(), grp["new_retaken"].cumsum()
    agg["first_attempt_share"] = (1 - retaken / touched.replace(0, np.nan))
    agg["n_retries"] = grp["retries"].cumsum()
    agg["n_no_shows"] = grp["no_shows"].cumsum()
    agg["n_fails"] = grp["fails"].cumsum()
    agg["n_fails_last"] = agg["fails"]
    agg["fail_rate_last"] = agg["fails"] / agg["marks"]

    if as_of is not None:
        latest = agg.groupby("student_id")["half"].transform("max")
        agg = agg[agg["half"] == latest].copy()
        agg["observation_date"] = pd.Timestamp(as_of)

    points = agg.merge(students, on="student_id", how="left")
    # Номер семестра считается от зачисления; если первая ведомость раньше
    # приказа о зачислении, отсчет идет от первой ведомости. Номер
    # ограничен двенадцатью: более длинные истории это повторные восстановления.
    points["admission_half"] = points["admission_date"].map(
        lambda d: half_index(d) if pd.notna(d) else np.nan)
    first_half = points["first_half"]
    earlier = points["admission_half"].isna() | (points["admission_half"] > first_half)
    points["admission_half"] = points["admission_half"].where(~earlier, first_half)
    points["semester_no"] = ((points["half"] - points["admission_half"]).astype(int) + 1).clip(1, 12)
    bounds = points["half"].map(half_bounds)
    points["period_end"] = [b[1] for b in bounds]
    points["window_end"] = points["half"].map(lambda h: half_bounds(h + 1)[1])
    if as_of is None:
        points["observation_date"] = points[["observation_date", "period_end"]].min(axis=1)
    # Возраст на дату наблюдения: в витрине хранится возраст на дату среза загрузки
    points = _add_age(points, eng)
    points["admission_year"] = points["admission_year"].astype("Int64")
    points["exam_score"] = pd.to_numeric(points["exam_score"], errors="coerce")

    # Нагрузка семестра из учебного плана: план берется из последней
    # ведомости полугодия (в записи состояния лежит другой документ плана)
    load_idx = load.set_index(["program_id", "semester"])
    plan_key = list(zip(points["program"], points["semester_no"]))
    in_plan = [k in load_idx.index for k in plan_key]
    for column, name in (("credits", "credits_planned"), ("n_exams", "n_exams_planned")):
        values = load_idx[column].reindex(plan_key).to_numpy(dtype=float)
        points[name] = np.where(in_plan, values, np.nan)

    # Даты: долги, общежитие, отпуск, выбытие, целевое событие
    points = points.sort_values(["student_id", "half"], kind="stable").reset_index(drop=True)
    timeline = _timeline(points, debts, movements)
    points = pd.concat([points, timeline], axis=1)
    points = points[~points["is_out"]].copy()

    # Групповой контекст: когорта плана за предыдущее полугодие
    points["cohort"] = (points["program_id"].fillna("") + "|"
                        + points["admission_year"].fillna(0).astype(int).astype(str))
    cohort_mean = (points.dropna(subset=["gpa_last"]).groupby(["cohort", "half"])["gpa_last"]
                   .mean().rename("group_gpa_prev"))
    points["prev_half"] = points["half"] - 1
    points = points.merge(cohort_mean, left_on=["cohort", "prev_half"],
                          right_index=True, how="left")

    points["gpa_delta"] = points["gpa_last"] - points["gpa_prev"]
    points["stale_debts"] = points["debts_open"] - points["debts_open_recent"]
    points["hostel"] = points["hostel_at"]
    points["target"] = points["target"].astype(int)
    return points[COLUMNS].sort_values(["student_id", "half"], kind="stable").reset_index(drop=True)


def build_snapshot(eng, as_of) -> pd.DataFrame:
    """Срез признаков на произвольную дату: по одной точке на студента."""
    return build_points(eng, as_of=as_of)

def _add_age(points: pd.DataFrame, eng) -> pd.DataFrame:
    """Возраст на дату наблюдения по возрасту на дату среза загрузки студентов."""
    reference = pd.Timestamp(pd.read_sql(
        "SELECT value FROM raw.onec_meta WHERE key = 'students_as_of'", eng).iloc[0, 0])
    born = reference.year - points["age"]
    day = points["observation_date"]
    beforeBirthday = (day.dt.month < reference.month) | (
        (day.dt.month == reference.month) & (day.dt.day < reference.day))
    points["age"] = (day.dt.year - born - beforeBirthday.astype(int)).astype("Int64")
    return points


DDL = """
CREATE SCHEMA IF NOT EXISTS features;
-- Таблица производная: пересоздается при каждом построении
DROP TABLE IF EXISTS features.real_points;
CREATE TABLE features.real_points (
    student_id       text NOT NULL,
    program_id       text,
    faculty          text,
    admission_year   integer,
    observation_date date NOT NULL,
    half             integer NOT NULL,
    semester_no      integer,
    period_end       date,
    age              integer,
    gender           text,
    region           text,
    is_non_local     boolean,
    hostel           boolean,
    privilege        boolean,
    study_form       text,
    basis            text,
    exam_score       numeric,
    semesters_done   integer,
    gpa_mean         double precision,
    gpa_last         double precision,
    gpa_prev         double precision,
    gpa_delta        double precision,
    gpa_slope        double precision,
    gpa_std          double precision,
    worsening_streak integer,
    first_attempt_share double precision,
    n_retries        integer,
    n_no_shows       integer,
    n_fails          integer,
    n_fails_last     integer,
    fail_rate_last   double precision,
    debts_open       integer,
    debts_open_recent integer,
    stale_debts      integer,
    debts_closed     integer,
    debts_days_open  double precision,
    group_gpa_prev   double precision,
    credits_planned  double precision,
    n_exams_planned  double precision,
    on_leave         boolean,
    leaves_taken     integer,
    target           integer NOT NULL,
    PRIMARY KEY (student_id, half)
);
TRUNCATE TABLE features.real_points;
"""


def save_points(points: pd.DataFrame, conn) -> int:
    """Запись точек в features.real_points (COPY, повторный запуск заменяет)."""
    import io
    buffer = io.StringIO()
    points.to_csv(buffer, index=False, header=False, na_rep="")
    buffer.seek(0)
    with conn.cursor() as cur:
        cur.execute(DDL)
        cur.copy_expert(
            f"COPY features.real_points ({', '.join(COLUMNS)}) FROM STDIN WITH (FORMAT csv, NULL '')",
            buffer)
    conn.commit()
    return len(points)


def main() -> None:
    eng = engine()
    points = build_points(eng)
    conn = connect()
    try:
        n = save_points(points, conn)
    finally:
        conn.close()
    print(f"features.real_points: {n} точек, студентов {points['student_id'].nunique()}")
    print(f"target = 1: {int(points['target'].sum())} ({points['target'].mean():.2%})")


if __name__ == "__main__":
    main()
