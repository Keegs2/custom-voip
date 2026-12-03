"""The buyer agent: four scenarios that pay the demo service with x402.

Every paid request goes through the SDK's HTTP transport, which reads the
402, has the wallet sign, retries, and resynchronises a payment channel when
the service reports that its charged total has moved (after a call was rated
below the blocks paid for). The agent itself only decides what to ask for
and when to buy the next block of an open-ended call.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import httpx
from eth_account import Account
from x402.http.clients.httpx import PaymentError, x402AsyncTransport
from x402.http.utils import decode_payment_required_header
from x402.mechanisms.evm.batch_settlement.client import RefundOptions
from x402.mechanisms.evm.signer import ClientEvmSigner
from x402.mechanisms.evm.signers import EthAccountSignerWithRPC

from x402demo.settings import AgentSettings, atomic_to_usd

from .chain import usdc_balance
from .wallet import SpendingLimitExceeded, build_wallet

log = logging.getLogger(__name__)

SCENARIOS = ("topup", "capped_call", "open_call", "close_channel")
_SETTLED = ("settled", "failed", "not_required")


class AgentError(Exception):
    """A scenario could not be completed. The message is safe to show."""


class Busy(Exception):
    """A run is already in progress."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _Reply:
    """What the SDK's (synchronous) refund helper wants back from a fetch."""

    def __init__(self, response: httpx.Response):
        self.status = response.status_code
        self._headers = response.headers

    def header(self, name: str) -> str | None:
        return self._headers.get(name)


class Agent:
    def __init__(
        self,
        settings: AgentSettings,
        *,
        signer: ClientEvmSigner | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        balance_reader: Callable[[str], int | None] | None = None,
        extend_lead_seconds: float = 4.0,
        poll_seconds: float = 0.5,
        settle_wait_seconds: float = 90.0,
    ):
        self._settings = settings
        if signer is None:
            # The RPC is used for reads only: the channel's on-chain balance
            # when resynchronising, and the token allowance and permit nonce.
            signer = EthAccountSignerWithRPC(Account.from_key(settings.private_key), settings.rpc_url)
        self._wallet = build_wallet(
            signer, network=settings.network, max_payment=settings.max_payment,
            max_deposit=settings.max_deposit, data_dir=settings.data_dir, emit=self._wallet_event,
        )
        inner = transport or httpx.AsyncHTTPTransport()
        self._paid = httpx.AsyncClient(
            base_url=settings.service_url, timeout=120.0,
            transport=x402AsyncTransport(self._wallet.client, inner),
        )
        self._plain = httpx.AsyncClient(base_url=settings.service_url, timeout=30.0, transport=inner)
        self._balance_reader = balance_reader or (
            lambda address: usdc_balance(settings.rpc_url, settings.network, address)
        )
        self._lead = extend_lead_seconds
        self._poll = poll_seconds
        self._settle_wait = settle_wait_seconds
        self._call_id: str | None = None
        self._runs: dict[str, dict[str, Any]] = {}
        self._last_run: dict[str, Any] | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def address(self) -> str:
        return self._wallet.address

    async def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        await self._paid.aclose()
        await self._plain.aclose()

    # ----------------------------------------------------------------- events
    async def _event(self, kind: str, summary: str, data: dict[str, Any] | None = None) -> None:
        """Add a line to the service's timeline. The demo must not fail
        because the timeline could not be written."""
        body = {"kind": kind, "summary": summary, "payer": self.address.lower(), "data": data or {}}
        if self._call_id is not None:
            body["call_id"] = self._call_id
        try:
            await self._plain.post(
                "/v1/admin/events", json=body,
                headers={"Authorization": f"Bearer {self._settings.admin_token}"},
            )
        except httpx.HTTPError as e:
            log.warning("could not post an agent event: %s", type(e).__name__)

    async def _wallet_event(self, kind: str, summary: str, data: dict[str, Any]) -> None:
        await self._event(kind, summary, data)

    # ---------------------------------------------------------------- requests
    @staticmethod
    def _problem(response: httpx.Response) -> str:
        try:
            body = response.json()
            return f"{body.get('error', response.status_code)}: {body.get('message', '')}".strip(": ")
        except ValueError:
            return f"HTTP {response.status_code}"

    async def _pay(self, path: str, body: dict[str, Any] | None, what: str, *,
                   token: str | None = None, allow: tuple[int, ...] = ()) -> httpx.Response:
        await self._event("agent_request", f"The agent asks to {what}.", {"path": path, "body": body})
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            response = await self._paid.post(path, json=body, headers=headers)
        except PaymentError as e:
            refusal = self._wallet.take_refusal()
            if refusal is not None:
                await self._event("agent_request", f"The agent refused to pay: {refusal}.", {"path": path})
                raise refusal from e
            raise AgentError(f"the payment could not be made: {e}") from e
        except httpx.HTTPError as e:
            raise AgentError(f"the service could not be reached: {type(e).__name__}") from e
        if response.status_code == 402:
            reason = "unknown"
            header = response.headers.get("PAYMENT-REQUIRED")
            if header:
                reason = decode_payment_required_header(header).error or reason
            raise AgentError(f"the service did not accept the payment: {reason}")
        if response.status_code >= 400 and response.status_code not in allow:
            raise AgentError(f"the service refused to {what}: {self._problem(response)}")
        return response

    async def _get_call(self, call_id: str, token: str) -> dict[str, Any]:
        try:
            response = await self._plain.get(
                f"/v1/calls/{call_id}", headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError as e:
            raise AgentError(f"the service could not be reached: {type(e).__name__}") from e
        if response.status_code != 200:
            raise AgentError(f"the call could not be read: {self._problem(response)}")
        return response.json()

    async def _hangup(self, call_id: str, token: str) -> dict[str, Any]:
        response = await self._plain.post(
            f"/v1/calls/{call_id}/hangup", headers={"Authorization": f"Bearer {token}"}
        )
        if response.status_code != 200:
            raise AgentError(f"the call could not be hung up: {self._problem(response)}")
        return response.json()

    async def _until(self, call_id: str, token: str, done: Callable[[dict[str, Any]], bool],
                     seconds: float, waiting_for: str) -> dict[str, Any]:
        deadline = _utcnow() + timedelta(seconds=seconds)
        while True:
            call = await self._get_call(call_id, token)
            if done(call):
                return call
            if _utcnow() >= deadline:
                raise AgentError(f"gave up waiting for {waiting_for}")
            await asyncio.sleep(self._poll)

    # --------------------------------------------------------------- scenarios
    async def topup(self, *, amount_usd: str) -> dict[str, Any]:
        response = await self._pay("/v1/topup", {"amount_usd": amount_usd},
                                   f"top up ${amount_usd}")
        return response.json()

    async def capped_call(self, *, to: str, max_seconds: int, talk_seconds: float,
                          sim: dict[str, Any] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"to": to, "mode": "capped", "max_seconds": max_seconds}
        if sim is not None:
            body["sim"] = sim
        placed = (await self._pay("/v1/calls", body,
                                  f"call {to} for at most {max_seconds} seconds")).json()
        call, token = placed["call"], placed["control_token"]
        self._call_id = call["id"]
        call = await self._until(call["id"], token, lambda c: c["state"] != "ringing",
                                 120.0, "the call to be answered")
        if call["state"] == "active":
            hang_up_at = _parse(call["answered_at"]) + timedelta(seconds=talk_seconds)
            while call["state"] == "active" and _utcnow() < hang_up_at:
                await asyncio.sleep(min(self._poll, max((hang_up_at - _utcnow()).total_seconds(), 0)))
                call = await self._get_call(call["id"], token)
            if call["state"] == "active":
                await self._hangup(call["id"], token)
        call = await self._until(
            call["id"], token,
            lambda c: c["state"] == "ended" and c["settlement"]["status"] in _SETTLED,
            self._settle_wait, "the call to be settled",
        )
        return {"answered": call["answered_at"] is not None, "call": call}

    async def open_call(self, *, to: str, talk_seconds: float, sim: dict[str, Any] | None = None,
                        stop_paying_after: int | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"to": to, "mode": "open"}
        if sim is not None:
            body["sim"] = sim
        response = await self._pay("/v1/calls", body, f"call {to} and pay as it goes", allow=(409,))
        if response.status_code == 409:
            # Not answered: the service released the payment, nothing was charged.
            return {"answered": False, "blocks_bought": 0, "call": None, **response.json()}
        placed = response.json()
        call, token = placed["call"], placed["control_token"]
        self._call_id = call["id"]
        hang_up_at = _parse(call["answered_at"]) + timedelta(seconds=talk_seconds)
        blocks = 1
        while call["state"] != "ended":
            now = _utcnow()
            if now >= hang_up_at:
                await self._hangup(call["id"], token)
                break
            paid_through = _parse(call["paid_through"])
            still_paying = stop_paying_after is None or blocks - 1 < stop_paying_after
            # Buy the next block shortly before the paid time runs out, and
            # only when the agent means to talk past it.
            if still_paying and hang_up_at > paid_through and (paid_through - now).total_seconds() <= self._lead:
                extended = await self._pay(
                    f"/v1/calls/{call['id']}/extend", None, "buy the next block of talk time",
                    token=token, allow=(409,),
                )
                if extended.status_code == 200:
                    blocks += 1
                    call = extended.json()["call"]
                    continue
            await asyncio.sleep(self._poll)
            call = await self._get_call(call["id"], token)
        call = await self._until(
            call["id"], token, lambda c: c["state"] == "ended" and c["rated_atomic"] is not None,
            self._settle_wait, "the call to be rated",
        )
        return {"answered": True, "blocks_bought": blocks, "call": call}

    async def close_channel(self) -> dict[str, Any]:
        """Ask the service to close the channel and return the unspent
        deposit. The SDK builds and signs the request; its helper is
        synchronous, so it runs in a thread and posts through this loop."""
        loop = asyncio.get_running_loop()
        url = f"{self._settings.service_url}/v1/channels/close"
        last: list[httpx.Response] = []

        def fetch(_url: str, headers: dict[str, str]) -> _Reply:
            response = asyncio.run_coroutine_threadsafe(
                self._plain.post("/v1/channels/close", headers=headers), loop
            ).result()
            last.append(response)
            return _Reply(response)

        await self._event("agent_request", "The agent asks to close its payment channel.",
                          {"path": "/v1/channels/close"})
        try:
            await asyncio.to_thread(self._wallet.channels.refund, url, RefundOptions(fetch=fetch))
        except Exception as e:
            if last and last[-1].status_code not in (200, 402):
                raise AgentError(f"the channel was not closed: {self._problem(last[-1])}") from e
            raise AgentError(f"the channel was not closed: {str(e)[:200]}") from e
        return last[-1].json()

    # -------------------------------------------------------------------- runs
    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def run(self, run_id: str) -> dict[str, Any] | None:
        return self._runs.get(run_id)

    def start(self, scenario: str, action: Callable[[], Awaitable[dict[str, Any]]]) -> str:
        if self.busy:
            raise Busy()
        run = {"id": "run_" + secrets.token_hex(8), "scenario": scenario, "state": "running",
               "started_at": _stamp(_utcnow()), "finished_at": None, "result": None, "error": None}
        self._runs[run["id"]] = run
        self._last_run = run
        self._task = asyncio.create_task(self._execute(run, action))
        return run["id"]

    async def _execute(self, run: dict[str, Any], action: Callable[[], Awaitable[dict[str, Any]]]) -> None:
        self._call_id = None
        await self._event("agent_run_started", f"The agent starts: {run['scenario'].replace('_', ' ')}.",
                          {"run_id": run["id"]})
        try:
            run["result"] = await action()
            run["state"] = "done"
        except (AgentError, SpendingLimitExceeded) as e:
            run["state"], run["error"] = "failed", str(e)
        except Exception as e:
            log.exception("run %s failed", run["id"])
            run["state"], run["error"] = "failed", f"unexpected error: {type(e).__name__}"
        run["finished_at"] = _stamp(_utcnow())
        outcome = "finished" if run["state"] == "done" else f"failed: {run['error']}"
        await self._event("agent_run_finished",
                          f"The agent's {run['scenario'].replace('_', ' ')} {outcome}.",
                          {"run_id": run["id"], "state": run["state"]})
        self._call_id = None

    async def status(self) -> dict[str, Any]:
        balance = await asyncio.to_thread(self._balance_reader, self.address)
        channel = None
        known = self._wallet.channel()
        if known is not None:
            channel_id, context = known
            deposit = int(context.balance or "0")
            charged = int(context.charged_cumulative_amount or "0")
            channel = {
                "channel_id": channel_id,
                "deposit_atomic": str(deposit), "deposit_usd": atomic_to_usd(deposit),
                "charged_atomic": str(charged), "charged_usd": atomic_to_usd(charged),
                "remaining_atomic": str(deposit - charged), "remaining_usd": atomic_to_usd(deposit - charged),
            }
        return {
            "address": self.address,
            "network": self._settings.network,
            "usdc_balance_atomic": str(balance) if balance is not None else None,
            "usdc_balance_usd": atomic_to_usd(balance) if balance is not None else None,
            "channel": channel,
            "busy": self.busy,
            "last_run": self._last_run,
        }
