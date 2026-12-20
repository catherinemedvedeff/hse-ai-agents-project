"""Инициализация SQLite и подключение к базе данных магазина."""

import sqlite3
from pathlib import Path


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
