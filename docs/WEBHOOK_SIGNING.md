# Webhook signing: verifying `X-Crag-Signature`

Every request Programmable Voice sends to a customer's server is signed:
the requests for instructions (voice URL, fallback URL, `action` and
`<Redirect>` URLs, sent by the call engine) and the status and recording
callbacks (sent by the API). Verify the signature before acting on a request.

The developer-facing version of this page is in the portal at
`/docs/programmable-voice/webhooks`. The scheme is defined by contract K5
(`docs/PV_FOUNDATION_CONTRACT.md`) and implemented twice, in
`docker/api/src/pv/signing.py` and `docker/freeswitch/scripts/lib/pv_sign.lua`.
Both, and the samples below, are checked against
`tests/fixtures/pv_signature_vectors.json`.

## Headers

| Header | On | Value |
|---|---|---|
| `X-Crag-Signature` | every request | `t=<unix seconds>,v1=<hex>[,v1=<hex>]` |
| `X-Revup-Signature` | every request | The legacy signature (below), kept for existing integrations |
| `X-Crag-Call-Sid` | every request | The call SID |
| `X-Crag-Event-Id` | callbacks only | The delivery id (`/v2/webhooks/deliveries/<id>`); the same on every retry, new on a replay |

An account with no active signing secret receives **unsigned** requests (no
signature headers; the call's `fetch` event shows `signed: false`). When the
engine cannot read the secrets at all, it sends nothing rather than an
unsigned request (`signing_unavailable`).

## `X-Crag-Signature`

```
X-Crag-Signature: t=1765238400,v1=697bc30bca25fb6c0ff73adb19d54245001512a7aefb4875713479b264b1ea57
```

- `t` is when the request was signed, in seconds since 1970.
- Each `v1` is `HMAC-SHA256(secret, "<t>." + payload)` in lower-case hex. The
  secret is used as its UTF-8 text; it is not hex-decoded.
- `payload` is the **exact request body bytes** for POST and the **exact URL
  as requested**, query string included, for GET. Nothing is re-encoded: the
  bytes that are sent are the bytes that are signed.
- There is one `v1` per unretired secret, newest first: one normally, two
  during a rotation. A receiver accepts the request when any `v1` matches a
  secret it holds.
- Receivers should reject a `t` more than 300 seconds from their clock, and
  compare in constant time.
- Retries and replays are signed again when they are sent (a new `t`, the
  secrets active at that moment).

### Node

```js
const crypto = require('crypto');

// payload: the raw request body (a Buffer) for POST, the full request URL for GET.
function verifyCragSignature(header, payload, secrets, toleranceSeconds = 300) {
  const pairs = header.split(',').map((part) => part.trim().split('='));
  const t = pairs.find(([name]) => name === 't')?.[1];
  const sent = pairs.filter(([name]) => name === 'v1').map(([, value]) => value);
  if (!t || Math.abs(Date.now() / 1000 - Number(t)) > toleranceSeconds) return false;

  return secrets.some((secret) => {
    const expected = crypto.createHmac('sha256', secret).update(`${t}.`).update(payload).digest('hex');
    return sent.some(
      (value) => value.length === expected.length && crypto.timingSafeEqual(Buffer.from(value), Buffer.from(expected)),
    );
  });
}
```

### Python

```python
import hashlib
import hmac
import time


def verify_crag_signature(header, payload, secrets, tolerance_seconds=300):
    """payload: the raw request body (bytes) for POST, the full request URL (bytes) for GET."""
    t, sent = None, []
    for part in (header or "").split(","):
        name, _, value = part.strip().partition("=")
        if name == "t":
            t = value
        elif name == "v1":
            sent.append(value)
    if t is None or not t.isdigit() or abs(time.time() - int(t)) > tolerance_seconds:
        return False
    for secret in secrets:
        expected = hmac.new(secret.encode(), t.encode() + b"." + payload, hashlib.sha256).hexdigest()
        if any(hmac.compare_digest(value.encode(), expected.encode()) for value in sent):
            return True
    return False
```

Use the raw body: read the bytes before a framework parses the form. For a
GET, rebuild the URL as it was configured (scheme, host, path) plus the query
string exactly as received; a proxy must not change it.

### Known answer

| Field | Value |
|---|---|
| secret | `3f6c1d0a9b8e7f605142332415069788a1b2c3d4e5f60718293a4b5c6d7e8f90` |
| `t` | `1765238400` |
| method, URL | `POST https://example.com/hooks/status` |
| body | `CallSid=CA0123456789abcdef0123456789abcdef&AccountSid=ACexampleaccountsidexample00000000&From=%2B16175550100&To=%2B16175550199&CallStatus=completed` |
| **`X-Crag-Signature`** | `t=1765238400,v1=697bc30bca25fb6c0ff73adb19d54245001512a7aefb4875713479b264b1ea57` |
| **`X-Revup-Signature`** | `Sm8zlqF+k33rg8yJ6NNZHMy6pfqyhSR1ZZE62+jzP4M=` |

This is the first case of `tests/fixtures/pv_signature_vectors.json`; the
file has ten more (two secrets, GET, an empty body, non-ASCII values, `&` and
`=` in values).

## Signing secrets

A customer manages their own secrets in the portal (Programmable Voice,
Developers) or with `/v2/signing-secrets` as a signed-in portal user; an API
key cannot (403 `session_required`).

- A secret is 64 hex characters and is shown **once**, when it is created.
  Afterwards only its last four characters are shown.
- At most two secrets are active (409 `too_many_secrets`). The last active
  secret cannot be retired (409 `last_secret`).
- **Rotation without a gap:** add a second secret (requests now carry two
  `v1` values), deploy the receiver with the new secret, then retire the old
  one.
- A new customer gets a first secret automatically. A customer that existed
  before script `50_pv_delivery.sql` kept the value of
  `customers.webhook_signing_secret` as their first secret; that column is no
  longer read.
- Platform administrators: `GET /v1/customers/<id>/webhook-secret` lists a
  customer's secrets without their values, and
  `POST /v1/customers/<id>/webhook-secret/rotate` adds one and returns it once
  (the previous one stays active until it is retired).
- The engine reads secrets from the view `pv_fs_signing_secret` by customer
  id. A secret is never placed in a channel variable, an event, a log line or
  a CDR.

## The legacy header: `X-Revup-Signature`

Sent next to `X-Crag-Signature` on every signed request, computed with the
**newest** secret only. It has no timestamp, so it cannot detect a replayed
request. New receivers should verify `X-Crag-Signature`.

```
POST: base64( HMAC-SHA256(secret, url + key1 + value1 + key2 + value2 ...) )
GET:  base64( HMAC-SHA256(secret, url) )
```

- POST: `url` is the URL the request was sent to; the form fields are decoded,
  sorted by key in byte order, and each contributes its key immediately
  followed by its value, with no separators.
- GET: `url` is the full URL as requested (the parameters are in its query
  string); no fields are appended.
- The digest is standard base64 with padding.

### Node

```js
const crypto = require('crypto');

// POST: url is the URL the request was sent to, params are the decoded form fields.
// GET: url is the full URL as requested (with its query string), params is {}.
function verifyRevupSignature(header, url, params, secret) {
  const keys = Object.keys(params).sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)));
  const signed = url + keys.map((key) => key + params[key]).join('');
  const expected = crypto.createHmac('sha256', secret).update(signed).digest('base64');
  const sent = Buffer.from(header || '');
  return sent.length === expected.length && crypto.timingSafeEqual(sent, Buffer.from(expected));
}
```

### Python

```python
import base64
import hashlib
import hmac


def verify_revup_signature(header, url, params, secret):
    """POST: url is the URL the request was sent to, params are the decoded form fields.
    GET: url is the full URL as requested (with its query string), params is {}."""
    keys = sorted(params, key=lambda key: key.encode())
    signed = url + "".join(key + params[key] for key in keys)
    digest = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest()
    expected = base64.b64encode(digest)
    return hmac.compare_digest((header or "").encode(), expected)
```

### Known answer (legacy)

The vector this page has always published; it is unchanged
(`tests/test_pv_delivery_signing.py`, and the last case of the vectors file).

| Field | Value |
|---|---|
| secret | `testsecret` |
| method, URL | `POST https://example.com/voice` |
| params | `{"From": "+15551234", "To": "+15555678"}` |
| signed string | `https://example.com/voiceFrom+15551234To+15555678` |
| **`X-Revup-Signature`** | `+Lu6H/dr1/c+r08GN5S/CmXvska+2DZCcySrWXSSPiI=` |

Build-a-Bot completion webhooks use their own signature, also named
`X-Revup-Signature` (base64 HMAC-SHA256 of the URL followed by the raw body);
see `docs/BUILD_A_BOT_CONTRACT.md`.
