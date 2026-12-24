"""One spoken order through all six real services, and the one trace it must leave (P12).

    scripts/e2e.sh [--keep] [--demo | --phone] [--browser] [--record FILE.gif]

Starts core, mcp, agent, voice, gateway and web as separate processes against a database
of their own, opens the call page, makes the call its page describes and checks what every
service was left with. Only the language model and the speech engines are scripted
(``e2e_apps.py``). ``--keep`` leaves everything running until Enter, to look around.

``--demo`` makes the same call as a guest of the public demo (P14): invite code, bot
check, pass, spending limit, and the call's deletion at the end. The bot check asks
Cloudflare with its published test keys, so this needs the internet.

``--phone`` makes the call as a phone provider's media stream (P15): the same order, then
WhatsApp to the calling number.

``--browser`` makes the call from the page in a real Chrome (``browser.py``) instead of
speaking the page's protocol; ``--record`` films it for the README.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2
import psycopg
from psycopg import sql
from websockets.exceptions import ConnectionClosed

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "services/voice/tests"), str(ROOT / "tests/e2e")]

from e2e_apps import BY_PHONE, SAID, SAID_BY_PHONE  # noqa: E402
from exotel_testkit import CALLER, KEY, TOKEN, PhoneCall  # noqa: E402
from voice_testkit import Guest  # noqa: E402

if TYPE_CHECKING:
    from browser import BrowserGuest

Processes = dict[str, subprocess.Popen[bytes]]

LOGS = ROOT / ".run" / "e2e"
DB_SUFFIX = "_e2e_test"
# Not the ports of scripts/dev.sh, except the gateway's, which is fixed.
PORTS = {"core": 8101, "mcp": 8102, "agent": 8103, "voice": 8104, "gateway": 4000, "web": 3100}
URL = {name: f"http://127.0.0.1:{port}" for name, port in PORTS.items()}
JAEGER_UI = "http://127.0.0.1:16686"
OTLP = "http://127.0.0.1:4318"
PHONE = "9876501234"
OWNER = "owner@example.com"
SESSION_COOKIE = "authjs.session-token"
IN_TRACE = {f"orderbol-{name}" for name in PORTS}
STEPS = {"turn", "speech-to-text", "text-to-speech", "deliver order.placed"}
SPANS_SENT_EVERY_S = 6  # the SDKs send every 5 s by default
# Cloudflare's published test keys: the check always passes, for its one dummy token.
# https://developers.cloudflare.com/turnstile/troubleshooting/testing/
DEMO = {
    "DEMO_MODE": "true",
    "TURNSTILE_SITE_KEY": "1x00000000000000000000AA",
    "TURNSTILE_SECRET_KEY": "1x0000000000000000000000000000000AA",
    "PUBLIC_GATEWAY_URL": URL["gateway"],
    # Room for one call at a time: a second pass must be refused while one is out.
    "DEMO_CALL_RESERVE_PAISE": "2500",
    "DEMO_DAILY_SPEND_PAISE": "4000",
}
# The caller and the secrets of the provider that the voice tests use.
PHONE_LINE = {BY_PHONE: "1", "PHONE_STREAM_KEY": KEY, "PHONE_STREAM_TOKEN": TOKEN}
DUMMY_TOKEN = "XXXX.DUMMY.TOKEN.XXXX"
NO_PASS = 4403


def say(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def check(ok: bool, what: str) -> None:
    say(f"  {'ok  ' if ok else 'FAIL'} {what}")
    if not ok:
        raise SystemExit(f"e2e failed: {what} (logs in {LOGS})")


# ---------- the stack ----------


def database_url() -> str:
    url = os.environ["DATABASE_URL"]
    if not re.search(r"@(localhost|127\.0\.0\.1)[:/]", url):
        raise SystemExit("DATABASE_URL does not point at localhost")
    return url + DB_SUFFIX


@contextmanager
def fresh_database(url: str) -> Iterator[None]:
    name = sql.Identifier(url.rsplit("/", 1)[1])
    drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name)
    admin = os.environ["DATABASE_URL"]
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(drop)
        conn.execute(sql.SQL("CREATE DATABASE {}").format(name))
    try:
        yield
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(drop)


def environment(url: str) -> dict[str, str]:
    """Nothing from .env reaches the services: no real key, no real recipient."""
    listed = {
        line.split("=", 1)[0]
        for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.startswith("#")
    }
    env = {k: v for k, v in os.environ.items() if k not in listed}
    env |= {f"INTERNAL_TOKEN_{n}": secrets.token_hex(24) for n in ("CORE", "GATEWAY", "MCP")}
    env |= {f"INTERNAL_TOKEN_{n}": secrets.token_hex(24) for n in ("AGENT", "VOICE")}
    env |= {f"{name.upper()}_URL": address for name, address in URL.items()}
    return env | {
        "DATABASE_URL": url,
        "REDIS_URL": os.environ["REDIS_URL"],
        "CONFIRM_TOKEN_KEYS": f"k1:{secrets.token_hex(32)}",
        "CONFIRM_TOKEN_ACTIVE_KID": "k1",
        "AUTH_SECRET": secrets.token_hex(24),
        "AUTH_TRUST_HOST": "true",
        "STAFF_JWT_SECRET": secrets.token_hex(24),
        "STAFF_OWNER_EMAILS": OWNER,
        "PHONE_HASH_SECRET": secrets.token_hex(24),
        "PHONE_ENCRYPTION_KEY": secrets.token_hex(24),
        "EMBEDDING_PROVIDER": "none",
        "OUTBOX_RELAY_ENABLED": "true",
        "OTEL_EXPORTER_OTLP_ENDPOINT": OTLP,
        "VOICE_WS_URL": URL["voice"].replace("http", "ws"),
        "VOICE_ALLOWED_ORIGINS": URL["web"],
        "VOICE_RECORDINGS_DIR": str(LOGS / "recordings"),
        "PYTHONUTF8": "1",
        "PYTHONPATH": str(ROOT / "tests/e2e"),
        "NEXT_TELEMETRY_DISABLED": "1",
    }


def commands() -> dict[str, list[str]]:
    apps = {
        "core": "orderbol_core.main:create_app",
        "mcp": "orderbol_mcp.main:create_app",
        "agent": "e2e_apps:agent_app",
        "voice": "e2e_apps:voice_app",
    }
    found = {
        name: [sys.executable, "-m", "uvicorn", app, "--factory", "--port", str(PORTS[name])]
        for name, app in apps.items()
    }
    # psycopg's async mode does not run on Windows' default event loop.
    found["agent"] += ["--loop", "asyncio:SelectorEventLoop"]
    found["gateway"] = ["node", "dist/server.js"]  # run in services/gateway
    found["web"] = ["node", "apps/web/.next/standalone/apps/web/server.js"]
    return found


@contextmanager
def running(env: dict[str, str]) -> Iterator[Processes]:
    for name, port in PORTS.items():
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise SystemExit(f"port {port} ({name}) is in use; is scripts/dev.sh running?")
    LOGS.mkdir(parents=True, exist_ok=True)
    processes: Processes = {}
    try:
        for name, command in commands().items():
            extra = {"PORT": str(PORTS[name]), "HOSTNAME": "127.0.0.1"}
            cwd = ROOT / "services/gateway" if name == "gateway" else ROOT
            with (LOGS / f"{name}.log").open("wb") as log:
                processes[name] = subprocess.Popen(
                    command, cwd=cwd, env=env | extra, stdout=log, stderr=subprocess.STDOUT
                )
        yield processes
    finally:
        for process in processes.values():
            process.terminate()
        for process in processes.values():
            process.wait(timeout=20)


async def until_healthy(client: httpx2.AsyncClient, processes: Processes) -> None:
    deadline = time.monotonic() + 60
    for name, address in URL.items():
        while True:
            try:
                if (await client.get(f"{address}/healthz")).status_code == 200:
                    break
            except httpx2.HTTPError:
                pass
            if processes[name].poll() is not None or time.monotonic() > deadline:
                raise SystemExit(f"{name} did not become healthy (log: {LOGS / f'{name}.log'})")
            await asyncio.sleep(0.3)


# ---------- the call ----------


async def make_an_invite(client: httpx2.AsyncClient, cookie: dict[str, str]) -> str:
    invites = f"{URL['web']}/api/staff/invites"
    wanted = {"label": "e2e", "calls_per_day": 2, "days": 1}
    check((await client.get(invites)).status_code == 401, "only the owner sees invites")
    made = await client.post(invites, json=wanted, headers=cookie)
    check(made.status_code == 201, "the owner makes an invite code")
    return str(made.json()["code"])


async def get_a_pass(client: httpx2.AsyncClient, invite: str) -> str:
    """What the guest's browser does before a call of the public demo."""

    async def ask(code: str) -> httpx2.Response:
        body = {"code": code, "bot_token": DUMMY_TOKEN}
        origin = {"Origin": URL["web"]}
        return await client.post(f"{URL['gateway']}/guest/passes", json=body, headers=origin)

    wrong = await ask("ABCD-EFGH-JKMN")
    check(wrong.json()["error"]["code"] == "INVITE_INVALID", "a made-up code gets no pass")
    good = await ask(invite)
    check(good.status_code == 201, "the code gets a pass for one call")
    allowed = good.headers.get("access-control-allow-origin")
    check(allowed == URL["web"], "which the call page may read")
    paused = await ask(invite)
    check(paused.json()["error"]["code"] == "DEMO_PAUSED", "the spending limit stops the next")
    return str(good.json()["token"])


async def refused_call(demo_pass: str | None) -> bool:
    base = URL["voice"].replace("http", "ws")
    try:
        async with Guest.call(base, origin=URL["web"], demo_pass=demo_pass) as guest:
            await guest.recv(10)
    except ConnectionClosed as err:
        return err.rcvd is not None and err.rcvd.code == NO_PASS
    return False


async def delete_the_call(
    client: httpx2.AsyncClient,
    call_id: str,
    core_headers: dict[str, str],
    browser: BrowserGuest | None,
) -> None:
    folder = LOGS / "recordings" / call_id
    check(folder.is_dir(), "the call has a recording")
    address = f"{URL['gateway']}/guest/calls/{call_id}"
    if browser is not None:
        await browser.delete_call()
        check(True, "the guest deletes the call on the privacy page")
    else:
        check((await client.delete(address)).status_code == 204, "the guest deletes the call")
    check(not folder.exists(), "the recording is gone")
    left = await client.get(f"{URL['core']}/calls/{call_id}", headers=core_headers)
    check(left.status_code == 404, "so is the call with its transcript")
    check((await client.delete(address)).status_code == 404, "a second deletion finds nothing")


async def make_the_call(traceparent: str, demo_pass: str | None = None) -> str:
    base = URL["voice"].replace("http", "ws")
    origin = URL["web"]
    async with Guest.call(
        base, origin=origin, traceparent=traceparent, demo_pass=demo_pass
    ) as guest:
        await guest.consent()
        call_id = str(guest.events[0]["call_id"])
        for turn in range(1, len(SAID) + 1):
            await guest.speak()
            heard = 0
            while True:  # play every sentence of the reply to its end
                event = await guest.recv(15)
                if event["type"] == "audio":
                    await guest.played(event["seq"])
                    heard += 1
                elif event["type"] == "marks" and event["turn"] == turn:
                    break
            assert heard
        contact = {"type": "contact", "phone": PHONE, "whatsapp_consent": True}
        await guest.send(contact)
        await guest.until("contact_saved")
        await guest.send({"type": "end"})
        await guest.until("ended")
    return call_id


async def make_the_phone_call() -> None:
    """The caller waits until nothing more is said, then speaks."""
    async with PhoneCall.dial(URL["voice"].replace("http", "ws")) as phone:

        async def listen() -> None:
            before = heard = len(phone.log)
            quiet_since = time.monotonic()
            while heard == before or time.monotonic() - quiet_since < 1.5:
                await asyncio.sleep(0.05)
                if len(phone.log) != heard:
                    heard, quiet_since = len(phone.log), time.monotonic()

        async with asyncio.timeout(60):
            await listen()  # the recording notice and the greeting
            for _ in SAID_BY_PHONE:
                await phone.speak()
                await listen()


async def check_the_phone_call(client: httpx2.AsyncClient, env: dict[str, str]) -> str:
    """What only a phone call has; returns the call's id."""
    await make_the_phone_call()
    headers = {"Authorization": f"Bearer {env['INTERNAL_TOKEN_GATEWAY']}"}
    listed = await client.get(f"{URL['core']}/calls?line=phone", headers=headers)
    [row] = listed.json()["calls"]
    check(True, "the call log shows a phone call")
    agreed = """
        SELECT count(*) FROM app.orders o JOIN app.guest_contacts c USING (phone_hash)
        WHERE c.whatsapp_consent
    """
    # psycopg's async mode does not run on Windows' default event loop.
    with psycopg.connect(env["DATABASE_URL"]) as conn:
        found = conn.execute(agreed).fetchone()
    check(found == (1,), "the order goes to the calling number on WhatsApp, after a yes")
    return str(row["id"])


def owner_session(secret: str) -> str:
    """The cookie a Google sign-in would leave, made with this run's own secret."""
    script = """
        import { encode } from "next-auth/jwt";
        const [email, salt] = process.argv.slice(1);
        const token = { sub: email, email };
        process.stdout.write(await encode({ token, secret: process.env.AUTH_SECRET, salt }));
    """
    made = subprocess.run(
        ["node", "--input-type=module", "-e", script, OWNER, SESSION_COOKIE],
        cwd=ROOT / "apps/web",
        env=os.environ | {"AUTH_SECRET": secret},
        capture_output=True,
        check=True,
    )
    return made.stdout.decode()


async def trace_from_jaeger(client: httpx2.AsyncClient, trace_id: str) -> dict[str, Any]:
    """The whole trace. Each service sends its spans every few seconds, so the first look may
    find every service and still not every step; what comes last must be checked as well."""
    deadline = time.monotonic() + 45
    missing = IN_TRACE | STEPS
    size, grew = 0, time.monotonic()
    while time.monotonic() < deadline:
        response = await client.get(f"{JAEGER_UI}/api/traces/{trace_id}")
        if response.status_code == 200:
            trace: dict[str, Any] = response.json()["data"][0]
            found = {p["serviceName"] for p in trace["processes"].values()}
            found |= {span["operationName"] for span in trace["spans"]}
            missing = (IN_TRACE | STEPS) - found
            if len(trace["spans"]) != size:
                size, grew = len(trace["spans"]), time.monotonic()
            if not missing and time.monotonic() - grew > SPANS_SENT_EVERY_S:
                return trace
        await asyncio.sleep(1)
    raise SystemExit(f"no complete trace: missing {sorted(missing) or 'nothing, still growing'}")


async def check_the_trace(client: httpx2.AsyncClient, trace_id: str) -> None:
    trace = await trace_from_jaeger(client, trace_id)
    spans = trace["spans"]
    check(True, f"one trace has all {len(IN_TRACE)} services ({len(spans)} spans)")
    names = {span["operationName"] for span in spans}
    check(names >= STEPS, "from the guest's speech to the kitchen's event")
    text = str(trace)
    check(PHONE not in text, "no phone number in the trace")
    check(not any(words in text for words in SAID), "nothing the guest said in the trace")


async def scenario(
    env: dict[str, str], processes: Processes, session: str, browser: BrowserGuest | None
) -> str:
    signed_in = {"Cookie": f"{SESSION_COOKIE}={session}"}
    demo = env.get("DEMO_MODE") == "true"
    by_phone = BY_PHONE in env
    trace_id = None
    invite = demo_pass = None
    async with httpx2.AsyncClient(timeout=10) as client:
        await until_healthy(client, processes)
        say("services are up; calling")
        if demo:
            check(await refused_call(None), "no call without a pass")
            invite = await make_an_invite(client, signed_in)
        if by_phone:
            call_id = await check_the_phone_call(client, env)
        elif browser is not None:
            trace_id = await browser.order(SAID, phone=PHONE, code=invite)
            call_id = browser.call_id
            check(True, "the order is on the guest's page and on the kitchen screen")
        else:
            page = await client.get(f"{URL['web']}/call?table=3")
            found = re.search(r"00-([0-9a-f]{32})-[0-9a-f]{16}-01", page.text)
            check(found is not None, "the call page starts a trace")
            assert found is not None
            trace_id = found.group(1)
            if invite is not None:
                demo_pass = await get_a_pass(client, invite)
            call_id = await make_the_call(found.group(0), demo_pass)
            if demo_pass is not None:
                check(await refused_call(demo_pass), "a pass is good for one call")

        headers = {"Authorization": f"Bearer {env['INTERNAL_TOKEN_GATEWAY']}"}
        for _ in range(20):  # the summary is written after the guest has hung up
            detail = (await client.get(f"{URL['core']}/calls/{call_id}", headers=headers)).json()
            if detail["summary"]:
                break
            await asyncio.sleep(0.25)
        check(detail["outcome"] == "placed", "the call placed an order")
        said = tuple(t["text"] for t in detail["transcript"] if t["role"] == "guest")
        expected = SAID_BY_PHONE if by_phone else SAID
        check(said == expected, "the transcript has what the guest said")
        heard = " ".join(t["text"] for t in detail["transcript"] if t["role"] != "guest")
        check("Kya main order place kar doon?" in heard, "who heard the order in Hinglish")
        check(len(detail["usage"]["lines"]) >= 3, "what the call used is stored")
        check("butter naan" in str(detail["summary"]), "so is a summary of the call")
        orders = (await client.get(f"{URL['core']}/orders", headers=headers)).json()["orders"]
        check(len(orders) == 1, "there is one order")
        [line] = orders[0]["lines"]
        check((line["name_en"], line["qty"]) == ("Butter Naan", 2), "for two butter naan")

        log_url = f"{URL['web']}/api/staff/calls"
        refused = await client.get(log_url)
        check(refused.status_code == 401, "the call log is closed without a sign-in")
        [row] = (await client.get(log_url, headers=signed_in)).json()["calls"]
        seen = (await client.get(f"{log_url}/{call_id}", headers=signed_in)).json()
        check(row["id"] == call_id, "the owner's call log lists the call")
        check(seen["usage"] == detail["usage"], "and shows what it used")
        check(seen["transcript"] == detail["transcript"], "and what was said")

        number = CALLER[2:] if by_phone else PHONE
        if trace_id is not None:  # a phone call starts at the voice service, not on our page
            await check_the_trace(client, trace_id)
        for name in PORTS:
            log = (LOGS / f"{name}.log").read_text(encoding="utf-8", errors="replace")
            check(number not in log, f"no phone number in {name}'s log")
        if demo:
            await delete_the_call(client, call_id, headers, browser)
    return "e2e passed" + (f"; trace: {JAEGER_UI}/trace/{trace_id}" if trace_id else "")


async def play(
    env: dict[str, str], processes: Processes, session: str, args: argparse.Namespace
) -> str:
    if not args.browser:
        return await scenario(env, processes, session, None)
    from browser import browser_guest  # needs packages that only e2e.sh --browser brings

    cookie = (SESSION_COOKIE, session)
    async with browser_guest(URL["web"], cookie, record=args.record, say=say) as guest:
        return await scenario(env, processes, session, guest)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="leave it running until Enter")
    way = parser.add_mutually_exclusive_group()
    way.add_argument("--demo", action="store_true", help="as a guest of the public demo")
    way.add_argument("--phone", action="store_true", help="by phone")
    parser.add_argument("--browser", action="store_true", help="call from a real Chrome")
    parser.add_argument("--record", type=Path, metavar="GIF", help="film the browser")
    args = parser.parse_args()
    if args.phone and args.browser:
        parser.error("--phone has no browser")
    url = database_url()
    env = environment(url) | (DEMO if args.demo else {}) | (PHONE_LINE if args.phone else {})
    with fresh_database(url):
        for step in (
            ["-m", "alembic", "-c", "services/core/alembic.ini", "upgrade", "head"],
            ["-m", "orderbol_core.seed"],
        ):
            subprocess.run([sys.executable, *step], cwd=ROOT, env=env, check=True)
        session = owner_session(env["AUTH_SECRET"])
        with running(env) as processes:
            say(asyncio.run(play(env, processes, session, args)))
            if args.keep:
                say(f"staff pages: open {URL['web']} and set this cookie in its console")
                say(f'  document.cookie = "{SESSION_COOKIE}={session}; path=/"')
                say("Enter stops the services")
                sys.stdin.readline()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
