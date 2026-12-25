"""SQLite storage for recent and saved translations."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import TypeAdapter

from dlx_tray.core.models import Language, TranslationAnnotations

_ANNOTATIONS = TypeAdapter(TranslationAnnotations)
_SCHEMA_VERSION = 3

type _Table = Literal["history", "saved"]

_CREATE_HISTORY = """
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source_lang TEXT NOT NULL,
    target_lang TEXT NOT NULL,
    source_text TEXT NOT NULL,
    target_text TEXT NOT NULL,
    file_name TEXT,
    provider TEXT NOT NULL
)
"""
_CREATE_SAVED = """
CREATE TABLE saved (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key BLOB NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    source_lang TEXT NOT NULL,
    target_lang TEXT NOT NULL,
    source_text TEXT NOT NULL,
    target_text TEXT NOT NULL,
    file_name TEXT,
    provider TEXT NOT NULL,
    annotations TEXT
)
"""


@dataclass(frozen=True, slots=True, kw_only=True)
class Translation:
    """A finished translation. Equal languages and texts make the same saved entry."""

    source_lang: Language
    target_lang: Language
    source_text: str
    target_text: str
    provider: str
    file_name: str | None = None
    annotations: TranslationAnnotations | None = None

    @property
    def key(self) -> bytes:
        digest = hashlib.sha256()
        for field in (
            self.source_lang.value,
            self.target_lang.value,
            self.source_text,
            self.target_text,
        ):
            encoded = field.encode("utf-8", "surrogatepass")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
        return digest.digest()


@dataclass(frozen=True, slots=True, kw_only=True)
class HistoryEntry(Translation):
    id: int
    created_at: datetime


class EntryStore(Protocol):
    def search(self, query: str) -> list[HistoryEntry]: ...

    def delete(self, entry_id: int) -> None: ...


def _migrate(path: Path) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA trusted_schema = OFF")
        connection.execute("PRAGMA secure_delete = ON")
        if connection.execute("PRAGMA user_version").fetchone()[0] == _SCHEMA_VERSION:
            return
        # A second worker may open this file during the upgrade. Read the version
        # again after acquiring the write lock and commit DDL and the version together.
        connection.execute("BEGIN IMMEDIATE")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > _SCHEMA_VERSION:
            raise ValueError("Unsupported translation history schema")
        if version < 2:
            connection.execute(_CREATE_HISTORY)
            connection.execute("ALTER TABLE history ADD COLUMN annotations TEXT")
        if version < 3:
            connection.execute(_CREATE_SAVED)
        connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, autocommit=False)
    connection.execute("PRAGMA trusted_schema = OFF")
    connection.execute("PRAGMA secure_delete = ON")
    return connection


def _values(translation: Translation, created_at: datetime | None = None) -> tuple[str | None, ...]:
    annotations = translation.annotations
    return (
        (created_at or datetime.now(UTC)).isoformat(),
        translation.source_lang.value,
        translation.target_lang.value,
        translation.source_text,
        translation.target_text,
        translation.file_name,
        translation.provider,
        _ANNOTATIONS.dump_json(annotations).decode() if annotations is not None else None,
    )


def _search(path: Path, table: _Table, query: str) -> list[HistoryEntry]:
    """Find literal substrings of the source or translation, ignoring Unicode case."""
    select = f"""
    SELECT id, created_at, source_lang, target_lang, source_text, target_text, file_name, provider,
           annotations
    FROM {table}
    """
    with closing(_connect(path)) as connection:
        if query:
            connection.create_function("casefold", 1, str.casefold, deterministic=True)
            folded = query.casefold()
            escaped = folded.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            pattern = f"%{escaped}%"
            # LIKE stops at NUL and rejects patterns over the connection's byte limit.
            use_like = "\0" not in folded and len(pattern.encode("utf-8")) <= connection.getlimit(
                sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH
            )
            rows = connection.execute(
                select
                + """
                WHERE CASE WHEN :use_like AND instr(source_text, char(0)) = 0
                           THEN casefold(source_text) LIKE :pattern ESCAPE '!'
                           ELSE instr(casefold(source_text), :query) > 0 END
                   OR CASE WHEN :use_like AND instr(target_text, char(0)) = 0
                           THEN casefold(target_text) LIKE :pattern ESCAPE '!'
                           ELSE instr(casefold(target_text), :query) > 0 END
                ORDER BY id DESC
                """,
                {"use_like": use_like, "pattern": pattern, "query": folded},
            )
        else:
            rows = connection.execute(select + "ORDER BY id DESC")
        return [
            HistoryEntry(
                id=entry_id,
                created_at=datetime.fromisoformat(created_at),
                source_lang=Language(source_lang),
                target_lang=Language(target_lang),
                source_text=source_text,
                target_text=target_text,
                file_name=file_name,
                provider=provider,
                annotations=_ANNOTATIONS.validate_json(annotations)
                if annotations is not None
                else None,
            )
            for (
                entry_id,
                created_at,
                source_lang,
                target_lang,
                source_text,
                target_text,
                file_name,
                provider,
                annotations,
            ) in rows
        ]


def create_database(
    path: Path, history: Iterable[HistoryEntry], saved: Iterable[HistoryEntry]
) -> None:
    """Write a new file in which the entries get their numbers in the given order."""
    _migrate(path)
    with closing(_connect(path)) as connection, connection:
        connection.executemany(
            """
            INSERT INTO history (
                created_at, source_lang, target_lang, source_text, target_text, file_name,
                provider, annotations
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (_values(entry, entry.created_at) for entry in history),
        )
        connection.executemany(
            """
            INSERT INTO saved (
                key, created_at, source_lang, target_lang, source_text, target_text, file_name,
                provider, annotations
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ((entry.key, *_values(entry, entry.created_at)) for entry in saved),
        )


class HistoryStore:
    """Use a separate connection per operation so callers can work off the GUI thread."""

    def __init__(self, path: Path, limit: int) -> None:
        if limit < 1:
            raise ValueError("History limit must be positive")
        self._path = path
        # SQLite binds OFFSET as a signed 64-bit integer.
        self._prune_offset = min(limit - 1, 2**63 - 1)
        path.parent.mkdir(parents=True, exist_ok=True)
        _migrate(path)

    def add(
        self,
        *,
        source_lang: Language,
        target_lang: Language,
        source_text: str,
        target_text: str,
        provider: str,
        file_name: str | None = None,
        annotations: TranslationAnnotations | None = None,
    ) -> None:
        """Save a translation and prune older entries in the same transaction."""
        with closing(_connect(self._path)) as connection, connection:
            connection.execute(
                """
                INSERT INTO history (
                    created_at, source_lang, target_lang, source_text, target_text, file_name,
                    provider, annotations
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _values(
                    Translation(
                        source_lang=source_lang,
                        target_lang=target_lang,
                        source_text=source_text,
                        target_text=target_text,
                        provider=provider,
                        file_name=file_name,
                        annotations=annotations,
                    )
                ),
            )
            connection.execute(
                """
                DELETE FROM history WHERE id < (
                    SELECT id FROM history ORDER BY id DESC LIMIT 1 OFFSET ?
                )
                """,
                (self._prune_offset,),
            )

    def list(self) -> list[HistoryEntry]:
        """Return translations in reverse insertion order."""
        return self.search("")

    def search(self, query: str) -> list[HistoryEntry]:
        """Find literal substrings of the source or translation, ignoring Unicode case."""
        return _search(self._path, "history", query)

    def delete(self, entry_id: int) -> None:
        with closing(_connect(self._path)) as connection, connection:
            connection.execute("DELETE FROM history WHERE id = ?", (entry_id,))

    def clear(self) -> None:
        with closing(_connect(self._path)) as connection, connection:
            connection.execute("DELETE FROM history")


class SavedStore:
    """Translations the user wants to keep, in the history file but without its limit."""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        _migrate(path)

    def add(self, translation: Translation) -> None:
        with closing(_connect(self._path)) as connection, connection:
            connection.execute(
                """
                INSERT INTO saved (
                    key, created_at, source_lang, target_lang, source_text, target_text, file_name,
                    provider, annotations
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (key) DO NOTHING
                """,
                (translation.key, *_values(translation)),
            )

    def remove(self, key: bytes) -> None:
        with closing(_connect(self._path)) as connection, connection:
            connection.execute("DELETE FROM saved WHERE key = ?", (key,))

    def keys(self) -> frozenset[bytes]:
        with closing(_connect(self._path)) as connection:
            return frozenset(key for (key,) in connection.execute("SELECT key FROM saved"))

    def search(self, query: str) -> list[HistoryEntry]:
        """Return matching entries, the last saved one first."""
        return _search(self._path, "saved", query)

    def delete(self, entry_id: int) -> None:
        with closing(_connect(self._path)) as connection, connection:
            connection.execute("DELETE FROM saved WHERE id = ?", (entry_id,))
