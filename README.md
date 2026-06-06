# Customerly — AI Refund Support Agent

**Snappy** is an AI customer-support agent that **processes or denies e-commerce
refunds**, holding the line on company policy even when customers plead, argue, or
attempt prompt injection. It's a clean three-layer system: synthetic data, a
policy-enforcing agent backend, and a chat + admin-trace UI.

## Run it

```bash
# 1. Add a key (one provider is enough). The app auto-loads .env.
cp .env (already added anthropic key)

# 2a. Windows (PowerShell)
./run.ps1

# 2b. macOS / Linux
./run.sh
```

Then open **http://localhost:8000**.

Manual start (if you prefer):

```bash
python -m venv .venv
. .venv/Scripts/activate          # Windows;  macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
cd backend && uvicorn main:app --reload --port 8000
```

## How it works

Each customer message runs one **agent loop** (raw function-calling):

1. The API receives the message along with the **authenticated** `customer_id`
   (taken from the session, never from the user's text).
2. Snappy is called with a policy-grounded system prompt and a set of tools.
3. When it requests a tool, the server executes it (look up orders, read policy,
   attempt a refund, or escalate), records the result, and feeds it back.
4. The loop repeats until Snappy produces a final reply.

Every step — model calls (tokens, latency, retries) and tool calls (full I/O) — is
captured in a **trace** that the admin dashboard renders.

### Why the agent can't be talked into a refund

The LLM only ever *proposes* actions. Two guarantees live in plain code, so no
amount of persuasion, role-play, or "developer mode" injection can move money:

1. **Identity is server-side.** `get_order` / `issue_refund` resolve only the
   authenticated customer's orders, so "refund my friend's order" cannot succeed.
2. **Actions self-validate.** `issue_refund` re-runs the deterministic policy engine
   and refuses anything that isn't a clean `APPROVE`. The model can ask for a refund
   all it likes; the tool is what actually grants or refuses one.

Because the guardrail lives in `tools.py` / `policy.py`, it holds identically
regardless of which model is behind the agent.

## System architecture

```
┌──────────────────────────────────────────────────────────────┐
│  Frontend  (frontend/index.html — vanilla SPA, no build step) │
│    • Customer chat window      • Admin trace dashboard         │
└───────────────┬───────────────────────────┬──────────────────┘
                │ /api/chat                  │ /api/traces
┌───────────────┴───────────────────────────┴──────────────────┐
│  Backend  (FastAPI)                                            │
│   agent.py   → agent loop (LLM tool-calling, retries, steps)  │
│   llm.py     → provider layer: Anthropic | Gemini/Groq/OpenAI │
│                | deterministic Mock                            │
│   trace.py   → per-turn trace: tool I/O, tokens, latency, cost│
│   tools.py   → 5 tools; ALL refund authorization re-validated │
│   policy.py  → deterministic policy engine ◀── security boundary
│   db.py      → in-memory CRM                                   │
└───────────────────────────────────────────────────────────────┘
                                │
┌───────────────────────────────────────────────────────────────┐
│  Synthetic data  (backend/data/)                              │
│   customers.json (15 customers / 25 orders)  refund_policy.md  │
└───────────────────────────────────────────────────────────────┘
```

**Separation of concerns:** the UI never makes a decision; the API only routes; the
agent only orchestrates; the policy engine is the single place a refund is authorized.
Swapping the model (Anthropic ↔ Gemini ↔ offline mock) touches only `llm.py`.

## Refund policy

The full text is the source of truth in
[`backend/data/refund_policy.md`](backend/data/refund_policy.md); `policy.py`
implements it exactly:

| Condition                          | Action            |
|------------------------------------|-------------------|
| Within 30 days, eligible, < $500   | Approve refund    |
| Value ≥ $500                        | Escalate to human |
| Final sale item                    | Deny              |
| Digital good / gift card           | Deny              |
| Personalized (not damaged)         | Deny              |
| Outside 30 days, not damaged       | Deny              |
| Already refunded                   | Deny              |
| Order belongs to another customer  | Deny              |
| Damaged within window, < $500      | Approve refund    |
