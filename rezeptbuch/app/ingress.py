"""Nur der HA-Ingress darf den Rezeptserver erreichen (App-Regel von Home Assistant).

Ab 0.10.77 nimmt der Server nur Verbindungen von 172.30.32.2 (Ingress-Gateway des
Supervisors) und vom Container selbst an. Alles andere bekommt 403 (bei WebSocket:
Schließen vor dem Verbindungsaufbau). Die Prüfung läuft als reine ASGI-Schicht und
gilt damit auch für den Live-Kanal.

``testclient`` ist der Absendername von Starlettes ``TestClient``; eine echte
Netzwerkadresse kann so nicht lauten.
"""

INGRESS_PEERS = frozenset({"172.30.32.2", "127.0.0.1", "::1", "testclient"})


class IngressOnly:
    def __init__(self, app, peers=INGRESS_PEERS):
        self.app = app
        self.peers = frozenset(peers)

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        peer = client[0] if client else None
        if peer in self.peers:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b'{"detail":"Nur ueber Home Assistant (Ingress) erreichbar"}'
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
