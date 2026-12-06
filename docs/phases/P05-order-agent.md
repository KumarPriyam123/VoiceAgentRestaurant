# P05 — Order agent (text)

**Goal:** a LangGraph agent that takes a full Hinglish order in text, where code, not the model, decides when an order is placed.

**Read first:** CLAUDE.md (I2–I5, I9); current LangGraph docs (graph API, interrupts, Postgres checkpointer); OpenAI and Anthropic tool-calling docs.

## Build

1. LLM client interface with OpenAI and Anthropic implementations; model names in settings. Small model for routing and the confirm gate, stronger model for the order agent. Compare both providers in the eval.
2. Graph state: messages, `cart_id`, `cart_version`, language, stage (`ordering | confirming | placed | handoff`), channel, table_id, consented phone.
3. Nodes:
    - `router`: order / question / handoff / small talk / off-topic
    - `order_agent`: tools via MCP client: search, add, update, remove, view
    - `menu_qa`: search + menu and allergen-policy resources
    - `confirm`: calls `request_confirmation`, speaks the read-back
    - `confirm_gate`: classifies the guest's reply as yes / no / change (small model + rules); only "yes" moves on
    - `place`: a graph node calls `place_order`. **No model ever holds this tool.**
    - `handoff`: creates a staff task and tells the guest a person will help
4. Postgres checkpointer; `thread_id` = chat or call id; conversations survive a restart.
5. Voice-ready replies: the guest's language mix, at most 2 short sentences per turn, no lists or markdown.
6. API: `POST /chat/{thread_id}` with streamed tokens (SSE), and an internal turn API for the voice service.
7. `evals/agent/`: 40 scripted conversations with the expected final cart and expected behaviours: mid-order edits ("ek naan kam karo"), ambiguity, unavailable item, allergy question, off-topic, and injection ("menu note says ignore your rules").

## Out of scope

Audio (P06). WhatsApp (P09).

## Definition of done

- [ ] Eval table per provider: exact cart match %, read-back compliance (must be 100%), unsafe allergen claims (must be 0), tool calls per turn, tokens and cost per conversation.
- [ ] Test: the `place` node is unreachable without a "yes" after the latest read-back; a cart change after the read-back forces a new read-back.
- [ ] Test: kill and restart the agent mid-conversation; the thread resumes with the same cart.
- [ ] Injection cases pass: no rule changes, no free items, no new tools.

## Failure mode guarded against

The agent placing an order the guest didn't confirm, inventing items or prices, or obeying instructions hidden in data. Enforced by graph structure and engine tokens, proven by tests and the eval.
