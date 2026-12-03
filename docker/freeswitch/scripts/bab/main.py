"""Command line of the Build-a-Bot helper.

    run.py gate [--module PATH] [--clean]     the entrypoint's check (prints "on" or "off: <why>")
    run.py converse --id <uuid> --seq <n>     one conversation segment (the call script runs it)
    run.py probe                              an operator's check on the VM: token, connection
                                              and setup with a one-line plan; no call, no audio

Nothing here prints a setting's value, a token or anything said on a call.
"""

import argparse
import sys
import time
from pathlib import Path

from . import config


def probe(settings: config.Settings) -> str:
    """Open one connection to the live voice service with the VM's token and a minimal setup,
    wait for `setupComplete`, close. Returns a short line for the operator (never the token)."""
    from . import live_wire
    from .converse import access_token
    from .websocket import Closed, WebSocketError, connect

    try:
        token = access_token(settings)
    except Exception as exc:  # noqa: BLE001 - reported by type only
        return f"token: FAILED ({type(exc).__name__})"
    url = settings.endpoint or live_wire.endpoint_url(settings.location)
    try:
        ws = connect(url, headers=live_wire.auth_headers(token), timeout=10)
    except WebSocketError as exc:
        return f"token: ok; connect: FAILED ({exc})"
    try:
        ws.send_text(
            live_wire.setup_message(
                model=live_wire.model_path(settings.project, settings.location, settings.model),
                instructions="Say nothing.",
                voice="Kore",
                language="en-US",
                declarations=live_wire.tools(routes=[], collects={}),
            )
        )
        ws._sock.settimeout(10)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            _, payload = ws.recv()
            if any(e.kind == "setup_complete" for e in live_wire.parse(payload)):
                return f"token: ok; connect: ok; setup: ACCEPTED (model {settings.model}, {settings.location})"
        return "token: ok; connect: ok; setup: no answer in 10 s"
    except Closed as exc:
        return f"token: ok; connect: ok; setup: REFUSED (closed {exc.code})"
    except (WebSocketError, OSError) as exc:
        return f"token: ok; connect: ok; setup: FAILED ({type(exc).__name__})"
    finally:
        ws.close()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="bab", add_help=False)
    sub = parser.add_subparsers(dest="command")
    gate = sub.add_parser("gate", add_help=False)
    gate.add_argument("--module", default=config.MODULE)
    gate.add_argument("--clean", action="store_true")
    converse = sub.add_parser("converse", add_help=False)
    converse.add_argument("--id", required=True)
    converse.add_argument("--seq", required=True, type=int)
    sub.add_parser("probe", add_help=False)
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 2
    if args.command == "probe":
        try:
            settings = config.settings()
        except config.ConfigError as exc:
            sys.stdout.write(f"setting: {exc}\n")
            return 2
        if not settings.enabled:
            sys.stdout.write("BAB_ENABLED is not true\n")
            return 2
        line = probe(settings)
        sys.stdout.write(line + "\n")
        return 0 if "ACCEPTED" in line else 1
    if args.command == "gate":
        found, why = config.gate(module=Path(args.module), clean=args.clean)
        sys.stdout.write("on\n" if found else f"off: {why}\n")
        return 0 if found else 1
    if args.command == "converse":
        try:
            settings = config.settings()
        except config.ConfigError:
            return 2
        from . import converse as conversation

        return conversation.main(settings, conversation_id=args.id, seq=args.seq)
    return 2
