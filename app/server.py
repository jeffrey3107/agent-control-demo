"""The web app: Auth0 sign-in, the chat, and the Google approval step."""

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal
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
from app.config import MODELS, Settings
from app.gateway import ConsentRequired, Gateway, GatewayError, SignInExpired, token_refused

log = logging.getLogger("agent-control-demo")
PAGE = Path(__file__).parent / "static" / "index.html"
EARLY = 90  # Seconds. Ask for a new sign-in this long before the old one ends. See token_refused.
ADVANCED = "model:advanced"  # The permission an administrator gives in Auth0.
SCOPE = f"openid profile {ADVANCED}"  # Auth0 leaves out what the person was not given.


@dataclass
class Session:
    """Kept in this process only. The browser holds a random ID, never a token."""

    name: str
    token: str
    expires_at: float
    user: str
    models: list[str]  # Which ones to show. The gateway makes the real decision.
    approval_token: str | None = None  # The exact token that started the Google approval.


@dataclass
class Conversation:
    history: list = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    time_zone: str = Field(max_length=64)
    model: Literal["standard", "advanced"] = "standard"


def model_client(settings: Settings, **options) -> anthropic.AsyncAnthropic:
    """Reaches Claude through the gateway, which adds the real key. This app has none."""
    base = settings.gateway_url.rstrip("/").removesuffix("/mcp") + "/inference"
    return anthropic.AsyncAnthropic(base_url=base, auth_token="replaced-for-each-person", **options)


def create_app(settings: Settings, http=None, claude=None, identity=None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    http = http or httpx.AsyncClient()
    claude = claude or model_client(settings)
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
            "scope": SCOPE,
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
        return session if session and session.expires_at - EARLY > time.time() else None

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
            models=list(MODELS) if ADVANCED in token.get("scope", SCOPE).split() else ["standard"],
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
        return {
            "name": session.name if session else None,
            "models": {name: MODELS[name] for name in session.models} if session else {},
        }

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
                    claude.copy(auth_token=session.token),
                    MODELS[body.model],
                    gateway,
                    conversation.history,
                    body.message,
                    stamp,
                )
            except ConsentRequired as needed:
                session.approval_token = session.token
                return {"connect_url": needed.url}
            except SignInExpired:
                return JSONResponse({"error": "Your sign-in has ended.", "sign_in": True}, 401)
            except GatewayError as error:
                # Only reached before any action has run, so trying again is safe.
                log.warning("Gateway call failed: %r", str(error))
                return JSONResponse({"error": "The gateway could not answer. Try again."}, 502)
            except anthropic.PermissionDeniedError as error:
                left = round(session.expires_at - time.time())
                log.warning("Model refused with %s seconds of sign-in left: %s", left, error.message)
                if token_refused(error.response) or not current(request):
                    return JSONResponse({"error": "Your sign-in has ended.", "sign_in": True}, 401)
                return JSONResponse(
                    {"error": f"{MODELS[body.model]} is paused, or your account may not use it."}, 403
                )
            except anthropic.RateLimitError:
                return JSONResponse({"error": "The model is over its usage limit. Try again in a minute."}, 429)
            except anthropic.APIError as error:
                # The gateway accepted this sign-in a moment ago, so a refusal now means it has just run out,
                # or the stored Claude key is wrong. Signing in again would not fix the key.
                if isinstance(error, anthropic.AuthenticationError) and not current(request):
                    return JSONResponse({"error": "Your sign-in has ended.", "sign_in": True}, 401)
                log.warning("Model call failed: %s", type(error).__name__)
                return JSONResponse({"error": "The model could not answer. Try again."}, 502)
        return {
            "reply": turn.reply,
            "actions": turn.actions,
            "tokens": {"input": turn.input_tokens, "output": turn.output_tokens},
        }

    return app
