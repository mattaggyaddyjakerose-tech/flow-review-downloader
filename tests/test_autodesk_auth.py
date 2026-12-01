from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
from pathlib import Path
from typing import Any

import pytest

from flow_review_downloader.autodesk_auth import (
    AppSessionPending,
    AutodeskAuthCancelled,
    AutodeskAuthError,
    _cdp_call,
    _extract_session_cookie,
    _ws_build_client_frame,
    decode_jwt_payload_unverified,
    normalize_site_url,
    poll_app_session_request,
    resolve_session_reviewer,
    resolve_user_id_from_session_token,
    start_app_session_request,
)
from flow_review_downloader.flow_client import FlowSessionExpiredError, LiveFlowClient
from flow_review_downloader.settings import AppSettings


class _FakeResp:
    def __init__(self, status_code: int, payload: Any = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeSession:
    def __init__(self, post_resps=None, put_resps=None) -> None:
        self._posts = list(post_resps or [])
        self._puts = list(put_resps or [])
        self.calls: list[tuple[str, str, Any]] = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self._posts.pop(0)

    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))
        return self._puts.pop(0)


def test_normalize_site_url():
    assert normalize_site_url("studio.shotgrid.autodesk.com/") == "https://studio.shotgrid.autodesk.com"
    assert normalize_site_url("https://studio.shotgrid.autodesk.com///") == "https://studio.shotgrid.autodesk.com"
    with pytest.raises(AutodeskAuthError):
        normalize_site_url("   ")
    with pytest.raises(AutodeskAuthError):
        normalize_site_url("ftp://studio.shotgrid.autodesk.com")


def test_app_session_launcher_happy_path():
    site = "https://studio.shotgrid.autodesk.com"
    sess = _FakeSession(
        post_resps=[
            _FakeResp(
                200,
                {
                    "sessionRequestId": "req-123",
                    "url": f"{site}/app_session_request/req-123?sticky_id=req-123",
                },
            )
        ],
        put_resps=[
            _FakeResp(200, {"approved": False}),
            _FakeResp(
                200,
                {
                    "approved": True,
                    "sessionToken": "tok_abc999",
                    "userLogin": "matt.rose",
                },
            ),
        ],
    )
    pending = start_app_session_request(site, session=sess)
    assert pending is not None
    assert pending.request_id == "req-123"
    res = poll_app_session_request(pending, poll_interval=0.01, session=sess)
    assert res.session_token == "tok_abc999"
    assert res.user_login == "matt.rose"
    assert res.method_used == "app_session_launcher"


def test_app_session_launcher_404_returns_none_for_fallback():
    sess = _FakeSession(post_resps=[_FakeResp(404, {"message": "Not Found"})])
    assert start_app_session_request("https://studio.shotgrid.autodesk.com", session=sess) is None


def test_app_session_launcher_rejects_untrusted_approve_host():
    sess = _FakeSession(
        post_resps=[
            _FakeResp(
                200,
                {
                    "sessionRequestId": "req-bad",
                    "url": "https://evil.example.net/steal",
                },
            )
        ]
    )
    with pytest.raises(AutodeskAuthError):
        start_app_session_request("https://studio.shotgrid.autodesk.com", session=sess)


def test_app_session_launcher_denied_or_expired_404():
    pending = AppSessionPending(
        site_url="https://studio.shotgrid.autodesk.com",
        request_id="req-expired",
        approve_url="https://studio.shotgrid.autodesk.com/app_session_request/req-expired",
    )
    sess = _FakeSession(put_resps=[_FakeResp(404, {"message": "Not Found"})])
    with pytest.raises(AutodeskAuthError, match="denied or timed out"):
        poll_app_session_request(pending, poll_interval=0.01, session=sess)


def test_app_session_launcher_cancel():
    pending = AppSessionPending(
        site_url="https://studio.shotgrid.autodesk.com",
        request_id="req-cancel",
        approve_url="https://studio.shotgrid.autodesk.com/app_session_request/req-cancel",
    )
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(AutodeskAuthCancelled):
        poll_app_session_request(pending, cancel_event=cancel)


def _make_fake_jwt(claims: dict[str, Any]) -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


def test_jwt_decode_and_resolve_user_id():
    jwt = _make_fake_jwt(
        {"user": {"type": "HumanUser", "id": 253}, "auth_type": "session_token"}
    )
    assert decode_jwt_payload_unverified(jwt)["user"]["id"] == 253

    sess = _FakeSession(
        post_resps=[_FakeResp(200, {"token_type": "Bearer", "access_token": jwt})]
    )
    uid = resolve_user_id_from_session_token(
        "https://studio.shotgrid.autodesk.com", "tok_123", session=sess
    )
    assert uid == 253


def test_resolve_session_reviewer_by_hint_login():
    class FakeSG:
        def find_one(self, entity, filters, fields):
            assert entity == "HumanUser"
            return {"id": 88, "name": "Matt Rose", "login": "mrose"}

    rev = resolve_session_reviewer(
        "https://studio.shotgrid.autodesk.com", "tok_123", FakeSG(), hint_login="mrose"
    )
    assert rev is not None
    assert rev.id == 88
    assert rev.name == "Matt Rose"
    assert rev.login == "mrose"


def test_extract_session_cookie():
    cookies = [
        {"name": "other", "value": "ignore", "domain": "studio.shotgrid.autodesk.com"},
        {"name": "_session_id", "value": "wrong_host", "domain": "other.example.com"},
        {"name": "_session_id", "value": "parent_tok", "domain": ".shotgrid.autodesk.com"},
        {"name": "_session_id", "value": "exact_tok", "domain": "studio.shotgrid.autodesk.com"},
    ]
    assert _extract_session_cookie(cookies, "studio.shotgrid.autodesk.com") == "exact_tok"


def test_cdp_call_loopback_websocket_roundtrip():
    """Verify pure-stdlib RFC 6455 WebSocket handshake + extended-length response frame."""
    response_payload = {
        "id": 1,
        "result": {
            "cookies": [
                {
                    "name": "_session_id",
                    "value": "sess_" + ("x" * 160),
                    "domain": "studio.shotgrid.autodesk.com",
                    "httpOnly": True,
                }
            ]
        },
    }
    response_bytes = json.dumps(response_payload).encode("utf-8")
    assert len(response_bytes) > 126  # Exercises 16-bit extended payload length!

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def _serve():
        conn, _ = server.accept()
        with conn:
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(4096)
            key = ""
            for line in req.decode("ascii").splitlines():
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
            accept = base64.b64encode(
                hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                ).digest()
            ).decode("ascii")
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            # Read client masked request frame
            hdr = conn.recv(2)
            length = hdr[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", conn.recv(2))[0]
            mask = conn.recv(4)
            masked = conn.recv(length)
            decoded = bytes(b ^ mask[i % 4] for i, b in enumerate(masked))
            req_msg = json.loads(decoded.decode("utf-8"))
            assert req_msg["method"] == "Network.getCookies"

            # Send unmasked server text frame with 16-bit extended length
            frame = bytearray([0x81, 126])
            frame.extend(struct.pack("!H", len(response_bytes)))
            frame.extend(response_bytes)
            conn.sendall(bytes(frame))

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    try:
        res = _cdp_call(f"ws://127.0.0.1:{port}/devtools/page/1", "Network.getCookies", {})
        token = _extract_session_cookie(res["cookies"], "studio.shotgrid.autodesk.com")
        assert token == "sess_" + ("x" * 160)
    finally:
        t.join(timeout=3.0)
        server.close()


def test_live_client_missing_session_token_raises_session_expired(monkeypatch):
    monkeypatch.setattr("flow_review_downloader.flow_client.load_secret", lambda _k: None)
    settings = AppSettings(
        demo_mode=False,
        site_url="https://studio.shotgrid.autodesk.com",
        auth_method="session",
    )
    client = LiveFlowClient(settings)
    with pytest.raises(FlowSessionExpiredError):
        client._connect_transport()
