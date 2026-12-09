"""Run the MCP server over stdio for a local host (Claude Desktop, MCP Inspector).

    uv run --frozen python -m orderbol_mcp.stdio [--env-file PATH/.env]

Reads the same settings as the HTTP service (CORE_URL, INTERNAL_TOKEN_MCP), from
the environment or, for a host that starts it with an empty environment, from
``--env-file``.

Logs go to stderr: stdout is the protocol wire. A stdio server's security
boundary is the process that launched it; core still checks this service's
token and still refuses an order without a valid read-back token.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from orderbol_mcp.core_client import CoreClient
from orderbol_mcp.server import build_server
from orderbol_mcp.settings import Settings
from pycommon.log import configure_logging


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="orderbol_mcp.stdio")
    parser.add_argument("--env-file", type=Path, help="read settings from this .env file")
    args = parser.parse_args(argv)
    if args.env_file is not None and not args.env_file.is_file():
        parser.error(f"no such file: {args.env_file}")
    settings = Settings(_env_file=args.env_file) if args.env_file else Settings()
    configure_logging("mcp", settings.log_level, stream=sys.stderr)
    core = CoreClient(settings.core_url, settings.internal_token_mcp.get_secret_value())
    build_server(core).run()


if __name__ == "__main__":
    main()
