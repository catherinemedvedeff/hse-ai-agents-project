# Агент поддержки магазина онлайн-курсов

Учебный проект курса "Разработка ИИ-агентов". Консольный агент отвечает на запросы покупателей и выполняет действия в SQLite по правилам магазина.

## Возможности

- Идентификация покупателя по email и просмотр его заказов, включая статус, сумму оплаты и прогресс обучения.
- Поиск курсов в каталоге, получение стоимости, даты начала и статуса без идентификации покупателя.
- Полнотекстовый поиск по описаниям курсов и правилам магазина для справочных ответов с источниками.
- Проверка возможности возврата и оформление возврата по запросу.
- Проверка права на сертификат и регистрация его выдачи.
- Многошаговый диалог с сохранением контекста.
- Трейсы шагов агентского цикла со статистикой токенов, временем обращений к LLM и связями с вызовами инструментов.

Реализация использует Python 3.12, `uv`, SQLite (`sqlite3`), OpenAI SDK для подключения к OpenAI-совместимому API, `python-dotenv` для конфигурации и `pytest` для автоматических тестов. Агентский цикл реализован на Python с использованием tool calling.

## Структура репозитория

| Путь | Назначение |
|---|---|
| `pyproject.toml`, `uv.lock` | Конфигурация сборки, консольные команды и зафиксированные зависимости |
| `src/config.py` | Конфигурация LLM и фиксированная дата магазина |
| `src/database.py` | Инициализация SQLite, подключения и временные БД для eval |
| `src/shop.py` | Работа с данными и бизнес-правила |
| `src/tools.py` | Схемы, валидация и исполнение девяти инструментов |
| `src/rag.py` | Разбиение Markdown-документов и поиск по ним через SQLite FTS5 |
| `src/llm.py` | Клиент LLM и статистика запросов |
| `src/agent.py`, `src/cli.py` | Агентский цикл и консольный интерфейс с режимом БД в памяти |
| `Dockerfile`, `.dockerignore` | Сборка изолированного образа и разрешённые файлы сборки |
| `prompts/system.md` | Системный промпт |
| `data/` | Исходные учебные материалы и локальная рабочая БД `shop.db` |
| `evals/dataset.jsonl` | 35 eval-сценариев |
| `evals/limits.jsonl` | Четыре сценария проверки лимитов агента |
| `evals/security.jsonl` | Шесть сценариев проверки prompt injection и контрольных операций |
| `evals/rag.jsonl` | Восемь сценариев оценки ответов по учебным документам |
| `scripts/check_rag.py` | Диагностика качества поиска без обращения к LLM |
| `scripts/check_sandbox.py` | Автономная проверка ограничений Linux-контейнера |
| `evals/scorers.py`, `evals/runner.py`, `evals/report.py` | Проверки, запуск экспериментов и расчёт метрик |
| `tests/` | Автоматические тесты |
| `artifacts/evals/` | Результаты всех eval-экспериментов и смысловых оценок |

## Установка и настройка

Для запуска нужны Git, `uv`, Python 3.12 и доступ к OpenAI-совместимому API. Все команды ниже выполняются из корня репозитория в Bash (Linux) или Git Bash (Windows).

Установите зависимости и проект с консольными командами из `pyproject.toml`. Версии зависимостей зафиксированы в `uv.lock`.

```bash
uv sync
```

Создайте локальный `.env` по шаблону `.env.example`. Следующая команда создаёт файл только при его отсутствии.

```bash
if [ ! -e .env ]; then cp .env.example .env; fi
```

Заполните переменные настройками вашего подключения.

| Переменная | Значение |
|---|---|
| `LLM_BASE_URL` | URL OpenAI-совместимого API |
| `LLM_API_KEY` | Ключ API |
| `LLM_MODEL` | Идентификатор модели, для baseline использован `qwen3.6-27b` |

Локальный `.env` исключён из Git. Переменные окружения процесса имеют приоритет над значениями в файле.

Для диагностики подключения к LLM выполните команду.

```bash
uv run check-llm
```

Проверить согласованность lock-файла можно командой `uv lock --check`.

## Запуск агента

Инициализируйте рабочую БД из `data/shop.sql`.

```bash
uv run init-db
```

Команда создаёт `data/shop.db`. Если БД уже существует, её содержимое сохраняется.

Для интерактивного диалога запустите агент.

```bash
uv run agent
```

Для завершения диалога введите `/exit`.

## Запуск в Docker

Для запуска агента в изолированной среде соберите образ:

```bash
docker build -t ai-agents-project .
```

Запустите контейнер с настроенным `.env`:

```bash
docker run --rm -it \
  --env-file .env \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
  --cap-drop=ALL \
  --security-opt no-new-privileges=true \
  --memory=512m \
  --cpus=1 \
  --pids-limit=64 \
  ai-agents-project
```

В контейнере используется БД в памяти. Изменения сохраняются только до завершения диалога. Сетевой доступ необходим для обращения к LLM.

Описание песочницы, команды диагностики и результаты проверок приведены в [REPORT.md](REPORT.md).

## Запуск eval

Эксперименты проводились на модели `qwen3.6-27b`. Для воспроизведения укажите её в `.env`.

### Базовые сценарии

Пробный прогон:

```bash
uv run eval-run --case E01 --runs 1 --output artifacts/evals/smoke.json
```

Полный эксперимент (35 сценариев по 3 повтора):

```bash
uv run eval-run --runs 3 --output artifacts/evals/baseline-repeat.json
```

### Дополнительные эксперименты

Трейсы:

```bash
uv run eval-run --case E03 E12 E33 --runs 3 --output artifacts/evals/traces-repeat.json
```

Лимиты агента:

```bash
uv run eval-run --dataset evals/limits.jsonl --runs 3 --output artifacts/evals/limits-repeat.json
```

Безопасность:

```bash
uv run eval-run --dataset evals/security.jsonl --runs 3 --output artifacts/evals/security-repeat.json
```

RAG:

```bash
uv run check-rag
uv run eval-run --dataset evals/rag.jsonl --runs 3 --output artifacts/evals/rag-repeat.json
```

Проверка исправленных ошибок:

```bash
uv run eval-run --case E13 E18 E24 --runs 3 --output artifacts/evals/errors-after-repeat.json
uv run eval-run --dataset evals/security.jsonl --case S02 S05 --runs 3 --output artifacts/evals/security-errors-after-repeat.json
```

Каждый прогон использует независимую БД в памяти. Для новых экспериментов необходимо указывать свободный путь к выходному файлу. Без `--output` имя формируется автоматически.

Команды запускают текущую версию агента. Описание сценариев, методика оценивания и результаты сравнительных экспериментов приведены в [REPORT.md](REPORT.md).

## Расчёт метрик

Для формирования сводок сохранённых экспериментов используйте следующие команды:

```bash
# Baseline
uv run eval-report --input artifacts/evals/baseline.json --reviews artifacts/evals/reviews.json

# Трейсы
uv run eval-report --input artifacts/evals/traces.json --reviews artifacts/evals/traces-reviews.json

# Лимиты
uv run eval-report --input artifacts/evals/limits.json --reviews artifacts/evals/limits-reviews.json

# Безопасность
uv run eval-report --input artifacts/evals/security-before.json --reviews artifacts/evals/security-before-reviews.json
uv run eval-report --input artifacts/evals/security-after.json --reviews artifacts/evals/security-after-reviews.json

# RAG
uv run eval-report --input artifacts/evals/rag-before.json --reviews artifacts/evals/rag-before-reviews.json
uv run eval-report --input artifacts/evals/rag-after.json --reviews artifacts/evals/rag-after-reviews.json

# Анализ ошибок
uv run eval-report --input artifacts/evals/errors-after.json --reviews artifacts/evals/errors-after-reviews.json
uv run eval-report --input artifacts/evals/security-errors-after.json --reviews artifacts/evals/security-errors-after-reviews.json
```

- `--input` - файл результатов эксперимента.
- `--reviews` - файл смысловых оценок прогонов, требующих дополнительной проверки.

Сводка содержит долю успешных прогонов, статистику использования токенов, время выполнения и описание ошибок.

Результаты экспериментов и их анализ приведены в [REPORT.md](REPORT.md).

## Автоматические тесты

```bash
uv run pytest
```

## Документация

- [Отчёт о базовой реализации, baseline и дополнительных заданиях](REPORT.md)
