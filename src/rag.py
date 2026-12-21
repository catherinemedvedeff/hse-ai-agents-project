"""Полнотекстовый поиск по учебным документам магазина."""

import re
import sqlite3
from contextlib import closing

from .database import PROJECT_ROOT


_DOCUMENTS = ("data/courses.md", "data/rules.md")
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*$", re.MULTILINE)
_STOP_WORDS = set(
    (
        "а без бы был была были было быть в во вот все всего вы где да для до его ее ей если "
        "есть еще же за зачем и из или их к как какая какие каков какой каком каких когда кого "
        "кому кто куда ли мне может можно мы на над надо не него нее нет ни но ну о об один "
        "они он она от по под после почему при про пусть с со сколько так такой там те тебя "
        "тем то тоже только тут ты у уж уже хотя чего чей чем что чтобы это этот я"
    ).split()
)


def _normalize(text: str) -> str:
    """Привести регистр и варианты е/ё к одному виду для поиска."""
    return text.casefold().replace("ё", "е")


def _load_sections() -> list[dict[str, str]]:
    """Загрузить непустые разделы Markdown с исходным текстом и заголовками."""
    sections = []
    for path in _DOCUMENTS:
        document = (PROJECT_ROOT / path).read_text(encoding="utf-8")
        headings = list(_HEADING.finditer(document))
        for index, heading in enumerate(headings):
            end = headings[index + 1].start() if index + 1 < len(headings) else len(document)
            body = document[heading.end():end].strip()
            if body:
                sections.append({"path": path, "section": heading.group(1).strip(), "text": body})
    return sections


def _match_query(query: str) -> str:
    """Составить безопасное выражение MATCH из слов, пригодных для поиска."""
    terms = []
    for token in re.findall(r"[^\W_]+", _normalize(query)):
        if token in _STOP_WORDS:
            continue
        # Префикс помогает сопоставлять распространённые русские словоформы.
        if len(token) >= 5 and re.fullmatch("[а-я]+", token):
            term = f'"{token[:-2]}"*'
        else:
            term = f'"{token}"'
        if term not in terms:
            terms.append(term)
        if len(terms) >= 64:
            break
    return " OR ".join(terms)


def search_documents(query: str) -> list[dict[str, str]]:
    """Вернуть до трёх релевантных разделов по безопасному запросу FTS5."""
    if not isinstance(query, str):
        return []
    match_query = _match_query(query)
    if not match_query:
        return []

    sections = _load_sections()
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute(
            """
            CREATE VIRTUAL TABLE documents USING fts5(
                path UNINDEXED, section UNINDEXED, text UNINDEXED,
                heading, body, tokenize='unicode61'
            )
            """
        )
        connection.executemany(
            "INSERT INTO documents (path, section, text, heading, body) VALUES (?, ?, ?, ?, ?)",
            [
                (item["path"], item["section"], item["text"], _normalize(item["section"]), _normalize(item["text"]))
                for item in sections
            ],
        )
        rows = connection.execute(
            """
            SELECT path, section, text
            FROM documents
            WHERE documents MATCH ?
            ORDER BY bm25(documents, 0, 0, 0, 5.0, 1.0), rowid
            LIMIT 3
            """,
            (match_query,),
        ).fetchall()

    return [{"path": path, "section": section, "text": text} for path, section, text in rows]

