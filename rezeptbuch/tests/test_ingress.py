"""Ingress-Einschränkung (0.10.77)."""

import asyncio

from app.ingress import IngressOnly, INGRESS_PEERS


async def _ok(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def _call(app, scope):
    sent = []

    async def send(msg):
        sent.append(msg)

    async def receive():
        return {"type": "http.request"}

    asyncio.run(app(scope, receive, send))
    return sent


def _status(peer, kind="http"):
    scope = {"type": kind, "client": (peer, 5555) if peer else None}
    sent = _call(IngressOnly(_ok), scope)
    return sent[0]


def test_ingress_gateway_and_local_allowed():
    for peer in ("172.30.32.2", "127.0.0.1", "::1"):
        assert _status(peer)["status"] == 200


def test_other_peers_get_403():
    for peer in ("172.30.33.5", "192.168.1.20", "172.30.32.3", None):
        assert _status(peer)["status"] == 403


def test_websocket_from_other_peer_is_closed():
    msg = _status("192.168.1.20", "websocket")
    assert msg["type"] == "websocket.close"


def test_lifespan_passes_through():
    sent = _call(IngressOnly(_ok), {"type": "lifespan"})
    assert sent[0]["status"] == 200


def test_peers_constant():
    assert "172.30.32.2" in INGRESS_PEERS and "192.168.1.20" not in INGRESS_PEERS


def test_real_app_blocks_foreign_peer():
    import pytest
    pytest.importorskip("fastapi")
    from app.main import app
    scope = {"type": "http", "client": ("192.168.1.20", 1), "method": "GET", "path": "/api/v1/health",
             "headers": [], "query_string": b"", "scheme": "http", "server": ("x", 80),
             "http_version": "1.1", "root_path": ""}
    assert _call(app, scope)[0]["status"] == 403
