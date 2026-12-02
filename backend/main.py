"""FastAPI server: chat, traces, policy, and health endpoints."""

from __future__ import annotations

import os
from pathlib import Path

# Load .env before importing modules that read env vars at import time.
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent.parent / ".env", override=True)
except ImportError:
    pass

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

import audit
import policy
import trace as tracing
from agent import agent
from db import crm

FRONTEND = Path(__file__).parent.parent / "frontend" / "index.html"

app = FastAPI(title="Customerly Refund Agent")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


class ChatRequest(BaseModel):
    session_id: str
    customer_id: str
    message: str


class ResetRequest(BaseModel):
    session_id: str


@app.get("/")
def index():
    return FileResponse(FRONTEND)


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "provider": agent.client.provider,
        "reference_today": str(policy.now()),
        "fault_injection": os.environ.get("REFUND_AGENT_FAULT_INJECT") == "1",
    }


@app.get("/api/customers")
def customers():
    out = []
    for c in crm.customers.values():
        out.append({
            "customer_id": c["customer_id"],
            "name": c["name"],
            "email": c["email"],
            "tier": c["tier"],
            "orders": [
                {"order_id": o["order_id"], "item_name": o["item_name"],
                 "amount": o["amount"], "status": o["status"]}
                for o in c["orders"]
            ],
        })
    return {"customers": out}


@app.get("/api/policy")
def get_policy():
    return {"policy": policy.policy_text()}


@app.post("/api/chat")
def chat(req: ChatRequest):
    if not crm.get_customer(req.customer_id):
        raise HTTPException(404, "Unknown customer")
    return agent.handle(req.session_id, req.customer_id, req.message)


@app.post("/api/reset")
def reset(req: ResetRequest):
    agent.reset(req.session_id)
    return {"ok": True}


@app.post("/api/reset-all")
def reset_all():
    """Restore the demo to its initial state: dataset, sessions, traces, audit."""
    crm.load()
    agent.reset_all()
    tracing.reset()
    audit.reset()
    return {"ok": True}


@app.get("/api/traces")
def traces():
    return {"traces": tracing.recent_traces()}


@app.get("/api/audit")
def audit_log():
    """Append-only log of every refund attempt (issued / replayed / refused)."""
    return {"audit": audit.recent()}


@app.get("/api/traces/{trace_id}")
def one_trace(trace_id: str):
    t = tracing.get_trace(trace_id)
    if not t:
        raise HTTPException(404, "Trace not found")
    return t
