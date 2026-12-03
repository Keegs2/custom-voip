"""The live voice service's wire shape: Gemini Live on Vertex AI (BidiGenerateContent).

Everything that depends on the provider's message and field names is in this one file, so it can
be corrected against the real service without touching the helper (converse.py).

Ported from the Granite IVR engine (agent/granite_ivr/live_wire.py). Changes: three tools built
from the bot's plan instead of one (contract B5: `route_call`, `save_details`,
`end_conversation`, each with enums taken from the plan), the plan's language and temperature,
and tool answers that name the tool they answer.

What is proved and what is not (the reference's own record, 2026-11-30, us-east1, model
`gemini-live-2.5-flash-native-audio`): the endpoint path and a setup message of this shape were
accepted (`setupComplete`) and a conversation ran with audio both ways. Not proved against the
real service: three function declarations in one setup, an OBJECT parameter with properties
(`save_details.fields`), `temperature`, whether each setup field does what it is set for
(accepted is not honoured), the tool call and tool response shapes and what the model does after
each, where the caller's transcription falls among the other messages, the `goAway.timeLeft`
format, session resumption and how `usageMetadata` reports audio tokens. The harness's fake
service (tests/fake_live.py) speaks exactly what this file speaks, so it proves the helper
against this file, not against Google.

Audio: 16-bit little-endian mono PCM, 16 kHz to the service and 24 kHz from it. G.711 is not
accepted, so FreeSWITCH's own resampler converts both ways (mod_bab_audio).
"""

import base64
import binascii
import json
from dataclasses import dataclass, field

AUDIO_IN_RATE = 16000
AUDIO_OUT_RATE = 24000
AUDIO_IN_MIME = f"audio/pcm;rate={AUDIO_IN_RATE}"
ROUTE = "route_call"
SAVE = "save_details"
END = "end_conversation"
ON_CALL = "on_call"
MOODS = ("positive", "neutral", "negative", "frustrated")
END_REASONS = ("done", "caller_asked", "do_not_call", "voicemail_reached", "cannot_help")
ENDPOINT = (
    "wss://{location}-aiplatform.googleapis.com/ws/"
    "google.cloud.aiplatform.v1.LlmBidiService/BidiGenerateContent"
)


def endpoint_url(location: str) -> str:
    return ENDPOINT.format(location=location)


def model_path(project: str, location: str, model: str) -> str:
    return f"projects/{project}/locations/{location}/publishers/google/models/{model}"


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _mood() -> dict:
    return {"type": "STRING", "enum": list(MOODS)}


def tools(
    *,
    routes: list[str],
    collects: dict[str, list[str]],
    only_end: bool = False,
) -> list[dict]:
    """The function declarations: exactly the actions the plan allows, enums from the plan.

    `routes` are the route ids the model may choose (with "on_call" when the plan has a roster);
    `collects` maps each collect id to its field ids. A tool whose enum would be empty is not
    declared at all. `only_end` declares `end_conversation` alone (the goodbye segment)."""
    declared = []
    if routes and not only_end:
        declared.append(
            {
                "name": ROUTE,
                "description": (
                    "Send the caller to one of the listed destinations. Call it once you know "
                    "where the caller wants to go."
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "route_id": {"type": "STRING", "enum": list(routes)},
                        "caller_mood": _mood(),
                    },
                    "required": ["route_id", "caller_mood"],
                },
            }
        )
    if collects and not only_end:
        field_ids = sorted({fid for fids in collects.values() for fid in fids})
        declared.append(
            {
                "name": SAVE,
                "description": (
                    "Save details the caller gave you, for one of the listed purposes. Only the "
                    "fields listed for that purpose, each as text."
                ),
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "collect_id": {"type": "STRING", "enum": list(collects)},
                        "fields": {
                            "type": "OBJECT",
                            "properties": {fid: {"type": "STRING"} for fid in field_ids},
                        },
                        "caller_mood": _mood(),
                    },
                    "required": ["collect_id", "fields", "caller_mood"],
                },
            }
        )
    declared.append(
        {
            "name": END,
            "description": "End the call, after you have said goodbye.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "reason": {"type": "STRING", "enum": list(END_REASONS)},
                    "caller_mood": _mood(),
                },
                "required": ["reason", "caller_mood"],
            },
        }
    )
    return declared


def setup_message(
    *,
    model: str,
    instructions: str,
    voice: str,
    language: str,
    declarations: list[dict],
    temperature: float | None = None,
    allow_interrupting: bool = True,
    resume_handle: str | None = None,
) -> str:
    """The first message on a connection. `resume_handle` continues an earlier connection's
    session (a renewal); None starts a new one that can be resumed later."""
    generation: dict = {
        "responseModalities": ["AUDIO"],
        "speechConfig": {
            "languageCode": language,
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}},
        },
    }
    if temperature is not None:
        generation["temperature"] = temperature
    setup: dict = {
        "model": model,
        "generationConfig": generation,
        "systemInstruction": {"parts": [{"text": instructions}]},
        "tools": [{"functionDeclarations": declarations}],
        "realtimeInputConfig": {
            "automaticActivityDetection": {"disabled": False},
            "activityHandling": (
                "START_OF_ACTIVITY_INTERRUPTS" if allow_interrupting else "NO_INTERRUPTION"
            ),
        },
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "sessionResumption": {"handle": resume_handle} if resume_handle else {},
        "contextWindowCompression": {"slidingWindow": {}},
    }
    return json.dumps({"setup": setup}, separators=(",", ":"))


def audio_message(pcm: bytes) -> str:
    """Caller audio, 16 kHz PCM."""
    data = base64.b64encode(pcm).decode("ascii")
    return '{"realtimeInput":{"audio":{"mimeType":"' + AUDIO_IN_MIME + '","data":"' + data + '"}}}'


def text_turn(text: str) -> str:
    """A typed turn from the helper itself (the cue to greet, or a renewal's prompt)."""
    return json.dumps(
        {
            "clientContent": {
                "turns": [{"role": "user", "parts": [{"text": text}]}],
                "turnComplete": True,
            }
        },
        separators=(",", ":"),
    )


def tool_response(call_id: str, name: str, response: dict) -> str:
    """The answer to one function call. `response` is the helper's own words: accepted
    ({"result": ...}), refused ({"error": ...}) or held (`hold_response`)."""
    return json.dumps(
        {"toolResponse": {"functionResponses": [{"id": call_id, "name": name, "response": response}]}},
        separators=(",", ":"),
    )


def hold_response() -> dict:
    """The answer to a `route_call` the helper holds (confirmation before routing): the caller
    was not sent anywhere. Not an error, so the model does not apologise for one. UNVERIFIED
    against the real service: that the model then speaks and waits, as told, is its behaviour."""
    return {
        "result": "not_sent",
        "reason": "the caller has not confirmed this destination yet",
        "next_step": (
            "Tell the caller in one short sentence where you are about to send them and ask if "
            "that is right. Then stop and wait for the caller's answer. Do not call "
            f"{ROUTE} again until the caller has answered. If they say yes, call {ROUTE} again "
            f"with the same route_id. If they say no or name somewhere else, call {ROUTE} with "
            "the destination they want."
        ),
    }


@dataclass
class Event:
    """One thing the service said. `kind` is one of: setup_complete, audio, interrupted,
    turn_complete, caller_text, ai_text, tool_call, tool_cancelled, go_away, resume_handle,
    usage."""

    kind: str
    audio: bytes = b""
    text: str = ""
    call_id: str = ""
    name: str = ""
    args: dict = field(default_factory=dict)
    seconds: float = 0.0
    usage: dict = field(default_factory=dict)


def _seconds(value: object) -> float:
    """A protobuf duration as JSON ("50s", "1.5s") or a number of seconds."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.rstrip("s"))
        except ValueError:
            return 0.0
    return 0.0


def _usage(value: dict) -> dict:
    def count(name: str) -> int:
        number = value.get(name)
        return number if isinstance(number, int) and not isinstance(number, bool) else 0

    return {
        "input_tokens": count("promptTokenCount"),
        "output_tokens": count("responseTokenCount") or count("candidatesTokenCount"),
        "total_tokens": count("totalTokenCount"),
    }


def parse(raw: bytes) -> list[Event]:
    """The events in one server message. Anything unknown or malformed is skipped: the helper
    acts only on what it understands."""
    try:
        message = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return []
    if not isinstance(message, dict):
        return []
    events: list[Event] = []
    if isinstance(message.get("setupComplete"), dict):
        events.append(Event("setup_complete"))
    content = message.get("serverContent")
    if isinstance(content, dict):
        if content.get("interrupted") is True:
            events.append(Event("interrupted"))
        turn = content.get("modelTurn")
        parts = turn.get("parts") if isinstance(turn, dict) else None
        for part in parts if isinstance(parts, list) else []:
            inline = part.get("inlineData") if isinstance(part, dict) else None
            if isinstance(inline, dict) and isinstance(inline.get("data"), str):
                try:
                    audio = base64.b64decode(inline["data"], validate=True)
                except (binascii.Error, ValueError):
                    continue
                if audio:
                    events.append(Event("audio", audio=audio))
        for name, kind in (
            ("inputTranscription", "caller_text"),
            ("outputTranscription", "ai_text"),
        ):
            spoken = content.get(name)
            if isinstance(spoken, dict) and isinstance(spoken.get("text"), str) and spoken["text"]:
                events.append(Event(kind, text=spoken["text"]))
        if content.get("turnComplete") is True:
            events.append(Event("turn_complete"))
    call = message.get("toolCall")
    calls = call.get("functionCalls") if isinstance(call, dict) else None
    for item in calls if isinstance(calls, list) else []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            args = item.get("args")
            events.append(
                Event(
                    "tool_call",
                    call_id=item["id"] if isinstance(item.get("id"), str) else "",
                    name=item["name"],
                    args=args if isinstance(args, dict) else {},
                )
            )
    if isinstance(message.get("toolCallCancellation"), dict):
        events.append(Event("tool_cancelled"))
    away = message.get("goAway")
    if isinstance(away, dict):
        events.append(Event("go_away", seconds=_seconds(away.get("timeLeft"))))
    update = message.get("sessionResumptionUpdate")
    if isinstance(update, dict) and update.get("resumable") is not False:
        handle = update.get("newHandle")
        if isinstance(handle, str) and handle:
            events.append(Event("resume_handle", text=handle))
    usage = message.get("usageMetadata")
    if isinstance(usage, dict):
        events.append(Event("usage", usage=_usage(usage)))
    return events
