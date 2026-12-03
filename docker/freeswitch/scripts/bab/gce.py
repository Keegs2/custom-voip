"""The VM's access token, from the Compute Engine metadata server (contract B9: no key stored).

Ported from the Granite IVR engine (agent/granite_ivr/gce.py), token part only. The token is
returned to the caller and never logged, written to a file or put in an error message.
"""

import json
import urllib.error
import urllib.request

METADATA = "http://169.254.169.254/computeMetadata/v1/"
TOKEN_PATH = "instance/service-accounts/default/token"


class MetadataError(RuntimeError):
    """The metadata server could not be read. The message names the error type only."""


def metadata(path: str, timeout: float = 3.0) -> str:
    request = urllib.request.Request(METADATA + path, headers={"Metadata-Flavor": "Google"})
    # The metadata server is link-local: never through a proxy from the environment.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.read(65536).decode()
    except (urllib.error.URLError, OSError, UnicodeDecodeError) as exc:
        raise MetadataError(f"metadata server read failed: {type(exc).__name__}") from None


def access_token(timeout: float = 3.0) -> str:
    """One access token for the VM's default service account (one per conversation: the helper
    lives for one call). Raises MetadataError when there is none."""
    try:
        body = json.loads(metadata(TOKEN_PATH, timeout))
        token = body["access_token"]
    except (ValueError, KeyError, TypeError):
        raise MetadataError("metadata server answer had no token") from None
    if not isinstance(token, str) or not token or any(c in token for c in "\r\n "):
        raise MetadataError("metadata server answer had no usable token")
    return token
