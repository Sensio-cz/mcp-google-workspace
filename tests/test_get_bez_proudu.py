"""
GET na /mcp nesmí otevřít SSE proud, který visí bez dat.

PROČ TENHLE TEST EXISTUJE. Server běží bezstavově (`stateless_http=True`),
přesto SDK na GET s Accept text/event-stream otevře samostatný SSE proud pro
zprávy od serveru. Bez relace do něj server nikdy nic nepošle, takže proud
visí, dokud ho neukončí klient nebo timeout Cloud Runu (300 s). Při účtování
podle požadavků může držet účtovaný čas instance; dopad na produkci se ověří
po nasazení. Změřeno 29. 12. 2026 lokálně na SDK 1.30.0:
200 text/event-stream a za 10 s žádná data ani konec.

Oprava (`server.http_aplikace`) vrací na přihlášený GET hned 405 (`Allow: POST`),
jak dovoluje specifikace streamable HTTP. Před tím proběhnou kontroly SDK
(verze protokolu, Host/Origin). GET a POST bez platného tokenu dál dostanou 401
a POST s tokenem vrací výsledek JSON-RPC.

Požadavek běží ve vlákně s časovým limitem: kdyby se proud vrátil, test
selže. Úklid TestClientu tím omezený není, takže negativní běh (bez opravy)
se ověřuje navíc s vnějším limitem procesu, např. `timeout 60 pytest ...`.

Spuštění: python -m pytest tests/test_get_bez_proudu.py -q
"""

import json
import os
import threading

import pytest
from cryptography.fernet import Fernet

os.environ.setdefault("MCP_TOKEN_KEY", Fernet.generate_key().decode())
os.environ.setdefault("MCP_SERVER_URL", "https://testserver")

from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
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


def _postav(zabezpeceni=None):
    # Spravce relaci jde v SDK spustit jen jednou; kazdy test ma svuj.
    srv.mcp._session_manager = None
    puvodni = srv.mcp.settings.transport_security
    srv.mcp.settings.transport_security = zabezpeceni
    try:
        return srv.http_aplikace()
    finally:
        srv.mcp.settings.transport_security = puvodni


@pytest.fixture
def klient():
    try:
        with TestClient(_postav(), base_url=srv.SERVER_URL) as k:
            yield k
    finally:
        srv.mcp._session_manager = None


@pytest.fixture
def klient_s_ochranou():
    ochrana = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["testserver"],
        allowed_origins=["https://testserver"],
    )
    try:
        with TestClient(_postav(ochrana), base_url=srv.SERVER_URL) as k:
            yield k
    finally:
        srv.mcp._session_manager = None


def _get_hlavicky(**navic):
    return {
        "Authorization": f"Bearer {_token()}",
        "Accept": "text/event-stream",
        "mcp-protocol-version": "2025-06-18",
        **navic,
    }


def _vysledek(odpoved):
    """Z odpovědi (JSON nebo SSE) vytáhne zprávu JSON-RPC."""
    for radek in odpoved.text.splitlines():
        radek = radek.removeprefix("data:").strip()
        if radek.startswith("{"):
            return json.loads(radek)
    raise AssertionError(f"Odpověď bez JSON-RPC: {odpoved.text[:300]}")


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
    odpoved = _s_limitem(lambda: klient.get("/mcp", headers=_get_hlavicky()))
    assert odpoved.status_code == 405
    assert odpoved.headers["allow"] == "POST"
    assert "text/event-stream" not in odpoved.headers.get("content-type", "")


def test_get_s_nepodporovanou_verzi_protokolu_vrati_400(klient):
    odpoved = _s_limitem(lambda: klient.get(
        "/mcp", headers=_get_hlavicky(**{"mcp-protocol-version": "1999-01-01"})))
    assert odpoved.status_code == 400
    assert "Unsupported protocol version" in odpoved.text


def test_get_se_zakazanym_originem_vrati_403(klient_s_ochranou):
    odpoved = _s_limitem(lambda: klient_s_ochranou.get(
        "/mcp", headers=_get_hlavicky(Origin="https://zly.example")))
    assert odpoved.status_code == 403


def test_get_s_povolenym_originem_pri_ochrane_vrati_405(klient_s_ochranou):
    odpoved = _s_limitem(lambda: klient_s_ochranou.get(
        "/mcp", headers=_get_hlavicky(Origin="https://testserver")))
    assert odpoved.status_code == 405


def test_get_bez_tokenu_dal_vrati_401(klient):
    odpoved = _s_limitem(lambda: klient.get("/mcp", headers={"Accept": "text/event-stream"}))
    assert odpoved.status_code == 401
    assert "www-authenticate" in odpoved.headers


def test_get_s_neplatnym_tokenem_vrati_401(klient):
    odpoved = _s_limitem(lambda: klient.get(
        "/mcp", headers=_get_hlavicky(Authorization="Bearer neplatny-token")))
    assert odpoved.status_code == 401


def test_get_s_propadlym_tokenem_vrati_401(klient):
    propadly = zapecet(
        "mcpt",
        {"ch": "x", "sc": ["mcp:tools"], "g": "1//rt-test", "e": "test@example.com", "r": None},
        platnost_s=-10,
    )
    odpoved = _s_limitem(lambda: klient.get(
        "/mcp", headers=_get_hlavicky(Authorization=f"Bearer {propadly}")))
    assert odpoved.status_code == 401


def test_post_bez_tokenu_vrati_401(klient):
    odpoved = _s_limitem(lambda: klient.post("/mcp", headers={
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}))
    assert odpoved.status_code == 401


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
    zprava = _vysledek(init)
    assert "error" not in zprava
    assert zprava["id"] == 1
    assert zprava["result"]["serverInfo"]["name"] == "mcp-google-workspace"

    nastroje = _s_limitem(lambda: klient.post("/mcp", headers=hlavicky, json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {},
    }))
    assert nastroje.status_code == 200
    zprava = _vysledek(nastroje)
    assert "error" not in zprava
    assert zprava["id"] == 2
    jmena = {n["name"] for n in zprava["result"]["tools"]}
    assert "query_gmail_emails" in jmena
