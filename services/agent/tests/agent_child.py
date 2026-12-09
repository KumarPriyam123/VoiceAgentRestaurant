"""Child process for the kill test (``test_restart.py``): one full turn, then a
second turn that adds to the cart and hangs in the model call until the parent
kills this process. Not a test module; run as ``python agent_child.py``.

argv: database url, thread id, first dish id, second dish id.
"""

from __future__ import annotations

import asyncio
import sys
import threading

from agent_testkit import stack

from orderbol_agent.llm import FakeLLM, FakeRequest, LLMResponse, call, say


def _hang(request: FakeRequest) -> LLMResponse:
    sys.stdout.write("ADDED\n")
    sys.stdout.flush()
    threading.Event().wait()  # until the parent kills the process
    raise AssertionError("unreachable")


async def main(dsn: str, thread_id: str, first: str, second: str) -> None:
    fake = FakeLLM()
    fake.add("router", say("order"), say("order"))
    fake.add(
        "order",
        call("add_to_cart", item_id=first, qty=1),
        say("One paneer tikka added."),
        call("add_to_cart", item_id=second, qty=2),
        _hang,
    )
    async with stack(dsn, fake) as agent:
        await agent.run(thread_id, "ek paneer tikka", channel="dine_in", table_number=7)
        sys.stdout.write("TURN1\n")
        sys.stdout.flush()
        await agent.run(thread_id, "aur do sweet lassi")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:5]), loop_factory=asyncio.SelectorEventLoop)
