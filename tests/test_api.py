"""Тесты API скоринга на фиктивных модели, хранилище и клиенте 1С.

Все данные фиктивные: идентификаторы синтетические, персональных данных
нет (NFR-2).
"""

import numpy as np
import pytest
from fastapi.testclient import TestClient

import api.main as api_main
from api.explain import explain_one, explain_row
from api.push import calculation_id_for, prepare_items, prepare_items_demo
from api.scoring import LIST_SIZE, ScoringService, StudentNotInStore

COLUMNS = ["gpa_mean", "debts_open", "gender"]
META = {"features": COLUMNS, "params": {"iterations": 250},
        "created": "2026-11-28T13:11:33"}
STUDENTS = {
    "11111111-1111-4111-8111-111111111111": {"gpa_mean": 4.5, "debts_open": 0, "gender": "Мужской"},
    "22222222-2222-4222-8222-222222222222": {"gpa_mean": 1.0, "debts_open": 2, "gender": "Женский"},
    "33333333-3333-4333-8333-333333333333": {"gpa_mean": 3.0, "debts_open": None, "gender": None},
}


class FakePre:
    def get_feature_names_out(self):
        return ["num__gpa_mean", "num__debts_open", "cat__gender_М", "cat__gender_Ж"]

    def transform(self, df):
        # имитация конвейера: числовые колонки и one-hot пола
        male = (df["gender"] == "Мужской").astype(float)
        female = (df["gender"] == "Женский").astype(float)
        return np.column_stack([df["gpa_mean"].fillna(0.0), df["debts_open"].fillna(0.0),
                                male, female])


class FakeClf:
    """SHAP строки: три вклада плюс базовое значение (последняя колонка)."""

    def get_feature_importance(self, pool, type="ShapValues"):
        n = len(pool.data) if hasattr(pool, "data") and pool.data is not None else 1
        rows = np.tile(np.array([[0.8, -0.2, 0.5, 0.0, 0.0]]), (n, 1))
        return rows


class FakePipeline:
    named_steps = {"pre": FakePre(), "clf": FakeClf()}

    def predict_proba(self, X):
        values = X["gpa_mean"].fillna(0.0) * 0.2
        return np.column_stack([1 - values, values])


class FakeStore:
    def __init__(self, students):
        self.students = students

    def read_online(self, student_id):
        return self.students.get(student_id)

    def read_online_batch(self, student_ids):
        return {sid: self.students[sid] for sid in student_ids if sid in self.students}

    def online_student_ids(self):
        return list(self.students)

    def online_meta(self):
        return {"as_of": "2026-11-21", "built_at": "2026-11-28T13:20:00",
                "n_students": str(len(self.students))}


class FakeOneCClient:
    sent = None

    @classmethod
    def from_env(cls):
        return cls()

    def scoring_batch(self, calculation_id, payload, calculation_date=None):
        FakeOneCClient.sent = (calculation_id, payload, calculation_date)
        return {"status": "ok", "calculationId": calculation_id,
                "accepted": len(payload)}

    def close(self):
        pass


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api_main, "OneCClient", FakeOneCClient)
    api_main.app.state.service = ScoringService(pipeline=FakePipeline(), meta=META,
                                                store=FakeStore(STUDENTS))
    return TestClient(api_main.app)


# ---------- объяснение ----------


def test_explain_one_aggregates_onehot():
    features = {"gpa_mean": 4.5, "debts_open": 0, "gender": "Мужской"}
    factors = explain_one(FakePipeline(), features, COLUMNS, top=3)
    assert [f["column"] for f in factors] == ["gpa_mean", "gender", "debts_open"]
    assert factors[0]["contribution"] == 0.8
    assert factors[0]["direction"] == "повышает риск"
    assert factors[2]["contribution"] == -0.2
    assert factors[2]["direction"] == "снижает риск"
    assert factors[0]["value"] == 4.5


# ---------- маршруты ----------


def test_health_reports_materialization(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["online_as_of"] == "2026-11-21"
    assert body["model_version"] == "catboost-250"


def test_score_returns_probability_and_factors(client):
    response = client.post("/score", json={"student_id": "11111111-1111-4111-8111-111111111111"})
    assert response.status_code == 200
    body = response.json()
    assert body["probability"] == pytest.approx(0.9, abs=0.001)
    assert body["category"] == "высокий"
    assert body["as_of"] == "2026-11-21"
    assert body["factors"][0]["column"] == "gpa_mean"


def test_score_unknown_student_404(client):
    response = client.post("/score", json={"student_id": "no-such-student"})
    assert response.status_code == 404


def test_score_requires_student_id(client):
    response = client.post("/score", json={})
    assert response.status_code == 422


def test_scores_list_sorted_desc(client):
    body = client.get("/scores/list").json()
    probabilities = [item["probability"] for item in body["items"]]
    assert probabilities == sorted(probabilities, reverse=True)
    assert body["count"] == 3
    assert body["items"][0]["student_id"] == "11111111-1111-4111-8111-111111111111"


def test_scores_list_limit_and_threshold(client):
    body = client.get("/scores/list?limit=1").json()
    assert body["count"] == 1
    body = client.get("/scores/list?min_probability=0.7").json()
    assert body["count"] == 1


def test_default_list_size_is_working_size(client, monkeypatch):
    """Список и отправка без limit берут рабочую длину списка (решение о 300)."""
    assert LIST_SIZE == 300
    service = api_main.app.state.service
    seen, original = [], service.session_list

    def recorder(limit=None, min_probability=None):
        seen.append(limit)
        return original(limit=limit, min_probability=min_probability)

    monkeypatch.setattr(service, "session_list", recorder)
    client.get("/scores/list")
    client.post("/scores/push", json={"demo": True})
    assert seen == [300, 300]
    assert api_main.PushRequest().limit == 300


def test_scores_list_empty_store():
    api_main.app.state.service = ScoringService(pipeline=FakePipeline(), meta=META,
                                                store=FakeStore({}))
    client = TestClient(api_main.app)
    assert client.get("/scores/list").json()["count"] == 0
    assert client.post("/score", json={"student_id": "x"}).status_code == 404


# ---------- отправка в 1С ----------


def test_push_demo_mode(client):
    FakeOneCClient.sent = None
    response = client.post("/scores/push", json={"demo": True, "limit": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["sent"] == 2
    assert body["skipped_unmapped"] == 0
    assert body["one_c_accepted"] == 2
    assert FakeOneCClient.sent[0] == "ar1c-2026-11-21"
    assert FakeOneCClient.sent[2] == "2026-11-21"


def test_push_demo_payload_contract(client):
    FakeOneCClient.sent = None
    client.post("/scores/push", json={"demo": True, "limit": 5})
    calculation_id, payload, calculation_date = FakeOneCClient.sent
    assert calculation_id == "ar1c-2026-11-21"
    assert calculation_date == "2026-11-21"
    assert payload[0]["studentId"] == "11111111-1111-4111-8111-111111111111"
    assert payload[0]["riskCategory"] == "высокий"
    assert payload[0]["modelVersion"] == "catboost-250"
    assert len(payload[0]["factors"]) <= 3


def test_push_real_mode_uses_book_mapping(client, monkeypatch):
    mapping = {"11111111-1111-4111-8111-111111111111": "aaaa0000-0000-4000-8000-000000000001"}
    monkeypatch.setattr(api_main, "book_mapping", lambda client, as_of, student_ids=None: mapping)
    FakeOneCClient.sent = None
    response = client.post("/scores/push", json={"limit": 5})
    assert response.status_code == 200
    body = response.json()
    assert body["sent"] == 1
    assert body["skipped_unmapped"] == 2
    _, payload, _date = FakeOneCClient.sent
    assert payload[0]["studentId"] == "aaaa0000-0000-4000-8000-000000000001"


def test_push_real_mode_without_mapping_409(client, monkeypatch):
    monkeypatch.setattr(api_main, "book_mapping", lambda client, as_of, student_ids=None: {})
    response = client.post("/scores/push", json={"limit": 5})
    assert response.status_code == 409


def test_push_custom_calculation_id(client):
    FakeOneCClient.sent = None
    response = client.post("/scores/push",
                           json={"demo": True, "calculation_id": "calc-manual-1", "limit": 1})
    assert response.json()["calculation_id"] == "calc-manual-1"
    assert FakeOneCClient.sent[0] == "calc-manual-1"


# ---------- вспомогательные функции отправки ----------


def test_prepare_items_maps_and_skips():
    rows = [{"student_id": "s1", "probability": 0.7, "category": "высокий"},
            {"student_id": "s2", "probability": 0.1, "category": "низкий"}]
    items, skipped = prepare_items(rows, {"s1": "book-1"})
    assert skipped == 1
    assert items == [{"studentId": "book-1", "riskProbability": 0.7,
                      "riskCategory": "высокий", "factors": []}]


def test_prepare_items_demo_keeps_student_id():
    rows = [{"student_id": "s1", "probability": 0.7, "category": "высокий"}]
    items = prepare_items_demo(rows, {"s1": [{"column": "gpa_mean", "contribution": 0.8}]})
    assert items[0]["studentId"] == "s1"
    assert items[0]["factors"] == [{"column": "gpa_mean", "contribution": 0.8}]


def test_calculation_id_is_stable_and_short():
    assert calculation_id_for("2026-11-21") == "ar1c-2026-11-21"
    assert calculation_id_for(None) == "ar1c-latest"
    assert len(calculation_id_for("2026-11-21")) <= 36


# ---------- служба ----------


def test_category_boundaries_default_thresholds():
    service = ScoringService(pipeline=FakePipeline(), meta=META, store=FakeStore(STUDENTS))
    assert service.category(0.6) == "высокий"
    assert service.category(0.59) == "средний"
    assert service.category(0.3) == "средний"
    assert service.category(0.29) == "низкий"
    assert service.version == "catboost-250"


def test_category_thresholds_come_from_model_metadata():
    meta = dict(META, params={"n_estimators": 400}, version="rf-400",
                thresholds={"high": 0.32, "medium": 0.14})
    service = ScoringService(pipeline=FakePipeline(), meta=meta, store=FakeStore(STUDENTS))
    assert service.category(0.32) == "высокий"
    assert service.category(0.2) == "средний"
    assert service.category(0.1) == "низкий"
    assert service.version == "rf-400"


def test_explain_forest_through_shap():
    """Объяснение модели без встроенного SHAP: объяснитель деревьев shap."""
    import numpy as np
    import pandas as pd
    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder, StandardScaler

    rng = np.random.RandomState(0)
    frame = pd.DataFrame({"gpa_mean": rng.uniform(2, 5, 200), "debts_open": rng.poisson(2, 200),
                          "gender": rng.choice(["Мужской", "Женский"], 200)})
    y = ((frame["gpa_mean"] < 3) | (frame["debts_open"] > 3)).astype(int)
    cols = ["gpa_mean", "debts_open", "gender"]
    forest = Pipeline([
        ("pre", ColumnTransformer([
            ("num", Pipeline([("imputer", SimpleImputer(strategy="median")),
                              ("scaler", StandardScaler())]), ["gpa_mean", "debts_open"]),
            ("cat", OneHotEncoder(handle_unknown="ignore"), ["gender"])])),
        ("clf", RandomForestClassifier(n_estimators=20, random_state=0)),
    ])
    forest.fit(frame, y)
    student = {"gpa_mean": 2.1, "debts_open": 6, "gender": "Мужской"}
    factors = explain_one(forest, student, cols, top=3)
    assert [f["column"] for f in factors] == cols or set(f["column"] for f in factors) == set(cols)
    by_column = {f["column"]: f["contribution"] for f in factors}
    assert by_column["debts_open"] > 0 and by_column["gpa_mean"] > 0
    assert all(f["direction"] in ("повышает риск", "снижает риск") for f in factors)
    # целые и категория с пропусками приводятся к числовым и неизвестной категории
    rows = explain_row(forest, pd.DataFrame([{"gpa_mean": 4.5, "debts_open": None, "gender": None}]), cols)
    assert len(rows) == 1


def test_student_not_in_store_exception():
    assert issubclass(StudentNotInStore, KeyError)
