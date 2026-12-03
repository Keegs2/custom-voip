"""Command line of the agent.

    python -m x402agent serve [--host 0.0.0.0]
    python -m x402agent topup --amount-usd 5
    python -m x402agent capped_call --to +16175550123 --max-seconds 60 --talk-seconds 20
    python -m x402agent open_call --to +16175550123 --talk-seconds 75 [--stop-paying-after 1]
    python -m x402agent close_channel

Settings come from the environment (``AgentSettings``). The result is printed
as JSON; the private key is never printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from pydantic import ValidationError

from x402demo.settings import AgentSettings, SettingsError

from .agent import Agent, AgentError
from .app import create_app, scenario_action
from .wallet import SpendingLimitExceeded


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m x402agent", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="run the control API")
    serve.add_argument("--host", default="127.0.0.1",
                       help="address to listen on (the container image uses 0.0.0.0)")
    topup = commands.add_parser("topup", help="buy prepaid balance (exact)")
    topup.add_argument("--amount-usd", required=True)
    capped = commands.add_parser("capped_call", help="a call of at most N seconds (upto)")
    opened = commands.add_parser("open_call", help="an open-ended call paid block by block (batch-settlement)")
    for call in (capped, opened):
        call.add_argument("--to", required=True, help="E.164 number")
        call.add_argument("--talk-seconds", type=float, required=True)
        call.add_argument("--sim-outcome", choices=("answer", "no_answer", "busy", "failed"))
        call.add_argument("--sim-ring-seconds", type=float)
        call.add_argument("--sim-remote-hangup-after", type=float)
    capped.add_argument("--max-seconds", type=int, required=True)
    opened.add_argument("--stop-paying-after", type=int)
    commands.add_parser("close_channel", help="close the payment channel and get the deposit back")
    return parser


def _params(args: argparse.Namespace) -> dict:
    if args.command == "topup":
        return {"amount_usd": args.amount_usd}
    if args.command == "close_channel":
        return {}
    params: dict = {"to": args.to, "talk_seconds": args.talk_seconds}
    sim = {
        key: value
        for key, value in (("outcome", args.sim_outcome), ("ring_seconds", args.sim_ring_seconds),
                           ("remote_hangup_after", args.sim_remote_hangup_after))
        if value is not None
    }
    if sim:
        params["sim"] = sim
    if args.command == "capped_call":
        params["max_seconds"] = args.max_seconds
    elif args.stop_paying_after is not None:
        params["stop_paying_after"] = args.stop_paying_after
    return params


async def _run_once(settings: AgentSettings, scenario: str, params: dict) -> int:
    agent = Agent(settings)
    try:
        result = await scenario_action(agent, scenario, params)()
    except (AgentError, SpendingLimitExceeded) as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 1
    finally:
        await agent.close()
    print(json.dumps(result, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = AgentSettings.from_env()
    except SettingsError as e:
        print(f"configuration: {e}", file=sys.stderr)
        return 2
    if args.command == "serve":
        import uvicorn

        uvicorn.run(create_app(Agent(settings), settings.admin_token), host=args.host,
                    port=settings.port, log_level="info")
        return 0
    try:
        return asyncio.run(_run_once(settings, args.command, _params(args)))
    except ValidationError as e:
        print(f"arguments: {e.errors()[0]['msg']}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
