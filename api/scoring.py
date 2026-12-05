"""Ядро скоринга: признаки из online-хранилища, модель, объяснение, список.

Послесессионный список это все студенты, материализованные в online-
хранилище, отсортированные по вероятности риска на дату материализации.
Метрики списка в требованиях (recall, precision, справедливость) считаются
по списку рабочей длины LIST_SIZE на одну дату наблюдения.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT), str(ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from api.explain import explain_one, explain_row, prepare_frame  # noqa: E402,F401
from features.store import FeatureStore  # noqa: E402
from models.loader import load_pipeline  # noqa: E402

# Рабочая длина послесессионного списка (решение заказчика 01.12.2026,
# корректировка 5 журнала отклонений docs/experiment_plan.md): список из 300
# на проверке 2023-2025 годов закрывает разрывы полноты по группам
# (0.03, 0.02, 0.10) при полноте 0.92; доли мест остаются экспериментом
# (notebooks/06_real_data_model, раздел 12).
LIST_SIZE = 300


class StudentNotInStore(KeyError):
    """Студента нет в online-хранилище."""


class ScoringService:
    """Модель + online-хранилище признаков с единым API для маршрутов."""

    def __init__(self, pipeline=None, meta=None, store: FeatureStore | None = None):
        self.pipeline, self.meta = (pipeline, meta) if pipeline is not None else load_pipeline()
        self.store = store or FeatureStore()
        self.columns = list(self.meta["features"])
        params = self.meta.get("params", {})
        size = params.get("iterations") or params.get("n_estimators") or ""
        self.version = self.meta.get("version") or (f"catboost-{size}" if size else "model")
        # Пороги категорий приходят с моделью (пороги реальной модели заданы
        # по валидации); для модели синтетического контура без порогов
        # действуют прежние значения 0.6 и 0.3.
        self.thresholds = self.meta.get("thresholds", {"high": 0.6, "medium": 0.3})
        self.created = self.meta.get("created", "")

    def category(self, probability: float) -> str:
        """Категория внимания куратора по вероятности."""
        if probability >= self.thresholds["high"]:
            return "высокий"
        if probability >= self.thresholds["medium"]:
            return "средний"
        return "низкий"

    def online_meta(self) -> dict:
        """Метаданные материализации: дата среза, число студентов."""
        return self.store.online_meta()

    def _score_frame(self, df):
        proba = self.pipeline.predict_proba(df[self.columns])[:, 1]
        return [float(v) for v in proba]

    def score_one(self, student_id: str) -> dict:
        """Оценка одного студента с объяснением.

        Студент без признаков в online-хранилище дает StudentNotInStore.
        """
        features = self.store.read_online(student_id)
        if features is None:
            raise StudentNotInStore(student_id)
        df = prepare_frame([features], self.columns)
        probability = self._score_frame(df)[0]
        return {
            "student_id": student_id,
            "probability": round(probability, 4),
            "category": self.category(probability),
            "model_version": self.version,
            "factors": explain_one(self.pipeline, features, self.columns, top=5),
        }

    def session_list(self, limit: int | None = None,
                     min_probability: float | None = None) -> dict:
        """Послесессионный список на дату материализации.

        Все студенты online-хранилища сортируются по убыванию вероятности;
        min_probability отбирает категорию внимания, limit ограничивает
        длину списка.
        """
        batch = self.store.read_online_batch(self.store.online_student_ids())
        rows = []
        for student_id, features in batch.items():
            df = prepare_frame([features], self.columns)
            probability = self._score_frame(df)[0]
            if min_probability is None or probability >= min_probability:
                rows.append({
                    "student_id": student_id,
                    "probability": round(probability, 4),
                    "category": self.category(probability),
                    "semester_no": features.get("semester_no"),
                    "debts_open": features.get("debts_open"),
                })
        rows.sort(key=lambda item: item["probability"], reverse=True)
        if limit is not None:
            rows = rows[:limit]
        meta = self.store.online_meta()
        return {
            "as_of": meta.get("as_of"),
            "model_version": self.version,
            "count": len(rows),
            "items": rows,
        }

    def explain_batch(self, student_ids: list[str], top: int = 5) -> dict[str, list[dict]]:
        """Объяснения нескольких студентов в формате score_one."""
        features = self.store.read_online_batch(student_ids)
        if not features:
            return {}
        ids = list(features)
        df = prepare_frame([features[sid] for sid in ids], self.columns)
        rows = explain_row(self.pipeline, df, self.columns, top=top)
        result = {}
        for sid, items in zip(ids, rows):
            for item in items:
                item["value"] = features[sid].get(item["column"])
                item["direction"] = "повышает риск" if item["contribution"] > 0 else "снижает риск"
            result[sid] = items
        return result

    def push_batch(self, items: list[dict], calculation_id: str, client,
                   calculation_date: str | None = None) -> dict:
        """Отправка оценок в 1С POST /scoring/batch (идемпотентно по расчету).

        items уже содержат studentId как идентификатор зачетной книги;
        факторы сокращаются до трех главных для регистра АР_ОценкиРиска.
        calculation_date это дата наблюдения списка, обязательное поле пакета.
        """
        payload = []
        for item in items:
            payload.append({
                "studentId": item["studentId"],
                "riskProbability": item["riskProbability"],
                "riskCategory": item["riskCategory"],
                "modelVersion": self.version,
                "factors": item.get("factors", [])[:3],
            })
        return client.scoring_batch(calculation_id, payload, calculation_date=calculation_date)
