import os
import logging
import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.auth.provider import construct_redirect_uri
from starlette.requests import Request
from starlette.responses import RedirectResponse, JSONResponse, HTMLResponse

from .auth.oauth_provider import GoogleProxyOAuthProvider
from .auth.token_store import token_store
from .config import GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET

logger = logging.getLogger(__name__)

# ADRESA, KTEROU SERVER O SOBE HLASI. Jde do OAuth metadat (issuer, resource)
# i do redirect_uri, ktere se posila Googlu. Kdyz nesedi s adresou, na kterou
# klient opravdu chodi, klient se autorizuje proti jednomu jmenu a vola druhe.
# Zmereno 22. 9. 2026: na produkci promenna nastavena nebyla, takze server
# hlasil `...run.app`, zatimco konektor chodil na mcp-google-workspace.sensio.cz.
SERVER_URL = os.environ.get(
    "MCP_SERVER_URL",
    "https://mcp-google-workspace.sensio.cz",
).rstrip("/")

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

# KLIC SE VYZADUJE AZ PRI HTTP REZIMU - kontrola je v `__main__.py:main()`,
# hned po precteni MCP_TRANSPORT. Lokalni stdio beh zadne MCP tokeny nevydava
# (bere Google credentials ze souboru), takze by ho povinny klic zbytecne
# rozbil. Nalez reviewu 22. 9. 2026, kontrola doplnena 23. 9. 2026 - do te doby
# tenhle komentar odkazoval na kontrolu, ktera neexistovala.

oauth_provider = GoogleProxyOAuthProvider(
    server_url=SERVER_URL,
    google_client_id=GOOGLE_CLIENT_ID,
    google_client_secret=GOOGLE_CLIENT_SECRET,
)

mcp = FastMCP(
    name="mcp-google-workspace",
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8080")),
    # BEZSTAVOVY REZIM, JINAK NASTROJE VIDI TOKEN Z PRVNIHO POZADAVKU RELACE.
    # Ve stavovem rezimu SDK spusti zpracovani relace v uloze zalozene prvnim
    # pozadavkem a `get_access_token()` pak vraci jeho token, ne token
    # aktualniho pozadavku. Klient po hodine token obnovi, middleware novy
    # prijme, ale nastroj dal cte ten puvodni - uz propadly - a konci hlaskou
    # "Tenhle MCP token nenese Google pristup". Zmereno 26. 9. 2026: v jedne
    # relaci poslan token 1 a pak token 2, nastroj videl dvakrat token 1.
    # Server zadny stav relace nepotrebuje (nastroje jsou request/response),
    # takze bezstavovy rezim nic nebere.
    stateless_http=True,
    auth_server_provider=oauth_provider,
    auth=AuthSettings(
        issuer_url=SERVER_URL,
        resource_server_url=SERVER_URL,
        client_registration_options=ClientRegistrationOptions(
            enabled=True,
            valid_scopes=["mcp:tools"],
            default_scopes=["mcp:tools"],
        ),
        # ODVOLANI SE NEINZERUJE, protoze ho server neumi: zapecetene tokeny
        # nemaji kde vest seznam odvolanych. Endpoint, ktery vrati 200 a nic
        # neudela, je horsi nez zadny - clovek si mysli, ze pristup ukoncil.
        # Hromadne odvolani = vymena MCP_TOKEN_KEY (docs/nasazeni-a-klice.md).
        revocation_options=RevocationOptions(enabled=False),
    ),
)


def http_aplikace():
    """Starlette aplikace pro streamable-http, ve ktere GET na MCP endpoint vraci 405.

    PROC. V bezstavovem rezimu (`stateless_http=True` vys) SDK na GET s Accept
    text/event-stream dal otevre samostatny SSE proud pro zpravy od serveru
    (mcp/server/streamable_http.py, `_handle_get_request`). Bez relace do nej
    server nikdy nic neposle, takze proud visi bez dat, dokud ho neukonci klient
    nebo timeout Cloud Runu (300 s). Zmereno 29. 12. 2026 lokalne na SDK 1.30.0:
    GET vratil 200 text/event-stream a za 10 s neprislo nic ani konec proudu.
    Pri uctovani podle pozadavku muze takovy otevreny pozadavek drzet uctovany
    cas instance; dopad na produkcni naklady a chovani claude.ai po 405 se
    overi az po nasazeni.

    Specifikace streamable HTTP dovoluje na GET odpovedet 405 Method Not Allowed
    (server samostatny proud na tomto endpointu nenabizi). Nastroje jsou
    request/response, odpovedi na POST se nemeni.

    Obaluje se `session_manager.handle_request`, tedy AZ ZA autentizaci: GET bez
    platneho tokenu dal dostane 401 s WWW-Authenticate jako dosud. Pred 405
    probehnou tytez kontroly jako v SDK u GET: ochrana Host/Origin
    (pokud je zapnuta) a verze protokolu (nepodporovana = 400).
    `Allow: POST` - DELETE bezstavovy server neumi (SDK na nej vraci 405).
    """
    from mcp.server.streamable_http import StreamableHTTPServerTransport
    from starlette.responses import Response

    app = mcp.streamable_http_app()
    spravce = mcp.session_manager
    puvodni = spravce.handle_request

    # Kontroly bere z transportu SDK (neverejne metody). Kdyby je jina verze SDK
    # nemela, server radsi nenastartuje, nez aby GET tise vynechal kontroly.
    kontrola = StreamableHTTPServerTransport(
        mcp_session_id=None,
        is_json_response_enabled=False,
        event_store=None,
        security_settings=spravce.security_settings,
    )
    if not (hasattr(kontrola, "_security") and hasattr(kontrola, "_validate_protocol_version")):
        raise RuntimeError(
            "Tahle verze mcp SDK nema kontroly, na ktere spoleha http_aplikace(); "
            "zkontroluj server.py proti mcp/server/streamable_http.py."
        )

    async def handle_request(scope, receive, send):
        if scope.get("type") == "http" and scope.get("method") == "GET":
            pozadavek = Request(scope, receive)
            chyba = await kontrola._security.validate_request(pozadavek, is_post=False)
            if chyba:
                await chyba(scope, receive, send)
                return
            if not await kontrola._validate_protocol_version(pozadavek, send):
                return
            odpoved = Response(
                "Method Not Allowed: server nenabizi SSE proud, pouzij POST",
                status_code=405,
                headers={"Allow": "POST"},
                media_type="text/plain",
            )
            await odpoved(scope, receive, send)
            return
        await puvodni(scope, receive, send)

    spravce.handle_request = handle_request
    return app


@mcp.custom_route("/", methods=["GET"])
async def status_page(request: Request):
    """Status stránka MCP serveru."""
    from importlib.metadata import version as pkg_version
    try:
        ver = pkg_version("mcp-google-workspace")
    except Exception:
        ver = "dev"

    tools_count = len(mcp._tool_manager._tools) if hasattr(mcp, '_tool_manager') else "?"

    html = f"""<html>
<head>
<meta charset="utf-8">
<title>Sensio MCP Google Workspace</title>
<link href="https://fonts.googleapis.com/css2?family=Barlow:wght@400;600;700&display=swap" rel="stylesheet">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: 'Barlow', Arial, sans-serif; background: #f5f7fa; display: flex; align-items: center; justify-content: center; min-height: 100vh; }}
  .card {{ background: white; border-radius: 12px; padding: 48px; max-width: 500px; text-align: center; box-shadow: 0 4px 24px rgba(28,62,99,0.1); }}
  .logo {{ color: #1C3E63; font-size: 28px; font-weight: 700; margin-bottom: 24px; }}
  .logo span {{ color: #D67E29; }}
  .status {{ display: inline-block; background: #C5DB33; color: white; padding: 4px 16px; border-radius: 20px; font-weight: 600; font-size: 14px; margin-bottom: 24px; }}
  h1 {{ color: #1C3E63; font-size: 20px; font-weight: 600; margin-bottom: 16px; }}
  .info {{ color: #555; font-size: 14px; line-height: 1.8; text-align: left; }}
  .info strong {{ color: #1C3E63; }}
  .footer {{ margin-top: 24px; color: #999; font-size: 12px; }}
</style>
</head>
<body>
<div class="card">
  <div class="logo">sensio<span>.cz</span></div>
  <div class="status">Online</div>
  <h1>MCP Google Workspace</h1>
  <div class="info">
    <strong>Verze:</strong> {ver}<br>
    <strong>Dostupné tools:</strong> {tools_count}<br>
    <strong>Služby:</strong> Gmail, Google Drive, Google Docs, Google Sheets, Google Calendar<br>
    <strong>Autentizace:</strong> OAuth 2.0 (Google)<br>
    <strong>Status:</strong> Running
  </div>
  <div class="footer">
    &copy; Sensio.cz s.r.o.
  </div>
</div>
</body>
</html>"""
    return HTMLResponse(html)


@mcp.custom_route("/status/users", methods=["GET"])
async def status_users(request: Request):
    """Statistiky uživatelů a tool callů. Chráněno API klíčem."""
    admin_key = os.environ.get("MCP_ADMIN_KEY", "")
    provided_key = request.query_params.get("key", "")
    if not admin_key or provided_key != admin_key:
        return HTMLResponse("""<html>
<head><meta charset="utf-8"><title>Sensio MCP</title>
<style>*{margin:0;padding:0;box-sizing:border-box}body{font-family:'Barlow',Arial,sans-serif;background:#f5f7fa;display:flex;align-items:center;justify-content:center;min-height:100vh}
.card{background:white;border-radius:12px;padding:48px;max-width:440px;text-align:center;box-shadow:0 4px 24px rgba(28,62,99,0.1)}
.logo{color:#1C3E63;font-size:28px;font-weight:700;margin-bottom:24px}.logo span{color:#D67E29}
h1{color:#1C3E63;font-size:22px;margin-bottom:12px}p{color:#555;font-size:15px;line-height:1.5}</style></head>
<body><div class="card">
<div class="logo">sensio<span>.cz</span></div>
<h1>Neautorizovaný přístup</h1>
<p>Tato stránka není veřejně dostupná.</p>
</div></body></html>""", status_code=403)

    stats = token_store.get_usage_stats()

    rows = ""
    for u in stats["users"]:
        rows += f"""<tr>
            <td>{u['email']}</td>
            <td>{u['tool_calls']}</td>
            <td>{u['errors']}</td>
            <td>{u['first_seen']}</td>
            <td>{u['last_seen']}</td>
            <td>{u.get('last_login', '-')}</td>
        </tr>"""

    html = f"""<html>
<head>
<meta charset="utf-8">
<title>MCP Google Workspace - Uživatelé</title>
<link href="https://fonts.googleapis.com/css2?family=Barlow:wght@400;600;700&display=swap" rel="stylesheet">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: 'Barlow', Arial, sans-serif; background: #f5f7fa; padding: 40px; }}
  .card {{ background: white; border-radius: 12px; padding: 32px; max-width: 900px; margin: 0 auto; box-shadow: 0 4px 24px rgba(28,62,99,0.1); }}
  .logo {{ color: #1C3E63; font-size: 24px; font-weight: 700; margin-bottom: 8px; }}
  .logo span {{ color: #D67E29; }}
  h1 {{ color: #1C3E63; font-size: 20px; margin-bottom: 24px; }}
  .summary {{ display: flex; gap: 24px; margin-bottom: 24px; }}
  .stat {{ background: #f5f7fa; border-radius: 8px; padding: 16px 24px; text-align: center; }}
  .stat .num {{ font-size: 28px; font-weight: 700; color: #1C3E63; }}
  .stat .label {{ font-size: 13px; color: #777; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
  th {{ background: #1C3E63; color: white; padding: 10px 12px; text-align: left; }}
  td {{ padding: 10px 12px; border-bottom: 1px solid #eee; }}
  tr:hover {{ background: #f9f9f9; }}
  .back {{ margin-top: 16px; display: inline-block; color: #D67E29; text-decoration: none; font-size: 13px; }}
</style>
</head>
<body>
<div class="card">
  <div class="logo">sensio<span>.cz</span></div>
  <h1>MCP Google Workspace - Uživatelé</h1>
  <div class="summary">
    <div class="stat"><div class="num">{stats['total_users']}</div><div class="label">Uživatelů</div></div>
    <div class="stat"><div class="num">{stats['total_tool_calls']}</div><div class="label">Tool callů</div></div>
    <div class="stat"><div class="num">{stats['total_errors']}</div><div class="label">Chyb</div></div>
  </div>
  <table>
    <tr><th>Email</th><th>Tool callů</th><th>Chyb</th><th>První přístup</th><th>Poslední aktivita</th><th>Poslední přihlášení</th></tr>
    {rows if rows else '<tr><td colspan="6" style="text-align:center;color:#999">Zatím žádní uživatelé</td></tr>'}
  </table>
  <h2 style="color:#1C3E63;font-size:16px;margin:24px 0 12px">Denní historie</h2>
  <table>
    <tr><th>Datum</th><th>Uživatel</th><th>Tool callů</th><th>Chyb</th></tr>
    {"".join(
        f'<tr><td>{day}</td><td>{u["email"]}</td><td>{d["calls"]}</td><td>{d["errors"]}</td></tr>'
        for u in stats["users"]
        for day, d in sorted(u.get("daily", {}).items(), reverse=True)
    ) or '<tr><td colspan="4" style="text-align:center;color:#999">Zatím žádná data</td></tr>'}
  </table>
  <h2 style="color:#1C3E63;font-size:16px;margin:24px 0 12px">Admin odkazy</h2>
  <div style="display:flex;gap:16px;flex-wrap:wrap">
    <a href="https://github.com/Sensio-cz/mcp-google-workspace" style="color:#D67E29;text-decoration:none;padding:8px 16px;border:1px solid #D67E29;border-radius:6px;font-size:13px">GitHub</a>
    <a href="https://console.cloud.google.com/cloud-build/builds;region=europe-west1?project=mzdy-487615" style="color:#D67E29;text-decoration:none;padding:8px 16px;border:1px solid #D67E29;border-radius:6px;font-size:13px">Cloud Build</a>
    <a href="https://console.cloud.google.com/run/detail/europe-west1/mcp-google-workspace/revisions?project=mzdy-487615" style="color:#D67E29;text-decoration:none;padding:8px 16px;border:1px solid #D67E29;border-radius:6px;font-size:13px">Cloud Run</a>
    <a href="https://console.cloud.google.com/logs/query?project=mzdy-487615" style="color:#D67E29;text-decoration:none;padding:8px 16px;border:1px solid #D67E29;border-radius:6px;font-size:13px">Logs</a>
    <a href="https://console.cloud.google.com/apis/credentials?project=mzdy-487615" style="color:#D67E29;text-decoration:none;padding:8px 16px;border:1px solid #D67E29;border-radius:6px;font-size:13px">OAuth Credentials</a>
  </div>
  <a href="/" class="back">← Zpět na status</a>
</div>
</body>
</html>"""
    return HTMLResponse(html)


@mcp.custom_route("/google/callback", methods=["GET"])
async def google_callback(request: Request):
    """
    Google OAuth callback. Receives the Google auth code, exchanges it for tokens,
    stores the Google token, then completes the MCP OAuth flow by redirecting
    back to claude.ai with the MCP auth code.
    """
    error = request.query_params.get("error")
    if error:
        logger.error(f"Google OAuth error: {error}")
        return JSONResponse({"error": f"Google OAuth error: {error}"}, status_code=400)

    google_code = request.query_params.get("code")
    google_state = request.query_params.get("state")

    if not google_code or not google_state:
        return JSONResponse({"error": "Missing code or state from Google"}, status_code=400)

    # Look up the pending MCP authorization
    pending = oauth_provider.get_pending_auth(google_state)
    if not pending:
        return JSONResponse({"error": "Invalid or expired state"}, status_code=400)

    client_id = pending["client_id"]
    mcp_params = pending["params"]

    # Exchange Google auth code for Google tokens
    google_redirect_uri = f"{SERVER_URL}/google/callback"
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": google_code,
                    "client_id": GOOGLE_CLIENT_ID,
                    "client_secret": GOOGLE_CLIENT_SECRET,
                    "redirect_uri": google_redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            resp.raise_for_status()
            google_tokens = resp.json()
    except Exception as e:
        logger.error(f"Failed to exchange Google auth code: {e}")
        return JSONResponse({"error": "Failed to exchange Google auth code"}, status_code=500)

    if "refresh_token" not in google_tokens:
        logger.error("Google did not return a refresh_token. User may need to revoke and re-authorize.")
        return JSONResponse(
            {"error": "No refresh_token from Google. Try revoking access at https://myaccount.google.com/permissions and retry."},
            status_code=400,
        )

    # Zjistit email uživatele z Google tokenu
    user_email = "unknown"
    try:
        async with httpx.AsyncClient() as client:
            userinfo = await client.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {google_tokens['access_token']}"},
            )
            if userinfo.status_code == 200:
                user_email = userinfo.json().get("email", "unknown")
    except Exception:
        pass

    logger.info(f"[AUTH] Nový uživatel přihlášen: {user_email}")
    token_store.track_login(user_email)

    # Google refresh token putuje UVNITR auth kodu a pak uvnitr vydanych tokenu.
    # Drive se ukladal do mapy v /tmp jedne instance - a prave tim se pristup
    # ztracel pri uspani instance nebo pri druhe instanci.
    mcp_code = oauth_provider.create_auth_code_for_client(
        client_id, mcp_params,
        google={"rt": google_tokens["refresh_token"], "e": user_email},
    )

    # Redirect back to claude.ai with the MCP auth code
    redirect_url = construct_redirect_uri(
        str(mcp_params.redirect_uri),
        code=mcp_code,
        state=mcp_params.state,
    )

    logger.info(f"Google OAuth complete for client {client_id}, redirecting to claude.ai")
    return RedirectResponse(url=redirect_url, status_code=302)
