"""Build-a-Bot settings (contract B9) and the gate the entrypoint runs before FreeSWITCH starts.

Ported from the Granite IVR engine's AI settings (config.py `ai_settings`) and launcher gate
(launcher.py `ai_gate`, `is_tmpfs`). Changes: the variable names are this product's (`BAB_*`),
the conversation cap and per-IVR settings are gone (owner: no usage limits), and the gate also
removes what an earlier run left in the directory.

A wrong setting never stops FreeSWITCH: it keeps Build-a-Bot off and says why. Messages name the
setting and the rule, never a value.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """A setting is wrong. The message names the setting, never its value."""


PROJECT = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
LOCATION = re.compile(r"^[a-z]+(-[a-z]+)?[0-9]?$|^global$")
MODEL = re.compile(r"^[a-z0-9][a-z0-9.-]{1,63}$")
PLAIN_PATH = re.compile(r"^/[A-Za-z0-9._/-]{1,80}$")
GOOGLE_HOST = re.compile(r"^wss://[a-z0-9-]+-aiplatform\.googleapis\.com/")
DEFAULT_LOCATION = "us-east1"
DEFAULT_MODEL = "gemini-live-2.5-flash-native-audio"
DEFAULT_DIR = "/dev/shm/bab"
MODULE = "/usr/local/freeswitch/lib/freeswitch/mod/mod_bab_audio.so"


@dataclass(frozen=True)
class Settings:
    enabled: bool
    project: str
    location: str
    model: str
    bab_dir: Path
    confirm_routing: bool
    endpoint: str
    """Empty: Google's endpoint for `location`. Set only for the test harness (a fake service)."""
    token_source: str
    """"gce" (the VM's service account, from the metadata server) or file:///path (tests)."""
    renew_after_seconds: int
    ready_timeout_ms: int
    """The call script's deadline for the service to take the setup (BAB_READY_TIMEOUT_MS). The
    helper bounds its own connect by it, plus a second."""


def _flag(env: dict, name: str, default: str) -> bool:
    value = env.get(name, default)
    if value not in ("true", "false"):
        raise ConfigError(f"{name} must be true or false")
    return value == "true"


def _int(env: dict, name: str, default: int, low: int, high: int) -> int:
    text = env.get(name, "")
    if text == "":
        return default
    if not text.isdigit():
        raise ConfigError(f"{name} must be a whole number")
    value = int(text)
    if not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}")
    return value


def settings(env: dict | None = None) -> Settings:
    """The settings from the environment. BAB_ENABLED is on only when it is exactly "true"
    (contract B1); with it on, the project is required."""
    env = dict(os.environ) if env is None else env
    enabled = env.get("BAB_ENABLED", "false") == "true"
    project = env.get("BAB_PROJECT", "")
    location = env.get("BAB_LOCATION", "") or DEFAULT_LOCATION
    model = env.get("BAB_MODEL", "") or DEFAULT_MODEL
    bab_dir = env.get("BAB_DIR", "") or DEFAULT_DIR
    endpoint = env.get("BAB_ENDPOINT", "")
    token_source = env.get("BAB_TOKEN_SOURCE", "") or "gce"
    if enabled and not PROJECT.match(project):
        raise ConfigError("BAB_PROJECT must be a Google Cloud project id")
    if not LOCATION.match(location):
        raise ConfigError("BAB_LOCATION must be a Google Cloud location")
    if not MODEL.match(model):
        raise ConfigError("BAB_MODEL must be a model name")
    if not PLAIN_PATH.match(bab_dir) or ".." in bab_dir.split("/") or bab_dir.endswith("/"):
        raise ConfigError("BAB_DIR must be a plain absolute path")
    if token_source != "gce" and not re.match(r"^file:///[A-Za-z0-9._/-]+$", token_source):
        raise ConfigError("BAB_TOKEN_SOURCE must be gce or file:///path")
    if endpoint:
        # The VM's token only ever goes to Google, over TLS. A plain ws:// endpoint (the test
        # harness's fake service) is accepted only with a file token.
        if token_source == "gce" and not GOOGLE_HOST.match(endpoint):
            raise ConfigError("BAB_ENDPOINT must be a googleapis.com wss:// address with a gce token")
        if not endpoint.startswith(("wss://", "ws://")):
            raise ConfigError("BAB_ENDPOINT must be a ws:// or wss:// address")
        if endpoint.startswith("ws://") and token_source == "gce":
            raise ConfigError("BAB_ENDPOINT may be ws:// only with a file token")
    return Settings(
        enabled=enabled,
        project=project,
        location=location,
        model=model,
        bab_dir=Path(bab_dir),
        confirm_routing=_flag(env, "BAB_CONFIRM_ROUTING", "true"),
        endpoint=endpoint,
        token_source=token_source,
        renew_after_seconds=_int(env, "BAB_RENEW_AFTER_SECONDS", 480, 5, 3600),
        ready_timeout_ms=_int(env, "BAB_READY_TIMEOUT_MS", 5000, 1000, 20000),
    )


def _unescape(field: str) -> str:
    """Mount points in /proc/self/mountinfo escape space, tab, newline and backslash as octal."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def on_tmpfs(path: Path, mountinfo: Path = Path("/proc/self/mountinfo")) -> bool:
    """Whether `path` lives on a tmpfs (memory only): the mount that holds it, the longest mount
    point that is the path or one of its parents, has the type tmpfs."""
    try:
        lines = mountinfo.read_text().splitlines()
    except OSError:
        return False
    target = str(path).rstrip("/") or "/"
    best, best_type = "", ""
    for line in lines:
        head, sep, tail = line.partition(" - ")
        fields = head.split(" ")
        if not sep or len(fields) < 5:
            continue
        point = _unescape(fields[4])
        inside = target == point or point == "/" or target.startswith(point.rstrip("/") + "/")
        if inside and len(point) >= len(best):
            best, best_type = point, tail.split(" ", 1)[0]
    return best_type == "tmpfs"


def gate(
    env: dict | None = None,
    module: Path = Path(MODULE),
    mountinfo: Path = Path("/proc/self/mountinfo"),
    clean: bool = False,
) -> tuple[Settings | None, str]:
    """Build-a-Bot may run only when BAB_ENABLED is true, every setting is valid, BAB_DIR exists
    on a tmpfs and the audio module is in the image. Returns the settings and "on", or None and
    why not. With `clean`, files an earlier run left in BAB_DIR are removed."""
    try:
        found = settings(env)
    except ConfigError as exc:
        return None, f"setting: {exc}"
    if not found.enabled:
        return None, "BAB_ENABLED is not true"
    if not found.bab_dir.is_dir():
        return None, "BAB_DIR does not exist"
    if not on_tmpfs(found.bab_dir, mountinfo):
        return None, "BAB_DIR is not a tmpfs"
    if not module.is_file():
        return None, "the audio module is not in the image"
    if clean:
        for leftover in found.bab_dir.iterdir():
            try:
                if leftover.is_file() or leftover.is_socket():
                    leftover.unlink()
            except OSError:
                pass
    return found, "on"
