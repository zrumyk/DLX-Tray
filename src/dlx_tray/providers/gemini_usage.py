"""Count the use of both Gemini keys, choose the next one and keep the spend limit.

Every request is written down before it leaves, with more than it will usually cost. So a crash or
parallel requests do not hide money. The file holds no key, no text and no names.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from dlx_tray.core.models import (
    FreeLimitPause,
    GeminiDailyLimitError,
    GeminiUsageError,
    OwnSpendLimitError,
)
from dlx_tray.secrets import GeminiPlan

# The limits of the free plan for Gemini Helium on 26 December 2026. Google names them only in its
# refusals, and those numbers replace these.
FREE_PER_MINUTE = 5
FREE_PER_DAY = 20
# Dollars for a million tokens on the paid plan, read on the same day. Thinking counts as output.
INPUT_PRICE = 1.5
OUTPUT_PRICE = 7.5
# A Flex request costs half, only on the paid plan, and can take 1 to 15 minutes.
FLEX_SHARE = 0.5
_MINUTE = 60.5
_KEEP_DAYS = 400
# A longer pause than this is no pause of the minute any more.
_LONGEST_PAUSE = 300.0
# A day of Google can have 25 hours. A longer hold comes from a wrong clock.
_LONGEST_HOLD = 25 * 3600.0
_SCHEMA_VERSION = 1
_CREATE = (
    "CREATE TABLE requests (id INTEGER PRIMARY KEY, key TEXT NOT NULL, plan TEXT NOT NULL, "
    "sent_at REAL NOT NULL, state TEXT NOT NULL, input INTEGER NOT NULL DEFAULT 0, "
    "output INTEGER NOT NULL DEFAULT 0, usd REAL NOT NULL)",
    "CREATE INDEX requests_time ON requests (sent_at)",
    "CREATE TABLE holds (key TEXT PRIMARY KEY, until REAL NOT NULL DEFAULT 0, "
    "daily INTEGER NOT NULL DEFAULT 0, per_minute INTEGER, per_day INTEGER)",
)
# "sent" waits for its answer, "done" has one and "lost" never got one. A "failed" request costs
# nothing but counts for Google, and a "limited" one was refused by a limit. A "held" row is no
# request. It keeps the money for one that has to follow, at most for an hour.
_HELD = 3600.0


@dataclass(frozen=True, slots=True)
class GeminiLimits:
    """What the user allows: dollars on the paid key, and seconds to wait for the free one."""

    daily_usd: float = 2.0
    monthly_usd: float = 10.0
    text_pause: float = 15.0
    file_pause: float = 60.0
    # Whether files may use the slower Flex requests.
    flex_files: bool = False


@dataclass(frozen=True, slots=True)
class Tokens:
    input: int
    # With thinking.
    output: int

    @property
    def usd(self) -> float:
        return (self.input * INPUT_PRICE + self.output * OUTPUT_PRICE) / 1_000_000


@dataclass(frozen=True, slots=True)
class Ticket:
    """The right to send one request with one key."""

    id: int
    plan: GeminiPlan
    key: str
    flex: bool = False
    # The row that keeps the money for the request after this one.
    held: int | None = None
    # Whether the paid key may take over from this free request.
    replaceable: bool = False
    # What is reserved for it.
    usd: float = 0.0


@dataclass(frozen=True, slots=True)
class PlanUsage:
    requests_today: int = 0
    requests_month: int = 0
    tokens_month: int = 0
    usd_today: float = 0.0
    usd_month: float = 0.0
    # Only for the free key.
    per_day: int = FREE_PER_DAY
    resets_at: float | None = None


def _fingerprint(key: str) -> str:
    return sha256(key.encode()).hexdigest()[:16]


def _sunday(year: int, month: int, number: int, hour: int) -> datetime:
    first = datetime(year, month, 1, hour, tzinfo=UTC)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (number - 1))


def google_day(now: float) -> tuple[float, float]:
    """Return the start and the end of the day in which Google counts, in Pacific time.

    Python finds no time zone database on Windows, so the rule of the United States is here.
    """

    def offset(moment: datetime) -> timedelta:
        summer = _sunday(moment.year, 3, 2, 10) <= moment < _sunday(moment.year, 11, 1, 9)
        return timedelta(hours=7 if summer else 8)

    moment = datetime.fromtimestamp(now, UTC)
    day = (moment - offset(moment)).replace(hour=0, minute=0, second=0, microsecond=0)
    bounds = []
    for midnight in (day, day + timedelta(days=1)):
        # At midnight the clocks of that day have not changed yet.
        guess = midnight + timedelta(hours=8)
        bounds.append((midnight + offset(guess - timedelta(minutes=1))).timestamp())
    return bounds[0], bounds[1]


def _own_periods(now: float) -> tuple[float, float]:
    """Return the start of the day and of the month on the clock of the user."""
    local = datetime.fromtimestamp(now)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return day.timestamp(), day.replace(day=1).timestamp()


class GeminiUsage:
    def __init__(self, path: Path, *, now: Callable[[], float] = time.time) -> None:
        self._path = path
        self._now = now

    @contextmanager
    def _connection(self, *, timeout: float = 5.0) -> Iterator[sqlite3.Connection]:
        try:
            with closing(
                sqlite3.connect(self._path, timeout=timeout, isolation_level=None)
            ) as connection:
                connection.execute("PRAGMA trusted_schema = OFF")
                connection.execute("BEGIN IMMEDIATE")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version > _SCHEMA_VERSION:
                    raise GeminiUsageError("The usage file comes from a later version")
                if version < 1:
                    for statement in _CREATE:
                        connection.execute(statement)
                    connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                yield connection
                connection.execute("COMMIT")
        except (sqlite3.Error, OSError):
            raise GeminiUsageError("Could not record the use of the Gemini key") from None

    def reserve(
        self,
        keys: Mapping[GeminiPlan, str | None],
        limits: GeminiLimits,
        expected: Tokens,
        *,
        pause: float,
        skip_free: bool = False,
        flex: bool = False,
        later: Tokens | None = None,
        release: int | None = None,
    ) -> Ticket:
        """Choose the key for one request and write the request down, or say why none can go.

        A Flex request reserves the full price, because Google can serve it as a normal one.
        ``later`` is a second request that the first one is useless without. Its money is
        kept for it, and ``release`` gives such money back to the request that it was kept for.

        A short wait for the free key is better than money, so it ends in ``FreeLimitPause``.
        """
        free = None if skip_free else keys["free"]
        paid = keys["paid"]
        with self._connection() as connection:
            now = self._now()
            self._release(connection, release)
            wait = resets_at = None
            affordable = monthly = False
            if paid is not None:
                today, month = self._spent(connection, now)
                needed = expected.usd + (later.usd if later is not None else 0.0)
                monthly = month + needed > limits.monthly_usd
                affordable = today + needed <= limits.daily_usd and not monthly
            if free is not None:
                key = _fingerprint(free)
                until, daily, per_minute = self._hold(connection, key, now)
                if daily and until > now:
                    resets_at = until
                else:
                    ready = max(until, self._minute_ends(connection, key, per_minute, now))
                    if ready <= now:
                        ticket = self._insert(connection, key, "free", now, 0.0)
                        return replace(ticket, replaceable=affordable)
                    wait = ready - now
            if paid is not None:
                if affordable and (wait is None or wait > pause):
                    key = _fingerprint(paid)
                    ticket = self._insert(connection, key, "paid", now, expected.usd, flex=flex)
                    if later is None:
                        return ticket
                    held = self._insert(connection, key, "paid", now, later.usd, state="held")
                    return replace(ticket, held=held.id)
                if not affordable and wait is None:
                    raise OwnSpendLimitError(
                        "The spend limit of the user is reached", monthly=monthly
                    )
        if wait is not None:
            raise FreeLimitPause("The free Gemini key has to rest", wait)
        raise GeminiDailyLimitError("The free Gemini key has no requests left today", resets_at)

    @staticmethod
    def _hold(connection: sqlite3.Connection, key: str, now: float) -> tuple[float, bool, int]:
        row = connection.execute(
            "SELECT until, daily, per_minute FROM holds WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return 0.0, False, FREE_PER_MINUTE
        until, daily, per_minute = row
        if until > now + (_LONGEST_HOLD if daily else _LONGEST_PAUSE):
            # The clock was wrong when this was written.
            until = 0.0
        return until, bool(daily), per_minute or FREE_PER_MINUTE

    @staticmethod
    def _minute_ends(
        connection: sqlite3.Connection, key: str, per_minute: int, now: float
    ) -> float:
        """Return when the oldest of the last requests leaves the minute."""
        row = connection.execute(
            "SELECT sent_at FROM requests WHERE key = ? AND state != 'limited' "
            "AND sent_at BETWEEN ? AND ? ORDER BY sent_at DESC LIMIT 1 OFFSET ?",
            (key, now - _MINUTE, now, per_minute - 1),
        ).fetchone()
        return row[0] + _MINUTE if row is not None else 0.0

    @staticmethod
    def _spent(connection: sqlite3.Connection, now: float) -> tuple[float, float]:
        day, month = _own_periods(now)
        return connection.execute(
            "SELECT COALESCE(SUM(CASE WHEN sent_at >= ? THEN usd END), 0), COALESCE(SUM(usd), 0) "
            "FROM requests WHERE plan = 'paid' AND sent_at >= ? "
            "AND (state != 'held' OR sent_at > ?)",
            (day, month, now - _HELD),
        ).fetchone()

    @staticmethod
    def _insert(
        connection: sqlite3.Connection,
        key: str,
        plan: GeminiPlan,
        now: float,
        usd: float,
        *,
        flex: bool = False,
        state: str = "sent",
    ) -> Ticket:
        connection.execute("DELETE FROM requests WHERE sent_at < ?", (now - _KEEP_DAYS * 86_400,))
        cursor = connection.execute(
            "INSERT INTO requests (key, plan, sent_at, state, usd) VALUES (?, ?, ?, ?, ?)",
            (key, plan, now, state, usd),
        )
        assert cursor.lastrowid is not None
        return Ticket(cursor.lastrowid, plan, key, flex, usd=usd)

    @staticmethod
    def _release(connection: sqlite3.Connection, held: int | None) -> None:
        connection.execute("DELETE FROM requests WHERE id = ? AND state = 'held'", (held,))

    def release(self, held: int) -> None:
        """Give back the money for a request that will not follow."""
        with self._connection() as connection:
            self._release(connection, held)

    def finish(
        self,
        ticket: Ticket,
        tokens: Tokens | None,
        *,
        flex: bool = False,
        at_least: Tokens | None = None,
    ) -> float:
        """Replace the expected cost by the real one, and return what counts now.

        Without tokens the expected one stays, unless what is known already costs more.
        """
        with self._connection() as connection:
            if tokens is None:
                self._set_state(connection, ticket, "lost")
                if at_least is not None and ticket.plan == "paid":
                    connection.execute(
                        "UPDATE requests SET usd = MAX(usd, ?) WHERE id = ?",
                        (at_least.usd, ticket.id),
                    )
                row = connection.execute(
                    "SELECT usd FROM requests WHERE id = ?", (ticket.id,)
                ).fetchone()
                return row[0] if row is not None else ticket.usd
            usd = tokens.usd * (FLEX_SHARE if flex else 1.0) if ticket.plan == "paid" else 0.0
            connection.execute(
                "UPDATE requests SET state = 'done', input = ?, output = ?, usd = ? "
                "WHERE id = ? AND state = 'sent'",
                (
                    tokens.input,
                    tokens.output,
                    usd,
                    ticket.id,
                ),
            )
            return usd

    def refuse(self, ticket: Ticket, *, limited: bool) -> None:
        """Google does not bill a refused request."""
        with self._connection() as connection:
            self._set_state(connection, ticket, "limited" if limited else "failed", free=True)

    @staticmethod
    def _set_state(
        connection: sqlite3.Connection, ticket: Ticket, state: str, *, free: bool = False
    ) -> None:
        connection.execute(
            "UPDATE requests SET state = ?, usd = CASE WHEN ? THEN 0 ELSE usd END "
            "WHERE id = ? AND state = 'sent'",
            (state, free, ticket.id),
        )

    def forget(self, ticket: Ticket) -> None:
        """Take back a request that never left the computer."""
        with self._connection() as connection:
            connection.execute("DELETE FROM requests WHERE id = ? AND state = 'sent'", (ticket.id,))

    def hold(self, ticket: Ticket, wait: float | None, *, daily: bool, allowed: int | None) -> None:
        """Keep the free key back as long as Google said, and remember the limit it named."""
        now = self._now()
        column = "per_day" if daily else "per_minute"
        if allowed == 0 or (wait is not None and wait > _LONGEST_PAUSE):
            # Nothing is allowed at all, or not for long. That is no pause to wait for.
            daily = True
        if wait is None or allowed == 0:
            wait = google_day(now)[1] - now if daily else _MINUTE
        # "Retry in 0s" must not become a loop.
        wait = max(wait, 1.0)
        until = now + min(wait, _LONGEST_HOLD)
        with self._connection() as connection:
            before, was_daily, _ = self._hold(connection, ticket.key, now)
            if was_daily and before > now:
                # Another request has found the end of the day in the meantime.
                until, daily = max(until, before), True
            connection.execute("INSERT OR IGNORE INTO holds (key) VALUES (?)", (ticket.key,))
            connection.execute(
                f"UPDATE holds SET until = ?, daily = ?, {column} = COALESCE(?, {column}) "
                "WHERE key = ?",
                (until, daily, allowed or None, ticket.key),
            )

    def summary(self, keys: Mapping[GeminiPlan, str | None]) -> dict[GeminiPlan, PlanUsage]:
        """Read what the settings show. The free key counts in the days of Google."""
        with self._connection(timeout=0.5) as connection:
            now = self._now()
            day, month = _own_periods(now)
            result: dict[GeminiPlan, PlanUsage] = {}
            for plan in ("free", "paid"):
                since = google_day(now)[0] if plan == "free" else day
                requests, tokens, usd = connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(input + output), 0), COALESCE(SUM(usd), 0.0) "
                    "FROM requests WHERE plan = ? AND sent_at >= ? "
                    "AND state NOT IN ('limited', 'held')",
                    (plan, month),
                ).fetchone()
                today, usd_today = connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(usd), 0.0) "
                    "FROM requests WHERE plan = ? AND sent_at >= ? "
                    "AND state NOT IN ('limited', 'held')",
                    (plan, since),
                ).fetchone()
                hold = None
                if plan == "free" and (key := keys["free"]) is not None:
                    hold = connection.execute(
                        "SELECT until, daily, per_day FROM holds WHERE key = ?",
                        (_fingerprint(key),),
                    ).fetchone()
                result[plan] = PlanUsage(
                    today,
                    requests,
                    tokens,
                    usd_today,
                    usd,
                    (hold[2] if hold is not None else None) or FREE_PER_DAY,
                    hold[0]
                    if hold is not None and hold[1] and now < hold[0] <= now + _LONGEST_HOLD
                    else None,
                )
            return result
