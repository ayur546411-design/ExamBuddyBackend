"""
AdMob rewarded-ad server-side verification (SSV).

When a student finishes a rewarded ad, Google calls our callback URL with the reward details
and an ECDSA signature. We check the signature against Google's published keys, so the app
can't fake a reward. Docs: https://developers.google.com/admob/android/ssv
"""
from __future__ import annotations

import base64
import logging
import time
from typing import Optional

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

logger = logging.getLogger(__name__)

KEYS_URL = "https://www.gstatic.com/admob/reward/verifier-keys.json"
KEYS_TTL = 24 * 3600

_keys: dict[str, ec.EllipticCurvePublicKey] = {}
_keys_at = 0.0


def _b64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def load_keys(payload: dict) -> dict[str, ec.EllipticCurvePublicKey]:
    keys = {}
    for k in payload.get("keys", []):
        try:
            if k.get("pem"):
                key = serialization.load_pem_public_key(k["pem"].encode())
            else:
                key = serialization.load_der_public_key(base64.b64decode(k["base64"]))
            keys[str(k["keyId"])] = key
        except Exception as exc:
            logger.warning(f"[AdMob SSV] bad key {k.get('keyId')}: {exc}")
    return keys


async def _get_key(key_id: str) -> Optional[ec.EllipticCurvePublicKey]:
    global _keys, _keys_at
    if key_id not in _keys or time.time() - _keys_at > KEYS_TTL:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(KEYS_URL)
            resp.raise_for_status()
            _keys = load_keys(resp.json())
            _keys_at = time.time()
    return _keys.get(key_id)


def split_query(raw_query: str) -> tuple[bytes, str, str]:
    """(signed message, signature, key_id). The signed part is everything before '&signature='."""
    marker = "&signature="
    idx = raw_query.find(marker)
    if idx < 0:
        raise ValueError("no signature")
    message = raw_query[:idx].encode()
    rest = raw_query[idx + 1:]
    params = dict(p.split("=", 1) for p in rest.split("&") if "=" in p)
    return message, params.get("signature", ""), params.get("key_id", "")


def verify_with(key: ec.EllipticCurvePublicKey, message: bytes, signature: str) -> bool:
    try:
        key.verify(_b64url(signature), message, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError):
        return False


async def verify(raw_query: str) -> bool:
    message, signature, key_id = split_query(raw_query)
    if not signature or not key_id:
        return False
    key = await _get_key(key_id)
    return bool(key) and verify_with(key, message, signature)
