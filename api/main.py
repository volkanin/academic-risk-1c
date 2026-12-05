"""REST API сервиса раннего предупреждения (блок 6 требований).

Маршруты:
- GET /health: доступность, версии модели и материализации признаков;
- POST /score: оценка одного студента с объяснением (студент, вероятность,
  категория, главные факторы);
- GET /scores/list: послесессионный список на дату материализации,
  отсортированный по вероятности; по умолчанию рабочая длина LIST_SIZE;
- POST /scores/push: отправка списка в 1С POST /scoring/batch (реальный
  режим через витрину соответствия book_id, демонстрационный --demo).

Запуск: .venv/Scripts/python -I -m uvicorn api.main:app --port 8000
Адрес 1С и Redis из .env (1C_BASE_URL, 1C_USER, 1C_PASSWORD, REDIS_*).
"""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT), str(ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from api.push import (book_mapping, calculation_id_for,  # noqa: E402
                      prepare_items, prepare_items_demo)
from api.scoring import LIST_SIZE, ScoringService, StudentNotInStore  # noqa: E402
from onec_client.client import OneCClient  # noqa: E402


class ScoreRequest(BaseModel):
    student_id: str = Field(min_length=1, description="идентификатор студента")


class PushRequest(BaseModel):
    calculation_id: str | None = Field(default=None,
                                       description="идентификатор расчета; по умолчанию ar1c-<дата среза>")
    limit: int = Field(default=LIST_SIZE, ge=1, le=5000,
                       description="сколько первых оценок списка отправить; по умолчанию рабочая длина списка")
    demo: bool = Field(default=False,
                       description="демонстрационный режим: student_id вместо book_id")


def create_service() -> ScoringService:
    """Сервис с моделью и online-хранилищем (подменяется в тестах)."""
    return ScoringService()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.service = None
    app.state.service_error = None
    try:
        app.state.service = create_service()
    except Exception as error:  # модель не загружается: health объясняет
        app.state.service_error = str(error)
    yield


app = FastAPI(
    title="Сервис раннего предупреждения об академическом риске",
    description="Оценка вероятности отчисления по признакам online-хранилища "
                "Feature Store, объяснение факторов, отправка оценок в 1С:Университет",
    version="1.0.0",
    lifespan=lifespan,
)


def get_service() -> ScoringService:
    service = app.state.service
    if service is None:
        raise HTTPException(status_code=503,
                            detail=f"модель не загружена: {app.state.service_error}")
    return service


@app.get("/health")
def health() -> dict:
    """Готовность: модель, дата материализации признаков, число студентов."""
    service = app.state.service
    result: dict = {"status": "ok" if service else "degraded", "api_version": app.version}
    if service is None:
        result["detail"] = f"модель не загружена: {app.state.service_error}"
        return result
    meta = service.online_meta()
    result["model_version"] = service.version
    result["model_created"] = service.created
    result["online_as_of"] = meta.get("as_of")
    result["online_built_at"] = meta.get("built_at")
    result["online_students"] = meta.get("n_students")
    return result


@app.post("/score")
def score(body: ScoreRequest) -> dict:
    """Оценка одного студента: вероятность, категория, главные факторы."""
    service = get_service()
    try:
        result = service.score_one(body.student_id)
    except StudentNotInStore:
        raise HTTPException(status_code=404,
                            detail=f"студента нет в online-хранилище: {body.student_id}")
    meta = service.online_meta()
    result["as_of"] = meta.get("as_of")
    return result


@app.get("/scores/list")
def scores_list(limit: int = Query(default=LIST_SIZE, ge=1,
                                    description="длина списка; по умолчанию рабочая длина"),
                min_probability: float | None = Query(default=None, ge=0.0, le=1.0)) -> dict:
    """Послесессионный список студентов на дату материализации."""
    return get_service().session_list(limit=limit, min_probability=min_probability)


@app.post("/scores/push")
def scores_push(body: PushRequest) -> dict:
    """Отправка оценок списка в регистр АР_ОценкиРиска через POST /scoring/batch."""
    service = get_service()
    scored = service.session_list(limit=body.limit)
    items = scored["items"]
    if not items:
        raise HTTPException(status_code=409, detail="список оценок пуст, отправлять нечего")

    calculation_id = body.calculation_id or calculation_id_for(scored.get("as_of"))
    factors = service.explain_batch([item["student_id"] for item in items], top=3)
    client = OneCClient.from_env()
    try:
        if body.demo:
            payload = prepare_items_demo(items, factors)
            accepted = service.push_batch(payload, calculation_id, client,
                                          calculation_date=scored.get("as_of"))
            skipped = 0
        else:
            mapping = book_mapping(client, scored.get("as_of"),
                                   {item["student_id"] for item in items})
            payload, skipped = prepare_items(items, mapping, factors)
            if not payload:
                raise HTTPException(
                    status_code=409,
                    detail="ни у одного студента списка нет соответствия book_id "
                           "в витрине /mapping/students-books")
            accepted = service.push_batch(payload, calculation_id, client,
                                          calculation_date=scored.get("as_of"))
    finally:
        client.close()

    return {
        "calculation_id": calculation_id,
        "list_count": len(items),
        "sent": len(payload),
        "skipped_unmapped": skipped,
        "one_c_accepted": accepted.get("accepted"),
        "one_c_status": accepted.get("status"),
    }
