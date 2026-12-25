"""Talks to AgentCore Gateway as the signed-in user, over MCP (JSON-RPC on HTTP)."""

import json
from urllib.parse import urlsplit

import httpx

PROTOCOL = "2025-11-25"
CONSENT_REQUIRED = -32042  # MCP: the user must open a link before this call can run.


class SignInExpired(Exception):
    """The gateway no longer accepts the user's token."""


class GatewayError(Exception):
    pass


class ConsentRequired(Exception):
    def __init__(self, url: str):
        super().__init__("The user must approve access first.")
        self.url = url


def token_refused(response) -> bool:
    """The gateway can refuse a token up to about a minute before it runs out, and calls that a missing
    scope. A refusal by a rule looks different, so the two are not confused."""
    said = response.headers.get("www-authenticate", "") + response.text
    return response.status_code == 401 or (response.status_code == 403 and "insufficient_scope" in said)


def _consent_url(error: dict) -> str:
    items = (error.get("data") or {}).get("elicitations") or []
    url = next((i.get("url", "") for i in items if i.get("mode") == "url"), "")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or not (host == "accounts.google.com" or host.endswith(".amazonaws.com")):
        raise GatewayError("The gateway returned an approval link we do not trust.")
    return url


def _message(response: httpx.Response, request_id: int) -> dict:
    """The gateway may answer with plain JSON or with a short event stream."""
    if "text/event-stream" not in response.headers.get("content-type", ""):
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data:"):
            message = json.loads(line[5:])
            if message.get("id") == request_id:
                return message
    raise GatewayError("The gateway sent no answer.")


class Gateway:
    def __init__(self, url: str, token: str, return_url: str, http: httpx.AsyncClient):
        self._url = url if url.rstrip("/").endswith("/mcp") else url.rstrip("/") + "/mcp"
        self._http = http
        # Bring people back to this app after an approval, not to the portal that Claude users visit.
        self._meta = {
            "aws.bedrock-agentcore.gateway/credentialProviderConfiguration": {
                "oauthCredentialProvider": {"returnUrl": return_url}
            }
        }
        self._id = 0
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
        }

    async def _post(self, body: dict) -> httpx.Response:
        try:
            response = await self._http.post(self._url, headers=self._headers, json=body, timeout=30)
        except httpx.HTTPError as error:
            raise GatewayError(
                "No answer from the gateway. An action may still have happened, so check before trying again."
            ) from error
        if token_refused(response):
            raise SignInExpired
        return response

    async def _call(self, method: str, params: dict) -> dict:
        self._id += 1
        response = await self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        try:
            message = _message(response, self._id)
        except ValueError as error:
            raise GatewayError(f"The gateway answered with HTTP {response.status_code}.") from error
        if error := message.get("error"):
            if error.get("code") == CONSENT_REQUIRED:
                raise ConsentRequired(_consent_url(error))
            raise GatewayError(error.get("message", "The gateway refused the call."))
        if "result" not in message:
            raise GatewayError(f"The gateway answered with HTTP {response.status_code}.")
        if session := response.headers.get("mcp-session-id"):
            self._headers["Mcp-Session-Id"] = session
        return message["result"]

    async def connect(self) -> None:
        """Say that we can show the user an approval link, which the gateway needs to know."""
        await self._call(
            "initialize",
            {
                "protocolVersion": PROTOCOL,
                "capabilities": {"elicitation": {"url": {}}},
                "clientInfo": {"name": "agent-control-demo", "version": "0.1.0"},
            },
        )
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def tools(self) -> list[dict]:
        found, cursor = [], None
        while True:
            page = await self._call("tools/list", {"cursor": cursor} if cursor else {})
            found += page["tools"]
            cursor = page.get("nextCursor")
            if not cursor:
                return found

    async def call_tool(self, name: str, arguments: dict) -> tuple[str, bool]:
        """Returns the text of the result, and whether it is an error."""
        result = await self._call("tools/call", {"name": name, "arguments": arguments, "_meta": self._meta})
        text = "\n".join(c["text"] for c in result.get("content", []) if c.get("type") == "text")
        return text, bool(result.get("isError"))
