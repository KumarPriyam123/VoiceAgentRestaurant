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
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from opentelemetry.trace import SpanKind

from orderbol_agent import prompts
from orderbol_agent.llm import (
    LLMClient,
    LLMError,
    LLMResponse,
    Message,
    ModelRole,
    Models,
    TextSink,
    ToolCall,
)
from orderbol_agent.text import (
    INTENTS,
    MAX_INPUT_CHARS,
    Language,
    Speaker,
    detect_language,
    parse_label,
    route_by_rules,
    split_sentences,
    template,
)
from orderbol_agent.tools import FINISH_ORDER, LOCAL_SPECS, ORDER_TOOLS, QA_TOOLS, READ_MENU
from orderbol_ordering.cart import (
    RETRY_PLACE,
    CartSession,
    ToolCaller,
    place_arguments,
    request_readback,
)
from orderbol_ordering.phone import extract_phone_digits, spoken_digits, wants_whatsapp
from orderbol_ordering.rules import VERDICTS, gate_by_rules, inr, mentions_allergy
from orderbol_ordering.tools import (
    ALLERGEN_POLICY_URI,
    CODE_OWNED_ARGS,
    MENU_URI,
    ToolResult,
    Tools,
    ToolSpec,
)
from pycommon import tracing

log = logging.getLogger(__name__)

Stage = Literal["ordering", "confirming", "placed", "handoff"]
MAX_TOOL_STEPS = 6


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
    phone_hash: str | None
    masked_phone: str | None
    pending_phone: str | None
    # offered: WhatsApp to the number the guest calls from (P15); declined: not again
    phone_stage: Literal["none", "asking", "confirming", "offered", "declined", "saved"]
    phone_heard: bool  # the question about WhatsApp was heard to its end
    reply: Annotated[list[str], add_or_reset]


@dataclass
class TurnContext:
    thread_id: str
    tools: Tools
    llm: LLMClient
    models: Models
    history_messages: int = 16
    # Here and not in the state, which is stored: the guest has not agreed to that yet.
    caller_phone: str | None = field(default=None, repr=False)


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
        resp = await _generate(
            ctx,
            role=ctx.models.small,
            purpose=purpose,
            system=system,
            messages=[{"role": "user", "content": text}],
        )
    except LLMError:
        log.warning("classifier failed", extra={"purpose": purpose})
        return default
    return parse_label(resp.text, labels, default)


async def generate(
    llm: LLMClient,
    *,
    role: ModelRole,
    purpose: str,
    system: str,
    messages: Sequence[Message],
    tools: Sequence[ToolSpec] = (),
    on_text: TextSink | None = None,
) -> LLMResponse:
    """One model call and its span (which model, why, how many tokens; never the words)."""
    with tracing.span(
        f"chat {role.model}",
        {
            "langfuse.observation.type": "generation",
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": llm.provider,
            "gen_ai.request.model": role.model,
            "gen_ai.request.max_tokens": role.max_output_tokens,
            "orderbol.purpose": purpose,
        },
        kind=SpanKind.CLIENT,
    ) as span:
        resp = await llm.generate(
            role=role,
            purpose=purpose,
            system=system,
            messages=messages,
            tools=tools,
            on_text=on_text,
        )
        span.set_attributes(
            {
                "gen_ai.usage.input_tokens": resp.usage.input_tokens,
                "gen_ai.usage.output_tokens": resp.usage.output_tokens,
                "orderbol.tool_calls": len(resp.tool_calls),
            }
        )
    return resp


async def _generate(
    ctx: TurnContext, *, role: ModelRole, purpose: str, **kwargs: Any
) -> LLMResponse:
    """A model call inside a turn, with its usage event: from these the voice service works
    out the call's cost."""
    resp = await generate(ctx.llm, role=role, purpose=purpose, **kwargs)
    _emit(
        {
            "type": "llm",
            "purpose": purpose,
            "model": role.model,
            "input_tokens": resp.usage.input_tokens,
            "output_tokens": resp.usage.output_tokens,
        }
    )
    return resp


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
            resp = await _generate(
                ctx,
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


def _by_code(ctx: TurnContext) -> ToolCaller:
    return lambda name, args: _code_call(ctx, name, args)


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
    if turn.get("phone_hash"):
        update["phone_hash"] = turn["phone_hash"]
        update["phone_stage"] = "saved"
        update["pending_phone"] = None
    elif state.get("phone_stage") == "offered" and gate_by_rules(text) not in ("yes", "no"):
        update["phone_stage"] = "none"  # the guest went on to something else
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
    if state.get("phone_stage") == "offered":
        return "phone_gate"
    if state.get("phone_stage") == "confirming" and state.get("pending_phone"):
        return "phone_gate"
    if state.get("stage") == "confirming" and state.get("readback"):
        return "confirm_gate"
    text = _last_user(state)
    if extract_phone_digits(text) is not None:
        return "phone_capture"
    if wants_whatsapp(text) and state.get("phone_stage") in (None, "none", "declined"):
        return "phone_ask"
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
    cart = CartSession(
        channel=state.get("channel") or "takeaway",
        table_number=state.get("table_number"),
        phone_hash=state.get("phone_hash"),
        cart_id=state.get("cart_id"),
        version=state.get("cart_version"),
        cart=state.get("cart"),
    )
    finish = False
    specs = await ctx.tools.specs()
    tools = [specs[n] for n in ORDER_TOOLS if n in specs] + [LOCAL_SPECS[FINISH_ORDER]]

    async def execute(c: ToolCall) -> ToolResult:
        nonlocal finish
        if c.name == FINISH_ORDER:
            finish = True
            return ToolResult(
                True, {"status": "The system now reads the order back. Do not repeat it."}
            )
        return await cart.run(c.name, c.arguments, call=ctx.tools.call, code_call=_by_code(ctx))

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
        "finish": finish,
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
    cart, cart_id = state.get("cart"), state.get("cart_id")
    if not cart_id or not cart or not cart.get("lines"):
        return {
            "reply": _say([template("empty_cart", language)]),
            "stage": "ordering",
            "readback": None,
        }
    update: dict[str, Any] = {"stage": "ordering", "readback": None}
    asked = await request_readback(cart_id, state.get("cart_version"), call=_by_code(ctx))
    result = asked.result
    if asked.fresh_cart is not None:
        # The cart changed under us: the read-back is of the cart as it is now.
        update.update(cart=asked.fresh_cart, cart_version=asked.fresh_cart["version"])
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
    readback, cart_id = state.get("readback"), state.get("cart_id")
    if state.get("gate") != "yes" or not readback or not cart_id:
        raise RuntimeError("place reached without a confirmed read-back")
    result = await _code_call(
        ctx,
        "place_order",
        place_arguments(ctx.thread_id, cart_id, readback["cart_version"], readback["token"]),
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
        said = [template("placed", language, number=order["number"], total=inr(total))]
        offer: dict[str, Any] = {}
        if ctx.caller_phone and state.get("phone_stage") in (None, "none"):
            said.append(_phone_offer(ctx.caller_phone, language))
            offer = {"phone_stage": "offered", "phone_heard": True}
        return {
            "order": {"id": order["id"], "number": order["number"], "total_paise": total},
            "stage": "placed",
            "readback": None,
            "cart_id": None,
            "cart_version": None,
            "cart": None,
            "reply": _say(said),
            **offer,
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


def _phone_offer(caller: str, language: Language) -> str:
    return template("phone_offer", language, digits=" ".join(caller[-4:]))


async def phone_ask(state: ChatState, runtime: Node) -> dict[str, Any]:
    """Ask for a 10-digit WhatsApp number (P09, I7), or offer the one that is calling."""
    caller = runtime.context.caller_phone
    if caller:
        return {
            "phone_stage": "offered",
            "phone_heard": True,
            "reply": _say([_phone_offer(caller, _lang(state))]),
        }
    return {
        "phone_stage": "asking",
        "reply": _say([template("phone_ask", _lang(state))]),
    }


async def phone_capture(state: ChatState, runtime: Node) -> dict[str, Any]:
    """Extract spoken/typed digits and read them back for explicit confirmation (P09)."""
    digits = extract_phone_digits(_last_user(state))
    if digits is None:
        return {
            "phone_stage": "asking",
            "reply": _say([template("phone_ask", _lang(state))]),
        }
    return {
        "pending_phone": digits,
        "phone_stage": "confirming",
        "phone_heard": True,
        "reply": _say([template("phone_readback", _lang(state), digits=spoken_digits(digits))]),
    }


async def phone_gate(state: ChatState, runtime: Node) -> dict[str, Any]:
    """Judge the guest's answer to the digit read-back; save only after a clear yes."""
    ctx = runtime.context
    language = _lang(state)
    text = _last_user(state)
    offered = state.get("phone_stage") == "offered"
    pending = ctx.caller_phone if offered else state.get("pending_phone")
    if not pending:
        return {"phone_stage": "none", "reply": _say([template("phone_ask", language)])}

    # If the guest corrected the number by speaking a new 10-digit number, read it back.
    replacement = extract_phone_digits(text)
    if replacement is not None and replacement != pending:
        return {
            "pending_phone": replacement,
            "phone_stage": "confirming",
            "phone_heard": True,
            "reply": _say(
                [template("phone_readback", language, digits=spoken_digits(replacement))]
            ),
        }

    verdict = gate_by_rules(text)
    if verdict == "yes" and state.get("phone_heard", True):
        args: dict[str, Any] = {"phone": pending, "whatsapp_consent": True}
        order = state.get("order")
        if isinstance(order, dict) and order.get("id"):
            args["order_id"] = order["id"]
        elif state.get("cart_id"):
            args["cart_id"] = state["cart_id"]
        result = await _code_call(ctx, "save_whatsapp_contact", args)
        if result.ok:
            _emit({"type": "contact_saved", "masked_phone": result.data.get("masked_phone")})
            return {
                "phone_hash": result.data.get("phone_hash"),
                "masked_phone": result.data.get("masked_phone"),
                "pending_phone": None,
                "phone_stage": "saved",
                "reply": _say([template("phone_saved", language)]),
            }
        return {
            "pending_phone": None,
            "phone_stage": "none",
            "reply": _say([template("trouble", language)]),
        }

    if verdict in ("no", "change"):
        return {
            "pending_phone": None,
            "phone_stage": "declined" if offered else "none",
            "reply": _say([template("phone_cancelled", language)]),
        }

    # Unclear, or a yes to a question that was not heard to its end: ask once more.
    question = (
        _phone_offer(pending, language)
        if offered
        else template("phone_readback", language, digits=spoken_digits(pending))
    )
    return {"phone_heard": True, "reply": _say([question])}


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
    g.add_node("phone_ask", phone_ask)
    g.add_node("phone_capture", phone_capture)
    g.add_node("phone_gate", phone_gate)
    g.add_node("respond", respond)
    g.add_edge(START, "ingest")
    g.add_conditional_edges(
        "ingest",
        after_ingest,
        ["phone_gate", "confirm_gate", "phone_capture", "phone_ask", "router"],
    )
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
    for name in ("handoff", "smalltalk", "offtopic", "phone_ask", "phone_capture", "phone_gate"):
        g.add_edge(name, "respond")
    g.add_edge("respond", END)
    return g
