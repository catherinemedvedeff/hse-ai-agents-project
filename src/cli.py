"""Интерактивный запуск агента поддержки магазина."""

import argparse
import sqlite3
import sys
from contextlib import closing

from .agent import Agent
from .config import ConfigError, load_config
from .database import DB_PATH, connect_database, create_database
from .llm import LLMClient


def main() -> int:
    """Запустить диалог с агентом на файловой или временной БД."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--memory", action="store_true", help="Создать независимую БД в памяти на время диалога.")
    args = parser.parse_args()

    if not args.memory and not DB_PATH.is_file():
        print("Рабочая база данных отсутствует. Выполните команду инициализации:")
        print("uv run --locked python -m src.database")
        return 1

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Ошибка конфигурации LLM. {error}")
        return 1
    except OSError:
        print("Не удалось прочитать конфигурацию LLM.")
        return 1

    try:
        client = LLMClient(config)
    except Exception:
        print("Не удалось создать клиент LLM. Проверьте конфигурацию подключения.")
        return 1

    with closing(client):
        try:
            connection = create_database(":memory:") if args.memory else connect_database()
        except (sqlite3.Error, OSError):
            if args.memory:
                print("Не удалось создать временную базу данных.")
            else:
                print("Не удалось подключиться к рабочей базе данных.")
            return 1

        with closing(connection):
            try:
                agent = Agent(client, connection)
            except OSError:
                print("Не удалось загрузить системный промпт или правила магазина.")
                return 1

            print("Агент поддержки магазина онлайн-курсов. Для выхода введите /exit.")
            while True:
                try:
                    user_message = input("Вы: ").strip()
                    if user_message == "/exit":
                        break
                    if not user_message:
                        continue
                    response = agent.reply(user_message)
                    print(f"Агент: {response.text}\n")
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
    return 0


if __name__ == "__main__":
    # Поддержка русскоязычного ввода и вывода при перенаправлении потоков Windows.
    if sys.platform == "win32":
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
