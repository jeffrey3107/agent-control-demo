"""Runs the real app, the real Claude SDK and the real MCP code against fake AWS, Auth0 and model servers."""

import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import httpx2
import pytest
from authlib.integrations.starlette_client import StarletteOAuth2App
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from app.config import Settings
from app.server import create_app, model_client

URL = "http://localhost:8100"
APPROVE = "https://bedrock-agentcore.us-east-1.amazonaws.com/identities/oauth2/authorize?request_uri=abc"
SETTINGS = Settings(
    app_url=URL,
    aws_region="us-east-1",
    gateway_url="https://gw.example.com/mcp",
    auth0_domain="tenant.example.com",
    auth0_app_client_id="client",
    auth0_app_client_secret="test-value",
    auth0_audience="https://agent-control-demo/gateway",
    auth0_connection="demo-users",
)
EVENT = {"summary": "Budget review", "start": {"dateTime": "2027-01-15T14:00:00-05:00"}}


class World:
    """The fake outside world. Records what the app sent to it."""

    def __init__(self):
        self.approved = set()
        self.approve_url = APPROVE
        self.gateway_calls = []
        self.model_calls = []
        self.model_requests = []
        self.completed = []
        self.created = []
        self.script = []
        self.gateway_status = 200
        self.gateway_says = ""
        self.stream = False
        self.tools = ["list_events", "create_event"]

    def gateway(self, request):
        body = json.loads(request.content)
        token = request.headers["authorization"].removeprefix("Bearer ")
        self.gateway_calls.append((token, body))
        if self.gateway_status != 200:
            return httpx.Response(self.gateway_status, text=self.gateway_says)
        if "id" not in body:
            return httpx.Response(202)
        answer = {"jsonrpc": "2.0", "id": body["id"]}
        if body["method"] == "initialize":
            answer["result"] = {}
        elif body["method"] == "tools/list":
            tool = {"description": "d", "inputSchema": {"type": "object"}}
            answer["result"] = {"tools": [{"name": f"calendar___{n}", **tool} for n in self.tools]}
        elif token not in self.approved:
            wait = {"mode": "url", "elicitationId": "1", "url": self.approve_url, "message": "Please log in."}
            answer["error"] = {"code": -32042, "message": "More needed.", "data": {"elicitations": [wait]}}
        else:
            self.created.append((token, body["params"]["arguments"]))
            answer["result"] = {"content": [{"type": "text", "text": "ok"}], "isError": False}
        if self.stream:
            text = f"event: message\ndata: {json.dumps(answer)}\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=text)
        return httpx.Response(200, json=answer)

    def model(self, request):
        self.model_calls.append(json.loads(request.content))
        self.model_requests.append(request)
        step = self.script.pop(0)
        if isinstance(step, httpx2.Response):
            return step
        if isinstance(step, int):
            return httpx2.Response(
                step, json={"type": "error", "error": {"type": "api_error", "message": "x"}}
            )
        reason, content = step
        return httpx2.Response(
            200,
            json={
                "id": "msg",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": content,
                "stop_reason": reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 100, "output_tokens": 10},
            },
        )

    def complete_resource_token_auth(self, **kwargs):
        token = kwargs["userIdentifier"]["userToken"]
        if kwargs["sessionUri"] != "urn:good":
            raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": token}}, "Complete")
        self.completed.append(kwargs)
        self.approved.add(token)


def create(name="calendar___create_event"):
    return ("tool_use", [{"type": "tool_use", "id": "t1", "name": name, "input": EVENT}])


def says(text):
    return ("end_turn", [{"type": "text", "text": text}])


@pytest.fixture
def world():
    return World()


@pytest.fixture
def app(world):
    claude = model_client(
        SETTINGS,
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(world.model)),
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(world.gateway))
    return create_app(SETTINGS, http=http, claude=claude, identity=world)


def browser(app):
    return TestClient(app, base_url=URL, headers={"origin": URL}, follow_redirects=False)


def sign_in(app, monkeypatch, who="sam", token=None, expires=600, scope="openid profile"):
    async def fake(self, request, **kwargs):
        return {
            "access_token": token or f"{who}-token",
            "expires_at": time.time() + expires,
            "scope": scope,
            "userinfo": {"sub": who, "name": who.title()},
        }

    monkeypatch.setattr(StarletteOAuth2App, "authorize_access_token", fake)
    client = browser(app)
    assert client.get("/auth/callback").status_code == 307
    return client


def ask(client, text="Book a budget review", **more):
    return client.post("/api/chat", json={"message": text, "time_zone": "America/New_York", **more})


def test_first_use_asks_for_approval_then_creates_the_event(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch)
    world.script = [create()]
    assert ask(sam).json() == {"connect_url": APPROVE}
    assert world.created == []
    settings = world.gateway_calls[-1][1]["params"]["_meta"]
    (settings,) = settings.values()
    assert settings["oauthCredentialProvider"]["returnUrl"] == f"{URL}/connect/callback"

    done = sam.get("/connect/callback", params={"session_id": "urn:good"})
    assert done.headers["location"] == "/?notice=connected"

    world.script = [create(), says("Booked.")]
    answer = ask(sam).json()
    assert answer["reply"] == "Booked."
    assert [a["ok"] for a in answer["actions"]] == [True]
    assert answer["tokens"] == {"input": 200, "output": 20}
    assert world.created == [("sam-token", EVENT)]


def test_approval_is_completed_with_the_exact_token_that_started_it(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch, token="first-token")
    world.script = [create()]
    ask(sam)
    session = next(iter(app.state.sessions.values()))
    session.token = "newer-token"
    sam.get("/connect/callback", params={"session_id": "urn:good"})
    assert world.completed == [{"sessionUri": "urn:good", "userIdentifier": {"userToken": "first-token"}}]


def test_nobody_else_can_finish_an_approval(app, world, monkeypatch):
    sam, priya = sign_in(app, monkeypatch), sign_in(app, monkeypatch, "priya")
    world.script = [create()]
    ask(sam)
    for client in (priya, browser(app)):
        answer = client.get("/connect/callback", params={"session_id": "urn:good"})
        assert answer.headers["location"] == "/?notice=connect_failed"
    assert world.completed == []


def test_an_approval_works_only_once(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch)
    world.script = [create()]
    ask(sam)
    sam.get("/connect/callback", params={"session_id": "urn:good"})
    again = sam.get("/connect/callback", params={"session_id": "urn:good"})
    assert again.headers["location"] == "/?notice=connect_failed"
    assert len(world.completed) == 1


def test_a_rejected_approval_does_not_log_the_token(app, world, monkeypatch, caplog):
    sam = sign_in(app, monkeypatch)
    world.script = [create()]
    ask(sam)
    answer = sam.get("/connect/callback", params={"session_id": "urn:bad"})
    assert answer.headers["location"] == "/?notice=connect_failed"
    assert "AccessDeniedException" in caplog.text and "sam-token" not in caplog.text


def test_each_person_uses_their_own_token_and_history(app, world, monkeypatch):
    sam, priya = sign_in(app, monkeypatch), sign_in(app, monkeypatch, "priya")
    world.script = [says("Hello Sam."), says("Hello Priya.")]
    ask(sam, "sam's secret question")
    ask(priya, "hi")
    assert "secret" not in json.dumps(world.model_calls[1])
    assert {t for t, _ in world.gateway_calls} == {"sam-token", "priya-token"}


def test_signed_out_and_expired_users_are_refused(app, world, monkeypatch):
    for client in (browser(app), sign_in(app, monkeypatch, expires=-1)):
        answer = ask(client)
        assert answer.status_code == 401 and answer.json()["sign_in"]
    assert world.gateway_calls == world.model_calls == []


def test_a_token_the_gateway_rejects_means_sign_in_again(app, world, monkeypatch):
    world.gateway_status = 401
    answer = ask(sign_in(app, monkeypatch))
    assert answer.status_code == 401 and answer.json()["sign_in"]


def test_requests_from_another_site_are_refused(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch)
    sam.headers["origin"] = "http://localhost:3000"
    assert ask(sam).status_code == 403


@pytest.mark.parametrize(
    "url", ["https://evil.example/x", "http://accounts.google.com/x", "javascript:alert(1)"]
)
def test_unknown_approval_links_are_not_shown(app, world, monkeypatch, url):
    world.approve_url = url
    world.script = [create(), says("I could not connect.")]
    answer = ask(sign_in(app, monkeypatch))
    assert "connect_url" not in answer.json() and url not in answer.text


def test_event_stream_answers_work(app, world, monkeypatch):
    world.stream = True
    world.approved.add("sam-token")
    world.script = [create(), says("Booked.")]
    assert ask(sign_in(app, monkeypatch)).json()["reply"] == "Booked."


def test_history_only_ever_grows_and_a_failed_turn_leaves_no_trace(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch)
    world.script = [says("One."), 500, says("Two.")]
    ask(sam, "first")
    assert ask(sam, "broken").status_code == 502
    ask(sam, "second")
    first, _, last = (c["messages"] for c in world.model_calls)
    assert last[0] == first[0] and len(last) == 3
    assert "broken" not in json.dumps(last)


def test_the_gateways_own_words_are_logged_and_not_shown(app, world, monkeypatch, caplog):
    sam = sign_in(app, monkeypatch)
    refusal = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32603, "message": "internal detail"}}
    world.gateway_status, world.gateway_says = 500, json.dumps(refusal)
    answer = ask(sam)
    assert answer.status_code == 502 and "Try again" in answer.json()["error"]
    assert "internal detail" not in answer.text and "internal detail" in caplog.text


def test_failure_after_an_action_does_not_invite_a_blind_retry(app, world, monkeypatch):
    world.approved.add("sam-token")
    world.script = [create(), 500]
    answer = ask(sign_in(app, monkeypatch))
    assert answer.status_code == 200 and "check them before you retry" in answer.json()["reply"]
    assert len(world.created) == 1


def test_a_model_that_never_stops_is_stopped(app, world, monkeypatch):
    world.approved.add("sam-token")
    world.script = [create("calendar___list_events")] * 20
    assert "stopped after 8 steps" in ask(sign_in(app, monkeypatch)).json()["reply"]
    assert len(world.model_calls) == 8


def test_sign_in_asks_auth0_for_a_gateway_token(app, monkeypatch):
    async def metadata(self):
        return {"authorization_endpoint": "https://tenant.example.com/authorize"}

    monkeypatch.setattr(StarletteOAuth2App, "load_server_metadata", metadata)
    query = parse_qs(urlsplit(browser(app).get("/auth/login").headers["location"]).query)
    assert query["audience"] == [SETTINGS.auth0_audience]
    assert query["connection"] == ["demo-users"]
    assert "model:advanced" in query["scope"][0].split()
    assert query["code_challenge_method"] == ["S256"] and query["state"]


def test_tokens_never_reach_the_browser(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch)
    world.script = [says("Hi.")]
    seen = ask(sam).text + sam.get("/api/me").text + str(dict(sam.cookies))
    assert "sam-token" not in seen


def test_when_everything_is_stopped_the_model_is_not_even_asked(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch)
    world.tools = []
    assert "paused by your administrator" in ask(sam).json()["reply"]
    assert world.model_calls == [] and world.created == []


def test_when_booking_is_stopped_the_model_is_not_offered_it(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch)
    world.tools = ["list_events"]
    world.script = [says("Booking is paused.")]
    assert ask(sam).json()["reply"] == "Booking is paused."
    assert [t["name"] for t in world.model_calls[0]["tools"]] == ["calendar___list_events"]


def test_a_chat_survives_booking_being_resumed(app, world, monkeypatch):
    """Claude rejects old thinking once the tool list changes, so finished turns must not keep it."""
    sam = sign_in(app, monkeypatch)
    world.approved.add("sam-token")
    thought = {"type": "thinking", "thinking": "", "signature": "tied-to-the-old-tools"}
    reason, listing = create("calendar___list_events")
    world.tools = ["list_events"]
    world.script = [(reason, [thought, *listing]), ("end_turn", [thought, *says("Booking is paused.")[1]])]
    ask(sam)
    assert "tied-to-the-old-tools" in json.dumps(world.model_calls[1])  # Kept while a tool call is open.

    world.tools = ["list_events", "create_event"]
    world.script = [says("Booked.")]
    assert ask(sam, "Try again").json()["reply"] == "Booked."
    resumed = json.dumps(world.model_calls[2]["messages"])
    assert "tied-to-the-old-tools" not in resumed
    assert "Booking is paused." in resumed and "tool_result" in resumed


def test_model_calls_go_through_the_gateway_as_the_person_with_no_key(app, world, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "an-old-key-left-on-the-laptop")
    world.script = [says("Hi."), says("Hi.")]
    for who in ("sam", "priya"):
        ask(sign_in(app, monkeypatch, who))
    for request, who in zip(world.model_requests, ("sam", "priya"), strict=True):
        assert str(request.url) == "https://gw.example.com/inference/v1/messages"
        assert request.headers["authorization"] == f"Bearer {who}-token"
        assert "x-api-key" not in request.headers
    assert model_client(SETTINGS).api_key is None


def test_people_are_offered_only_the_models_they_were_given(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch)
    assert sam.get("/api/me").json()["models"] == {"standard": "claude-sonnet-5-6"}
    priya = sign_in(app, monkeypatch, "priya", scope="openid profile model:advanced")
    assert priya.get("/api/me").json()["models"]["advanced"] == "claude-opus-5-6"

    world.script = [says("One."), says("Two.")]
    ask(priya)
    ask(priya, model="advanced")
    assert [c["model"] for c in world.model_calls] == ["claude-sonnet-5-6", "claude-opus-5-6"]
    assert ask(priya, model="claude-haiku-5-5").status_code == 422


def test_a_refused_model_is_named_and_never_swapped(app, world, monkeypatch):
    world.script = [403]
    answer = ask(sign_in(app, monkeypatch), model="advanced")
    assert answer.status_code == 403 and "claude-opus-5-6 is paused" in answer.json()["error"]
    assert len(world.model_calls) == 1


def test_a_bad_stored_key_does_not_send_people_to_sign_in_again(app, world, monkeypatch):
    sam = sign_in(app, monkeypatch)
    world.script = [401]
    answer = ask(sam)
    assert answer.status_code == 502 and "sign_in" not in answer.json()


def test_too_much_use_is_explained(app, world, monkeypatch):
    world.script = [429]
    answer = ask(sign_in(app, monkeypatch))
    assert answer.status_code == 429 and "usage limit" in answer.json()["error"]


EARLY_REFUSAL = 'Bearer error="insufficient_scope"'


def test_a_token_refused_early_asks_for_a_new_sign_in(app, world, monkeypatch):
    """Seen live: the gateway refused a sign-in before its ten minutes were up."""
    sam = sign_in(app, monkeypatch)
    refusal = {"type": "error", "error": {"type": "permission_error", "message": "x"}}
    world.script = [httpx2.Response(403, json=refusal, headers={"www-authenticate": EARLY_REFUSAL})]
    answer = ask(sam)
    assert answer.status_code == 401 and answer.json()["sign_in"]

    world.gateway_status, world.gateway_says = 403, "insufficient_scope - The request requires higher privileges."
    answer = ask(sam)
    assert answer.status_code == 401 and answer.json()["sign_in"]


def test_a_sign_in_about_to_end_is_renewed_before_it_is_used(app, world, monkeypatch):
    answer = ask(sign_in(app, monkeypatch, expires=60))
    assert answer.status_code == 401 and answer.json()["sign_in"]
    assert world.gateway_calls == world.model_calls == []
