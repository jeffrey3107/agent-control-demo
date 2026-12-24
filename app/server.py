"""The web app: Auth0 sign-in, the chat, and the Google approval step."""

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import anthropic
import boto3
import httpx
from authlib.integrations.starlette_client import OAuth, OAuthError
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from app import agent
from app.config import Settings
from app.gateway import ConsentRequired, Gateway, GatewayError, SignInExpired

log = logging.getLogger("agent-control-demo")
PAGE = Path(__file__).parent / "static" / "index.html"


@dataclass
class Session:
    """Kept in this process only. The browser holds a random ID, never a token."""

    name: str
    token: str
    expires_at: float
    user: str
    approval_token: str | None = None  # The exact token that started the Google approval.


@dataclass
class Conversation:
    history: list = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    time_zone: str = Field(max_length=64)


def create_app(settings: Settings, http=None, claude=None, identity=None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    http = http or httpx.AsyncClient()
    claude = claude or anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
    identity = identity or boto3.client("bedrock-agentcore", region_name=settings.aws_region)
    sessions: dict[str, Session] = {}
    conversations: dict[str, Conversation] = {}
    app.state.sessions = sessions

    oauth = OAuth()
    oauth.register(
        "auth0",
        client_id=settings.auth0_app_client_id,
        client_secret=settings.auth0_app_client_secret,
        server_metadata_url=f"https://{settings.auth0_domain}/.well-known/openid-configuration",
        client_kwargs={
            "scope": "openid profile",
            "code_challenge_method": "S256",
            "token_endpoint_auth_method": "client_secret_post",
        },
    )

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        if request.method == "POST" and request.headers.get("origin") != settings.app_url:
            return JSONResponse({"error": "Request came from another site."}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    # A new key at each start: sessions live in memory, so old cookies are useless anyway.
    app.add_middleware(
        SessionMiddleware,
        secret_key=secrets.token_urlsafe(32),
        same_site="lax",
        https_only=settings.app_url.startswith("https://"),
    )

    def current(request: Request) -> Session | None:
        session = sessions.get(request.session.get("sid", ""))
        return session if session and session.expires_at > time.time() else None

    @app.get("/")
    async def page():
        return FileResponse(PAGE)

    @app.get("/auth/login")
    async def login(request: Request):
        return await oauth.auth0.authorize_redirect(
            request,
            f"{settings.app_url}/auth/callback",
            audience=settings.auth0_audience,
            connection=settings.auth0_connection,
        )

    @app.get("/auth/callback")
    async def login_callback(request: Request):
        try:
            token = await oauth.auth0.authorize_access_token(request)
        except OAuthError as error:
            log.warning("Sign-in failed: %s", error.error)
            return RedirectResponse("/?notice=signin_failed")
        user = token["userinfo"]
        sessions.pop(request.session.get("sid", ""), None)
        request.session.clear()
        sid = secrets.token_urlsafe(32)
        request.session["sid"] = sid
        sessions[sid] = Session(
            name=user.get("name", "Signed in"),
            token=token["access_token"],
            expires_at=token["expires_at"],
            user=user["sub"],
        )
        return RedirectResponse("/")

    @app.post("/auth/logout")
    async def logout(request: Request):
        if session := sessions.pop(request.session.get("sid", ""), None):
            conversations.pop(session.user, None)
        request.session.clear()
        query = urlencode({"client_id": settings.auth0_app_client_id, "returnTo": settings.app_url})
        return {"url": f"https://{settings.auth0_domain}/v2/logout?{query}"}

    @app.get("/connect/callback")
    async def connect_callback(request: Request, session_id: str = ""):
        """Google approval finished. Prove to AgentCore that the same person started it."""
        session = sessions.get(request.session.get("sid", ""))
        if not session or not session.approval_token or not session_id:
            return RedirectResponse("/?notice=connect_failed")
        token, session.approval_token = session.approval_token, None
        try:
            await run_in_threadpool(
                identity.complete_resource_token_auth,
                sessionUri=session_id,
                userIdentifier={"userToken": token},
            )
        except (ClientError, BotoCoreError) as error:
            # The error can repeat the request, so log only its code.
            code = error.response["Error"]["Code"] if isinstance(error, ClientError) else type(error).__name__
            log.warning("Google approval failed: %s", code)
            return RedirectResponse("/?notice=connect_failed")
        return RedirectResponse("/?notice=connected")

    @app.get("/api/me")
    async def me(request: Request):
        session = current(request)
        return {"name": session.name if session else None, "model": settings.model}

    @app.post("/api/chat")
    async def chat(request: Request, body: ChatRequest):
        session = current(request)
        if not session:
            return JSONResponse({"error": "Your sign-in has ended.", "sign_in": True}, 401)
        try:
            now = datetime.now(ZoneInfo(body.time_zone))
        except (KeyError, ValueError, OSError):
            return JSONResponse({"error": "Unknown time zone."}, 400)
        stamp = f"{now:%A} {now.isoformat(timespec='minutes')} {body.time_zone}"

        conversation = conversations.setdefault(session.user, Conversation())
        gateway = Gateway(settings.gateway_url, session.token, f"{settings.app_url}/connect/callback", http)
        async with conversation.lock:
            try:
                turn = await agent.run(
                    claude, settings.model, gateway, conversation.history, body.message, stamp
                )
            except ConsentRequired as needed:
                session.approval_token = session.token
                return {"connect_url": needed.url}
            except SignInExpired:
                return JSONResponse({"error": "Your sign-in has ended.", "sign_in": True}, 401)
            except GatewayError as error:
                return JSONResponse({"error": str(error)}, 502)
            except anthropic.APIError as error:
                log.warning("Model call failed: %s", type(error).__name__)
                return JSONResponse({"error": "The model could not answer. Try again."}, 502)
        return {
            "reply": turn.reply,
            "actions": turn.actions,
            "tokens": {"input": turn.input_tokens, "output": turn.output_tokens},
        }

    return app
