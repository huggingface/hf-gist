"""Local HTTP fixture for browser tests; never contacts the real OAuth provider."""

import socket
import time
from threading import Thread
from unittest.mock import AsyncMock

import pytest
import uvicorn

from gist.web import create_app


@pytest.fixture
def userinfo():
    return AsyncMock(return_value={"preferred_username": "alice"})


@pytest.fixture
def site(tmp_path, monkeypatch, userinfo):
    monkeypatch.setenv("GIST_ALLOWLIST", "alice")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app(tmp_path, base)
        hf = app.state.auth.hf
        hf.authorize_access_token = AsyncMock(return_value={"access_token": "opaque"})
        hf.userinfo = userinfo
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            yield base
        finally:
            server.should_exit = True
            thread.join(10)
