"""Local account page and protected MCP authority endpoints."""

import json
import re
import secrets
from html import escape
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from chainlit.auth import get_token_from_cookies
from chainlit.auth.jwt import decode_jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from . import runner
from .api_keys import KeyStore

PAGE = "/account/api-keys"
MCP_URL = "http://127.0.0.1:8004/mcp"
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}


def render(rows: list[dict], token: str | None = None, error: str = "", status: int = 200) -> HTMLResponse:
    table = "".join(
        f"<tr><td>{escape(row['name'])}</td><td><code>{escape(row['key_prefix'])}…</code></td>"
        f"<td>{escape(str(row['expires_at']))}</td><td>{escape(str(row['last_used_at'] or 'Mai'))}</td>"
        f"<td><form method='post' action='{PAGE}/{row['id']}/revoke'><button>Revoca</button></form></td></tr>"
        for row in rows
    )
    body = (f"<section><h2>Copia la chiave ora</h2><p>Non sarà mostrata di nuovo.</p>"
            f"<pre>{escape(token)}</pre><a href='{PAGE}'>Torna alle chiavi</a></section>" if token else
            f"""<p class="error">{escape(error)}</p>
<form action="{PAGE}" method="post"><label>Nome <input name="name" required maxlength="80"></label>
<label>Scadenza <select name="days"><option value="30">30 giorni</option><option value="90" selected>90 giorni</option><option value="365">365 giorni</option></select></label>
<button>Genera chiave</button></form>
<p>Massimo 5 chiavi non revocate. Revoca quelle scadute per liberare spazio.</p>
<div style="overflow:auto"><table><thead><tr><th>Nome</th><th>Chiave</th><th>Scadenza</th><th>Ultimo utilizzo</th><th></th></tr></thead><tbody>{table}</tbody></table></div>""")
    return HTMLResponse(f"""<!doctype html><html lang="it"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Chiavi API · Prête-à-Porter</title>
<style>body{{font:16px system-ui;max-width:60rem;margin:2rem auto;padding:1rem;color:#222}}table{{border-collapse:collapse;width:100%}}td,th{{text-align:left;padding:.6rem;border-bottom:1px solid #ccc}}input,button,select{{font:inherit;padding:.45rem}}pre{{overflow-wrap:anywhere;white-space:pre-wrap;background:#eee;padding:1rem}}section{{border:1px solid #999;padding:1rem}}.error{{color:#a00}}@media(prefers-color-scheme:dark){{body{{background:#171717;color:#eee}}pre{{background:#333}}a{{color:#a8d1ff}}.error{{color:#ffb4b4}}}}</style>
<a href="/">← Torna alla chat</a><h1>Chiavi API MCP</h1>
<p>Endpoint locale: <code>{MCP_URL}</code>. Le chiavi condividono la quota del tuo account.</p>
{body}</html>""", status_code=status, headers=HEADERS)


async def small_body(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 4096:
            raise HTTPException(413, "Richiesta troppo grande.", headers=HEADERS)
        data.extend(chunk)
    return bytes(data)


def create_router(store: KeyStore, *, origin: str, service_key: str) -> APIRouter:
    router = APIRouter()
    host = urlsplit(origin).netloc

    async def account(request: Request) -> UUID:
        if request.headers.getlist("host") != [host]:
            raise HTTPException(403, "Host non consentito.", headers=HEADERS)
        # Chainlit's get_current_user can create a missing user. Credential
        # issuance instead requires a valid browser session AND an existing row.
        token = get_token_from_cookies(request.cookies)
        if not token:
            raise HTTPException(401, "Accedi prima a Prête-à-Porter.", headers=HEADERS)
        try:
            user = decode_jwt(token)
        except Exception:
            raise HTTPException(401, "Sessione non valida.", headers=HEADERS) from None
        user_id = await store.account(user.identifier)
        if user_id is None:
            raise HTTPException(401, "Account non disponibile.", headers=HEADERS)
        return user_id

    def csrf(request: Request) -> None:
        if request.headers.getlist("origin") != [origin]:
            raise HTTPException(403, "Origine non consentita.", headers=HEADERS)

    @router.get(PAGE, response_class=HTMLResponse)
    async def list_page(request: Request):
        try:
            return render(await store.list_keys(await account(request)))
        except SQLAlchemyError:
            raise HTTPException(503, "Servizio temporaneamente non disponibile.", headers=HEADERS) from None

    @router.post(PAGE, response_class=HTMLResponse)
    async def create_key(request: Request):
        csrf(request)
        try:
            user_id = await account(request)
            if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
                raise HTTPException(415, "Formato non supportato.", headers=HEADERS)
            try:
                fields = parse_qs((await small_body(request)).decode("utf-8"), max_num_fields=4)
                names, expiries = fields.get("name", []), fields.get("days", [])
                name = names[0].strip() if len(names) == 1 else ""
                days = int(expiries[0]) if len(expiries) == 1 else 0
            except (ValueError, UnicodeError):
                name, days = "", 0
            if not name or len(name) > 80 or days not in {30, 90, 365}:
                return render(await store.list_keys(user_id), error="Nome o scadenza non validi.", status=400)
            token = await store.create(user_id, name, days)
            # Do not perform a second DB lookup after committing a credential:
            # if it fails, the user would lose the only copy of the token.
            if token is not None:
                return render([], token=token)
            return render(await store.list_keys(user_id), error="Limite raggiunto o modifica concorrente. Riprova.", status=409)
        except SQLAlchemyError:
            raise HTTPException(503, "Servizio temporaneamente non disponibile.", headers=HEADERS) from None

    @router.post(PAGE + "/{key_id}/revoke")
    async def revoke_key(key_id: UUID, request: Request):
        csrf(request)
        try:
            if not await store.revoke(await account(request), key_id):
                raise HTTPException(404, "Chiave non trovata.", headers=HEADERS)
            return RedirectResponse(PAGE, status_code=303, headers=HEADERS)
        except SQLAlchemyError:
            raise HTTPException(503, "Servizio temporaneamente non disponibile.", headers=HEADERS) from None

    @router.post("/internal/mcp/authorize", include_in_schema=False)
    async def authorize(request: Request):
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not secrets.compare_digest(values[0].encode(), b"Bearer " + service_key.encode()):
            return Response(status_code=403, headers=HEADERS)
        try:
            payload = json.loads(await small_body(request))
            if (not isinstance(payload, dict) or set(payload) != {"digest", "consume"}
                    or not isinstance(payload["digest"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", payload["digest"])
                    or type(payload["consume"]) is not bool):
                return Response(status_code=400, headers=HEADERS)
            identifier = await store.authenticate(payload["digest"], record_use=payload["consume"])
            if identifier is None:
                return Response(status_code=401, headers=HEADERS)
            if payload["consume"] and not (await runner.check_quota(identifier)).ok:
                return Response(status_code=429, headers=HEADERS)
            return JSONResponse({"ok": True}, headers=HEADERS)
        except (ValueError, UnicodeError):
            return Response(status_code=400, headers=HEADERS)
        except (SQLAlchemyError, OSError, TimeoutError):
            return Response(status_code=503, headers=HEADERS)

    return router
