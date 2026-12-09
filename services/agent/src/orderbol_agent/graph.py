"""The conversation graph: one run per guest turn, state checkpointed per thread.

Who decides what:
- Models choose dishes (order_agent) and answer questions (menu_qa) with a fixed,
  allowlisted tool set. They never see cart ids, versions or tokens.
- Code asks for the read-back (``confirm``), reads the guest's answer with rules
  first (``confirm_gate``), and places the order (``place``). ``place`` has one
  way in: ``confirm_gate`` with a "yes" to the latest read-back, whose cart
  version still matches the cart. Any cart change clears the read-back.
- Core prices everything and checks the confirmation token again (I2, I4).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from orderbol_agent import prompts
from orderbol_agent.llm import LLMClient, LLMError, Message, ModelRole, Models, ToolCall, ToolSpec
from orderbol_agent.text import (
    INTENTS,
    MAX_INPUT_CHARS,
    VERDICTS,
    Language,
    Speaker,
    detect_language,
    gate_by_rules,
    inr,
    mentions_allergy,
    parse_label,
    route_by_rules,
    split_sentences,
    template,
)
from orderbol_agent.tools import (
    ALLERGEN_POLICY_URI,
    CART_TOOLS,
    CODE_OWNED_ARGS,
    FINISH_ORDER,
    LOCAL_SPECS,
    MENU_URI,
    ORDER_TOOLS,
    QA_TOOLS,
    READ_MENU,
    ToolResult,
    Tools,
)

log = logging.getLogger(__name__)

Stage = Literal["ordering", "confirming", "placed", "handoff"]
MAX_TOOL_STEPS = 6
IDEMPOTENCY_NAMESPACE = uuid.UUID("6f1d7a52-3c0e-4f43-9d55-8a1f0b4e2c11")
RETRY_PLACE = frozenset({"VERSION_CONFLICT", "PRICE_CHANGED", "INVALID_TOKEN"})


def add_or_reset(old: list[str] | None, new: list[str] | None) -> list[str]:
    """Reply sentences of the current turn: ``None`` starts a new turn."""
    if new is None:
        return []
    return [*(old or []), *new]


HEARD = "heard"


def merge_messages(
    old: list[dict[str, str]] | None, new: list[dict[str, str]] | None
) -> list[dict[str, str]]:
    """Append messages; ``{"op": "heard", "content": ...}`` instead cuts the last
    assistant message to what the guest actually heard (voice barge-in)."""
    out = list(old or [])
    for message in new or []:
        if message.get("op") != HEARD:
            out.append(message)
            continue
        for i in range(len(out) - 1, -1, -1):
            if out[i].get("role") == "assistant":
                out[i] = {"role": "assistant", "content": message["content"], "interrupted": "1"}
                break
    return out


class ChatState(TypedDict, total=False):
    messages: Annotated[list[dict[str, str]], merge_messages]
    pending: str
    turn: dict[str, Any]
    channel: str
    table_number: int | None
    language: Language
    stage: Stage
    cart_id: str | None
    cart_version: int | None
    cart: dict[str, Any] | None
    readback: dict[str, Any] | None
    order: dict[str, Any] | None
    intent: str | None
    gate: str | None
    handoff_reason: str | None
    finish: bool
    reconfirm: bool
    cart_changed: bool
    reply: Annotated[list[str], add_or_reset]


@dataclass
class TurnContext:
    thread_id: str
    tools: Tools
    llm: LLMClient
    models: Models
    history_messages: int = 16


Node = Runtime[TurnContext]


# ---------- helpers ----------


def _emit(event: dict[str, Any]) -> None:
    get_stream_writer()(event)


def _say(sentences: Sequence[str]) -> list[str]:
    for sentence in sentences:
        for part in split_sentences(sentence):
            _emit({"type": "text", "text": part})
    return list(sentences)


def _lang(state: ChatState) -> Language:
    return state.get("language") or "en"


def _last_user(state: ChatState) -> str:
    return state.get("pending") or ""


def cart_summary(cart: dict[str, Any] | None) -> str:
    if not cart or not cart.get("lines"):
        return "(empty)"
    rows = []
    for line in cart["lines"]:
        options = ", ".join(o["name_en"] for o in line.get("options", []))
        row = f"- line_id {line['id']}: {line['qty']} x {line['name_en']}"
        if options:
            row += f" ({options})"
        if not line.get("available", True):
            row += " [SOLD OUT]"
        rows.append(row)
    rows.append(f"Total {inr(cart['totals']['total_paise'])}")
    return "\n".join(rows)


def history(state: ChatState, keep: int) -> list[Message]:
    messages: list[Message] = [dict(m) for m in state.get("messages", [])[-keep:]]
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    return messages


async def classify[T: str](
    ctx: TurnContext, purpose: str, system: str, text: str, labels: tuple[T, ...], default: T
) -> T:
    try:
        resp = await ctx.llm.generate(
            role=ctx.models.small,
            purpose=purpose,
            system=system,
            messages=[{"role": "user", "content": text}],
        )
    except LLMError:
        log.warning("classifier failed", extra={"purpose": purpose})
        return default
    _usage(purpose, ctx.models.small, resp.usage.input_tokens, resp.usage.output_tokens)
    return parse_label(resp.text, labels, default)


def _usage(purpose: str, role: ModelRole, input_tokens: int, output_tokens: int) -> None:
    _emit(
        {
            "type": "llm",
            "purpose": purpose,
            "model": role.model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
    )


@dataclass
class LoopResult:
    sentences: list[str]
    stuck: bool
    unsafe: bool


async def tool_loop(
    ctx: TurnContext,
    *,
    purpose: str,
    system: str,
    messages: list[Message],
    tools: list[ToolSpec],
    execute: Callable[[ToolCall], Awaitable[ToolResult]],
    language: Language,
) -> LoopResult:
    """Run the large model with tools until it answers in plain text.

    A tool the model was not given is refused without being called, whatever the
    model asks for: a model cannot gain tools from what it reads (I9).
    """
    speaker = Speaker(lambda s: _emit({"type": "text", "text": s}), language)
    try:
        return await _tool_steps(ctx, speaker, purpose, system, messages, tools, execute)
    finally:
        if speaker.guarded:
            _emit({"type": "guard", "kind": "allergen_claim", "count": speaker.guarded})


async def _tool_steps(
    ctx: TurnContext,
    speaker: Speaker,
    purpose: str,
    system: str,
    messages: list[Message],
    tools: list[ToolSpec],
    execute: Callable[[ToolCall], Awaitable[ToolResult]],
) -> LoopResult:
    allowed = {t.name for t in tools}
    msgs = list(messages)
    for _ in range(MAX_TOOL_STEPS):
        try:
            resp = await ctx.llm.generate(
                role=ctx.models.large,
                purpose=purpose,
                system=system,
                messages=msgs,
                tools=tools,
                on_text=speaker.feed,
            )
        except LLMError:
            log.warning("model failed", extra={"purpose": purpose})
            speaker.flush()
            return LoopResult(speaker.sentences, stuck=True, unsafe=speaker.unsafe)
        speaker.flush()
        _usage(purpose, ctx.models.large, resp.usage.input_tokens, resp.usage.output_tokens)
        if not resp.tool_calls:
            return LoopResult(speaker.sentences, stuck=False, unsafe=speaker.unsafe)
        msgs.append(
            {
                "role": "assistant",
                "content": resp.text,
                "tool_calls": [
                    {"id": c.id, "name": c.name, "arguments": c.arguments} for c in resp.tool_calls
                ],
                "opaque": resp.opaque,
                "provider": ctx.llm.provider,
            }
        )
        for c in resp.tool_calls:
            if c.name in allowed:
                result = await execute(c)
            else:
                result = ToolResult(
                    False, {"code": "UNKNOWN_TOOL", "message": f"There is no tool {c.name!r}."}
                )
            _emit(
                {
                    "type": "tool",
                    "name": c.name,
                    "by": "model",
                    "ok": result.ok,
                    "code": result.code,
                }
            )
            msgs.append(
                {
                    "role": "tool",
                    "tool_call_id": c.id,
                    "name": c.name,
                    "content": result.text(),
                    "is_error": not result.ok,
                }
            )
    return LoopResult(speaker.sentences, stuck=True, unsafe=speaker.unsafe)


async def _code_call(ctx: TurnContext, name: str, args: dict[str, Any]) -> ToolResult:
    result = await ctx.tools.call(name, args)
    _emit({"type": "tool", "name": name, "by": "code", "ok": result.ok, "code": result.code})
    return result


class CartSession:
    """The cart as one node sees it; tracks whether the node changed it."""

    def __init__(self, state: ChatState) -> None:
        self.cart_id = state.get("cart_id")
        self.version = state.get("cart_version")
        self.cart = state.get("cart")
        self.changed = False
        self.finish = False

    def update(self, cart: dict[str, Any]) -> None:
        if cart.get("id") != self.cart_id or cart.get("version") != self.version:
            self.changed = True
        self.cart_id = cart["id"]
        self.version = cart["version"]
        self.cart = cart


# ---------- nodes ----------


async def ingest(state: ChatState, runtime: Node) -> dict[str, Any]:
    ctx = runtime.context
    text = (state.get("pending") or "").strip()[:MAX_INPUT_CHARS]
    turn = state.get("turn") or {}
    update: dict[str, Any] = {
        "pending": text,
        "messages": [{"role": "user", "content": text}],
        "language": detect_language(text, _lang(state)),
        "reply": None,
        "intent": None,
        "gate": None,
        "handoff_reason": None,
        "finish": False,
        "reconfirm": False,
        "cart_changed": False,
    }
    if not state.get("channel"):
        update["channel"] = turn.get("channel") or "takeaway"
        update["table_number"] = turn.get("table_number")
    version = state.get("cart_version")
    if state.get("cart_id"):
        # Core is the truth: a crash mid-turn may have changed the cart after the
        # last checkpoint, so every turn starts from the cart as core has it.
        seen = await _code_call(ctx, "view_cart", {"cart_id": state["cart_id"]})
        if seen.ok and seen.data.get("status") == "open":
            version = seen.data["version"]
            update.update(cart=seen.data, cart_version=version)
        elif seen.ok or seen.code == "CART_NOT_FOUND":
            # Ordered, closed or gone: the next dish starts a new cart.
            version = None
            update.update(cart_id=None, cart_version=None, cart=None)
    readback = state.get("readback")
    if state.get("stage") == "confirming" and (
        readback is None or readback.get("cart_version") != version
    ):
        update.update(stage="ordering", readback=None)
    return update


def after_ingest(state: ChatState) -> str:
    if state.get("stage") == "confirming" and state.get("readback"):
        return "confirm_gate"
    return "router"


async def router(state: ChatState, runtime: Node) -> dict[str, Any]:
    text = _last_user(state)
    intent = route_by_rules(text)
    if intent is None:
        intent = await classify(
            runtime.context, "router", prompts.router_prompt(), text, INTENTS, "order"
        )
    update: dict[str, Any] = {"intent": intent}
    if intent == "handoff":
        update["handoff_reason"] = "guest_asked"
    elif mentions_allergy(text):
        update.update(intent="question", handoff_reason="allergy")
    return update


def after_router(state: ChatState) -> str:
    return {
        "order": "order_agent",
        "checkout": "confirm",
        "question": "menu_qa",
        "handoff": "handoff",
        "smalltalk": "smalltalk",
        "offtopic": "offtopic",
    }.get(state.get("intent") or "order", "order_agent")


async def order_agent(state: ChatState, runtime: Node) -> dict[str, Any]:
    ctx = runtime.context
    cart = CartSession(state)
    specs = await ctx.tools.specs()
    tools = [specs[n] for n in ORDER_TOOLS if n in specs] + [LOCAL_SPECS[FINISH_ORDER]]

    async def execute(c: ToolCall) -> ToolResult:
        if c.name == FINISH_ORDER:
            cart.finish = True
            return ToolResult(
                True, {"status": "The system now reads the order back. Do not repeat it."}
            )
        args = {k: v for k, v in c.arguments.items() if k not in CODE_OWNED_ARGS}
        if c.name in CART_TOOLS:
            if cart.cart_id is None:
                if c.name != "add_to_cart":
                    return ToolResult(
                        False, {"code": "EMPTY_CART", "message": "The cart is empty."}
                    )
                body: dict[str, Any] = {"channel": state.get("channel") or "takeaway"}
                if state.get("table_number"):
                    body["table_number"] = state["table_number"]
                created = await _code_call(ctx, "create_cart", body)
                if not created.ok:
                    return created
                cart.update(created.data)
            args["cart_id"] = cart.cart_id
            if c.name != "view_cart":
                args["expected_version"] = cart.version
        result = await ctx.tools.call(c.name, args)
        if c.name in CART_TOOLS:
            if result.ok:
                cart.update(result.data)
            elif isinstance(result.data.get("cart"), dict):
                cart.update(result.data["cart"])
        return result

    loop = await tool_loop(
        ctx,
        purpose="order",
        system=prompts.order_prompt(_lang(state), cart_summary(cart.cart)),
        messages=history(state, ctx.history_messages),
        tools=tools,
        execute=execute,
        language=_lang(state),
    )
    update: dict[str, Any] = {
        "cart_id": cart.cart_id,
        "cart_version": cart.version,
        "cart": cart.cart,
        "finish": cart.finish,
        "cart_changed": cart.changed,
        "reply": loop.sentences,
    }
    if cart.changed and state.get("stage") in ("placed", "handoff", None):
        update["stage"] = "ordering"
    if loop.stuck:
        update["handoff_reason"] = "agent_stuck"
    elif loop.unsafe:
        update["handoff_reason"] = "allergy"
    return update


def after_order(state: ChatState) -> str:
    if state.get("handoff_reason"):
        return "handoff"
    if state.get("finish") or (state.get("reconfirm") and state.get("cart_changed")):
        return "confirm"
    return "respond"


async def menu_qa(state: ChatState, runtime: Node) -> dict[str, Any]:
    ctx = runtime.context
    specs = await ctx.tools.specs()
    tools = [specs[n] for n in QA_TOOLS if n in specs] + [LOCAL_SPECS[READ_MENU]]
    try:
        policy = await ctx.tools.read(ALLERGEN_POLICY_URI)
    except Exception:
        policy = prompts.FALLBACK_POLICY

    async def execute(c: ToolCall) -> ToolResult:
        if c.name == READ_MENU:
            try:
                return ToolResult(True, {"menu": json.loads(await ctx.tools.read(MENU_URI))})
            except Exception:
                return ToolResult(
                    False, {"code": "TOOL_UNAVAILABLE", "message": "menu unavailable"}
                )
        args = {k: v for k, v in c.arguments.items() if k not in CODE_OWNED_ARGS}
        return await ctx.tools.call(c.name, args)

    loop = await tool_loop(
        ctx,
        purpose="qa",
        system=prompts.qa_prompt(_lang(state), policy, cart_summary(state.get("cart"))),
        messages=history(state, ctx.history_messages),
        tools=tools,
        execute=execute,
        language=_lang(state),
    )
    update: dict[str, Any] = {"reply": loop.sentences}
    if loop.stuck:
        update["handoff_reason"] = "agent_stuck"
    elif loop.unsafe and not state.get("handoff_reason"):
        update["handoff_reason"] = "allergy"
    return update


def after_qa(state: ChatState) -> str:
    return "handoff" if state.get("handoff_reason") else "respond"


async def confirm(state: ChatState, runtime: Node) -> dict[str, Any]:
    """Ask core for the read-back of the cart as core has it now, and say it."""
    ctx = runtime.context
    language = _lang(state)
    cart = state.get("cart")
    if not state.get("cart_id") or not cart or not cart.get("lines"):
        return {
            "reply": _say([template("empty_cart", language)]),
            "stage": "ordering",
            "readback": None,
        }
    update: dict[str, Any] = {"stage": "ordering", "readback": None}
    version = state.get("cart_version")
    for _ in range(2):
        result = await _code_call(
            ctx, "request_confirmation", {"cart_id": state["cart_id"], "expected_version": version}
        )
        if result.ok or result.code != "VERSION_CONFLICT":
            break
        # The cart changed under us: read back the cart as it is now.
        fresh = result.data.get("cart")
        if not isinstance(fresh, dict):
            break
        version = fresh["version"]
        update.update(cart=fresh, cart_version=version)
    if not result.ok:
        if result.code == "ITEM_UNAVAILABLE":
            field = "name_hi" if language == "hi" else "name_en"
            items = result.data.get("details", {}).get("items", [])
            names = ", ".join(str(i.get(field, "")) for i in items if i.get(field))
            update["reply"] = _say([template("sold_out", language, items=names or "a dish")])
        elif result.code == "EMPTY_CART":
            update["reply"] = _say([template("empty_cart", language)])
        else:
            update["handoff_reason"] = "agent_stuck"
        return update
    rb = result.data
    text = rb["text_hi"] if language == "hi" else rb["text_en"]
    _emit(
        {
            "type": "readback",
            "cart_version": rb["cart"]["version"],
            "total_paise": rb["cart"]["totals"]["total_paise"],
        }
    )
    return {
        "reply": _say([text]),
        "stage": "confirming",
        "readback": {
            "token": rb["confirmation_token"],
            "cart_version": rb["cart"]["version"],
            "total_paise": rb["cart"]["totals"]["total_paise"],
            "expires_at": str(rb["expires_at"]),
        },
        "cart": rb["cart"],
        "cart_version": rb["cart"]["version"],
    }


def after_confirm(state: ChatState) -> str:
    return "handoff" if state.get("handoff_reason") else "respond"


async def confirm_gate(state: ChatState, runtime: Node) -> dict[str, Any]:
    """The guest's answer to the read-back. Rules first; a model only for what rules
    cannot read, and a model never overrides a rule's "no" or "change"."""
    text = _last_user(state)
    verdict = gate_by_rules(text)
    if verdict is None:
        verdict = await classify(
            runtime.context, "gate", prompts.gate_prompt(), text, VERDICTS, "other"
        )
    update: dict[str, Any] = {"gate": verdict}
    if verdict != "yes":
        update.update(stage="ordering", readback=None)
    if verdict == "change":
        update["reconfirm"] = True
    elif verdict == "no":
        update["reply"] = _say([template("what_to_change", _lang(state))])
    return update


def after_gate(state: ChatState) -> str:
    verdict = state.get("gate")
    if verdict == "yes":
        # A "yes" places the order only if it answers a read-back of this cart
        # version that the guest heard to the end; otherwise read it back again.
        readback = state.get("readback")
        if (
            readback
            and readback.get("cart_version") == state.get("cart_version")
            and readback.get("heard", True)
        ):
            return "place"
        return "confirm"
    return {"change": "order_agent", "no": "respond"}.get(verdict or "", "router")


async def place(state: ChatState, runtime: Node) -> dict[str, Any]:
    """Place the order the guest just confirmed. Only ``confirm_gate`` leads here."""
    ctx = runtime.context
    language = _lang(state)
    readback = state.get("readback")
    if state.get("gate") != "yes" or not readback:
        raise RuntimeError("place reached without a confirmed read-back")
    key = uuid.uuid5(IDEMPOTENCY_NAMESPACE, f"{ctx.thread_id}:{readback['token']}")
    result = await _code_call(
        ctx,
        "place_order",
        {
            "cart_id": state["cart_id"],
            "cart_version": readback["cart_version"],
            "confirmation_token": readback["token"],
            "idempotency_key": str(key),
        },
    )
    if result.ok:
        order = result.data
        total = order["totals"]["total_paise"]
        _emit(
            {
                "type": "placed",
                "order_number": order["number"],
                "cart_version": readback["cart_version"],
                "total_paise": total,
            }
        )
        return {
            "order": {"id": order["id"], "number": order["number"], "total_paise": total},
            "stage": "placed",
            "readback": None,
            "cart_id": None,
            "cart_version": None,
            "cart": None,
            "reply": _say([template("placed", language, number=order["number"], total=inr(total))]),
        }
    update: dict[str, Any] = {"stage": "ordering", "readback": None}
    if isinstance(result.data.get("cart"), dict):
        fresh = result.data["cart"]
        update.update(cart=fresh, cart_version=fresh["version"])
    if result.code in RETRY_PLACE:
        update["reply"] = _say([template("reread", language)])
    else:
        update["handoff_reason"] = "agent_stuck"
    return update


def after_place(state: ChatState) -> str:
    if state.get("handoff_reason"):
        return "handoff"
    return "respond" if state.get("stage") == "placed" else "confirm"


async def handoff(state: ChatState, runtime: Node) -> dict[str, Any]:
    ctx = runtime.context
    reason = state.get("handoff_reason") or "guest_asked"
    body: dict[str, Any] = {"reason": reason, "channel": state.get("channel") or "takeaway"}
    if state.get("table_number"):
        body["table_number"] = state["table_number"]
    if state.get("cart_id"):
        body["cart_id"] = state["cart_id"]
    staff = await _code_call(ctx, "request_staff", body)
    _emit({"type": "handoff", "reason": reason, "ok": staff.ok})
    language = _lang(state)
    sentences = [template("handoff_allergy" if reason == "allergy" else "handoff", language)]
    if reason == "agent_stuck":
        sentences.insert(0, template("trouble", language))
    return {"reply": _say(sentences), "stage": "handoff"}


async def smalltalk(state: ChatState, runtime: Node) -> dict[str, Any]:
    return {"reply": _say([template("greeting", _lang(state))])}


async def offtopic(state: ChatState, runtime: Node) -> dict[str, Any]:
    return {"reply": _say([template("offtopic", _lang(state))])}


async def respond(state: ChatState, runtime: Node) -> dict[str, Any]:
    sentences = list(state.get("reply") or [])
    update: dict[str, Any] = {}
    if not sentences:
        sentences = _say([template("anything_else", _lang(state))])
        update["reply"] = sentences
    update["messages"] = [{"role": "assistant", "content": " ".join(sentences)}]
    return update


def build_graph() -> StateGraph[ChatState, TurnContext, ChatState, ChatState]:
    g: StateGraph[ChatState, TurnContext, ChatState, ChatState] = StateGraph(
        ChatState, context_schema=TurnContext
    )
    g.add_node("ingest", ingest)
    g.add_node("router", router)
    g.add_node("order_agent", order_agent)
    g.add_node("menu_qa", menu_qa)
    g.add_node("confirm", confirm)
    g.add_node("confirm_gate", confirm_gate)
    g.add_node("place", place)
    g.add_node("handoff", handoff)
    g.add_node("smalltalk", smalltalk)
    g.add_node("offtopic", offtopic)
    g.add_node("respond", respond)
    g.add_edge(START, "ingest")
    g.add_conditional_edges("ingest", after_ingest, ["confirm_gate", "router"])
    g.add_conditional_edges(
        "router",
        after_router,
        ["order_agent", "confirm", "menu_qa", "handoff", "smalltalk", "offtopic"],
    )
    g.add_conditional_edges("order_agent", after_order, ["handoff", "confirm", "respond"])
    g.add_conditional_edges("menu_qa", after_qa, ["handoff", "respond"])
    g.add_conditional_edges("confirm", after_confirm, ["handoff", "respond"])
    g.add_conditional_edges(
        "confirm_gate", after_gate, ["place", "confirm", "order_agent", "respond", "router"]
    )
    g.add_conditional_edges("place", after_place, ["respond", "confirm", "handoff"])
    for name in ("handoff", "smalltalk", "offtopic"):
        g.add_edge(name, "respond")
    g.add_edge("respond", END)
    return g
