# Agent control demo

A chatbot that works in Google Calendar **as the signed-in person**, through Amazon Bedrock AgentCore Gateway.

This is step one of a larger demo about controlling AI agents in a company. It proves one thing: a person signs in with Auth0, approves Google Calendar once, and the agent creates an event for them without the chatbot or the model ever seeing a Google token.

**Status:** the code is tested against fake services only. It has not been deployed, and the real sign-in through AgentCore is not yet proven.

## How sign-in works

```mermaid
sequenceDiagram
    actor Sam
    participant Bot as Chatbot
    participant Auth0
    participant GW as AgentCore Gateway
    participant ID as AgentCore Identity
    participant Google
    Sam->>Bot: Sign in
    Bot->>Auth0: Who is this?
    Auth0-->>Bot: Token for Sam, valid 10 minutes
    Sam->>Bot: Book a meeting tomorrow at 2
    Bot->>GW: create_event, with Sam's Auth0 token
    GW-->>Bot: Sam must approve Google first (link)
    Sam->>Google: Approve
    Google-->>ID: Approval code
    ID-->>Bot: Back to the chatbot with a session ID
    Bot->>ID: This session belongs to the holder of Sam's token
    Bot->>GW: create_event again
    GW->>Google: Create it with Sam's Google token
```

The second-to-last chatbot step is the important one. AgentCore will release the Google token only if the app presents the same Auth0 token that started the approval. This chatbot keeps that token on the server, so it can.

## What the agent can do

List events and create events on the person's own calendar. The tool definition in [openapi/calendar.json](openapi/calendar.json) has no way to delete, edit or invite people.

## Set up once

You need Terraform 1.5.7 or later, [uv](https://docs.astral.sh/uv/), an AWS account, an [Anthropic API key](https://platform.claude.com/), and **demo accounts, not work or personal ones**, for Google and Auth0.

**1. Google.** In a new Google Cloud project:
- Enable the Google Calendar API.
- Set up the OAuth consent screen as External, in testing mode. Add the demo Google account as a test user, add the scope `https://www.googleapis.com/auth/calendar.events.owned`, and add `bedrock-agentcore.us-east-1.amazonaws.com` as an authorized domain.
- Create an OAuth client of type Web application. Leave the redirect URI empty for now.

**2. AWS.** In Secrets Manager, in us-east-1, store a new secret of type "Other", with the key `client_secret` and the Google client secret as its value. Name it `agent-control-demo/google`. Doing this by hand keeps the value out of Terraform's state file.

**3. Auth0.** In a new tenant, create a Machine to Machine application for Terraform. Authorize it for the Management API with read, create, update and delete on `clients`, `resource_servers` and `connections`. Then set its details in your terminal:

```bash
export AUTH0_DOMAIN=dev-example.us.auth0.com AUTH0_CLIENT_ID=example
```

```bash
read -rs AUTH0_CLIENT_SECRET && export AUTH0_CLIENT_SECRET
```

**4. Build the base.** Copy `infra/base/terraform.tfvars.example` to `terraform.tfvars` in the same folder and fill it in. Do the same in `infra/demo`. Then:

```bash
terraform -chdir=infra/base init && terraform -chdir=infra/base apply
```

**5. Finish the connections.**
- Add the printed `google_redirect_uri` to the Google OAuth client.
- In Auth0, create the demo user in the `agent-control-demo-users` database.
- In Auth0, open the `agent-control-demo chatbot` application and check that this database is the only connection turned on.
- Copy `.env.example` to `.env`, then add the Anthropic key and that application's client secret.

## Run a demo

```bash
terraform -chdir=infra/demo init && terraform -chdir=infra/demo apply
```

```bash
terraform -chdir=infra/demo output -raw app_env > .env.demo
```

```bash
uv run python -m app
```

Open http://localhost:8100. When finished:

```bash
terraform -chdir=infra/demo destroy
```

Rebuilding creates a new gateway, and AgentCore stores approvals per gateway, so expect to approve Google again after each rebuild. The Google and Auth0 settings stay as they are.

## Cost

Nothing here runs by the hour. AgentCore Gateway is charged per call, the model per token, and the stored Google secret costs about $0.40 a month. Check current AWS prices before relying on this.

## Known limits

- The chatbot runs on one laptop and keeps sessions and conversations in memory. Restarting it signs everyone out.
- Signing out ends the chatbot session. The Auth0 token itself stays valid for up to 10 minutes.
- The gateway has no per-group rules yet. Every user in the demo database gets both calendar tools.
- The model is called directly with an API key, not yet through the gateway.
- Terraform state is a local file, so keep the `infra/base` folder.

## Tests

```bash
uv run pytest
```

They run the real app, Claude SDK and gateway code against fake AWS, Auth0 and model servers.

Next steps: Claude and GPT through the gateway with rules on who may use which, Confluence with a second user, Gmail drafts, a kill switch, and a value report.
