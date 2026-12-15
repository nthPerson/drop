import json
import os

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from drop.server import webpush as W


def _subscriber():
    private = ec.generate_private_key(ec.SECP256R1())
    return private, W.public_bytes(private), os.urandom(16)


def test_encrypt_round_trips_with_decrypt():
    private, public, auth = _subscriber()
    body = W.encrypt(b"hello \xe2\x80\xa6", public, auth)
    assert W.decrypt(body, private, auth) == b"hello \xe2\x80\xa6"


def test_encrypt_refuses_more_than_3993_bytes():
    _, public, auth = _subscriber()
    W.encrypt(b"x" * W.MAX_PLAINTEXT, public, auth)  # the most that fits
    with pytest.raises(ValueError):
        W.encrypt(b"x" * (W.MAX_PLAINTEXT + 1), public, auth)


def test_vapid_header_verifies_with_the_public_key():
    server = ec.generate_private_key(ec.SECP256R1())
    header = W.vapid_header("https://fcm.googleapis.com/fcm/send/abc?x=1", server,
                            "https://drop.example.com")
    token = header.removeprefix("vapid t=").split(", k=")[0]
    k = header.split(", k=")[1]
    public = W.load_public(W.unb64u(k))
    claims = jwt.decode(token, public, algorithms=["ES256"],
                        audience="https://fcm.googleapis.com")
    assert (claims["aud"], claims["sub"], W.public_bytes(server) == W.unb64u(k)) == (
        "https://fcm.googleapis.com", "https://drop.example.com", True)


def test_send_never_follows_a_redirect():
    import httpx

    _, public, auth = _subscriber()
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(301, headers={"Location": "https://127.0.0.1/x"})

    r = W.send("https://fcm.googleapis.com/fcm/send/abc", W.b64u(public), W.b64u(auth),
               json.dumps({"a": 1}).encode(), ec.generate_private_key(ec.SECP256R1()),
               sub=None, ttl=60, urgency="normal", topic=None,
               transport=httpx.MockTransport(handler))
    assert (r.status_code, seen) == (301, ["https://fcm.googleapis.com/fcm/send/abc"])
