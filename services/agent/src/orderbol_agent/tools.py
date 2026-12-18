"""Which tools each of the agent's models may call, and the two tools that live in
the graph itself. The MCP client and its specs are in ``orderbol_ordering.tools``.
"""

from __future__ import annotations

from orderbol_ordering.tools import ToolSpec

FINISH_ORDER = "finish_order"
READ_MENU = "read_menu"

# Tools a model may call, by node. Everything else is called by code or not at all.
ORDER_TOOLS = (
    "search_menu",
    "resolve_dish",
    "get_item",
    "add_to_cart",
    "update_cart_line",
    "remove_from_cart",
    "view_cart",
)
QA_TOOLS = ("search_menu", "resolve_dish", "get_item")

LOCAL_SPECS = {
    FINISH_ORDER: ToolSpec(
        FINISH_ORDER,
        "The guest has finished choosing. Call this when they say that is all, or ask to "
        "place or confirm the order. The system then reads the order back and asks the "
        "guest to confirm; you cannot place orders.",
        {"type": "object", "properties": {}, "additionalProperties": False},
    ),
    READ_MENU: ToolSpec(
        READ_MENU,
        "The whole current menu as JSON (categories, dishes, prices, options, listed "
        "allergens). Use search_menu for one dish; use this for questions about the menu "
        "as a whole.",
        {"type": "object", "properties": {}, "additionalProperties": False},
    ),
}
