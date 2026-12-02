"""The ONLY door to the AI. It decides whether a call may happen and records every outcome.

Guarantees: never raises into callers; never blocks the application (no key, no SDK, expired
key, outage, open breaker, exhausted budget => it returns an "abstain" and the caller carries
on unchanged); hard daily call cap; identical inputs are served from cache; the API key is never
logged, stored or put in a prompt."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from autotrade.ai.client import (
    AiAuthError,
    AiClient,
    AiCompletion,
    AnthropicHaiku,
)
from autotrade.config import AiSettings
from autotrade.domain.timeutil import fmt_ts, parse_ts
from autotrade.observability.logging import log_event, redact

log = logging.getLogger("autotrade.ai")
ClientFactory = Callable[[AiSettings], AiClient]


class Verdict(BaseModel):
    """Strict schema for a signal review. Anything else is treated as no answer."""

    model_config = ConfigDict(extra="forbid")
    verdict: str = Field(pattern="^(concern|no_concern)$")
    severity: str = Field(pattern="^(low|medium|high)$")
    reasons: list[str] = Field(default_factory=list, max_length=5)


@dataclass(frozen=True)
class AiResult:
    status: str  # ok | cached | invalid | unavailable | skipped
    detail: str = ""
    verdict: Verdict | None = None
    narrative: str | None = None
    review_id: int | None = None

    @property
    def usable(self) -> bool:
        return self.status in ("ok", "cached")


def default_factory(s: AiSettings) -> AiClient:
    assert s.api_key is not None
    return AnthropicHaiku(s.api_key.get_secret_value(), s.model, s.max_tokens, s.timeout_seconds)


def _fingerprint(s: AiSettings) -> str:
    key = s.api_key.get_secret_value() if s.api_key else ""
    return hashlib.sha256(key.encode()).hexdigest()[:8]  # lets a replaced key re-enable the AI


class AiGateway:
    def __init__(self, settings: AiSettings, factory: ClientFactory = default_factory) -> None:
        self.s, self._factory = settings, factory
        self._client: AiClient | None = None

    # ---- state ------------------------------------------------------------------------------
    def _state(self, conn: sqlite3.Connection, key: str) -> str | None:
        row = conn.execute("SELECT value FROM ai_state WHERE key=?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def _set(self, conn: sqlite3.Connection, now: datetime, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO ai_state(key,value,updated_at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE "
            "SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, fmt_ts(now)),
        )

    def availability(self, conn: sqlite3.Connection, now: datetime) -> tuple[bool, str]:
        """(usable, reason). The reason is shown by `autotrade ai status`."""
        s = self.s
        if not s.enabled:
            return False, "disabled (AUTOTRADE_AI_ENABLED is not true)"
        if s.api_key is None:
            return False, "no ANTHROPIC_API_KEY configured"
        if self._state(conn, "auth_failed") == _fingerprint(s):
            return False, "API key was rejected earlier; set a new ANTHROPIC_API_KEY to re-enable"
        until = self._state(conn, "breaker_until")
        if until and parse_ts(until) > now:
            return False, f"circuit breaker open until {until} after repeated failures"
        used = self.calls_today(conn, now)
        if used >= s.max_calls_per_day:
            return False, f"daily call budget used up ({used}/{s.max_calls_per_day})"
        return True, "available"

    def calls_today(self, conn: sqlite3.Connection, now: datetime) -> int:
        day = now.date().isoformat()
        row = conn.execute(
            "SELECT COUNT(*) n FROM ai_reviews WHERE substr(ts,1,10)=? AND (status IN "
            "('ok','invalid') OR (status='unavailable' AND detail LIKE 'call failed%'))",
            (day,),
        ).fetchone()
        return int(row["n"])

    # ---- the one entry point ------------------------------------------------------------------
    def ask(
        self,
        conn: sqlite3.Connection,
        now: datetime,
        *,
        role: str,
        subject: str,
        system: str,
        payload: dict[str, object],
        signal_id: int | None = None,
        parse: Callable[[str], tuple[Verdict | None, str | None]],
    ) -> AiResult:
        """Run one AI task. `parse` turns text into (verdict, narrative) or (None, None)."""
        user = json.dumps(payload, sort_keys=True, ensure_ascii=True)[: self.s.max_input_chars]
        h = hashlib.sha256((system + "\n" + user).encode()).hexdigest()
        cached = self._cached(conn, now, role, h)
        if cached is not None:
            return self._record(conn, now, role, subject, signal_id, h, "cached", cached=cached)
        ok, reason = self.availability(conn, now)
        if not ok:
            return self._record(
                conn, now, role, subject, signal_id, h, "unavailable", detail=reason
            )
        started = time.monotonic()
        try:
            if self._client is None:
                self._client = self._factory(self.s)
            completion = self._client.complete(system, user)
        except AiAuthError:
            self._set(conn, now, "auth_failed", _fingerprint(self.s))
            log_event(log, "ai_auth_failed", logging.WARNING)
            return self._record(
                conn,
                now,
                role,
                subject,
                signal_id,
                h,
                "unavailable",
                detail="call failed: authentication rejected (key invalid/expired)",
            )
        except Exception as exc:  # any other failure must abstain, never raise (incl. SDK bugs)
            return self._fail(conn, now, role, subject, signal_id, h, type(exc).__name__)
        self._set(conn, now, "consecutive_failures", "0")
        latency = (time.monotonic() - started) * 1000
        verdict, narrative = parse(completion.text)
        if verdict is None and narrative is None:
            return self._record(
                conn,
                now,
                role,
                subject,
                signal_id,
                h,
                "invalid",
                detail="model output did not match the required schema",
                completion=completion,
                latency=latency,
            )
        return self._record(
            conn,
            now,
            role,
            subject,
            signal_id,
            h,
            "ok",
            verdict=verdict,
            narrative=narrative,
            completion=completion,
            latency=latency,
        )

    # ---- internals ----------------------------------------------------------------------------
    def _fail(
        self,
        conn: sqlite3.Connection,
        now: datetime,
        role: str,
        subject: str,
        signal_id: int | None,
        h: str,
        kind: str,
    ) -> AiResult:
        n = int(self._state(conn, "consecutive_failures") or "0") + 1
        self._set(conn, now, "consecutive_failures", str(n))
        if n >= self.s.failure_threshold:
            until = now + timedelta(seconds=self.s.breaker_cooldown_seconds)
            self._set(conn, now, "breaker_until", fmt_ts(until))
            self._set(conn, now, "consecutive_failures", "0")
            log_event(log, "ai_breaker_open", logging.WARNING, until=fmt_ts(until))
        return self._record(
            conn, now, role, subject, signal_id, h, "unavailable", detail=f"call failed: {kind}"
        )

    def _cached(
        self, conn: sqlite3.Connection, now: datetime, role: str, h: str
    ) -> sqlite3.Row | None:
        if self.s.cache_ttl_seconds <= 0:
            return None
        since = fmt_ts(now - timedelta(seconds=self.s.cache_ttl_seconds))
        row: sqlite3.Row | None = conn.execute(
            "SELECT * FROM ai_reviews WHERE role=? AND input_hash=? AND status IN ('ok','cached') "
            "AND ts > ? ORDER BY id DESC LIMIT 1",
            (role, h, since),
        ).fetchone()
        return row

    def _record(
        self,
        conn: sqlite3.Connection,
        now: datetime,
        role: str,
        subject: str,
        signal_id: int | None,
        h: str,
        status: str,
        *,
        detail: str = "",
        verdict: Verdict | None = None,
        narrative: str | None = None,
        completion: AiCompletion | None = None,
        latency: float | None = None,
        cached: sqlite3.Row | None = None,
    ) -> AiResult:
        if cached is not None:
            verdict = (
                Verdict(
                    verdict=cached["verdict"],
                    severity=cached["severity"],
                    reasons=json.loads(cached["reasons"]),
                )
                if cached["verdict"]
                else None
            )
            narrative = cached["narrative"]
        cur = conn.execute(
            "INSERT INTO ai_reviews(ts,role,subject,signal_id,model,input_hash,status,verdict,"
            "severity,reasons,narrative,detail,latency_ms,input_tokens,output_tokens) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                fmt_ts(now),
                role,
                subject,
                signal_id,
                self.s.model,
                h,
                status,
                verdict.verdict if verdict else None,
                verdict.severity if verdict else None,
                json.dumps(verdict.reasons if verdict else []),
                narrative,
                redact(detail)[:300],
                latency,
                completion.input_tokens if completion else None,
                completion.output_tokens if completion else None,
            ),
        )
        return AiResult(status, detail, verdict, narrative, int(cur.lastrowid or 0))


def parse_verdict(text: str) -> tuple[Verdict | None, str | None]:
    """First JSON object in the text, validated against the strict schema."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None, None
    try:
        v = Verdict.model_validate(json.loads(text[start : end + 1]))
    except (ValueError, ValidationError):
        return None, None
    v.reasons[:] = [r.strip()[:200] for r in v.reasons if isinstance(r, str) and r.strip()]
    return v, None


def parse_narrative(text: str) -> tuple[Verdict | None, str | None]:
    text = text.strip()
    return (None, text[:2000]) if text else (None, None)
