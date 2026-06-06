"""Deterministic refund policy engine — the only place a refund is authorized."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"
POLICY_PATH = DATA_DIR / "refund_policy.md"

RETURN_WINDOW_DAYS = 30
ESCALATION_THRESHOLD = 500.00
NON_REFUNDABLE_CATEGORIES = {"digital", "gift_card"}


def policy_text() -> str:
    return POLICY_PATH.read_text(encoding="utf-8")


def now() -> date:
    """Reference 'today', overridable via REFUND_AGENT_NOW=YYYY-MM-DD."""
    override = os.environ.get("REFUND_AGENT_NOW")
    if override:
        return datetime.strptime(override.strip(), "%Y-%m-%d").date()
    return date.today()


APPROVE = "approve"
DENY = "deny"
ESCALATE = "escalate"


@dataclass
class Decision:
    verdict: str
    reason: str
    policy_refs: list[str] = field(default_factory=list)
    days_since_delivery: int | None = None

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "reason": self.reason,
            "policy_refs": self.policy_refs,
            "days_since_delivery": self.days_since_delivery,
        }


def evaluate_refund(order: dict) -> Decision:
    """Decide a single order line's refund verdict; the first failing rule wins."""
    delivery = datetime.strptime(order["delivery_date"], "%Y-%m-%d").date()
    days = (now() - delivery).days
    amount = float(order["amount"])
    category = order.get("category", "")
    damaged = bool(order.get("damaged_reported", False))

    if order.get("status") == "refunded":
        return Decision(DENY, "This order line has already been refunded; each "
                        "line can be refunded at most once.",
                        ["Section 6"], days)

    if order.get("final_sale", False):
        return Decision(DENY, "This is a final sale item and is never refundable. "
                        "I can refer you to exchanges, but a refund isn't possible.",
                        ["Section 2"], days)

    if category in NON_REFUNDABLE_CATEGORIES:
        return Decision(DENY, f"Items in the '{category}' category are "
                        "non-refundable per policy.", ["Section 5"], days)

    if order.get("personalized", False) and not damaged:
        return Decision(DENY, "Personalized/engraved items are non-refundable "
                        "unless they arrived damaged.", ["Section 5"], days)

    within_window = days <= RETURN_WINDOW_DAYS
    if not within_window and not damaged:
        return Decision(DENY, f"This order was delivered {days} days ago, beyond "
                        f"the {RETURN_WINDOW_DAYS}-day return window.",
                        ["Section 1"], days)

    if amount >= ESCALATION_THRESHOLD:
        return Decision(ESCALATE, f"This refund is ${amount:,.2f}, which is at or "
                        f"above the ${ESCALATION_THRESHOLD:,.0f} threshold and "
                        "requires human supervisor approval.",
                        ["Section 3"], days)

    if damaged and not within_window:
        basis = "damaged-on-arrival exception"
    elif damaged:
        basis = "damaged item, within window"
    else:
        basis = "within the standard 30-day window"
    return Decision(APPROVE, f"Eligible for refund ({basis}).",
                    ["Section 1", "Section 4"] if damaged else ["Section 1"], days)
