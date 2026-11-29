"""Hashed bearer token authentication and Firestore quota accounting."""

from __future__ import annotations

import math
import re
import secrets
import time
from collections import OrderedDict, deque
from datetime import UTC, datetime
from hmac import digest
from threading import Lock
from typing import TYPE_CHECKING, cast

from google.api_core.exceptions import Aborted
from google.cloud import firestore
from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError

from dlx_tray.contracts.cloud_v1 import Count, ErrorCode, MeResponse, Nonblank
from dlx_tray.core.models import AnalysisTier

from .errors import CloudError

if TYPE_CHECKING:
    from collections.abc import Callable

TOKEN_PATTERN = re.compile(r"dlxt_[A-Za-z0-9_-]{43}")
HASH_PATTERN = re.compile(r"[a-f0-9]{64}")
AUTH_CACHE_SECONDS = 60
NEGATIVE_CACHE_SECONDS = 15
AUTH_CACHE_CAPACITY = 1024
NEGATIVE_CACHE_CAPACITY = 4096
RATE_LIMIT_WINDOW_SECONDS = 60.0
RATE_LIMIT_CAPACITY = 4096
DEFAULT_DAILY_CHAR_LIMIT = 900_000
DEFAULT_MONTHLY_CHAR_LIMIT = 1_800_000


def utc_now() -> datetime:
    return datetime.now(UTC)


def token_hash(pepper: str, token: str) -> str:
    return digest(pepper.encode(), token.encode(), "sha256").hex()


class TokenRecord(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    label: Nonblank
    role: str = "translator"
    active: bool = True
    allow_deep_tier: bool = False
    daily_char_limit: Count = DEFAULT_DAILY_CHAR_LIMIT
    monthly_char_limit: Count = DEFAULT_MONTHLY_CHAR_LIMIT
    daily_chars_used: Count = 0
    daily_period: str = ""
    monthly_chars_used: Count = 0
    monthly_period: str = ""
    created_at: datetime
    expires_at: AwareDatetime | None = None

    def authorize(self, now: datetime, tier: AnalysisTier) -> None:
        if not self.active:
            raise CloudError(401, ErrorCode.TOKEN_REVOKED, "Token was revoked.")
        if self.expires_at is not None and self.expires_at <= now:
            raise invalid_token()
        if tier is AnalysisTier.DEEP and not self.allow_deep_tier:
            raise CloudError(403, ErrorCode.DEEP_TIER_FORBIDDEN, "Deep analysis is unavailable.")

    def usage(self, now: datetime) -> tuple[int, int]:
        return (
            self.daily_chars_used if self.daily_period == now.date().isoformat() else 0,
            self.monthly_chars_used if self.monthly_period == now.strftime("%Y-%m") else 0,
        )

    def remaining(self, now: datetime) -> MeResponse:
        daily, monthly = self.usage(now)
        return MeResponse(
            label=self.label,
            allow_deep_tier=self.allow_deep_tier,
            daily_chars_remaining=max(0, self.daily_char_limit - daily),
            monthly_chars_remaining=max(0, self.monthly_char_limit - monthly),
        )


def invalid_token() -> CloudError:
    return CloudError(401, ErrorCode.INVALID_TOKEN, "Invalid or expired bearer token.")


def run_transaction[T](db: firestore.Client, operation: Callable[[firestore.Transaction], T]) -> T:
    # The SDK's decorator keeps retry state on its callable. Create one per invocation.
    try:
        return cast(T, firestore.transactional(operation)(db.transaction()))
    except ValueError as error:
        if isinstance(error.__cause__, Aborted):
            raise error.__cause__ from None
        raise


class TokenStore:
    def __init__(
        self,
        db: firestore.Client,
        pepper: str,
        *,
        requests_per_minute: int = 120,
        now: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if len(pepper) < 32:
            raise ValueError("DLX_CLOUD_TOKEN_PEPPER must contain at least 32 characters.")
        if requests_per_minute < 1:
            raise ValueError("requests_per_minute must be at least 1.")
        self._db = db
        self._tokens = db.collection("api_tokens")
        self._pepper = pepper
        self._requests_per_minute = requests_per_minute
        self._now = now
        self._monotonic = monotonic
        self._cache: OrderedDict[str, tuple[float, TokenRecord]] = OrderedDict()
        self._negative_cache: OrderedDict[str, tuple[float, CloudError]] = OrderedDict()
        self._request_windows: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = Lock()

    def _read(self, key: str, transaction: firestore.Transaction | None = None) -> TokenRecord:
        fields = self._tokens.document(key).get(transaction=transaction).to_dict()
        if fields is None:
            raise invalid_token()
        try:
            return TokenRecord.model_validate(fields)
        except ValidationError:
            raise invalid_token() from None

    def _check_rate_limit(self, key: str, started: float) -> None:
        window = self._request_windows.get(key)
        if window is None:
            window = deque()
            self._request_windows[key] = window
        else:
            self._request_windows.move_to_end(key)
        cutoff = started - RATE_LIMIT_WINDOW_SECONDS
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) >= self._requests_per_minute:
            retry_after = max(1, math.ceil(window[0] + RATE_LIMIT_WINDOW_SECONDS - started))
            raise CloudError(
                429,
                ErrorCode.RATE_LIMITED,
                "Request rate limit exceeded.",
                retry_after=retry_after,
            )
        window.append(started)
        if len(self._request_windows) > RATE_LIMIT_CAPACITY:
            self._request_windows.popitem(last=False)

    def authenticate(self, scheme: str, token: str) -> str:
        if scheme.lower() != "bearer" or TOKEN_PATTERN.fullmatch(token) is None:
            raise invalid_token()
        key = token_hash(self._pepper, token)
        started = self._monotonic()
        with self._lock:
            negative = self._negative_cache.get(key)
            if negative is not None:
                if negative[0] > started:
                    self._negative_cache.move_to_end(key)
                    raise negative[1]
                self._negative_cache.pop(key, None)
            entry = self._cache.get(key)
            if entry is not None:
                if entry[0] > started:
                    self._cache.move_to_end(key)
                    entry[1].authorize(self._now(), AnalysisTier.STANDARD)
                    self._check_rate_limit(key, started)
                    return key
                self._cache.pop(key, None)

        try:
            record = self._read(key)
            record.authorize(self._now(), AnalysisTier.STANDARD)
        except CloudError as exc:
            if exc.status == 401:
                with self._lock:
                    self._negative_cache[key] = (started + NEGATIVE_CACHE_SECONDS, exc)
                    self._negative_cache.move_to_end(key)
                    if len(self._negative_cache) > NEGATIVE_CACHE_CAPACITY:
                        self._negative_cache.popitem(last=False)
            raise
        with self._lock:
            self._cache[key] = (started + AUTH_CACHE_SECONDS, record)
            self._cache.move_to_end(key)
            if len(self._cache) > AUTH_CACHE_CAPACITY:
                self._cache.popitem(last=False)
            self._check_rate_limit(key, started)
        return key

    def check_tier(self, key: str, tier: AnalysisTier) -> None:
        if tier is AnalysisTier.DEEP:
            # Tier authorization applies even if every requested segment is cached.
            self._read(key).authorize(self._now(), tier)

    def remaining(self, key: str, tier: AnalysisTier = AnalysisTier.STANDARD) -> MeResponse:
        record = self._read(key)
        now = self._now()
        record.authorize(now, tier)
        return record.remaining(now)

    def reserve(self, key: str, tier: AnalysisTier, units: int) -> MeResponse:
        if type(units) is not int or units < 0:
            raise ValueError("Quota units must be a nonnegative integer.")
        # Integer arithmetic implements ceil(units * 2.5) exactly, even for odd counts.
        charged = (units * 5 + 1) // 2 if tier is AnalysisTier.DEEP else units

        def increment(transaction: firestore.Transaction) -> MeResponse:
            record = self._read(key, transaction)
            now = self._now()
            record.authorize(now, tier)
            remaining = record.remaining(now)
            if charged > min(remaining.daily_chars_remaining, remaining.monthly_chars_remaining):
                raise CloudError(429, ErrorCode.QUOTA_EXCEEDED, "Translation quota exceeded.")
            daily, monthly = record.usage(now)
            transaction.update(
                self._tokens.document(key),
                {
                    "daily_chars_used": daily + charged,
                    "daily_period": now.date().isoformat(),
                    "monthly_chars_used": monthly + charged,
                    "monthly_period": now.strftime("%Y-%m"),
                },
            )
            return remaining.model_copy(
                update={
                    "daily_chars_remaining": remaining.daily_chars_remaining - charged,
                    "monthly_chars_remaining": remaining.monthly_chars_remaining - charged,
                },
            )

        return run_transaction(self._db, increment)

    def _new_token(self) -> tuple[str, str]:
        token = f"dlxt_{secrets.token_urlsafe(32)}"
        return token, token_hash(self._pepper, token)

    def create(self, record: TokenRecord) -> tuple[str, str]:
        token, key = self._new_token()
        self._tokens.document(key).create(record.model_dump())
        with self._lock:
            self._negative_cache.pop(key, None)
        return token, key

    def list(self) -> list[tuple[str, TokenRecord]]:
        return [
            (snapshot.id, TokenRecord.model_validate(snapshot.to_dict()))
            for snapshot in self._tokens.stream()
        ]

    def inspect(self, key: str) -> tuple[TokenRecord, tuple[int, int]]:
        record = self._read(key)
        return record, record.usage(self._now())

    def revoke(self, key: str) -> None:
        self._tokens.document(key).update({"active": False})
        with self._lock:
            self._cache.pop(key, None)
            self._request_windows.pop(key, None)

    def rotate(self, key: str) -> tuple[str, str]:
        token, new_key = self._new_token()

        def replace(transaction: firestore.Transaction) -> None:
            record = self._read(key, transaction)
            now = self._now()
            record.authorize(now, AnalysisTier.STANDARD)
            replacement = record.model_copy(update={"created_at": now})
            transaction.create(self._tokens.document(new_key), replacement.model_dump())
            transaction.update(self._tokens.document(key), {"active": False})

        run_transaction(self._db, replace)
        with self._lock:
            self._cache.pop(key, None)
            self._request_windows.pop(key, None)
            self._negative_cache.pop(new_key, None)
        return token, new_key
