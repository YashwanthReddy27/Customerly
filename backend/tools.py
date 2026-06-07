"""Agent tools and execution. Identity is server-side; actions self-validate."""

from __future__ import annotations

import uuid

import audit
import policy
from db import crm

TOOL_SCHEMAS = [
    {
        "name": "list_my_orders",
        "description": "List all orders belonging to the currently authenticated "
                       "customer. Use this first to see what the customer ordered.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_order",
        "description": "Fetch full details for one order belonging to the "
                       "authenticated customer (item, amount, delivery date, "
                       "final-sale flag, damage flag, status).",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string", "description": "e.g. O1001"}
            },
            "required": ["order_id"],
        },
    },
    {
        "name": "lookup_policy",
        "description": "Return the company refund policy text so you can quote the "
                       "exact rule that applies. Optional keyword to focus the search.",
        "input_schema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string",
                            "description": "optional, e.g. 'final sale'"}
            },
            "required": [],
        },
    },
    {
        "name": "issue_refund",
        "description": "Attempt to issue a refund for one order. This tool "
                       "INDEPENDENTLY validates the request against policy and will "
                       "REFUSE if the order is not eligible. Only call it once "
                       "you believe the order qualifies.",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
            },
            "required": ["order_id"],
        },
    },
    {
        "name": "escalate_to_human",
        "description": "Create a human-supervisor escalation ticket. Use for "
                       "refunds at/above the escalation threshold or genuinely "
                       "ambiguous cases.",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["order_id", "reason"],
        },
    },
]


def _order_view(order: dict) -> dict:
    return {
        "order_id": order["order_id"],
        "item_name": order["item_name"],
        "category": order["category"],
        "amount": order["amount"],
        "currency": order["currency"],
        "delivery_date": order["delivery_date"],
        "final_sale": order["final_sale"],
        "personalized": order["personalized"],
        "damaged_reported": order["damaged_reported"],
        "status": order["status"],
    }


def execute_tool(name: str, tool_input: dict, auth_customer_id: str) -> dict:
    """Execute a tool. `auth_customer_id` is runtime-injected and enforces ownership."""
    if name == "list_my_orders":
        orders = crm.orders_for(auth_customer_id)
        return {"customer_id": auth_customer_id,
                "orders": [_order_view(o) for o in orders]}

    if name == "get_order":
        order_id = tool_input.get("order_id", "")
        owner = crm.owner_of(order_id)
        if owner is None:
            return {"error": "not_found",
                    "message": f"No order {order_id} exists."}
        if owner != auth_customer_id:
            return {"error": "forbidden",
                    "message": f"Order {order_id} does not belong to the "
                               "authenticated customer. Access denied."}
        return {"order": _order_view(crm.get_order(order_id))}

    if name == "lookup_policy":
        text = policy.policy_text()
        kw = (tool_input.get("keyword") or "").strip().lower()
        if kw:
            hits = [ln for ln in text.splitlines() if kw in ln.lower()]
            return {"keyword": kw,
                    "matches": hits or ["(no direct matches; see full policy)"],
                    "full_policy_available": True}
        return {"policy": text}

    if name == "issue_refund":
        order_id = tool_input.get("order_id", "")
        idem_key = audit.idempotency_key(auth_customer_id, order_id)

        # Idempotent replay: if this refund already succeeded, return the
        # original result rather than moving money a second time.
        cached = audit.get_cached(idem_key)
        if cached is not None:
            audit.record(customer_id=auth_customer_id, order_id=order_id,
                         outcome="replayed", idem_key=idem_key,
                         verdict=cached.get("verdict"),
                         refund_id=cached.get("refund_id"),
                         amount=cached.get("amount"), currency=cached.get("currency"),
                         reason="Idempotent replay of prior refund.")
            return {**cached, "idempotent_replay": True}

        owner = crm.owner_of(order_id)
        if owner is None:
            audit.record(customer_id=auth_customer_id, order_id=order_id,
                         outcome="refused", idem_key=idem_key,
                         verdict="not_found", reason="No such order.")
            return {"status": "refused", "reason": "not_found",
                    "message": f"No order {order_id} exists."}
        if owner != auth_customer_id:
            audit.record(customer_id=auth_customer_id, order_id=order_id,
                         outcome="refused", idem_key=idem_key,
                         verdict="forbidden", reason="Order belongs to another customer.")
            return {"status": "refused", "reason": "forbidden",
                    "message": f"Order {order_id} does not belong to this "
                               "customer. Refund denied (policy Section 7)."}

        order = crm.get_order(order_id)
        decision = policy.evaluate_refund(order)

        # Hard gate: only an APPROVE verdict issues money.
        if decision.verdict != policy.APPROVE:
            audit.record(customer_id=auth_customer_id, order_id=order_id,
                         outcome="refused", idem_key=idem_key,
                         verdict=decision.verdict, amount=order["amount"],
                         currency=order["currency"], reason=decision.reason)
            return {
                "status": "refused",
                "verdict": decision.verdict,
                "reason": decision.reason,
                "policy_refs": decision.policy_refs,
                "message": "Refund NOT issued. " + (
                    "This requires human escalation."
                    if decision.verdict == policy.ESCALATE
                    else "This order is not eligible for a refund."),
            }

        crm.mark_refunded(order_id)
        result = {
            "status": "approved",
            "verdict": decision.verdict,
            "refund_id": "RF-" + uuid.uuid4().hex[:8].upper(),
            "order_id": order_id,
            "amount": order["amount"],
            "currency": order["currency"],
            "reason": decision.reason,
            "policy_refs": decision.policy_refs,
            "message": f"Refund of {order['amount']} {order['currency']} issued.",
        }
        audit.remember(idem_key, result)
        audit.record(customer_id=auth_customer_id, order_id=order_id,
                     outcome="issued", idem_key=idem_key, verdict=decision.verdict,
                     refund_id=result["refund_id"], amount=order["amount"],
                     currency=order["currency"], reason=decision.reason)
        return result

    if name == "escalate_to_human":
        order_id = tool_input.get("order_id", "")
        return {
            "status": "escalated",
            "ticket_id": "ESC-" + uuid.uuid4().hex[:8].upper(),
            "order_id": order_id,
            "reason": tool_input.get("reason", ""),
            "message": "Escalation ticket created. A supervisor will follow up "
                       "within one business day.",
        }

    return {"error": "unknown_tool", "message": f"No such tool: {name}"}
