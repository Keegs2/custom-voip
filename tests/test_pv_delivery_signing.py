"""Webhook signing (contract K5): the shared vectors and the legacy header.

``tests/fixtures/pv_signature_vectors.json`` is the cross-check point with the
FreeSWITCH engine: the Lua signer is tested against the same file.
"""
import hashlib
import hmac
import json
from pathlib import Path

import pytest

import api_harness  # noqa: F401  (import path)
from pv import signing
from services.webhook_signing import SIGNATURE_HEADER, compute_signature, verify_signature

FIXTURE = Path(__file__).parent / "fixtures" / "pv_signature_vectors.json"
VECTORS = json.loads(FIXTURE.read_text(encoding="utf-8"))["vectors"]


def test_vector_file_covers_the_contract_cases():
    assert len(VECTORS) >= 8
    assert any(len(v["secrets"]) == 2 for v in VECTORS)
    assert any(v["method"] == "GET" for v in VECTORS)
    assert any(v["method"] == "POST" and v["body"] == "" for v in VECTORS)
    assert any(any(ord(ch) > 127 for ch in v["body"]) for v in VECTORS)
    assert any(any(("&" in val or "=" in val) for val in v["params"].values()) for v in VECTORS)
    assert len({v["name"] for v in VECTORS}) == len(VECTORS)


@pytest.mark.parametrize("vector", VECTORS, ids=[v["name"] for v in VECTORS])
def test_every_vector_passes(vector):
    body = vector["body"].encode("utf-8")
    assert body.hex() == vector["body_hex"]
    headers = signing.signature_headers(
        vector["secrets"], method=vector["method"], url=vector["url"],
        body=body, params=vector["params"], t=vector["t"])
    assert headers == vector["expected"]


@pytest.mark.parametrize("vector", VECTORS, ids=[v["name"] for v in VECTORS])
def test_vectors_are_what_the_scheme_says(vector):
    """An independent recomputation, so the file cannot drift with the code."""
    payload = bytes.fromhex(vector["signed_payload_hex"])
    expected = f"t={vector['t']}," + ",".join(
        "v1=" + hmac.new(s.encode(), payload, hashlib.sha256).hexdigest()
        for s in vector["secrets"])
    assert vector["expected"][signing.CRAG_SIGNATURE_HEADER] == expected
    signed = vector["url"] if vector["method"] == "GET" else vector["body"]
    assert payload == f"{vector['t']}.".encode() + signed.encode("utf-8")


def test_legacy_header_keeps_its_known_answer():
    """docs/WEBHOOK_SIGNING.md's published vector is unchanged, and the K5
    signer emits exactly that value in X-Revup-Signature."""
    known = "+Lu6H/dr1/c+r08GN5S/CmXvska+2DZCcySrWXSSPiI="
    params = {"From": "+15551234", "To": "+15555678"}
    assert compute_signature("testsecret", "https://example.com/voice", params) == known
    headers = signing.signature_headers(
        ["testsecret"], method="POST", url="https://example.com/voice",
        body=b"From=%2B15551234&To=%2B15555678", params=params, t=1)
    assert headers[SIGNATURE_HEADER] == known
    assert verify_signature("testsecret", "https://example.com/voice", params,
                            headers[SIGNATURE_HEADER])


def test_legacy_header_uses_the_newest_secret_only():
    headers = signing.signature_headers(
        ["newest", "older"], method="POST", url="https://example.com/x",
        body=b"a=1", params={"a": "1"}, t=5)
    assert headers[SIGNATURE_HEADER] == compute_signature("newest", "https://example.com/x", {"a": "1"})
    assert headers[signing.CRAG_SIGNATURE_HEADER].count("v1=") == 2


def test_no_secret_means_no_signature_headers():
    assert signing.signature_headers(
        [], method="POST", url="https://example.com/x", body=b"a=1", params={"a": "1"}, t=5) == {}
