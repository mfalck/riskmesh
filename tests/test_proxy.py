"""Calls to the other programs on this computer."""

import http.server
import threading

import httpx
import pytest

from riskmesh.services import integration


def test_a_token_for_this_computer_is_not_given_to_a_proxy(monkeypatch):
    seen = []

    class Proxy(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(502)
            self.end_headers()

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in ("NO_PROXY", "no_proxy", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(integration.TOKEN_VARIABLES["ContractMesh"], "invented")
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{server.server_port}")
    try:
        with integration._client("http://127.0.0.1:9", "ContractMesh") as client, pytest.raises(httpx.ConnectError):
            client.get("/a")  # nothing listens there: a proxy answers 502
    finally:
        server.shutdown()
        server.server_close()
    assert seen == []
