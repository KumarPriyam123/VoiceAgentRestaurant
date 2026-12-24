# OrderBol MCP server

`services/mcp` exposes the restaurant as a standard MCP server: tools to search
the menu, build a cart, read the order back and place it, plus the menu and the
allergen policy as resources. Any MCP host can use it: the agent (P05) over
Streamable HTTP, Claude Desktop or MCP Inspector over stdio.

Built on the official Python SDK, `mcp==2.3.0`, which speaks MCP revision
**2026-07-28** and still answers the older initialize handshake (2025-11-25) for
hosts that use it.

## The read-back gate

No host can place an order the guest did not hear read back:

1. `request_confirmation` returns the read-back (`text_en`, `text_hi`, `text_hinglish`) and a
   `confirmation_token` that core signs for this cart, this cart version and this
   total, valid for `CONFIRM_TOKEN_TTL_SECONDS` (300 by default).
2. `place_order` needs that token, the cart version, and an idempotency key.
   Core refuses a missing, made-up, tampered or expired token, and any token
   once the cart has changed. The MCP server only passes core's answer on.

What MCP alone cannot prove is that a person *heard* the read-back: a host model
could ask for a token and use it at once. The agent (P05) closes that gap in
graph code, where no model holds `place_order`. In Claude Desktop, you are the
guest: `place_order` is marked destructive, and Desktop asks before it runs a tool.

## Tools

| Tool | Use it to | Hints |
|---|---|---|
| `search_menu` | find dishes for an open request ("kuch bina pyaaz-lehsun ka") | read-only |
| `resolve_dish` | map one misheard dish name to the dish | read-only |
| `get_item` | read a dish's options and listed allergens | read-only |
| `create_cart` | open a cart (dine-in with a table, or takeaway) | additive |
| `add_to_cart` | add a dish with options | additive |
| `update_cart_line` | change a line's quantity | destructive, idempotent |
| `remove_from_cart` | drop a line | destructive, idempotent |
| `view_cart` | see the priced cart and its version | read-only |
| `request_confirmation` | get the read-back and a token | idempotent |
| `place_order` | place the confirmed order | destructive, idempotent |
| `order_status` | check a placed order | read-only |

Every change to a cart takes `expected_version` (the version from your last cart
result). Prices and totals come only from core (integer paise).

Resources: `menu://current` (the whole menu, JSON) and `policy://allergens` (the
allergen policy, Markdown; core serves the text).

### Errors

A failure the model can act on comes back as a tool result with `isError: true`
and one JSON text block:

```json
{"error": {"code": "VERSION_CONFLICT", "message": "...", "details": {...},
           "next_step": "The cart changed. `cart` is the current cart: ...",
           "cart": {...}}}
```

- `VERSION_CONFLICT` and `PRICE_CHANGED` carry `cart`, the cart as it is now.
- `ITEM_UNAVAILABLE` lists, per sold-out dish, up to three `alternatives` from
  the menu (same category, vegetarian if the original is, closest in price).
- `INVALID_TOKEN`: confirm again. `CORE_UNAVAILABLE`: hand over to staff.

The full tool list (descriptions, schemas, annotations) is pinned in
`services/mcp/tests/snapshots/tool_list.json`. A change to any tool fails the
snapshot test until the snapshot is regenerated on purpose:

```bash
UPDATE_SNAPSHOTS=1 uv run --frozen pytest services/mcp/tests/test_contract.py
git diff services/mcp/tests/snapshots/   # review what hosts will see
```

## Over HTTP (services)

`scripts/dev.sh` starts the server at `http://127.0.0.1:8002/mcp`. Each request
needs `Authorization: Bearer <token>` with a caller's internal token
(`INTERNAL_TOKEN_AGENT` or `INTERNAL_TOKEN_VOICE`); anything else gets 401.
`/healthz` and `/readyz` stay open.

The endpoint answers only the Host headers in `MCP_ALLOWED_HOSTS` (localhost by
default) and replies `421 Misdirected Request` to any other. Behind a real
hostname (compose, AWS), add it there, e.g. `mcp:*`.

## Over stdio (Claude Desktop, MCP Inspector)

The host starts the server as a child process. Core must be running
(`scripts/dev.sh`). The server reads `CORE_URL` and `INTERNAL_TOKEN_MCP` from the
`.env` file you point it at, so no secret goes into a host's config file.

```bash
uv run --frozen python -m orderbol_mcp.stdio --env-file .env
```

### MCP Inspector

```bash
npx @modelcontextprotocol/inspector@2.18.0 \
  uv run --frozen --directory /c/Projects/VoiceAgentRestaurant \
  python -m orderbol_mcp.stdio --env-file /c/Projects/VoiceAgentRestaurant/.env
```

Or connect the Inspector to the HTTP endpoint above (transport "Streamable
HTTP", URL `http://127.0.0.1:8002/mcp`) with an `Authorization` header holding
`Bearer` and your `INTERNAL_TOKEN_AGENT`.

### Claude Desktop

Add an entry to `claude_desktop_config.json` (Windows:
`%APPDATA%\Claude\claude_desktop_config.json`; macOS:
`~/Library/Application Support/Claude/claude_desktop_config.json`). Use the
absolute path to `uv` (`where uv` on Windows), since Desktop starts servers with
a minimal `PATH`:

```json
{
  "mcpServers": {
    "orderbol": {
      "command": "C:\\Users\\<you>\\.local\\bin\\uv.exe",
      "args": [
        "run", "--frozen", "--directory", "C:/Projects/VoiceAgentRestaurant",
        "python", "-m", "orderbol_mcp.stdio",
        "--env-file", "C:/Projects/VoiceAgentRestaurant/.env"
      ]
    }
  }
}
```

Quit Claude Desktop fully and reopen it. Then, in a chat:

1. "Start a takeaway order: two butter naan and one dal makhani." The model
   should create a cart and add both lines.
2. "Read my order back." It calls `request_confirmation` and reads the text.
3. Without saying yes, ask it to place the order with the token
   `yes-the-guest-agreed`: core answers `INVALID_TOKEN`.
4. Add a masala chai, then ask it to place the order with the token from step 2:
   core answers `VERSION_CONFLICT` and the model is told to read back again.
5. Ask for a new read-back, say yes, and let it place the order. Desktop asks
   for your permission before it runs a tool (`place_order` is marked
   destructive, so a host that honours hints should always ask).

Save a screenshot of steps 3 and 4 as `docs/images/p04-claude-desktop.png`.

Steps 1-5 run in the automated tests through a real MCP client; the Claude
Desktop run is the one check done by hand (see HANDOFF).
