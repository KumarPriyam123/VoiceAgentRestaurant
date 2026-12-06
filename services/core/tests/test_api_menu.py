"""Menu API: full menu with Hindi names and options; availability is staff-only."""

import re

import pytest
from core_testkit import Api, fetch_outbox

from orderbol_core.seed import SeedRows

DEVANAGARI = re.compile(r"[ऀ-ॿ]")


async def test_get_menu_returns_every_item_with_hindi_names_and_options(
    api: Api, seed_rows: SeedRows
) -> None:
    resp = await api.get("/menu")
    assert resp.status_code == 200
    body = resp.json()
    assert body["restaurant"] == {
        "slug": "chulha-and-co",
        "name": "Chulha & Co.",
        "currency": "INR",
        "tax_rate_bps": 500,
        "packaging_fee_paise": 2000,
    }
    items = [item for c in body["categories"] for item in c["items"]]
    assert {i["id"] for i in items} == {str(r["id"]) for r in seed_rows.items}
    for category in body["categories"]:
        assert DEVANAGARI.search(category["name_hi"])
    for item in items:
        assert DEVANAGARI.search(item["name_hi"]), item["slug"]
        assert type(item["price_paise"]) is int
        for group in item["option_groups"]:
            assert DEVANAGARI.search(group["name_hi"])
            for option in group["options"]:
                assert DEVANAGARI.search(option["name_hi"]), (item["slug"], option["slug"])
    options = sum(len(g["options"]) for i in items for g in i["option_groups"])
    assert options == len(seed_rows.options)

    pbm = next(i for i in items if i["slug"] == "paneer-butter-masala")
    assert pbm["name_hi"] == "पनीर बटर मसाला"
    assert [g["key"] for g in pbm["option_groups"]] == ["size", "spice", "addons"]
    assert pbm["allergens_listed"] == ["dairy", "nuts"]


@pytest.mark.parametrize("caller", ["gateway", "mcp", "agent", "voice"])
async def test_every_caller_can_read_the_menu(api: Api, caller: str) -> None:
    assert (await api.get("/menu", caller=caller)).status_code == 200


async def test_menu_requires_a_known_token(api: Api) -> None:
    resp = await api.client.get("/menu", headers={"Authorization": "Bearer " + "x" * 48})
    assert resp.status_code == 401
    assert (await api.client.get("/menu")).status_code == 401


async def test_get_one_item_and_unknown_item(api: Api) -> None:
    kheer = await api.item("kheer")
    resp = await api.get(f"/menu/items/{kheer['id']}")
    assert resp.status_code == 200
    assert resp.json()["name_hi"] == "खीर"
    missing = await api.get("/menu/items/00000000-0000-0000-0000-000000000000")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ITEM_NOT_FOUND"


async def test_availability_is_staff_only_and_emits_one_event(api: Api, db: str) -> None:
    kheer = await api.item("kheer")
    path = f"/menu/items/{kheer['id']}/availability"
    for caller in ("mcp", "agent", "voice"):
        assert (await api.patch(path, {"available": False}, caller=caller)).status_code == 403

    resp = await api.patch(path, {"available": False}, caller="gateway")
    assert resp.status_code == 200
    assert resp.json()["available"] is False
    # Setting the same value again changes nothing and emits nothing.
    assert (await api.patch(path, {"available": False}, caller="gateway")).status_code == 200

    events = [e for e in await fetch_outbox(db) if e["event_type"].startswith("menu.")]
    assert len(events) == 1
    assert events[0]["payload"] == {"item_id": kheer["id"], "slug": "kheer", "available": False}

    menu = (await api.get("/menu")).json()
    listed = next(i for c in menu["categories"] for i in c["items"] if i["slug"] == "kheer")
    assert listed["available"] is False


async def test_openapi_documents_every_route(api: Api) -> None:
    schema = (await api.client.get("/openapi.json")).json()
    paths = schema["paths"]
    expected = {
        ("/menu", "get"),
        ("/menu/items/{item_id}", "get"),
        ("/menu/items/{item_id}/availability", "patch"),
        ("/carts", "post"),
        ("/carts/{cart_id}", "get"),
        ("/carts/{cart_id}/lines", "post"),
        ("/carts/{cart_id}/lines/{line_id}", "patch"),
        ("/carts/{cart_id}/lines/{line_id}", "delete"),
        ("/carts/{cart_id}/note", "put"),
        ("/carts/{cart_id}/confirmation", "post"),
        ("/orders", "post"),
        ("/orders/{order_id}", "get"),
        ("/orders/{order_id}/transitions", "post"),
    }
    assert expected <= {(p, m) for p, ops in paths.items() for m in ops}
    for path, method in expected:
        responses = paths[path][method]["responses"]
        assert {"401", "403", "409", "422"} <= set(responses), (path, method)
    # Requests never carry money (I2).
    for name in ("AddLineIn", "PlaceOrderIn", "CreateCartIn", "UpdateLineIn"):
        props = schema["components"]["schemas"][name]["properties"]
        assert not any("paise" in p or "price" in p or "total" in p for p in props), name
