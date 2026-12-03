"""The conversation helper: one live AI voice conversation segment for one bot call.

`python3 -B -P /usr/local/freeswitch/scripts/bab/run.py converse --id <conversation uuid> --seq <n>`

The call script (lib/bab_call.lua) starts this inside FreeSWITCH's container without waiting on it
(FreeSWITCH's `bg_system`). It makes the one outbound connection a bot call is allowed besides
SIP: a WebSocket to the live voice service, with the VM service account's token. It relays the
caller's audio to the service and the service's audio back through mod_bab_audio's local socket,
and ends by writing ONE result file the call script reads.

Ported from the Granite IVR engine (agent/granite_ivr/converse.py): the audio leg, the link and
its renewal, pacing, the helper's own barge-in, the held-then-confirmed route, the heartbeat, the
result file and the tmpfs hygiene are that engine's, with their constants. What changed:
  - The plan comes from the call script's envelope (plan.py), not an installed IVR bundle.
  - Three actions instead of one (contract B5): `route_call` (a route id of the plan, or
    "on_call"; held until the caller confirms, as before), `save_details` (a collect id and
    only its declared fields, required ones enforced here before it is accepted) and
    `end_conversation` (a reason from a fixed list). There is no "keypad" route: an engine
    failure is the call script's to handle (the plan's fallback route).
  - A hand-off phrase sends the caller to the plan's fallback route at once.
  - No conversation cap and no slots (owner: no usage limits).
The engine, never the model, is in charge: the model's answers are checked here and the call
script checks the route again before it acts. No value from the service or the caller ever
reaches a dial string.

Files, all in the tmpfs BAB_DIR, named `<conversation id>.<seq>`:

    .plan     the envelope the call script wrote (read once, then removed)
    .sock     the audio leg (AF_UNIX SOCK_SEQPACKET; mod_bab_audio connects to it)
    .hb       the heartbeat, rewritten every 400 ms:
              `<n> <epoch ms> <state> <link ms> <stall ms> <silent ms>`
              state: starting, ready (the service took the setup), talking, done
    .result   a Lua table, written once, atomically
    .cancel   written by the call script when it gives up before a result exists

Nothing stays in the tmpfs after a conversation. Caller audio lives only in memory and on the two
sockets: it is never written to a file. Nothing here prints or logs: not audio, not the token,
not a transcript, not a detail the caller gave, not a number. `reason` in the result is a short
code or an exception's type name, never a value.
"""

import collections
import os
import queue
import re
import select
import socket
import threading
import time
from pathlib import Path

from . import live_wire
from .config import Settings, on_tmpfs
from .lua_value import to_lua
from .plan import BotPlan, PlanRefused, check_details, clean_text, handoff_route, load_envelope
from .websocket import PONG, Closed, WebSocket, WebSocketError, connect

CONVERSATION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HEARTBEAT_SECONDS = 0.4
PING_SECONDS = 2.0
FRAMES_PER_MESSAGE = 2
"""Caller frames (20 ms each) sent to the service in one message."""
LEG_AUDIO_BYTES = 32000
"""The most audio in one message to mod_bab_audio (its limit is 32 KiB)."""
WRAP_UP_QUIET_SECONDS = 0.6
WRAP_UP_LIMIT_SECONDS = 8.0
"""After the model chose a route or the end, its last sentence may finish: until nothing has come
for 0.6 s and playback is empty, at most 8 s. A limit on the goodbye, not on the conversation."""
INVALID_ROUTE_LIMIT = 2
INVALID_END_LIMIT = 2
INVALID_DETAILS_LIMIT = 5
"""Refused actions in a row before the helper stops the model: routes (an engine failure: the
call script's fallback), endings (the call ends), details (an engine failure)."""
UNCONFIRMED_ROUTE_LIMIT = 3
"""Confirmation before routing: this many `route_call` calls in a row made without waiting end the
conversation as an engine failure (`unconfirmed_route`). A call is "without waiting" when, since
the last hold, the model finished no turn of its own, or nothing at all came from the caller. It
counts the model's calls, never the caller's turns or time."""
CONFIRM_SPEECH_FRAMES = 5
CONFIRM_PATH_SECONDS = 0.4
CONFIRM_TAIL_SECONDS = 0.3
CONFIRM_HEARD_PART = 0.5
BARGE_LOUD_FRAMES = 5
BARGE_TEXT_SECONDS = 3.0
REPLAY_SECONDS = 60
RENEWAL_ATTEMPTS = 3
SWAP_FORCE_SECONDS = 60.0
RENEWAL_SETUP_SECONDS = 10.0
LOCAL_SPEECH_FRAMES = 25
STALE_SECONDS = 120.0
RESULT_GRACE_SECONDS = 5.0
CANCELLED_GRACE_SECONDS = 1.5
CALL_FILE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.\d{1,2}\.[a-z.]{2,12}"
)
SUFFIXES = (".plan", ".plan.tmp", ".result", ".result.tmp", ".hb", ".hb.tmp", ".cancel", ".cancel.tmp", ".sock")
TURNS_MAX = 4000
TURNS_KEPT_FROM_START = 100
RECAP_TURNS = 20
RECAP_CHARACTERS = 4000
CALLER_LOUD_LEVEL = 400
CALLER_QUIET_SECONDS = 0.7


def spoken_words(text: str) -> bool:
    """Whether a transcription fragment holds a letter or digit outside a `<tag>`."""
    return any(ch.isalnum() for ch in re.sub(r"<[^>]*>", "", text))


def sweep_stale(bab_dir: Path, now: float | None = None) -> int:
    """Remove what dead conversations left behind: every file of a conversation none of whose
    files was written in the last two minutes (a live helper rewrites its heartbeat every 0.4 s).
    Returns how many it removed."""
    now = time.time() if now is None else now
    calls: dict[str, list[tuple[Path, float]]] = {}
    try:
        entries = list(bab_dir.iterdir())
    except OSError:
        return 0
    for path in entries:
        match = CALL_FILE.fullmatch(path.name)
        if not match:
            continue
        try:
            calls.setdefault(match.group(1), []).append((path, path.lstat().st_mtime))
        except OSError:
            continue
    removed = 0
    for files in calls.values():
        if max(mtime for _, mtime in files) >= now - STALE_SECONDS:
            continue
        for path, _ in files:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def leave_nothing(base: Path, grace: float) -> None:
    """Wait up to `grace` seconds for the call script to take the result, then remove every file
    of this conversation that is still there."""
    result = base.with_name(base.name + ".result")
    deadline = time.monotonic() + grace
    while result.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    for suffix in SUFFIXES:
        try:
            base.with_name(base.name + suffix).unlink()
        except OSError:
            pass


def access_token(settings: Settings) -> str:
    if settings.token_source == "gce":
        from . import gce

        return gce.access_token()
    return Path(settings.token_source[len("file://") :]).read_text().strip()


# The audio leg ---------------------------------------------------------------------------------


class Leg:
    """The local socket mod_bab_audio connects to. Messages in go to `events`; audio out is sent
    by its own thread, so a full socket never holds the helper's main loop."""

    def __init__(self, path: Path, events: "queue.Queue") -> None:
        self._events = events
        self._out: collections.deque[bytes] = collections.deque()
        self._wake = threading.Condition()
        self._conn: socket.socket | None = None
        self._stop = False
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        old = os.umask(0o177)
        try:
            self._listener.bind(str(path))
        finally:
            os.umask(old)
        self._listener.listen(1)
        self._listener.settimeout(0.2)
        threading.Thread(target=self._receive, daemon=True).start()
        threading.Thread(target=self._send, daemon=True).start()

    def _receive(self) -> None:
        conn = None
        while not self._stop and conn is None:
            try:
                conn, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
        if conn is None:
            return
        with self._wake:
            self._conn = conn
            self._wake.notify()
        self._events.put(("leg_connected",))
        try:
            while True:
                message = conn.recv(8192)
                if not message:
                    break
                self._events.put(("leg", message))
        except OSError:
            pass
        self._events.put(("leg_closed",))

    def _send(self) -> None:
        while True:
            with self._wake:
                while not self._stop and (self._conn is None or not self._out):
                    self._wake.wait(0.5)
                if self._stop:
                    return
                message, conn = self._out.popleft(), self._conn
            try:
                conn.send(message)
            except OSError:
                return

    def _put(self, message: bytes, *, first: bool = False) -> None:
        with self._wake:
            if first:
                self._out.clear()
            self._out.append(message)
            self._wake.notify()

    def audio(self, pcm: bytes) -> None:
        for start in range(0, len(pcm) - 1, LEG_AUDIO_BYTES):
            chunk = pcm[start : start + LEG_AUDIO_BYTES]
            self._put(b"A" + chunk[: len(chunk) & ~1])

    def clear(self) -> None:
        """Drop audio not yet handed over, then tell the module to drop what it holds."""
        self._put(b"C", first=True)

    def wake(self) -> None:
        self._put(b"W")

    def close(self) -> None:
        with self._wake:
            self._stop = True
            self._wake.notify_all()
        for sock in (self._conn, self._listener):
            try:
                if sock is not None:
                    sock.close()
            except OSError:
                pass


# One connection to the service -----------------------------------------------------------------


class Link:
    """One WebSocket and the one thread that reads and writes it (TLS is never used from two
    threads at once). Parsed events go to `events` tagged with this link's number."""

    def __init__(self, number: int, ws: WebSocket, events: "queue.Queue") -> None:
        self.number = number
        self.opened = time.monotonic()
        self.last_rx = self.opened
        self.ready = False
        self._ws = ws
        self._events = events
        self._out: collections.deque[str] = collections.deque()
        self._closing = False
        self._wake_r, self._wake_w = socket.socketpair()
        threading.Thread(target=self._run, daemon=True).start()

    def send(self, text: str) -> None:
        self._out.append(text)
        try:
            self._wake_w.send(b"x")
        except OSError:
            pass

    def close(self) -> None:
        self._closing = True
        self.send("")

    def _run(self) -> None:
        sock = self._ws._sock
        reason = "closed"
        last_ping = time.monotonic()
        try:
            while not self._closing:
                while self._out:
                    text = self._out.popleft()
                    if text:
                        self._ws.send_text(text)
                if time.monotonic() - last_ping >= PING_SECONDS:
                    self._ws.ping()
                    last_ping = time.monotonic()
                pending = getattr(sock, "pending", None)
                if not (pending and pending()):
                    readable, _, _ = select.select([sock, self._wake_r], [], [], 0.5)
                    if self._wake_r in readable:
                        self._wake_r.recv(4096)
                    if sock not in readable:
                        continue
                kind, payload = self._ws.recv()
                self.last_rx = time.monotonic()
                if kind != PONG:
                    self._events.put(("link", self.number, live_wire.parse(payload)))
        except Closed as exc:
            reason = f"closed_{exc.code}"
        except (WebSocketError, OSError, ValueError):
            reason = "broken"
        self._ws.close()
        for end in (self._wake_r, self._wake_w):
            try:
                end.close()
            except OSError:
                pass
        self._events.put(("link_closed", self.number, reason))


# The conversation ------------------------------------------------------------------------------


class Conversation:
    def __init__(self, settings: Settings, plan: BotPlan, base: Path) -> None:
        self.settings, self.plan, self.base = settings, plan, base
        self.events: queue.Queue = queue.Queue()
        self.started = time.time()
        self.state = "starting"
        self.beats = 0
        self.last_beat = 0.0
        self.leg: Leg | None = None
        self.leg_connected = False
        self.active: Link | None = None
        self.next: Link | None = None
        self.links = 0
        self.handle: str | None = None
        self.renew_due = False
        self.renew_deadline: float | None = None
        self.renew_attempts = 0
        self.renew_retry_at = 0.0
        self.next_ready_at: float | None = None
        self.renewals = 0
        self.renewal_failures = 0
        self.renewing = False
        self.forced_swaps = 0
        # Audio and turn state.
        self.pending_frames: list[bytes] = []
        self.turn_open = False
        self.playing = False
        self.awaiting_reply = False
        self.last_content = time.monotonic()
        self.last_caller_text = 0.0
        self.caller_loud_at = 0.0
        self.caller_speaking = False
        self.loud_frames = 0
        self.quiet_since = time.monotonic()
        self.next_started = 0.0
        self.queue_ms_max = 0
        self.await_play: float | None = None
        self.clear_sent: float | None = None
        self.kickoff: float | None = None
        # What goes into the result.
        self.result: str | None = None
        self.reason: str | None = None
        self.chosen: tuple[str, str] | None = None
        """(kind, value): ("route", route id), ("end", reason) or ("error", code)."""
        self.chosen_at = 0.0
        self.mood: str | None = None
        self.collections: dict[str, dict[str, str]] = {}
        self.invalid_routes = 0
        self.invalid_ends = 0
        self.invalid_details = 0
        self.actions = 0
        # The model's current sentence (turn): when its first audio came, and that audio.
        self.turn_began = 0.0
        self.turn_audio: list[bytes] = []
        self.turn_audio_bytes = 0
        # Confirmation before routing (hold, caller_confirmed).
        self.pending: str | None = None
        self.pending_tail_until = 0.0
        self.pending_asked = False
        self.pending_audible_at = 0.0
        self.pending_audio_until = 0.0
        self.pending_turn_ended = False
        self.pending_heard = False
        self.pending_turn_seen = False
        self.pending_caller_seen = False
        self.pending_frames_seen = 0
        self.confirm_frames = 0
        self.confirm_burst = False
        self.confirm_loud_at = 0.0
        self.route_holds = 0
        self.unheard_holds = 0
        self.confirmed = False
        # The helper's own barge-in (local_barge_in).
        self.play_until = 0.0
        self.play_loud = 0
        self.play_loud_at = 0.0
        self.play_loud_began = 0.0
        self.barge_ins_local = 0
        self.drop_turn_audio = False
        self.turns: list[dict] = []
        self.turns_dropped = 0
        self.caller_text: list[str] = []
        self.ai_text: list[str] = []
        self.ready_ms: int | None = None
        self.first_audio_ms: int | None = None
        self.pipeline_ms: list[int] = []
        self.barge_stop_ms: list[int] = []
        self.barge_ins = 0
        self.audio_gaps = 0
        self.stats = (0, 0, 0, 0)
        self.usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        self.done = False

    # Files -----------------------------------------------------------------------------------

    def path(self, suffix: str) -> Path:
        return self.base.with_name(self.base.name + suffix)

    def write_atomic(self, suffix: str, text: str) -> None:
        temporary = self.path(suffix + ".tmp")
        temporary.write_text(text, encoding="ascii")
        os.replace(temporary, self.path(suffix))

    def beat(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.last_beat < HEARTBEAT_SECONDS:
            return
        self.last_beat = now
        self.beats += 1
        link_ms = int((now - self.active.last_rx) * 1000) if self.active else 0
        self.write_atomic(
            ".hb",
            f"{self.beats} {int(time.time() * 1000)} {self.state} {link_ms} {self.stall_ms(now)}"
            f" {self.silent_ms(now)}\n",
        )

    def silent_ms(self, now: float) -> int:
        """How long the caller has made no sound, counted from the end of the model's own speech.
        The call script decides what it means."""
        if self.state != "talking" or self.playing or self.turn_open or self.chosen:
            return 0
        return int((now - max(self.quiet_since, self.caller_loud_at)) * 1000)

    def caller_tick(self, now: float) -> None:
        """The caller stopped speaking (heard here, by loudness): an answer is owed from now,
        whether or not the service ever sends a transcription."""
        if self.caller_speaking and now - self.caller_loud_at > CALLER_QUIET_SECONDS:
            self.caller_speaking = False
            if self.loud_frames >= LOCAL_SPEECH_FRAMES and not self.turn_open and not self.chosen:
                self.awaiting_reply = True
                self.last_caller_text = max(self.last_caller_text, self.caller_loud_at)
            self.loud_frames = 0

    def stall_ms(self, now: float) -> int:
        """How long the service has owed the caller audio: the rest of a sentence it began (and
        playback has run out), or an answer to what it heard the caller say."""
        if self.chosen or self.state != "talking":
            return 0
        if self.turn_open and not self.playing:
            return int((now - self.last_content) * 1000)
        if self.awaiting_reply and not self.playing:
            return int((now - self.last_caller_text) * 1000)
        return 0

    # Transcript ------------------------------------------------------------------------------

    def close_turn(self, speaker: str) -> None:
        parts = self.caller_text if speaker == "caller" else self.ai_text
        text = clean_text("".join(parts))
        parts.clear()
        if not text:
            return
        if len(self.turns) >= TURNS_MAX:
            del self.turns[TURNS_KEPT_FROM_START]
            self.turns_dropped += 1
        self.turns.append({"ms": int(time.time() * 1000), "speaker": speaker, "text": text})

    # The service -----------------------------------------------------------------------------

    def open_link(self, *, resume: bool) -> Link:
        """Connect and send the setup. Blocking; raises WebSocketError or OSError."""
        settings = self.settings
        url = settings.endpoint or live_wire.endpoint_url(settings.location)
        ws = connect(
            url,
            headers=live_wire.auth_headers(access_token(settings)),
            timeout=settings.ready_timeout_ms / 1000 + 1,
        )
        self.links += 1
        link = Link(self.links, ws, self.events)
        instructions = self.plan.instructions
        if resume and not self.handle:
            # The service gave no handle to resume by: the new session gets the talk so far.
            recap = [f"{turn['speaker']}: {turn['text']}" for turn in self.turns[-RECAP_TURNS:]]
            instructions += (
                "\n\nThe call is already under way; do not greet again. So far:\n"
                + "\n".join(recap)[-RECAP_CHARACTERS:]
            )
        link.send(
            live_wire.setup_message(
                model=live_wire.model_path(
                    settings.project, settings.location, self.plan.model or settings.model
                ),
                instructions=instructions,
                voice=self.plan.voice,
                language=self.plan.language,
                declarations=self.plan.declarations(),
                temperature=self.plan.temperature,
                allow_interrupting=self.plan.allow_interrupt,
                resume_handle=self.handle if resume else None,
            )
        )
        return link

    def start_renewal(self) -> None:
        self.renew_attempts += 1
        self.renew_retry_at = time.monotonic() + 1.0

        def run() -> None:
            try:
                self.events.put(("renewal_link", self.open_link(resume=True)))
            except Exception:  # noqa: BLE001 - any failure is one failed attempt
                self.events.put(("renewal_failed",))

        threading.Thread(target=run, daemon=True).start()

    def swap(self) -> None:
        """The renewed connection takes over; the old one is closed. When that cuts off an answer
        the old connection owed or had begun, the resumed session is asked for it again."""
        owed = self.turn_open or self.awaiting_reply
        old, self.active, self.next = self.active, self.next, None
        self.next_ready_at = None
        self.renew_due, self.renew_deadline, self.renew_attempts = False, None, 0
        self.renewals += 1
        self.pending_frames.clear()
        if old:
            old.close()
        if owed:
            now = time.monotonic()
            self.close_turn("bot")
            self.turn_open, self.await_play = False, None
            self.awaiting_reply, self.last_caller_text, self.last_content = True, now, now
            self.forced_swaps += 1
            self.drop_turn_audio = False
            text = (
                "The connection was renewed while you were answering. Do not greet again: "
                "answer the caller's last request now."
            )
            if self.pending is not None and not self.pending_heard:
                self.pending_asked = self.pending_turn_ended = False
                self.pending_tail_until = 0.0
                text += (
                    " You were waiting for the caller to confirm where you are about to "
                    "send them: ask them again and wait for their answer."
                )
            self.active.send(live_wire.text_turn(text))

    def renewal_tick(self, now: float) -> None:
        if self.chosen or not self.active or self.state != "talking":
            return
        if self.next is not None and self.next_ready_at is None:
            if now - self.next_started >= RENEWAL_SETUP_SECONDS:
                self.next.close()
                self.next = None
                self.renewal_failures += 1
            return
        if self.next is not None:
            pause = (
                not self.turn_open
                and not self.playing
                and not self.awaiting_reply
                and now - self.last_caller_text > 1.0
                and now - self.caller_loud_at > CALLER_QUIET_SECONDS
            )
            forced = (
                self.renew_deadline is not None and now >= self.renew_deadline - 2.0
            ) or now - self.next_ready_at >= SWAP_FORCE_SECONDS
            if pause or forced:
                self.swap()
            return
        due = self.renew_due or now - self.active.opened >= self.settings.renew_after_seconds
        if (
            due
            and self.next is None
            and not self.renewing
            and self.renew_attempts < RENEWAL_ATTEMPTS
            and now >= self.renew_retry_at
        ):
            self.renewing = True
            self.start_renewal()

    def choose(self, kind: str, value: str, reason: str | None = None) -> None:
        """The conversation's decision: ("route", id), ("end", reason) or ("error", code). The
        model's last sentence may still finish (the wrap-up), then the helper ends."""
        if self.chosen:
            return
        self.chosen = (kind, value)
        self.chosen_at = time.monotonic()
        self.result = kind
        self.reason = reason if kind != "error" else value

    def owe_reply(self, now: float) -> None:
        """A tool answer the model has to speak after: the stall deadline runs from now."""
        self.awaiting_reply, self.last_caller_text = True, now

    # Confirmation before routing (ported unchanged) -------------------------------------------

    def hold(self, route: str, now: float) -> None:
        waited = self.pending is None or (self.pending_turn_seen and self.pending_caller_seen)
        self.unheard_holds = 0 if waited else self.unheard_holds + 1
        self.route_holds += 1
        self.pending = route
        self.pending_tail_until = now + CONFIRM_TAIL_SECONDS if self.turn_open else 0.0
        self.pending_asked = self.pending_turn_ended = False
        self.pending_heard = self.pending_turn_seen = self.pending_caller_seen = False
        self.pending_frames_seen = self.confirm_frames = 0
        self.confirm_burst = False
        self.awaiting_reply, self.last_caller_text = True, now

    def caller_confirmed(self, route: str) -> bool:
        return (
            self.pending == route
            and self.pending_asked
            and self.pending_turn_ended
            and self.pending_heard
        )

    def answer_counts(self, now: float) -> bool:
        return (
            self.pending is not None
            and self.pending_asked
            and now >= self.pending_audible_at + CONFIRM_PATH_SECONDS
        )

    def play(self, audio: bytes, now: float) -> None:
        starts = max(self.play_until, now)
        self.play_until = starts + len(audio) / (2 * live_wire.AUDIO_OUT_RATE)
        if self.pending is not None and now >= self.pending_tail_until:
            if not self.pending_asked:
                self.pending_asked, self.pending_audible_at = True, starts
                self.confirm_frames, self.confirm_burst = 0, False
            self.pending_audio_until = self.play_until
        if self.leg:
            self.leg.audio(audio)

    def stop_playback(self, now: float) -> None:
        self.clear_sent = now
        self.leg.clear()
        if self.pending is not None and self.pending_asked:
            whole = self.pending_audio_until - self.pending_audible_at
            if now - self.pending_audible_at < whole * CONFIRM_HEARD_PART:
                self.pending_asked = self.pending_turn_ended = self.pending_heard = False
                self.confirm_frames, self.confirm_burst = 0, False
        self.play_until = now
        self.play_loud = 0

    def turn_over(self) -> None:
        if self.pending is not None:
            self.pending_turn_seen = True
            self.pending_tail_until = 0.0
            if self.pending_asked:
                self.pending_turn_ended = True

    def local_barge_in(self, now: float, text: str) -> None:
        if not (
            self.plan.allow_interrupt
            and self.leg
            and not self.chosen
            and (self.playing or self.await_play is not None)
            and self.play_loud >= BARGE_LOUD_FRAMES
            and now - self.play_loud_at <= BARGE_TEXT_SECONDS
            and spoken_words(text)
        ):
            return
        reply = self.turn_began > self.play_loud_began
        if reply and self.turn_audio_bytes > REPLAY_SECONDS * 2 * live_wire.AUDIO_OUT_RATE:
            return
        self.barge_ins += 1
        self.barge_ins_local += 1
        if not reply and self.turn_open:
            self.drop_turn_audio = True
            self.turn_open = False
            self.close_turn("bot")
        self.await_play = None
        self.stop_playback(now)
        if reply:
            for audio in self.turn_audio:
                self.play(audio, now)
            if not self.turn_open:
                self.turn_over()

    def fail(self, reason: str) -> None:
        if self.result is None or self.chosen is None:
            self.result, self.reason = "error", reason
        self.done = True

    # The three actions (contract B5) ---------------------------------------------------------

    def on_tool(self, link: Link, event: live_wire.Event, now: float) -> None:
        if self.chosen:
            return  # the decision is made: nothing more is acted on (or answered)
        self.actions += 1
        args = event.args
        mood = args.get("caller_mood")
        if isinstance(mood, str) and mood in live_wire.MOODS:
            self.mood = mood
        self.last_content = now
        name = event.name

        def answer(response: dict) -> None:
            link.send(live_wire.tool_response(event.call_id, name, response))

        if name == live_wire.ROUTE and not self.plan.only_end:
            self.on_route(answer, args.get("route_id"), now)
        elif name == live_wire.SAVE and not self.plan.only_end:
            saved, problem = check_details(self.plan, args.get("collect_id"), args.get("fields"))
            if problem:
                answer({"error": problem})
                self.invalid_details += 1
                if self.invalid_details >= INVALID_DETAILS_LIMIT:
                    self.choose("error", "invalid_details")
                else:
                    self.owe_reply(now)
            else:
                # A second save for the same purpose replaces the first (the caller corrected it).
                self.collections[args["collect_id"]] = saved
                self.invalid_details = 0
                answer({"result": "saved"})
                self.owe_reply(now)
        elif name == live_wire.END:
            reason = args.get("reason")
            if isinstance(reason, str) and reason in live_wire.END_REASONS:
                self.awaiting_reply = False
                answer({"result": "ok"})
                self.choose("end", reason)
            else:
                self.invalid_ends += 1
                answer({"error": "unknown reason; use one of the listed ones"})
                if self.invalid_ends >= INVALID_END_LIMIT:
                    self.choose("end", "done", "invalid_end_reason")
                else:
                    self.owe_reply(now)
        else:
            answer({"error": "that action is not available"})
            self.owe_reply(now)

    def on_route(self, answer, route: object, now: float) -> None:
        valid = isinstance(route, str) and route in self.plan.routes
        if not valid:
            answer({"error": "unknown route_id; choose a listed one"})
            self.invalid_routes += 1
            if self.invalid_routes >= INVALID_ROUTE_LIMIT:
                self.choose("error", "invalid_route")
            else:
                self.owe_reply(now)
            return
        self.awaiting_reply = False
        if not self.plan.confirm_before_routing:
            answer({"result": "ok"})
            self.choose("route", route)
        elif self.caller_confirmed(route):
            answer({"result": "ok"})
            self.confirmed = True
            self.choose("route", route)
        else:
            self.hold(route, now)
            if self.unheard_holds >= UNCONFIRMED_ROUTE_LIMIT:
                # The model keeps calling without waiting for the caller. It gets no answer (one
                # would only make it speak again): the call script handles it as a failure.
                self.choose("error", "unconfirmed_route")
            else:
                answer(live_wire.hold_response())

    # Events ----------------------------------------------------------------------------------

    def on_link(self, number: int, events: list[live_wire.Event]) -> None:
        link = self.active if self.active and self.active.number == number else None
        if link is None:
            if self.next and self.next.number == number:
                for event in events:
                    if event.kind == "setup_complete":
                        self.next.ready = True
                        self.next_ready_at = time.monotonic()
                    elif event.kind == "resume_handle":
                        self.handle = event.text
            return
        now = time.monotonic()
        for event in events:
            kind = event.kind
            if kind == "setup_complete":
                link.ready = True
                if self.state == "starting":
                    self.state = "ready"
                    self.ready_ms = int((time.time() - self.started) * 1000)
                    self.beat(force=True)
            elif kind == "audio":
                if self.drop_turn_audio:
                    continue
                if self.caller_text:
                    self.close_turn("caller")
                if not self.turn_open:
                    self.turn_open = True
                    self.turn_began = now
                    self.turn_audio, self.turn_audio_bytes = [], 0
                    if not self.playing and self.await_play is None:
                        self.await_play = now
                self.awaiting_reply = False
                self.last_content = now
                self.turn_audio_bytes += len(event.audio)
                if self.turn_audio_bytes <= REPLAY_SECONDS * 2 * live_wire.AUDIO_OUT_RATE:
                    self.turn_audio.append(event.audio)
                else:
                    self.turn_audio = []
                self.play(event.audio, now)
            elif kind == "interrupted":
                if self.drop_turn_audio:
                    self.drop_turn_audio = False
                else:
                    self.turn_open = False
                    self.await_play = None
                    self.close_turn("bot")
                    if self.plan.allow_interrupt and self.leg:
                        self.barge_ins += 1
                        self.stop_playback(now)
                self.turn_over()
            elif kind == "turn_complete":
                if self.drop_turn_audio:
                    self.drop_turn_audio = False
                else:
                    self.turn_open = False
                    self.last_content = now
                    self.close_turn("bot")
                self.turn_over()
            elif kind == "caller_text":
                self.caller_text.append(event.text)
                self.last_caller_text = now
                self.awaiting_reply = True
                self.local_barge_in(now, event.text)
                if self.pending is not None and spoken_words(event.text):
                    self.pending_caller_seen = True
                    if self.pending_turn_ended and self.answer_counts(now):
                        self.pending_heard = True
                route = handoff_route(self.plan, "".join(self.caller_text))
                if route and not self.chosen:
                    # A hand-off phrase: the route is decided here, not by the model.
                    self.close_turn("caller")
                    if self.leg:
                        self.leg.clear()
                    self.choose("route", route, "handoff_phrase")
                    self.done = True
            elif kind == "ai_text":
                if self.caller_text:
                    self.close_turn("caller")
                self.ai_text.append(event.text)
                self.awaiting_reply = False
            elif kind == "tool_call":
                self.on_tool(link, event, now)
            elif kind == "go_away":
                self.renew_due = True
                self.renew_deadline = now + max(event.seconds, 0.0)
            elif kind == "resume_handle":
                self.handle = event.text
            elif kind == "usage":
                for name, value in event.usage.items():
                    self.usage[name] += value

    def on_link_closed(self, number: int, reason: str) -> None:
        if self.next and self.next.number == number:
            self.next, self.next_ready_at, self.renewing = None, None, False
            self.renewal_failures += 1
        elif self.active and self.active.number == number:
            if self.chosen:
                self.done = True
            elif self.next and self.next.ready:
                self.swap()
            elif self.state == "starting":
                self.fail(
                    "setup_rejected" if reason.startswith("closed_") else "provider_" + reason
                )
            else:
                self.fail("provider_" + reason)

    def on_leg(self, message: bytes) -> None:
        kind, now = message[:1], time.monotonic()
        if kind == b"a":
            if self.chosen or not self.active or not self.active.ready:
                return
            self.pending_frames.append(message[1:])
            sparse = memoryview(message)[1 : 1 + (len(message) - 1) // 16 * 16].cast("h")[::8]
            if sparse and sum(map(abs, sparse)) > CALLER_LOUD_LEVEL * len(sparse):
                self.caller_loud_at = now
                self.caller_speaking = True
                self.loud_frames += 1
                if self.playing:
                    if not self.play_loud or now - self.play_loud_at > CALLER_QUIET_SECONDS:
                        self.play_loud_began = now
                    self.play_loud += 1
                    self.play_loud_at = now
                if self.pending is not None:
                    if now - self.confirm_loud_at > CALLER_QUIET_SECONDS:
                        self.pending_frames_seen = self.confirm_frames = 0
                        self.confirm_burst = self.answer_counts(now)
                    self.confirm_loud_at = now
                    self.pending_frames_seen += 1
                    if self.pending_frames_seen >= CONFIRM_SPEECH_FRAMES:
                        self.pending_caller_seen = True
                    if self.confirm_burst and self.answer_counts(now):
                        self.confirm_frames += 1
                        if self.confirm_frames >= CONFIRM_SPEECH_FRAMES:
                            self.pending_heard = True
            if len(self.pending_frames) >= FRAMES_PER_MESSAGE:
                self.active.send(live_wire.audio_message(b"".join(self.pending_frames)))
                self.pending_frames.clear()
        elif kind == b"p":
            self.playing = True
            self.play_loud = 0
            if self.await_play is not None:
                self.pipeline_ms.append(int((now - self.await_play) * 1000))
                self.await_play = None
            if self.first_audio_ms is None and self.kickoff is not None:
                self.first_audio_ms = int((now - self.kickoff) * 1000)
        elif kind == b"e":
            self.playing = False
            self.play_until = now
            self.play_loud = 0
            self.quiet_since = now
            if self.awaiting_reply:
                self.last_caller_text = max(self.last_caller_text, now)
            if self.turn_open:
                self.audio_gaps += 1
                self.await_play = None
        elif kind == b"c" and self.clear_sent is not None:
            self.barge_stop_ms.append(int((now - self.clear_sent) * 1000))
            self.clear_sent = None
            self.playing = False
        elif kind == b"s" and len(message) == 17:
            self.stats = tuple(int.from_bytes(message[i : i + 4], "little") for i in (1, 5, 9, 13))
            self.queue_ms_max = max(self.queue_ms_max, self.stats[0])

    def handle_event(self, item: tuple) -> None:
        kind = item[0]
        if kind == "link":
            self.on_link(item[1], item[2])
        elif kind == "link_closed":
            self.on_link_closed(item[1], item[2])
        elif kind == "leg":
            self.on_leg(item[1])
        elif kind == "leg_connected":
            self.leg_connected = True
            self.state = "talking"
            self.kickoff = time.monotonic()
            self.last_content = self.quiet_since = self.kickoff
            if self.active:
                self.active.send(live_wire.text_turn(self.plan.kickoff))
                self.awaiting_reply, self.last_caller_text = True, self.kickoff
            self.beat(force=True)
        elif kind == "leg_closed":
            # The call script stopped the audio leg: a key, a hang-up or one of its deadlines.
            if self.result is None:
                self.result, self.reason = "cancelled", None
            self.done = True
        elif kind == "renewal_link":
            self.renewing = False
            self.next = item[1]
            self.next_started = time.monotonic()
        elif kind == "renewal_failed":
            self.renewing = False
            self.renewal_failures += 1

    # The run ---------------------------------------------------------------------------------

    def run(self) -> None:
        self.beat(force=True)
        self.leg = Leg(self.path(".sock"), self.events)
        try:
            self.active = self.open_link(resume=False)
        except (WebSocketError, OSError, ValueError, KeyError, RuntimeError) as exc:
            token_problem = not isinstance(exc, WebSocketError)
            self.fail("token_failed" if token_problem else "connect_failed")
        leg_wait_until = None
        while not self.done:
            try:
                self.handle_event(self.events.get(timeout=0.1))
                while not self.done:
                    self.handle_event(self.events.get_nowait())
            except queue.Empty:
                pass
            now = time.monotonic()
            if self.path(".cancel").exists():
                self.result = self.result or "cancelled"
                break
            if self.state == "ready" and not self.leg_connected:
                leg_wait_until = leg_wait_until or now + 10.0
                if now >= leg_wait_until:
                    self.fail("audio_leg_never_connected")
            if self.chosen and not self.done:
                quiet = not self.playing and now - self.last_content >= WRAP_UP_QUIET_SECONDS
                if quiet or now - self.chosen_at >= WRAP_UP_LIMIT_SECONDS:
                    self.done = True
            self.caller_tick(now)
            self.renewal_tick(now)
            self.beat()
        self.finish()

    def result_value(self) -> dict:
        self.close_turn("caller")
        self.close_turn("bot")
        kind, value = self.chosen or (None, None)
        pipeline = self.pipeline_ms
        confirm = self.plan.confirm_before_routing
        return {
            "result": self.result or "error",
            "route": value if kind == "route" else None,
            "end_reason": value if kind == "end" else None,
            "mood": self.mood,
            "reason": self.reason,
            "collections": [
                {"collect_id": cid, "fields": fields} for cid, fields in self.collections.items()
            ],
            "started_ms": int(self.started * 1000),
            "ended_ms": int(time.time() * 1000),
            "ready_ms": self.ready_ms,
            "first_audio_ms": self.first_audio_ms,
            "pipeline_ms": max(pipeline) if pipeline else None,
            "pipeline_ms_median": sorted(pipeline)[len(pipeline) // 2] if pipeline else None,
            "barge_ins": self.barge_ins,
            "barge_ins_local": self.barge_ins_local,
            "barge_stop_ms": max(self.barge_stop_ms) if self.barge_stop_ms else None,
            "renewals": self.renewals,
            "renewal_failures": self.renewal_failures,
            "forced_swaps": self.forced_swaps,
            "audio_gaps": self.audio_gaps,
            "queue_ms_max": self.queue_ms_max,
            "caller_frames_dropped": self.stats[1],
            "ai_audio_dropped_ms": self.stats[2],
            "invalid_routes": self.invalid_routes,
            "invalid_details": self.invalid_details,
            "actions": self.actions,
            "route_holds": self.route_holds if confirm else None,
            "confirmed": self.confirmed if confirm else None,
            "model": self.plan.model or self.settings.model,
            "voice": self.plan.voice,
            "turns_dropped": self.turns_dropped,
            "turns": self.turns,
            **self.usage,
        }

    def finish(self) -> None:
        self.state = "done"
        self.write_atomic(".result", "return " + to_lua(self.result_value()) + "\n")
        self.beat(force=True)
        if self.leg:
            self.leg.wake()
        # The call script closes the audio leg once it has read the result.
        deadline = time.monotonic() + 3.0
        while self.leg_connected and time.monotonic() < deadline:
            try:
                if self.events.get(timeout=0.1)[0] == "leg_closed":
                    break
            except queue.Empty:
                pass
        for link in (self.active, self.next):
            if link:
                link.close()
        if self.leg:
            self.leg.close()
        cancelled = self.path(".cancel").exists()
        time.sleep(0.1)
        leave_nothing(self.base, CANCELLED_GRACE_SECONDS if cancelled else RESULT_GRACE_SECONDS)


def write_error(base: Path, reason: str, turns: list | None = None) -> None:
    result = {"result": "error", "reason": reason, "collections": [], "turns": turns or []}
    temporary = base.with_name(base.name + ".result.tmp")
    try:
        temporary.write_text("return " + to_lua(result) + "\n", encoding="ascii")
        os.replace(temporary, base.with_name(base.name + ".result"))
    except OSError:
        pass


def main(settings: Settings, *, conversation_id: str, seq: int) -> int:
    """Run one conversation segment. Always leaves a result file unless the arguments themselves
    are wrong (the call script then falls back at its own deadline)."""
    if not (settings.enabled and CONVERSATION_ID.fullmatch(conversation_id) and 1 <= seq <= 99):
        return 2
    base = settings.bab_dir / f"{conversation_id}.{seq}"
    sweep_stale(settings.bab_dir)
    conversation = None
    try:
        if not on_tmpfs(settings.bab_dir):
            raise PlanRefused("dir_not_tmpfs")
        plan_file = base.with_name(base.name + ".plan")
        raw = plan_file.read_bytes()
        try:
            plan_file.unlink()
        except OSError:
            pass
        plan = load_envelope(raw, confirm_default=settings.confirm_routing)
        conversation = Conversation(settings, plan, base)
        conversation.run()
    except PlanRefused as exc:
        write_error(base, "plan_refused_" + str(exc))
        leave_nothing(base, RESULT_GRACE_SECONDS)
        return 1
    except Exception as exc:  # noqa: BLE001 - whatever happens, the call script gets a result
        write_error(base, "helper_" + type(exc).__name__, conversation.turns if conversation else [])
        leave_nothing(base, RESULT_GRACE_SECONDS)
        return 1
    return 0
