from __future__ import annotations

import json
from pathlib import Path
import secrets
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response


SCOPES = ["cases.read", "cases.audit", "events.subscribe"]


class DemoOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    def __init__(self, issuer_url: str, resource_url: str) -> None:
        self.issuer_url = issuer_url.rstrip("/")
        self.resource_url = resource_url
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.pending: dict[str, tuple[OAuthClientInformationFull, AuthorizationParams]] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.access_tokens: dict[str, AccessToken] = {}
        self.refresh_tokens: dict[str, RefreshToken] = {}

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.client_id:
            raise ValueError("client_id is required")
        self.clients[client_info.client_id] = client_info

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        request_id = secrets.token_urlsafe(32)
        self.pending[request_id] = (client, params)
        return f"{self.issuer_url}/oauth/consent?request_id={request_id}"

    async def approve(self, request_id: str) -> str:
        pending = self.pending.pop(request_id, None)
        if pending is None:
            raise ValueError("授权请求已过期，请返回 OpenTopia 重试。")
        client, params = pending
        code_value = secrets.token_urlsafe(32)
        scopes = [scope for scope in (params.scopes or SCOPES) if scope in SCOPES]
        self.codes[code_value] = AuthorizationCode(
            code=code_value,
            scopes=scopes,
            expires_at=time.time() + 300,
            client_id=str(client.client_id),
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource or self.resource_url,
            subject="demo-credit-reviewer",
        )
        target = list(urlsplit(str(params.redirect_uri)))
        query = dict(parse_qsl(target[3], keep_blank_values=True))
        query["code"] = code_value
        if params.state:
            query["state"] = params.state
        target[3] = urlencode(query)
        return urlunsplit(target)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        code = self.codes.get(authorization_code)
        if code and code.client_id == client.client_id and code.expires_at > time.time():
            return code
        return None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        self.codes.pop(authorization_code.code, None)
        return self._issue_tokens(str(client.client_id), authorization_code.scopes)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        token = self.refresh_tokens.get(refresh_token)
        return token if token and token.client_id == client.client_id else None

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        self.refresh_tokens.pop(refresh_token.token, None)
        return self._issue_tokens(str(client.client_id), scopes or refresh_token.scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        access = self.access_tokens.get(token)
        if access and (access.expires_at is None or access.expires_at > int(time.time())):
            return access
        return None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.access_tokens.pop(token.token, None)
        self.refresh_tokens.pop(token.token, None)

    def _issue_tokens(self, client_id: str, scopes: list[str]) -> OAuthToken:
        access_value = secrets.token_urlsafe(32)
        refresh_value = secrets.token_urlsafe(32)
        self.access_tokens[access_value] = AccessToken(
            token=access_value,
            client_id=client_id,
            scopes=scopes,
            expires_at=int(time.time()) + 3600,
            resource=self.resource_url,
            subject="demo-credit-reviewer",
        )
        self.refresh_tokens[refresh_value] = RefreshToken(
            token=refresh_value,
            client_id=client_id,
            scopes=scopes,
            expires_at=int(time.time()) + 30 * 24 * 3600,
            subject="demo-credit-reviewer",
        )
        return OAuthToken(
            access_token=access_value,
            refresh_token=refresh_value,
            expires_in=3600,
            scope=" ".join(scopes),
        )


class EventSubscriptionStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def save(self, value: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def load(self) -> dict[str, str] | None:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        required = {"callbackUrl", "signingSecret", "connectionId"}
        return value if isinstance(value, dict) and required <= value.keys() else None

    def delete(self, connection_id: str) -> bool:
        current = self.load()
        if current is None or current.get("connectionId") != connection_id:
            return False
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True


def oauth_settings(issuer_url: str, resource_url: str) -> AuthSettings:
    return AuthSettings(
        issuer_url=issuer_url,
        resource_server_url=resource_url,
        required_scopes=SCOPES,
        client_registration_options=ClientRegistrationOptions(
            enabled=True,
            valid_scopes=SCOPES,
            default_scopes=SCOPES,
        ),
    )


def install_oauth_routes(
    server: Any,
    provider: DemoOAuthProvider,
    subscriptions: EventSubscriptionStore,
) -> None:
    @server.custom_route("/oauth/consent", methods=["GET"])
    async def oauth_consent(request: Request) -> Response:
        request_id = request.query_params.get("request_id", "")
        if request_id not in provider.pending:
            return HTMLResponse("<h1>授权请求已失效</h1>", status_code=400)
        return HTMLResponse(
            """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>授权 OpenTopia</title><style>body{font-family:system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;background:#f6f7f9;color:#20242a}main{max-width:36rem;padding:2rem;border:1px solid #dfe3e8;border-radius:16px;background:#fff;box-shadow:0 12px 40px #00000012}a{display:inline-block;margin-top:1rem;padding:.7rem 1rem;border-radius:8px;background:#1667d9;color:#fff;text-decoration:none}</style><main><h1>连接信贷审核助手</h1><p>OpenTopia 将获得读取演示案件、运行审核以及订阅案件提交事件的权限。Token 不会暴露给 Flow 或提示词。</p><a href="/oauth/approve?request_id="""
            + request_id
            + """">允许并连接</a></main></html>"""
        )

    @server.custom_route("/oauth/approve", methods=["GET"])
    async def oauth_approve(request: Request) -> Response:
        try:
            target = await provider.approve(request.query_params.get("request_id", ""))
        except ValueError as exc:
            return HTMLResponse(f"<h1>授权失败</h1><p>{exc}</p>", status_code=400)
        return RedirectResponse(target, status_code=302)

    @server.custom_route("/opentopia/event-subscriptions", methods=["POST"])
    async def register_subscription(request: Request) -> Response:
        token_value = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        token = await provider.load_access_token(token_value)
        if token is None or "events.subscribe" not in token.scopes:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        payload = await request.json()
        callback_url = str(payload.get("callbackUrl") or "").strip()
        signing_secret = str(payload.get("signingSecret") or "").strip()
        connection_id = str(payload.get("connectionId") or "").strip()
        if not callback_url.startswith(("http://", "https://")) or len(signing_secret) < 32:
            return JSONResponse({"error": "invalid subscription"}, status_code=400)
        subscriptions.save(
            {
                "callbackUrl": callback_url,
                "signingSecret": signing_secret,
                "connectionId": connection_id,
            }
        )
        return JSONResponse({"status": "registered", "eventIds": ["case.submitted"]})

    @server.custom_route(
        "/opentopia/event-subscriptions/{connection_id}", methods=["DELETE"]
    )
    async def unregister_subscription(request: Request) -> Response:
        authorization = request.headers.get("authorization", "")
        token_value = authorization.removeprefix("Bearer ").strip()
        token = await provider.load_access_token(token_value)
        if token is None or "events.subscribe" not in token.scopes:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        connection_id = str(request.path_params.get("connection_id") or "").strip()
        return JSONResponse(
            {
                "status": "deleted" if subscriptions.delete(connection_id) else "not_found",
                "connectionId": connection_id,
            }
        )
