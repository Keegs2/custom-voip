/**
 * The verification recipe for `X-Crag-Signature` (contract K5), as shown
 * under Developers. Both samples were run against every case of
 * tests/fixtures/pv_signature_vectors.json; change them only with that file.
 */

export const VERIFY_NODE = `const crypto = require('crypto');

// payload: the raw request body (a Buffer) for POST, the full request URL for GET.
function verifyCragSignature(header, payload, secrets, toleranceSeconds = 300) {
  const pairs = header.split(',').map((part) => part.trim().split('='));
  const t = pairs.find(([name]) => name === 't')?.[1];
  const sent = pairs.filter(([name]) => name === 'v1').map(([, value]) => value);
  if (!t || Math.abs(Date.now() / 1000 - Number(t)) > toleranceSeconds) return false;

  return secrets.some((secret) => {
    const expected = crypto.createHmac('sha256', secret).update(\`\${t}.\`).update(payload).digest('hex');
    return sent.some(
      (value) => value.length === expected.length && crypto.timingSafeEqual(Buffer.from(value), Buffer.from(expected)),
    );
  });
}`;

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
