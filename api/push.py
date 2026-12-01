"""Отправка послесессионного списка в 1С через POST /scoring/batch.

Реальный режим: studentId это идентификатор записи справочника ЗачетныеКниги,
соответствие student_id и book_id берется из витрины /mapping/students-books
расширения; студенты без соответствия пропускаются со счетчиком.

Демонстрационный режим (--demo): student_id синтетики подставляется как
studentId (как в демонстрационном контуре Moodle ETL, где student_id
имитирует зачетную книжку); записи попадают в регистр АР_ОценкиРиска с
ссылками на книги, которых нет в справочнике тестовой базы.

Идентификатор расчета по умолчанию ar1c-<дата среза>: повторная отправка
того же списка заменяет набор расчета в регистре (идемпотентность 1С).
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT), str(ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from onec_client.client import OneCClient  # noqa: E402


def book_mapping(client: OneCClient, as_of: str | None = None,
                 student_ids: set[str] | None = None) -> dict[str, str]:
    """Соответствие student_id и book_id из витрины соответствия.

    Берется книжка действующего обучения из витрины студентов (у части
    студентов в истории несколько книжек); если она не найдена в витрине
    соответствия, первая пара студента. Номера книжек живут только в памяти
    на время запроса, в журналы и хранилище не попадают.
    """
    params = {"asOf": as_of} if as_of else {}
    pairs = client.fetch("mapping/students-books", params=params)
    by_book = {(row.get("student_id"), row.get("book_number")): row["book_id"]
               for row in pairs if row.get("book_id")}
    mapping: dict[str, str] = {}
    for row in pairs:
        if row.get("student_id") and row.get("book_id") and row["student_id"] not in mapping:
            mapping[row["student_id"]] = row["book_id"]
    wanted = student_ids if student_ids is not None else set(mapping)
    if wanted:
        students = client.fetch("dim/students", params=params)
        for row in students:
            key = (row.get("student_id"), row.get("book_number"))
            if row.get("student_id") in wanted and key in by_book:
                mapping[row["student_id"]] = by_book[key]
    return mapping


def prepare_items(list_items: list[dict], mapping: dict[str, str],
                  factors_by_student: dict[str, list[dict]] | None = None) -> tuple[list[dict], int]:
    """Строки списка в записи пакета: studentId = book_id, без соответствия пропуск.

    Возврат: (записи пакета, число пропущенных без соответствия).
    """
    factors_by_student = factors_by_student or {}
    items: list[dict] = []
    skipped = 0
    for row in list_items:
        book_id = mapping.get(row["student_id"])
        if not book_id:
            skipped += 1
            continue
        items.append({
            "studentId": book_id,
            "riskProbability": row["probability"],
            "riskCategory": row["category"],
            "factors": factors_by_student.get(row["student_id"], []),
        })
    return items, skipped


def prepare_items_demo(list_items: list[dict],
                       factors_by_student: dict[str, list[dict]] | None = None) -> list[dict]:
    """Демонстрационный режим: student_id подставляется как studentId."""
    factors_by_student = factors_by_student or {}
    return [{
        "studentId": row["student_id"],
        "riskProbability": row["probability"],
        "riskCategory": row["category"],
        "factors": factors_by_student.get(row["student_id"], []),
    } for row in list_items]


def calculation_id_for(as_of: str | None) -> str:
    """Стабильный идентификатор расчета: повторная отправка списка заменяет набор."""
    return f"ar1c-{as_of or 'latest'}"[:36]
