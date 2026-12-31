"""
GET na /mcp nesmí otevřít SSE proud, který visí bez dat.

PROČ TENHLE TEST EXISTUJE. Server běží bezstavově (`stateless_http=True`),
přesto SDK na GET s Accept text/event-stream otevře samostatný SSE proud pro
zprávy od serveru. Bez relace do něj server nikdy nic nepošle, takže proud
visí, dokud ho neukončí klient nebo timeout Cloud Runu (300 s), a celou dobu
drží instanci a účtovaný čas CPU. Změřeno 29. 12. 2026 lokálně na SDK 1.30.0:
200 text/event-stream a za 10 s žádná data ani konec.

Oprava (`server.http_aplikace`) vrací na přihlášený GET hned 405, jak dovoluje
specifikace streamable HTTP. GET bez tokenu dál dostane 401 a POST funguje.

Požadavek běží ve vlákně s časovým limitem: kdyby se proud vrátil, test
nezamrzne, ale selže.

Spuštění: python -m pytest tests/test_get_bez_proudu.py -q
"""

import os
import threading

import pytest
from cryptography.fernet import Fernet

os.environ.setdefault("MCP_TOKEN_KEY", Fernet.generate_key().decode())
os.environ.setdefault("MCP_SERVER_URL", "https://testserver")

from starlette.testclient import TestClient  # noqa: E402

from mcp_google_workspace import server as srv  # noqa: E402
from mcp_google_workspace.auth.sealed import zapecet  # noqa: E402
from mcp_google_workspace.tools import gmail  # noqa: E402,F401  (registruje nastroje)

LIMIT_S = 5


def _token() -> str:
    return zapecet(
        "mcpt",
        {"ch": "x", "sc": ["mcp:tools"], "g": "1//rt-test", "e": "test@example.com", "r": None},
        platnost_s=3600,
    )


@pytest.fixture
def klient():
    # Spravce relaci jde v SDK spustit jen jednou; testy maji kazdy svuj.
    srv.mcp._session_manager = None
    try:
        with TestClient(srv.http_aplikace(), base_url=srv.SERVER_URL) as k:
            yield k
    finally:
        srv.mcp._session_manager = None


def _s_limitem(funkce):
    vysledek = {}

    def beh():
        try:
            vysledek["odpoved"] = funkce()
        except Exception as e:  # pragma: no cover - jen pro hlaseni
            vysledek["chyba"] = e

    vlakno = threading.Thread(target=beh, daemon=True)
    vlakno.start()
    vlakno.join(LIMIT_S)
    assert not vlakno.is_alive(), f"pozadavek po {LIMIT_S} s stale bezi (visici SSE proud)"
    if "chyba" in vysledek:
        raise vysledek["chyba"]
    return vysledek["odpoved"]


def test_prihlaseny_get_vrati_405_hned(klient):
    odpoved = _s_limitem(lambda: klient.get("/mcp", headers={
        "Authorization": f"Bearer {_token()}",
        "Accept": "text/event-stream",
        "mcp-protocol-version": "2025-06-18",
    }))
    assert odpoved.status_code == 405
    assert odpoved.headers["allow"] == "POST, DELETE"
    assert "text/event-stream" not in odpoved.headers.get("content-type", "")


def test_get_bez_tokenu_dal_vrati_401(klient):
    odpoved = _s_limitem(lambda: klient.get("/mcp", headers={"Accept": "text/event-stream"}))
    assert odpoved.status_code == 401
    assert "www-authenticate" in odpoved.headers


def test_post_dal_funguje(klient):
    hlavicky = {
        "Authorization": f"Bearer {_token()}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "mcp-protocol-version": "2025-06-18",
    }
    init = _s_limitem(lambda: klient.post("/mcp", headers=hlavicky, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "1"}},
    }))
    assert init.status_code == 200
    assert "mcp-google-workspace" in init.text

    nastroje = _s_limitem(lambda: klient.post("/mcp", headers=hlavicky, json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {},
    }))
    assert nastroje.status_code == 200
    assert "query_gmail_emails" in nastroje.text
