"""Append-only audit log + refund idempotency store for `issue_refund`.

Replays a retried refund instead of paying twice, and records every refund
attempt (issued / replayed / refused) both in memory and to stdout as JSON.
See the README ("Idempotency & audit") for the design rationale.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections import deque

_AUDIT: "deque[dict]" = deque(maxlen=500)
_IDEMPOTENCY: dict[str, dict] = {}  # key -> stored successful refund result

_LOG_TO_STDOUT = os.environ.get("REFUND_AGENT_AUDIT_STDOUT", "1") == "1"


def idempotency_key(customer_id: str, order_id: str) -> str:
    return f"refund:{customer_id}:{order_id}"


def get_cached(key: str) -> dict | None:
    return _IDEMPOTENCY.get(key)


def remember(key: str, result: dict) -> None:
    _IDEMPOTENCY[key] = result


def record(*, customer_id: str, order_id: str, outcome: str, idem_key: str,
           verdict: str | None = None, refund_id: str | None = None,
           amount=None, currency=None, reason: str = "") -> dict:
    """Append one immutable refund-attempt entry and emit it to stdout."""
    entry = {
        "audit_id": "AUD-" + uuid.uuid4().hex[:10].upper(),
        "ts": round(time.time(), 3),
        "event": "refund.attempt",
        "customer_id": customer_id,
        "order_id": order_id,
        "idempotency_key": idem_key,
        "outcome": outcome,          # "issued" | "replayed" | "refused"
        "verdict": verdict,
        "refund_id": refund_id,
        "amount": amount,
        "currency": currency,
        "reason": reason,
    }
    _AUDIT.appendleft(entry)
    if _LOG_TO_STDOUT:
        print("AUDIT " + json.dumps(entry), flush=True)
    return entry


def recent(limit: int = 100) -> list[dict]:
    return list(_AUDIT)[:limit]


def reset() -> None:
    """Clear both stores (test isolation and the demo's fresh-start reset)."""
    _AUDIT.clear()
    _IDEMPOTENCY.clear()
