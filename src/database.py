"""Инициализация SQLite и подключение к базе данных магазина."""

import sqlite3
from datetime import date
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SQL_PATH = PROJECT_ROOT / "data" / "shop.sql"
DB_PATH = PROJECT_ROOT / "data" / "shop.db"


def create_database(db_path: str | Path = DB_PATH) -> sqlite3.Connection:
    """Создать новую БД из SQL-дампа и вернуть открытое подключение.

    Для временной БД передать ":memory:". Существующий файл вызывает FileExistsError.
    """
    path = None if str(db_path) == ":memory:" else PROJECT_ROOT / db_path
    if path is not None:
        # Зарезервировать новый файл, не затрагивая существующую БД.
        path.touch(exist_ok=False)

    connection = None
    try:
        connection = sqlite3.connect(":memory:" if path is None else path)
        connection.row_factory = sqlite3.Row

        # В дампе сертификаты загружаются раньше связанных с ними заказов.
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(SQL_PATH.read_text(encoding="utf-8"))

        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise sqlite3.IntegrityError("В исходной БД обнаружены нарушения внешних ключей.")

        connection.execute("PRAGMA foreign_keys = ON")
        return connection
    except BaseException:
        # При ошибке удалить только файл, созданный в этом вызове.
        if connection is not None:
            connection.close()
        if path is not None:
            path.unlink(missing_ok=True)
        raise


def create_eval_database(
    fixture: list[dict[str, Any]] | None = None,
) -> sqlite3.Connection:
    """Создать независимую БД в памяти и применить поправки eval-прогона."""
    connection = create_database(":memory:")
    try:
        if fixture is not None and not isinstance(fixture, list):
            raise ValueError("Fixture должна быть списком поправок.")

        for patch in fixture or []:
            if not isinstance(patch, dict) or set(patch) != {"order_id", "set"}:
                raise ValueError("Поправка должна содержать order_id и set.")

            order_id = patch["order_id"]
            changes = patch["set"]
            if not isinstance(order_id, str) or not order_id.strip():
                raise ValueError("order_id должен быть непустой строкой.")
            if not isinstance(changes, dict) or not changes:
                raise ValueError("set должен содержать изменяемые поля.")
            if set(changes) - {"created_at", "progress_pct"}:
                raise ValueError("Допустимы только поля created_at и progress_pct.")

            if "created_at" in changes:
                created_at = changes["created_at"]
                try:
                    if date.fromisoformat(created_at).isoformat() != created_at:
                        raise ValueError
                except (TypeError, ValueError):
                    raise ValueError("created_at должна быть датой в формате YYYY-MM-DD.") from None

            if "progress_pct" in changes:
                progress = changes["progress_pct"]
                if type(progress) is not int or not 0 <= progress <= 100:
                    raise ValueError("progress_pct должен быть целым числом от 0 до 100.")

            updated = connection.execute(
                """
                UPDATE orders
                SET created_at = COALESCE(?, created_at),
                    progress_pct = COALESCE(?, progress_pct)
                WHERE id = ?
                """,
                (changes.get("created_at"), changes.get("progress_pct"), order_id),
            )
            if updated.rowcount != 1:
                raise ValueError(f"Заказ {order_id!r} не найден.")

        connection.commit()
        return connection
    except BaseException:
        connection.close()
        raise


def connect_database(db_path: str | Path = DB_PATH) -> sqlite3.Connection:
    """Открыть существующую файловую БД для чтения и записи."""
    path = PROJECT_ROOT / db_path
    connection = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def main() -> None:
    try:
        connection = create_database()
    except FileExistsError:
        print(f"Database already exists: {DB_PATH.name}")
        return

    connection.close()
    print(f"Database created: {DB_PATH.name}")


if __name__ == "__main__":
    main()
