# P04 — MCP server

**Goal:** expose the restaurant's capabilities as a standard MCP server that any MCP host (the agent, Claude Desktop) can use, without any host being able to skip the read-back.

**Read first:** CLAUDE.md (I3, I4, I9); the current MCP specification and the official Python SDK docs (record the spec revision the SDK supports).

## Build

1. `services/mcp` on the official MCP Python SDK, Streamable HTTP (bearer token) for services and stdio for local Claude Desktop use.
2. Tools (clear descriptions that say when to use each; read-only vs destructive annotations; deterministic list order):
    - `search_menu`, `get_item`
    - `create_cart`, `add_to_cart`, `update_cart_line`, `remove_from_cart`, `view_cart`
    - `request_confirmation` → read-back text + token for the current cart version
    - `place_order` → requires `confirmation_token` + `idempotency_key`
    - `order_status`
3. Resources: the current menu, and the allergen policy text.
4. Errors as structured tool results the model can act on (`VERSION_CONFLICT` with the current cart, `ITEM_UNAVAILABLE` with alternatives).
5. Every tool calls core's API; the MCP server holds no state and no business rules.
6. `docs/mcp.md`: connecting from MCP Inspector and Claude Desktop.

## Out of scope

The agent graph (P05).

## Definition of done

- [x] An automated MCP client test calls every tool and reads every resource.
- [x] Snapshot test of the tool list (names, descriptions, schemas) so changes are deliberate.
- [x] `place_order` without a token, with a stale token, or after a cart change fails (tests).
- [ ] Claude Desktop builds a cart and receives a read-back, and cannot place an order without a token from `request_confirmation` for the current version (checked by hand, screenshot in `docs/`). *Waiting on a person: steps in `docs/mcp.md`, see HANDOFF.*

## Failure mode guarded against

An MCP host placing orders without the read-back step, or tool descriptions drifting from behaviour. Covered by the token tests and the snapshot test.
