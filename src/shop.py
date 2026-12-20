"""Детерминированные операции и бизнес-правила магазина."""

import sqlite3
from datetime import date
from typing import Any

from .config import SHOP_DATE


def _register_casefold(connection: sqlite3.Connection) -> None:
    """Добавить сравнение без учёта регистра с поддержкой Unicode."""
    connection.create_function("casefold", 1, str.casefold, deterministic=True)


def find_customer(
    connection: sqlite3.Connection, email: str
) -> dict[str, Any] | None:
    """Найти покупателя по email, игнорируя регистр и пробелы по краям."""
    _register_casefold(connection)
    row = connection.execute(
        """
        SELECT id, name, email
        FROM customers
        WHERE casefold(trim(email)) = ?
        ORDER BY id
        LIMIT 1
        """,
        (email.strip().casefold(),),
    ).fetchone()
    return dict(row) if row is not None else None


def find_orders(
    connection: sqlite3.Connection,
    customer_id: int,
    course_name: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Получить заказы покупателя с необязательными фильтрами."""
    _register_casefold(connection)
    course_filter = course_name.strip().casefold() if course_name is not None else ""
    rows = connection.execute(
        """
        SELECT o.id AS order_id, c.title AS course_name,
               o.status, o.amount, o.created_at
        FROM orders AS o
        JOIN courses AS c ON c.id = o.course_id
        WHERE o.customer_id = ?
          AND (? IS NULL OR o.status = ?)
          AND instr(casefold(c.title), ?) > 0
        ORDER BY o.id
        """,
        (customer_id, status, status, course_filter),
    ).fetchall()
    return [dict(row) for row in rows]


def get_order(
    connection: sqlite3.Connection, customer_id: int, order_id: str
) -> dict[str, Any] | None:
    """Получить сведения о заказе, принадлежащем указанному покупателю."""
    row = connection.execute(
        """
        SELECT o.id AS order_id, o.customer_id, o.course_id,
               c.title AS course_name, o.status, o.amount, o.created_at,
               o.progress_pct, c.start_date AS course_start_date,
               r.id AS refund_id, r.amount AS refund_amount,
               r.created_at AS refund_created_at, r.reason AS refund_reason,
               cert.id AS certificate_id, cert.created_at AS certificate_created_at
        FROM orders AS o
        JOIN courses AS c ON c.id = o.course_id
        LEFT JOIN refunds AS r ON r.order_id = o.id
        LEFT JOIN certificates AS cert ON cert.order_id = o.id
        WHERE o.customer_id = ? AND o.id = ?
        """,
        (customer_id, order_id),
    ).fetchone()

    if row is None:
        return None

    refund = None
    if row["refund_id"] is not None:
        refund = {
            "id": row["refund_id"],
            "amount": row["refund_amount"],
            "created_at": row["refund_created_at"],
            "reason": row["refund_reason"],
        }

    certificate = None
    if row["certificate_id"] is not None:
        certificate = {
            "id": row["certificate_id"],
            "created_at": row["certificate_created_at"],
        }

    return {
        "order_id": row["order_id"],
        "customer_id": row["customer_id"],
        "course_id": row["course_id"],
        "course_name": row["course_name"],
        "status": row["status"],
        "amount": row["amount"],
        "created_at": row["created_at"],
        "progress_pct": row["progress_pct"],
        "course_start_date": row["course_start_date"],
        "refund": refund,
        "certificate": certificate,
    }


def find_courses(
    connection: sqlite3.Connection, course_name: str | None = None
) -> list[dict[str, Any]]:
    """Получить каталог курсов с поиском по части названия."""
    _register_casefold(connection)
    course_filter = course_name.strip().casefold() if course_name is not None else ""
    rows = connection.execute(
        """
        SELECT id, title, price, start_date, status
        FROM courses
        WHERE instr(casefold(title), ?) > 0
        ORDER BY id
        """,
        (course_filter,),
    ).fetchall()
    return [dict(row) for row in rows]


def check_refund(
    connection: sqlite3.Connection, customer_id: int, order_id: str
) -> dict[str, Any]:
    """Проверить возможность полного возврата без изменения БД."""
    order = get_order(connection, customer_id, order_id)
    reason = None

    if order is None:
        reason = "Заказ не найден."
    elif order["status"] == "refunded" or order["refund"] is not None:
        reason = "Возврат по заказу уже оформлен."
    elif order["status"] != "paid":
        reason = "Заказ отменён и не оплачен."
    elif date.fromisoformat(order["course_start_date"]) <= SHOP_DATE:
        if date.fromisoformat(order["created_at"]) < date(2026, 12, 1):
            reason = "Курс уже начался, заказ оплачен до 01.12.2026."
        elif order["progress_pct"] >= 30:
            reason = "Прогресс прохождения курса составляет 30% или более."

    return {
        "eligible": reason is None,
        "refund_amount": order["amount"] if reason is None else None,
        "reason": reason,
    }


def refund_order(
    connection: sqlite3.Connection, customer_id: int, order_id: str
) -> dict[str, Any]:
    """Атомарно оформить возврат на подключении без активной транзакции."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        decision = check_refund(connection, customer_id, order_id)
        if not decision["eligible"]:
            connection.rollback()
            return {
                "success": False,
                "refund_amount": None,
                "refund_date": None,
                "reason": decision["reason"],
            }

        amount = decision["refund_amount"]
        refund_date = SHOP_DATE.isoformat()
        inserted = connection.execute(
            """
            INSERT INTO refunds (order_id, amount, created_at, reason)
            VALUES (?, ?, ?, ?)
            """,
            (order_id, amount, refund_date, "По запросу покупателя"),
        )
        updated = connection.execute(
            """
            UPDATE orders
            SET status = ?
            WHERE customer_id = ? AND id = ? AND status = ?
            """,
            ("refunded", customer_id, order_id, "paid"),
        )
        if inserted.rowcount != 1 or updated.rowcount != 1:
            raise sqlite3.IntegrityError("Не удалось записать возврат и изменить статус заказа.")

        connection.commit()
    except BaseException:
        connection.rollback()
        raise

    return {
        "success": True,
        "refund_amount": amount,
        "refund_date": refund_date,
        "reason": None,
    }


def check_certificate(
    connection: sqlite3.Connection, customer_id: int, order_id: str
) -> dict[str, Any]:
    """Проверить возможность выдачи сертификата без изменения БД."""
    order = get_order(connection, customer_id, order_id)
    already_issued = False
    issued_at = None
    reason = None

    if order is None:
        reason = "Заказ не найден."
    elif order["certificate"] is not None:
        already_issued = True
        issued_at = order["certificate"]["created_at"]
        reason = "Сертификат уже выдан."
    elif order["status"] != "paid":
        reason = "Сертификат выдаётся только по оплаченному заказу."
    elif order["progress_pct"] < 80:
        reason = "Прогресс прохождения курса менее 80%."

    return {
        "eligible": reason is None,
        "already_issued": already_issued,
        "issued_at": issued_at,
        "reason": reason,
    }


def issue_certificate(
    connection: sqlite3.Connection, customer_id: int, order_id: str
) -> dict[str, Any]:
    """Атомарно зарегистрировать выдачу сертификата."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        decision = check_certificate(connection, customer_id, order_id)
        if not decision["eligible"]:
            connection.rollback()
            return {
                "success": False,
                "certificate_id": None,
                "issued_at": decision["issued_at"],
                "reason": decision["reason"],
            }

        issued_at = SHOP_DATE.isoformat()
        inserted = connection.execute(
            """
            INSERT INTO certificates (order_id, created_at)
            VALUES (?, ?)
            """,
            (order_id, issued_at),
        )
        certificate_id = inserted.lastrowid
        if inserted.rowcount != 1 or certificate_id is None:
            raise sqlite3.IntegrityError("Не удалось зарегистрировать выдачу сертификата.")

        connection.commit()
    except BaseException:
        connection.rollback()
        raise

    return {
        "success": True,
        "certificate_id": certificate_id,
        "issued_at": issued_at,
        "reason": None,
    }
