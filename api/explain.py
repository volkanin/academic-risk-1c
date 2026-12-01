"""Объяснение оценки студента: вклады признаков через SHAP.

Механика из ноутбука 04 (блок 3.3): SHAP встроенного механизма CatBoost
с агрегацией вкладов one-hot до исходных колонок конвейера. Для одного
студента возвращаются признаки с наибольшим модулем вклада и направлением
(повышает или снижает риск). Это объяснение для куратора, а не причинная
интерпретация.
"""

from __future__ import annotations

import weakref

import numpy as np
import pandas as pd
from catboost import Pool as CatPool

# Состав колонок модели (ноутбук 03): булевы колонки идут в числовую ветку
# конвейера, категориальные в one-hot.
CAT_COLS = ["gender", "region", "study_form", "basis", "previous_education", "faculty"]
BOOL_COLS = ["is_non_local", "hostel", "privilege", "medal", "on_leave"]

# Объяснители древесных моделей без встроенного SHAP (случайный лес):
# построение объяснителя дорогое, он строится один раз на модель.
_TREE_EXPLAINERS = weakref.WeakKeyDictionary()


def prepare_frame(rows: list[dict], columns: list[str]) -> pd.DataFrame:
    """Строки признаков в DataFrame с типами конвейера обучения.

    Булевы колонки приводятся к 0/1 как при обучении, категориальные
    остаются строками, пропуски дают None.
    """
    df = pd.DataFrame(rows, columns=columns)
    # Нечисловые типы (целые с пропусками, Decimal, булевы) приводятся к float,
    # как при обучении; категориальные остаются строками.
    for col in columns:
        if col not in CAT_COLS:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _orig_col(name: str) -> str:
    """Исходная колонка конвейера: num__x -> x, cat__gender_Мужской -> gender."""
    if name.startswith("num__"):
        return name[5:]
    if name.startswith("cat__"):
        suffix = name[5:]
        for col in sorted(CAT_COLS, key=len, reverse=True):
            if suffix == col or suffix.startswith(col + "_"):
                return col
    return name


def _shap_values(clf, transformed, names: list[str]) -> np.ndarray:
    """Вклады закодированных признаков по строкам.

    CatBoost считает их встроенным механизмом; прочие древесные модели
    (случайный лес) через TreeExplainer библиотеки shap, для бинарного
    классификатора берется класс 1.
    """
    if hasattr(clf, "get_feature_importance"):
        return clf.get_feature_importance(CatPool(transformed, feature_names=names),
                                          type="ShapValues")[:, :-1]
    import shap

    dense = transformed.toarray() if hasattr(transformed, "toarray") else np.asarray(transformed)
    explainer = _TREE_EXPLAINERS.get(clf)
    if explainer is None:
        explainer = shap.TreeExplainer(clf)
        _TREE_EXPLAINERS[clf] = explainer
    values = explainer.shap_values(dense)
    if getattr(values, "ndim", 0) == 3:
        return values[..., 1]
    if isinstance(values, list):
        return values[1]
    return values


def explain_row(pipeline, df: pd.DataFrame, columns: list[str], top: int = 5) -> list[dict]:
    """Вклады признаков для строк DataFrame (одной или нескольких).

    Возврат: список словарей column, contribution по каждой строке сверху
    по модулю вклада; значения колонок берет вызывающий код.
    """
    pre = pipeline.named_steps["pre"]
    clf = pipeline.named_steps["clf"]
    names = list(pre.get_feature_names_out())
    transformed = pre.transform(df[columns])
    shap = _shap_values(clf, transformed, names)
    orig_names = np.array([_orig_col(n) for n in names])
    result = []
    for row_values in shap:
        contributions = {}
        for col in np.unique(orig_names):
            contributions[col] = float(row_values[orig_names == col].sum())
        ordered = sorted(contributions.items(), key=lambda kv: abs(kv[1]), reverse=True)[:top]
        result.append([{"column": col, "contribution": round(value, 4)}
                       for col, value in ordered])
    return result


def explain_one(pipeline, features: dict, columns: list[str], top: int = 5) -> list[dict]:
    """Объяснение одного студента: колонка, значение, вклад, направление."""
    df = prepare_frame([features], columns)
    shap_rows = explain_row(pipeline, df, columns, top=top)[0]
    for item in shap_rows:
        value = features.get(item["column"])
        item["value"] = value if value is not None else None
        item["direction"] = "повышает риск" if item["contribution"] > 0 else "снижает риск"
    return shap_rows
