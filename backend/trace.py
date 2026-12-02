"""In-memory tracing: one Trace per turn with model/tool steps and the outcome."""

from __future__ import annotations

import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field

_TRACES: "deque[Trace]" = deque(maxlen=200)


@dataclass
class Step:
    type: str
    label: str
    started_at: float
    duration_ms: float = 0.0
    data: dict = field(default_factory=dict)


@dataclass
class Trace:
    trace_id: str
    session_id: str
    user_message: str
    created_at: float
    steps: list[Step] = field(default_factory=list)
    final_response: str = ""
    outcome: str = ""
    total_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_retries: int = 0
    provider: str = ""
    error: str | None = None

    @property
    def latency_ms(self) -> float:
        return round((time.time() - self.created_at) * 1000, 1)

    def add_model_call(self, label, duration_ms, input_tokens, output_tokens,
                       retries, stop_reason, text_preview):
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.total_tokens += input_tokens + output_tokens
        self.total_retries += retries
        self.steps.append(Step(
            type="model_call", label=label,
            started_at=time.time(), duration_ms=round(duration_ms, 1),
            data={
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "retries": retries,
                "stop_reason": stop_reason,
                "text_preview": text_preview,
            },
        ))

    def add_tool_call(self, name, tool_input, tool_output, duration_ms, ok=True):
        self.steps.append(Step(
            type="tool_call", label=name,
            started_at=time.time(), duration_ms=round(duration_ms, 1),
            data={"input": tool_input, "output": tool_output, "ok": ok},
        ))

    def add_error(self, label, detail):
        self.steps.append(Step(
            type="error", label=label, started_at=time.time(),
            data={"detail": detail},
        ))

    def finish(self, final_response, outcome):
        self.final_response = final_response
        self.outcome = outcome
        self.steps.append(Step(
            type="outcome", label=outcome, started_at=time.time(),
            data={"response": final_response},
        ))

    def to_dict(self) -> dict:
        d = asdict(self)
        d["latency_ms"] = self.latency_ms
        # Haiku 4.5 pricing: $1.00 / 1M input, $5.00 / 1M output.
        d["est_cost_usd"] = round(
            self.input_tokens / 1_000_000 * 1.00
            + self.output_tokens / 1_000_000 * 5.00, 6)
        return d


def new_trace(session_id: str, user_message: str, provider: str) -> Trace:
    t = Trace(
        trace_id=uuid.uuid4().hex[:12],
        session_id=session_id,
        user_message=user_message,
        created_at=time.time(),
        provider=provider,
    )
    _TRACES.appendleft(t)
    return t


def recent_traces(limit: int = 50) -> list[dict]:
    return [t.to_dict() for t in list(_TRACES)[:limit]]


def reset() -> None:
    _TRACES.clear()


def get_trace(trace_id: str) -> dict | None:
    for t in _TRACES:
        if t.trace_id == trace_id:
            return t.to_dict()
    return None


class Timer:
    def __enter__(self):
        self._t = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.ms = (time.perf_counter() - self._t) * 1000
