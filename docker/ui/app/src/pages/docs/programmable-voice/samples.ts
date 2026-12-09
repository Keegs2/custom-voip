/**
 * Code samples of the Programmable Voice documentation.
 *
 * Every sample here was run before it was written down: the API samples
 * against a stub that validates each request with the API's own request
 * models (`docker/api/src/pv/schemas.py`), the signature samples against every
 * case of `tests/fixtures/pv_signature_vectors.json`, and the two servers with
 * requests signed by the API's own signer (`pv/signing.py`). Change a sample
 * only together with a new run.
 *
 * `String.raw` keeps backslashes as written. No sample may contain a backtick
 * or a dollar sign followed by a brace.
 */

/** Shell variables every sample reads. */
export const ENVIRONMENT = String.raw`export CRAG_API="https://YOUR-PORTAL-HOST/api/v2"
export CRAG_ACCOUNT_SID="ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
export CRAG_API_KEY="crag_live_xxxxxxxxxxxx_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
export CRAG_FROM="+16175550100"   # one of your Programmable Voice numbers
export CRAG_TO="+16175550199"     # the phone that should ring`;

export const QUICKSTART_CURL = String.raw`# 1. Read the account. hello_url is a hosted document that says a sentence and hangs up.
HELLO_URL=$(curl -s "$CRAG_API/account" -H "Authorization: Bearer $CRAG_API_KEY" \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['hello_url'])")

# 2. Place the call. The answer is 201 at once, with the call in "queued".
curl -s -X POST "$CRAG_API/calls" \
  -H "Authorization: Bearer $CRAG_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d "{\"from\": \"$CRAG_FROM\", \"to\": \"$CRAG_TO\", \"url\": \"$HELLO_URL\"}"

# 3. Follow it. Replace the SID with call_sid from step 2.
curl -s "$CRAG_API/calls/CA0123456789abcdef0123456789abcdef" \
  -H "Authorization: Bearer $CRAG_API_KEY"`;

export const QUICKSTART_NODE = String.raw`// first-call.mjs. Node 18 or later. Run: node first-call.mjs
import { randomUUID } from 'node:crypto';

const api = process.env.CRAG_API;
const headers = {
  Authorization: 'Bearer ' + process.env.CRAG_API_KEY,
  'Content-Type': 'application/json',
};

async function request(method, path, body, extraHeaders = {}) {
  const res = await fetch(api + path, {
    method,
    headers: { ...headers, ...extraHeaders },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json();
  if (!res.ok) {
    const e = data.error;
    throw new Error(res.status + ' ' + e.code + ': ' + e.message + ' (' + e.request_id + ')');
  }
  return data;
}

const account = await request('GET', '/account');
let call = await request(
  'POST',
  '/calls',
  { from: process.env.CRAG_FROM, to: process.env.CRAG_TO, url: account.hello_url },
  { 'Idempotency-Key': randomUUID() },
);
console.log(call.call_sid, call.status);

const finished = ['completed', 'busy', 'no-answer', 'failed', 'canceled'];
while (!finished.includes(call.status)) {
  await new Promise((resolve) => setTimeout(resolve, 2000));
  call = await request('GET', '/calls/' + call.call_sid);
  console.log(call.status);
}
console.log('talk seconds:', call.duration_seconds, 'failure:', call.failure_reason);`;

export const QUICKSTART_PYTHON = String.raw`# first_call.py. Python 3.8 or later, standard library only. Run: python3 first_call.py
import json
import os
import time
import urllib.error
import urllib.request
import uuid

API = os.environ["CRAG_API"]
KEY = os.environ["CRAG_API_KEY"]


def request(method, path, body=None, idempotency_key=None):
    headers = {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.load(res)
    except urllib.error.HTTPError as err:
        e = json.load(err)["error"]
        raise SystemExit("%d %s: %s (%s)" % (err.code, e["code"], e["message"], e["request_id"]))


account = request("GET", "/account")
call = request(
    "POST",
    "/calls",
    {"from": os.environ["CRAG_FROM"], "to": os.environ["CRAG_TO"], "url": account["hello_url"]},
    idempotency_key=str(uuid.uuid4()),
)
print(call["call_sid"], call["status"])

finished = {"completed", "busy", "no-answer", "failed", "canceled"}
while call["status"] not in finished:
    time.sleep(2)
    call = request("GET", "/calls/" + call["call_sid"])
    print(call["status"])
print("talk seconds:", call["duration_seconds"], "failure:", call["failure_reason"])`;

export const AUTH_CURL = String.raw`# Bearer: the API key
curl -s "$CRAG_API/account" -H "Authorization: Bearer $CRAG_API_KEY"

# Basic: the account SID is the user name, the API key is the password
curl -s "$CRAG_API/account" -u "$CRAG_ACCOUNT_SID:$CRAG_API_KEY"`;

export const POINT_NUMBER_CURL = String.raw`# "+" is written %2B in a path
curl -s -X PATCH "$CRAG_API/numbers/%2B16175550100" \
  -H "Authorization: Bearer $CRAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"voice_url": "https://voice.example.com/voice", "status_callback": "https://voice.example.com/status", "status_callback_events": ["answered", "completed"]}'`;

export const ACTION_CURL = String.raw`# Hang up (any call that has not ended)
curl -s -X POST "$CRAG_API/calls/CA0123456789abcdef0123456789abcdef/actions" \
  -H "Authorization: Bearer $CRAG_API_KEY" -H "Content-Type: application/json" \
  -d '{"action": "hangup"}'

# Send the call to a new document (only while the call is in-progress)
curl -s -X POST "$CRAG_API/calls/CA0123456789abcdef0123456789abcdef/actions" \
  -H "Authorization: Bearer $CRAG_API_KEY" -H "Content-Type: application/json" \
  -d '{"action": "redirect", "url": "https://voice.example.com/next", "method": "POST"}'

# Send keypad digits into the call (only while the call is in-progress)
curl -s -X POST "$CRAG_API/calls/CA0123456789abcdef0123456789abcdef/actions" \
  -H "Authorization: Bearer $CRAG_API_KEY" -H "Content-Type: application/json" \
  -d '{"action": "send_digits", "digits": "1234#"}'`;

export const VERIFY_PYTHON = String.raw`import hashlib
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
    return False`;

export const LEGACY_NODE = String.raw`const crypto = require('crypto');

// POST: url is the URL the request was sent to, params are the decoded form fields.
// GET: url is the full URL as requested (with its query string), params is {}.
function verifyRevupSignature(header, url, params, secret) {
  const keys = Object.keys(params).sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)));
  const signed = url + keys.map((key) => key + params[key]).join('');
  const expected = crypto.createHmac('sha256', secret).update(signed).digest('base64');
  const sent = Buffer.from(header || '');
  return sent.length === expected.length && crypto.timingSafeEqual(sent, Buffer.from(expected));
}`;

export const LEGACY_PYTHON = String.raw`import base64
import hashlib
import hmac


def verify_revup_signature(header, url, params, secret):
    """POST: url is the URL the request was sent to, params are the decoded form fields.
    GET: url is the full URL as requested (with its query string), params is {}."""
    keys = sorted(params, key=lambda key: key.encode())
    signed = url + "".join(key + params[key] for key in keys)
    digest = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest()
    expected = base64.b64encode(digest)
    return hmac.compare_digest((header or "").encode(), expected)`;

/** Appended to the Node verification function to make a complete server. */
export const SERVER_NODE_BODY = String.raw`const http = require('http');

const SECRETS = process.env.CRAG_SIGNING_SECRETS.split(','); // one, or two while rotating
const PUBLIC_URL = process.env.PUBLIC_URL; // the origin your URLs use, for example https://voice.example.com

function document(...lines) {
  return ['<?xml version="1.0" encoding="UTF-8"?>', '<Response>', ...lines, '</Response>'].join('\n');
}

http
  .createServer((req, res) => {
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => {
      const body = Buffer.concat(chunks);
      // POST: the signature covers the raw body. GET: the full URL as it was requested.
      const payload = req.method === 'POST' ? body : Buffer.from(PUBLIC_URL + req.url);
      if (!verifyCragSignature(req.headers['x-crag-signature'] || '', payload, SECRETS)) {
        res.writeHead(403).end();
        return;
      }
      const form = new URLSearchParams(body.toString());

      if (req.url === '/status') {
        console.log(form.get('CallSid'), form.get('CallStatus'), 'sequence', form.get('SequenceNumber'));
        res.writeHead(204).end();
        return;
      }

      let xml;
      if (req.url === '/menu') {
        xml =
          form.get('Digits') === '1'
            ? document('  <Say>Connecting you to sales.</Say>', '  <Dial timeout="20">+16175550123</Dial>')
            : document('  <Say>Support is closed. Goodbye.</Say>', '  <Hangup/>');
      } else {
        xml = document(
          '  <Gather numDigits="1" timeout="5" action="/menu">',
          '    <Say>Press 1 for sales, or 2 for support.</Say>',
          '  </Gather>',
          '  <Say>We did not get a key. Goodbye.</Say>',
        );
      }
      res.writeHead(200, { 'Content-Type': 'text/xml' }).end(xml);
    });
  })
  .listen(3000);`;

/** Appended to the Python verification function to make a complete server. */
export const SERVER_PYTHON_BODY = String.raw`import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

SECRETS = os.environ["CRAG_SIGNING_SECRETS"].split(",")  # one, or two while rotating


def document(*lines):
    return "\n".join(['<?xml version="1.0" encoding="UTF-8"?>', "<Response>", *lines, "</Response>"])


class Voice(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        # The signature covers the raw body, exactly as received.
        if not verify_crag_signature(self.headers.get("X-Crag-Signature"), body, SECRETS):
            self.send_response(403)
            self.end_headers()
            return
        form = {name: values[0] for name, values in parse_qs(body.decode(), keep_blank_values=True).items()}

        if self.path == "/status":
            print(form.get("CallSid"), form.get("CallStatus"), "sequence", form.get("SequenceNumber"))
            self.send_response(204)
            self.end_headers()
            return

        if self.path == "/menu":
            if form.get("Digits") == "1":
                xml = document("  <Say>Connecting you to sales.</Say>", '  <Dial timeout="20">+16175550123</Dial>')
            else:
                xml = document("  <Say>Support is closed. Goodbye.</Say>", "  <Hangup/>")
        else:
            xml = document(
                '  <Gather numDigits="1" timeout="5" action="/menu">',
                "    <Say>Press 1 for sales, or 2 for support.</Say>",
                "  </Gather>",
                "  <Say>We did not get a key. Goodbye.</Say>",
            )
        data = xml.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


HTTPServer(("", 3000), Voice).serve_forever()`;

export const FIRST_DOCUMENT = String.raw`<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say>Thanks for calling. Press 1 for sales, or 2 for support.</Say>
  <Gather numDigits="1" timeout="5" action="https://voice.example.com/menu">
    <Say>Please choose now.</Say>
  </Gather>
  <Say>We did not get a key. Goodbye.</Say>
</Response>`;

export const ERROR_BODY = String.raw`{
  "error": {
    "code": "insufficient_scope",
    "message": "This request needs the calls:write scope.",
    "request_id": "req_5d1f0c3a9b7e4f2c8a6d0e1b2c3d4e5f",
    "doc_url": "/docs/programmable-voice/errors#insufficient_scope"
  }
}`;

export const LIST_BODY = String.raw`{
  "data": [ ... ],
  "next_cursor": "WyIyMDI2LTEyLTA5VDE1OjA0OjA1KzAwOjAwIiwiQ0EwMTIzIl0"
}`;

export const SIGNATURE_HEADER = String.raw`X-Crag-Signature: t=1765238400,v1=697bc30bca25fb6c0ff73adb19d54245001512a7aefb4875713479b264b1ea57`;
