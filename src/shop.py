"""Детерминированные операции чтения данных магазина."""

import sqlite3
from typing import Any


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
