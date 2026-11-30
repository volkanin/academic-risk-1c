"""Тесты потока событий: партия потребителя и сбор событий продюсера.

Kafka и Redis заменяются фиктивными объектами; проверяется логика
дедупликации, смещений и счета метаданных, персональных данных нет.
"""

from datetime import date
from types import SimpleNamespace

from streaming.consumer import BATCH_SIZE, process_batch
from streaming.producer import query_events


class FakePipeline:
    def __init__(self, server):
        self.server = server
        self.ops = []

    def sadd(self, key, value):
        self.ops.append(("sadd", key, value))

    def exists(self, key):
        self.ops.append(("exists", key))

    def hincrby(self, key, field, amount):
        self.ops.append(("hincrby", key, field, amount))

    def hset(self, key, *args, mapping=None):
        self.ops.append(("hset", key, mapping if mapping else args))

    def execute(self):
        results = []
        for op in self.ops:
            if op[0] == "sadd":
                member = op[2]
                results.append(1 if member not in self.server.seen else 0)
                self.server.seen.add(member)
            elif op[0] == "exists":
                results.append(1 if op[1] in self.server.students else 0)
            elif op[0] == "hincrby":
                counters = self.server.counters.setdefault(op[1], {})
                counters[op[2]] = counters.get(op[2], 0) + op[3]
            # hset результатов не возвращает
        self.ops = []
        return results


class FakeRedis:
    def __init__(self, students):
        self.students = students
        self.seen = set()
        self.counters = {}

    def pipeline(self):
        return FakePipeline(self)


class FakeConsumer:
    def __init__(self):
        self.commits = []

    def commit(self, offsets=None, asynchronous=False):
        self.commits.append([(tp.topic, tp.partition, tp.offset) for tp in offsets])


def msg(event_id, student_id, kind="grade", partition=0, offset=0):
    return {"event_id": event_id, "student_id": student_id, "kind": kind,
            "occurred_at": "2026-11-21T00:00:00",
            "_tp": SimpleNamespace(topic="ar1c.events", partition=partition),
            "_offset": offset}


def test_process_batch_dedup_writes_and_commits():
    server = FakeRedis(students={"fs:student:s1", "fs:student:s2"})
    consumer = FakeConsumer()
    batch = [msg("e1", "s1", offset=10), msg("e1", "s1", offset=11),  # дубликат
             msg("e2", "s9", offset=12),                              # вне материализации
             msg("e3", "s2", kind="payment", offset=13)]
    written, duplicates, outside = process_batch(consumer, server, batch)
    assert (written, duplicates, outside) == (2, 1, 1)
    counters = server.counters["fs:student:s1"]
    assert counters["n_grade_events"] == 1
    assert server.counters["fs:student:s2"]["n_payment_events"] == 1
    assert "fs:student:s9" not in server.counters
    # смещения фиксируются по партициям наибольшим значением
    assert consumer.commits == [[("ar1c.events", 0, 14)]]
    meta = server.counters["fs:kafka:meta"]
    assert meta["events_written"] == 2
    assert meta["events_duplicated"] == 1
    assert meta["events_outside_snapshot"] == 1
    assert meta["events_consumed"] == 4


def test_process_batch_highest_offset_per_partition():
    server = FakeRedis(students={"fs:student:s1"})
    consumer = FakeConsumer()
    batch = [msg("e1", "s1", partition=0, offset=5),
             msg("e2", "s1", partition=1, offset=7),
             msg("e3", "s1", partition=0, offset=9)]
    process_batch(consumer, server, batch)
    assert sorted(consumer.commits[0]) == [("ar1c.events", 0, 10), ("ar1c.events", 1, 8)]


def test_process_batch_empty_dedup_result_still_commits():
    server = FakeRedis(students=set())
    consumer = FakeConsumer()
    batch = [msg("e1", "s1", offset=3)]
    written, duplicates, outside = process_batch(consumer, server, batch)
    assert (written, duplicates, outside) == (0, 0, 1)
    assert consumer.commits == [[("ar1c.events", 0, 4)]]


def test_batch_size_constant():
    # партия до 200 событий или 2 секунды (постоянная зафиксирована в модуле)
    assert BATCH_SIZE == 200


# ---------- продюсер: сбор событий из витрин ----------


class FakeCursor:
    """Три последовательных запроса: оценки, задолженности, оплаты."""

    def __init__(self, results):
        self.results = results
        self.queries = []

    def execute(self, sql, params=None):
        self.queries.append(sql)

    def fetchall(self):
        return self.results.pop(0)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeConn:
    def __init__(self, results):
        self._cursor = FakeCursor(results)

    def cursor(self):
        return self._cursor


def test_query_events_builds_kinds_and_payloads():
    grades = [("s1", date(2026, 2, 1), "Отлично", "d1", "Первый семестр")]
    debts = [("s1", date(2026, 1, 10), None, "d1"),
             ("s2", date(2026, 1, 15), date(2026, 2, 1), "d2")]
    payments = [("s3", date(2026, 1, 20), 1000, 0, date(2026, 1, 15))]
    conn = FakeConn([grades, debts, payments])
    events = query_events(conn, count=10)
    kinds = [e["kind"] for e in events]
    assert kinds == ["grade", "debt_open", "debt_closed", "payment"]
    assert events[0]["occurred_at"] == "2026-02-01"
    assert events[1]["occurred_at"] == "2026-01-10"
    assert events[2]["occurred_at"] == "2026-02-01"
    assert events[2]["payload"]["closed_date"] == "2026-02-01"
    assert events[3]["occurred_at"] == "2026-01-20"
    assert events[3]["payload"]["amount"] == 1000.0
