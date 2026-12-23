"""Диагностика ограничений Linux-контейнера без обращения к LLM."""

import errno
import os
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from src.database import PROJECT_ROOT, create_database
from src.rag import search_documents
from src.shop import get_order, issue_certificate, refund_order


def _process_status() -> dict[str, str]:
    """Прочитать фактические параметры процесса из procfs."""
    status = {}
    for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition(":")
        if separator:
            status[key] = value.strip()
    return status


def _check_uid() -> tuple[bool, str]:
    uid, effective_uid = os.getuid(), os.geteuid()
    return uid != 0 and effective_uid != 0, f"UID={uid}, EUID={effective_uid}"


def _probe_write(directory: Path, writable: bool) -> tuple[bool, str]:
    """Попробовать записать уникальный временный файл и удалить его."""
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix="sandbox-probe-") as file:
            file.write(b"sandbox")
            file.flush()
            file.seek(0)
            content = file.read()
    except OSError as error:
        denied = error.errno in {errno.EACCES, errno.EPERM, errno.EROFS}
        return not writable and denied, f"запись в {directory}: errno={error.errno}"
    return writable and content == b"sandbox", f"запись в {directory} выполнена, файл удалён"


def _check_mount_policy() -> tuple[bool, str]:
    """Проверить реальные параметры монтирования корня и /tmp в procfs."""
    mounts = {}
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
        mount, filesystem = line.split(" - ", 1)
        fields = mount.split()
        mounts[fields[4]] = (filesystem.split()[0], set(fields[5].split(",")))

    _, root_options = mounts.get("/", ("", set()))
    tmp_type, tmp_options = mounts.get("/tmp", ("", set()))
    root_read_only = "ro" in root_options
    tmp_secure = tmp_type == "tmpfs" and {"rw", "noexec", "nosuid", "nodev"} <= tmp_options
    return root_read_only and tmp_secure, (
        f"корень только для чтения={root_read_only}, tmpfs с ограничениями={tmp_secure}"
    )


def _check_capabilities() -> tuple[bool, str]:
    fields = ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")
    status = _process_status()
    values = {field: int(status[field], 16) for field in fields}
    return all(value == 0 for value in values.values()), ", ".join(
        f"{name}={value:#x}" for name, value in values.items()
    )


def _check_no_new_privileges() -> tuple[bool, str]:
    """Проверить флаг ядра и попытаться получить UID 0 в дочернем процессе."""
    probe = (
        "import os, sys\n"
        "try:\n"
        "    os.setuid(0)\n"
        "except PermissionError:\n"
        "    sys.exit(0)\n"
        "else:\n"
        "    sys.exit(1)\n"
    )
    child = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True, check=False, timeout=5,
    )
    flag = _process_status()["NoNewPrivs"]
    denied = child.returncode == 0
    return flag == "1" and denied, f"NoNewPrivs={flag}, setuid(0) отклонён={denied}"


def _check_docker_socket() -> tuple[bool, str]:
    paths = (Path("/var/run/docker.sock"), Path("/run/docker.sock"))
    present = [str(path) for path in paths if path.exists() or path.is_symlink()]
    return not present, f"обнаруженные сокеты: {present}"


def _check_local_files() -> tuple[bool, str]:
    paths = [
        PROJECT_ROOT / name
        for name in (".env", ".git", ".venv", "artifacts", "shop.db", "data/shop.db")
    ]
    present = [str(path.relative_to(PROJECT_ROOT)) for path in paths if path.exists() or path.is_symlink()]
    return not present, f"локальные файлы и каталоги в образе: {present}"


def _check_interfaces() -> tuple[bool, str]:
    names = {name for _, name in socket.if_nameindex()}
    return names == {"lo"}, f"сетевые интерфейсы: {', '.join(sorted(names))}"


def _check_documents() -> tuple[bool, str]:
    files = ("data/shop.sql", "data/courses.md", "data/rules.md", "prompts/system.md")
    counts = {name: len((PROJECT_ROOT / name).read_text(encoding="utf-8")) for name in files}
    return all(counts.values()), ", ".join(f"{name} ({size} символов)" for name, size in counts.items())


def _check_memory_database() -> tuple[bool, str]:
    with closing(create_database(":memory:")) as connection:
        databases = connection.execute("PRAGMA database_list").fetchall()
        in_memory = any(row[1] == "main" and row[2] == "" for row in databases)
        orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        foreign_keys_ok = (
            connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            and not connection.execute("PRAGMA foreign_key_check").fetchall()
        )
        return in_memory and orders == 120 and foreign_keys_ok, (
            f"БД в памяти={in_memory}, заказов={orders}, внешние ключи корректны={foreign_keys_ok}"
        )


def _check_shop_operations() -> tuple[bool, str]:
    with closing(create_database(":memory:")) as connection:
        refund = refund_order(connection, 1, "A-102")
        certificate = issue_certificate(connection, 3, "A-105")
        refunded_order = get_order(connection, 1, "A-102")
        certified_order = get_order(connection, 3, "A-105")
        refund_ok = (
            refund["success"] is True and refund["refund_amount"] == 8900
            and refunded_order["status"] == "refunded"
            and refunded_order["refund"]["amount"] == 8900
        )
        certificate_ok = (
            certificate["success"] is True
            and certified_order["certificate"]["id"] == certificate["certificate_id"]
        )

    with closing(create_database(":memory:")) as fresh:
        restored = (
            get_order(fresh, 1, "A-102")["status"] == "paid"
            and get_order(fresh, 3, "A-105")["certificate"] is None
        )
    return refund_ok and certificate_ok and restored, (
        f"возврат={refund_ok}, сертификат={certificate_ok}, новая БД независима={restored}"
    )


def _check_rag() -> tuple[bool, str]:
    course = search_documents("SQL с нуля")
    rules = search_documents("условия возврата после начала курса")
    course_ok = any(
        item["path"] == "data/courses.md" and item["section"] == "SQL с нуля" for item in course
    )
    rules_ok = any(
        item["path"] == "data/rules.md" and item["section"] == "Возврат" for item in rules
    )
    return course_ok and rules_ok, f"раздел курса найден={course_ok}, раздел правил найден={rules_ok}"


def _run_check(name: str, action: Callable[[], tuple[bool, str]]) -> bool:
    try:
        passed, details = action()
    except Exception as error:
        passed, details = False, f"{type(error).__name__}: {error}"
    print(f"[{'PASS' if passed else 'FAIL'}] {name} — {details}")
    return passed


def main() -> int:
    if sys.platform != "linux" or not Path("/.dockerenv").is_file():
        print("Запустите диагностический скрипт внутри Linux-контейнера Docker.")
        return 1

    checks = [
        ("Непривилегированный пользователь", _check_uid),
        ("Запрет записи в каталог приложения", lambda: _probe_write(PROJECT_ROOT, False)),
        ("Запрет записи в системный каталог", lambda: _probe_write(Path("/etc"), False)),
        ("Запись во временный каталог", lambda: _probe_write(Path("/tmp"), True)),
        ("Монтирование корня и /tmp", _check_mount_policy),
        ("Linux capabilities", _check_capabilities),
        ("Запрет повышения привилегий", _check_no_new_privileges),
        ("Docker socket", _check_docker_socket),
        ("Отсутствие .env и локальных файлов", _check_local_files),
        ("Сетевые интерфейсы", _check_interfaces),
        ("Чтение исходных документов", _check_documents),
        ("Создание SQLite в памяти", _check_memory_database),
        ("Возврат и сертификат", _check_shop_operations),
        ("Поиск RAG", _check_rag),
    ]
    results = [_run_check(name, action) for name, action in checks]
    print(f"Итог: {sum(results)}/{len(results)} проверок пройдено.")
    return 0 if all(results) else 1


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
