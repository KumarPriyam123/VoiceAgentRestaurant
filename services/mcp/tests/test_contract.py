"""What hosts see: the tool list is a reviewed snapshot, and its shapes match core.

Changing a tool's name, description, schema or annotations fails this test until
the snapshot is regenerated on purpose:

    UPDATE_SNAPSHOTS=1 uv run pytest services/mcp/tests/test_contract.py

and the diff of ``snapshots/tool_list.json`` is reviewed with the change.
"""

import json
import os
import typing
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from pydantic import BaseModel

from orderbol_core.api import models as core_models
from orderbol_core.schema import LINE_QTY_MAX
from orderbol_core.seed import ALLERGENS
from orderbol_mcp import models, server
from orderbol_mcp.core_client import CoreClient

SNAPSHOT = Path(__file__).parent / "snapshots" / "tool_list.json"

EXPECTED_TOOLS = [
    "search_menu",
    "resolve_dish",
    "get_item",
    "create_cart",
    "add_to_cart",
    "update_cart_line",
    "remove_from_cart",
    "view_cart",
    "request_confirmation",
    "place_order",
    "order_status",
    "request_staff",
    "save_whatsapp_contact",
]


async def _listing() -> dict[str, Any]:
    # No core needed to list: listing never calls a tool.
    srv = server.build_server(CoreClient("http://127.0.0.1:1", "x" * 32))
    async with Client(srv, raise_exceptions=True) as client:
        tools = (await client.list_tools()).tools
        resources = (await client.list_resources()).resources
        templates = (await client.list_resource_templates()).resource_templates
        instructions = client.instructions
    return {
        "instructions": instructions,
        "tools": [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools],
        "resources": [
            r.model_dump(mode="json", by_alias=True, exclude_none=True) for r in resources
        ],
        "resource_templates": [
            t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in templates
        ],
    }


def _dump(listing: dict[str, Any]) -> str:
    return json.dumps(listing, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


async def test_tool_list_matches_the_reviewed_snapshot() -> None:
    listing = _dump(await _listing())
    if os.environ.get("UPDATE_SNAPSHOTS") == "1":
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_bytes(listing.encode("utf-8"))
    assert SNAPSHOT.exists(), "no snapshot yet: run with UPDATE_SNAPSHOTS=1 and review it"
    assert listing == SNAPSHOT.read_text(encoding="utf-8"), (
        "the tool list changed: if deliberate, regenerate with UPDATE_SNAPSHOTS=1 "
        "and review the diff"
    )


async def test_tool_list_is_complete_and_in_a_fixed_order() -> None:
    first, second = await _listing(), await _listing()
    assert first == second
    assert [t["name"] for t in first["tools"]] == EXPECTED_TOOLS
    for tool in first["tools"]:
        assert tool["description"].strip(), tool["name"]
        assert "outputSchema" in tool, tool["name"]
        notes = tool["annotations"]
        assert notes["openWorldHint"] is False
    by_name = {t["name"]: t for t in first["tools"]}
    for read_only in ("search_menu", "resolve_dish", "get_item", "view_cart", "order_status"):
        assert by_name[read_only]["annotations"]["readOnlyHint"] is True
    place = by_name["place_order"]
    assert place["annotations"]["destructiveHint"] is True  # hosts should ask first
    assert set(place["inputSchema"]["required"]) == {
        "cart_id",
        "cart_version",
        "confirmation_token",
        "idempotency_key",
    }
    assert {r["uri"] for r in first["resources"]} == {server.MENU_URI, server.ALLERGEN_POLICY_URI}


# ---------- shapes match core's API ----------

PAIRS: list[tuple[type[BaseModel], type[BaseModel]]] = [
    (models.Option, core_models.OptionOut),
    (models.OptionGroup, core_models.OptionGroupOut),
    (models.MenuItem, core_models.MenuItemOut),
    (models.Reason, core_models.ReasonOut),
    (models.Constraint, core_models.ConstraintOut),
    (models.AppliedFilters, core_models.FiltersOut),
    (models.SearchHit, core_models.SearchHitOut),
    (models.SearchResult, core_models.SearchOut),
    (models.Resolution, core_models.ResolveOut),
    (models.LineOption, core_models.LineOptionOut),
    (models.CartLine, core_models.CartLineOut),
    (models.Totals, core_models.TotalsOut),
    (models.Cart, core_models.CartOut),
    (models.Readback, core_models.ReadbackOut),
    (models.OrderLine, core_models.OrderLineOut),
    (models.Order, core_models.OrderOut),
    (models.StaffRequest, core_models.StaffRequestOut),
    (models.Contact, core_models.ContactOut),
]


@pytest.mark.parametrize(("mine", "core"), PAIRS, ids=[m.__name__ for m, _ in PAIRS])
def test_output_models_have_core_fields(mine: type[BaseModel], core: type[BaseModel]) -> None:
    assert list(mine.model_fields) == list(core.model_fields)
    for name, field in mine.model_fields.items():
        assert field.is_required() == core.model_fields[name].is_required(), name


def test_input_vocabularies_match_core() -> None:
    assert set(typing.get_args(server.Allergen)) == set(ALLERGENS)
    assert set(typing.get_args(server.Allergen)) == set(typing.get_args(core_models.Allergen))
    field = typing.get_args(server.Qty)[1]
    assert next(m.le for m in field.metadata if hasattr(m, "le")) == LINE_QTY_MAX
