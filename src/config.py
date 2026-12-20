"""Конфигурация проекта и подключения к LLM."""

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from dotenv import dotenv_values


SHOP_DATE = date(2026, 12, 15)


@dataclass(frozen=True)
class LLMConfig:
    base_url: str
    api_key: str = field(repr=False)
    model: str


class ConfigError(ValueError):
    """Отсутствуют обязательные параметры подключения к LLM."""


def load_config(env_path: Path | None = None) -> LLMConfig:
    """Загрузить .env проекта с приоритетом переменных окружения процесса."""
    if env_path is None:
        env_path = Path(__file__).resolve().parents[1] / ".env"

    file_values = dotenv_values(env_path, encoding="utf-8-sig")
    names = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")
    values = {
        name: (os.environ.get(name, file_values.get(name)) or "").strip()
        for name in names
    }
    missing = [name for name in names if not values[name]]
    if missing:
        raise ConfigError("Missing LLM configuration: " + ", ".join(missing))

    return LLMConfig(
        base_url=values["LLM_BASE_URL"],
        api_key=values["LLM_API_KEY"],
        model=values["LLM_MODEL"],
    )
