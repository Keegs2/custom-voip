"""The voices of the live voice service (contract B4 ``GET /bots/voices``).

The 30 prebuilt voices the Gemini Live native-audio models speak with. The
``character`` is the one-word description the service publishes for each voice;
``recommended`` marks the voices that sound clearest on a narrow-band phone line.
"""
from __future__ import annotations

# (name, gender, character)
_VOICES: tuple[tuple[str, str, str], ...] = (
    ("Achernar", "female", "Soft"),
    ("Achird", "male", "Friendly"),
    ("Algenib", "male", "Gravelly"),
    ("Algieba", "male", "Smooth"),
    ("Alnilam", "male", "Firm"),
    ("Aoede", "female", "Breezy"),
    ("Autonoe", "female", "Bright"),
    ("Callirrhoe", "female", "Easy-going"),
    ("Charon", "male", "Informative"),
    ("Despina", "female", "Smooth"),
    ("Enceladus", "male", "Breathy"),
    ("Erinome", "female", "Clear"),
    ("Fenrir", "male", "Excitable"),
    ("Gacrux", "female", "Mature"),
    ("Iapetus", "male", "Clear"),
    ("Kore", "female", "Firm"),
    ("Laomedeia", "female", "Upbeat"),
    ("Leda", "female", "Youthful"),
    ("Orus", "male", "Firm"),
    ("Puck", "male", "Upbeat"),
    ("Pulcherrima", "female", "Forward"),
    ("Rasalgethi", "male", "Informative"),
    ("Sadachbia", "male", "Lively"),
    ("Sadaltager", "male", "Knowledgeable"),
    ("Schedar", "male", "Even"),
    ("Sulafat", "female", "Warm"),
    ("Umbriel", "male", "Easy-going"),
    ("Vindemiatrix", "female", "Gentle"),
    ("Zephyr", "female", "Bright"),
    ("Zubenelgenubi", "male", "Casual"),
)

RECOMMENDED = frozenset({"Kore", "Aoede", "Sulafat", "Charon", "Achird", "Puck"})

VOICE_IDS = frozenset(name for name, _, _ in _VOICES)

DEFAULT_VOICE = "Kore"


def list_voices() -> list[dict]:
    """The registry, recommended voices first, then alphabetical."""
    rows = [
        {"id": name, "name": name, "gender": gender, "character": character,
         "recommended": name in RECOMMENDED}
        for name, gender, character in _VOICES
    ]
    return sorted(rows, key=lambda v: (not v["recommended"], v["name"]))


def is_voice(value: object) -> bool:
    return isinstance(value, str) and value in VOICE_IDS
