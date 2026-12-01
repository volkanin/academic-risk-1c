"""Справедливость послесессионных списков: разрыв полноты и доли мест.

Разрыв полноты: для каждого списка (даты наблюдения) считается полнота
внутри групп, доля найденных отчислений среди отчислений группы; разрыв это
разность наибольшей и наименьшей полноты. Группы с числом отчислений меньше
MIN_POSITIVES в разрыв не входят: их полнота слишком шумная. Оценка разрыва
по малому числу отчислений неточная, поэтому считается доверительный
интервал (бутстреп по студентам при фиксированном списке: студент попадает
в выборку целиком, со всеми своими точками).

Доли мест по группам: мера выравнивания полноты. Вместо одного списка
«первые k по вероятности» каждой группе выделяется своя доля мест. Доли
подбираются на датах настройки: для каждой группы считается, сколько мест
ей нужно на дату, чтобы полнота группы достигла заданной цели; доля это
среднее по датам. Внутри группы места занимаются по вероятности. Если
целые части долей не заполняют список, остаток добирается по вероятности
без учета групп; если какая-то группа меньше своей доли, лишние места
отдаются обратно общему списку.

Функции работают с DataFrame со столбцами: half (дата наблюдения),
student_id, target (0 или 1), столбец вероятности и столбец групп.
Исполнение на реальных данных: notebooks/06_real_data_model, разделы 8 и 12.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

UNKNOWN = "не указан"
MIN_POSITIVES = 15
LABELS = {
    "is_non_local": {0.0: "местный", 1.0: "иногородний"},
    "hostel": {0.0: "своё жильё", 1.0: "общежитие"},
}


def group_labels(part: pd.DataFrame, column: str) -> pd.Series:
    """Названия групп; пропуск отдельная группа."""
    values = part[column]
    if column in LABELS:
        values = values.map(LABELS[column]).astype(object)
    else:
        values = values.astype(object)
    return values.where(values.notna(), UNKNOWN).astype(str)


def group_table(df: pd.DataFrame, score: str, column: str, k: int = 100) -> pd.DataFrame:
    """Отчисления и найденные по группам в списках из k (объединение дат)."""
    rows = []
    for _, part in df.groupby("half"):
        rows.append(_counts(part, group_labels(part, column), top_flags(part, score, k).to_numpy()))
    return pd.concat(rows).groupby("group").sum().astype(int)


def _counts(part: pd.DataFrame, labels: pd.Series, flags: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame({"group": labels.to_numpy(), "pos": part["target"].to_numpy(),
                         "hit": part["target"].to_numpy() * flags}).groupby("group").sum()


def gap_of(table: pd.DataFrame) -> tuple[float, dict]:
    """Разрыв полноты между группами, где не меньше MIN_POSITIVES отчислений."""
    big = table[table["pos"] >= MIN_POSITIVES]
    recall = big["hit"] / big["pos"]
    return float(recall.max() - recall.min()), recall.round(3).to_dict()


def gap_interval(df: pd.DataFrame, score: str, column: str, k: int = 100,
                 repeats: int = 1000, seed: int = 0) -> tuple[float, float, float]:
    """Доверительный интервал разрыва: бутстреп по студентам, список фиксирован.

    Возврат: нижняя и верхняя границы 95% и доля повторов, где разрыв в
    допуске 0.10.
    """
    labels = group_labels(df, column).to_numpy()
    in_top = (df.groupby("half")[score].rank(ascending=False) <= k).to_numpy()
    students = pd.factorize(df["student_id"])[0]
    codes = pd.factorize(labels)[0]
    positives = df["target"].to_numpy().astype(float)
    found = positives * in_top
    rng = np.random.RandomState(seed)
    gaps = []
    for _ in range(repeats):
        drawn = np.bincount(rng.randint(0, students.max() + 1, students.max() + 1),
                            minlength=students.max() + 1)
        weight = drawn[students]
        pos = np.bincount(codes, weights=positives * weight, minlength=codes.max() + 1)
        hit = np.bincount(codes, weights=found * weight, minlength=codes.max() + 1)
        enough = pos >= MIN_POSITIVES
        if enough.any():
            recall = hit[enough] / pos[enough]
            gaps.append(recall.max() - recall.min())
    gaps = np.array(gaps)
    return (float(np.percentile(gaps, 2.5)), float(np.percentile(gaps, 97.5)),
            float((gaps <= 0.10).mean()))


def _by_probability(values: np.ndarray) -> np.ndarray:
    """Позиции строк по убыванию вероятности; равные сохраняют порядок строк."""
    return np.argsort(-values, kind="stable")


def top_flags(part: pd.DataFrame, score: str, k: int) -> pd.Series:
    """Список из k первых по вероятности: истина у попавших."""
    values = part[score].to_numpy(dtype=float)
    chosen = np.zeros(len(part), dtype=bool)
    chosen[_by_probability(values)[:min(k, len(part))]] = True
    return pd.Series(chosen, index=part.index)


def quota_flags(part: pd.DataFrame, score: str, labels, quotas: dict) -> pd.Series:
    """Список с долями мест: целые части долей по группам, остаток по вероятности.

    Отбор позиционный: метки индекса не используются, повторяющиеся метки
    не смешивают строки.
    """
    values = part[score].to_numpy(dtype=float)
    labels = np.asarray(labels)
    chosen = np.zeros(len(part), dtype=bool)
    for value in np.unique(labels):
        members = np.flatnonzero(labels == value)
        k = min(int(np.floor(quotas.get(value, 0))), len(members))
        if k > 0:
            chosen[members[_by_probability(values[members])[:k]]] = True
    rest = int(round(sum(quotas.values()))) - int(chosen.sum())
    order = _by_probability(values)
    if rest > 0:
        chosen[order[~chosen[order]][:rest]] = True
    elif rest < 0:
        # какая-то группа меньше своей доли: лишние места возвращаются общему списку
        chosen[order[chosen[order]][-rest:]] = False
    return pd.Series(chosen, index=part.index)


def quotas_for(df: pd.DataFrame, score: str, column: str, target: float) -> dict:
    """Доли мест из дат настройки: сколько мест группе нужно, чтобы полнота достигла цели."""
    need: dict = {}
    for _, part in df.groupby("half"):
        labels = group_labels(part, column).to_numpy()
        values = part[score].to_numpy(dtype=float)
        for value in np.unique(labels):
            members = np.flatnonzero(labels == value)
            ordered = members[_by_probability(values[members])]
            cumulative = part["target"].to_numpy()[ordered].cumsum()
            positives = int(cumulative[-1]) if len(cumulative) else 0
            if positives == 0:
                need.setdefault(value, []).append(0)
                continue
            reached = np.nonzero(cumulative >= target * positives)[0]
            need.setdefault(value, []).append(len(members) if len(reached) == 0 else int(reached[0]) + 1)
    return {value: float(np.mean(places)) for value, places in need.items()}


def list_result(df: pd.DataFrame, score: str, column: str, flags_of) -> dict:
    """Разрыв, общая полнота и средняя длина списка при заданном правиле отбора."""
    rows, sizes = [], []
    for _, part in df.groupby("half"):
        flags = flags_of(part)
        sizes.append(int(flags.sum()))
        rows.append(_counts(part, group_labels(part, column), flags.to_numpy()))
    table = pd.concat(rows).groupby("group").sum()
    gap, _ = gap_of(table)
    return {"gap": gap, "recall": float(table["hit"].sum() / table["pos"].sum()),
            "size": float(np.mean(sizes))}
