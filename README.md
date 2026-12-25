# Agent control demo

A chatbot, and the Claude app, that work in Google Calendar **as the signed-in person**, through Amazon Bedrock AgentCore Gateway.

This is step one of a larger demo about controlling AI agents in a company. It proves one thing: a person signs in with Auth0, approves Google Calendar once, and the agent creates an event for them without the chatbot, Claude or the model ever seeing a Google token.

**Status:** the chatbot is tested against fake services only. It has not been deployed, and neither real sign-in, from the chatbot or from Claude, is proven yet.

## How the chatbot signs in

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

## How Claude signs in

Claude keeps its Auth0 token to itself, so nothing outside Claude can do that last step for it. AgentCore's consent portal, a page AWS hosts, does it instead:

```mermaid
sequenceDiagram
    actor Sam
    participant Portal as Consent portal (AWS)
    participant Google
    participant Claude
    participant Auth0
    participant GW as AgentCore Gateway
    Sam->>Portal: Sign in with Auth0, connect Google once
    Portal->>Google: Sam approves
    Note over Portal,Google: AgentCore stores the approval for Sam
    Sam->>Claude: Add the connector
    Claude->>Auth0: Sam signs in with the same account
    Auth0-->>Claude: Token for Sam, valid 10 minutes, renewed by Claude for up to a day
    Sam->>Claude: Book a meeting tomorrow at 2
    Claude->>GW: create_event, with Sam's Auth0 token
    GW->>Google: Create it with Sam's Google token
```

Both sign-ins must be the same Auth0 user. The gateway decides which tools Claude can use, but not which model Claude runs or what is said in the chat.

## What the agent can do

List events and create events on the person's own calendar. This holds for the chatbot and Claude alike. The tool definition in [openapi/calendar.json](openapi/calendar.json) has no way to delete, edit or invite people.

## Set up once

You need Terraform 1.5.7 or later, [uv](https://docs.astral.sh/uv/), an AWS account, an [Anthropic API key](https://platform.claude.com/), and **demo accounts, not work or personal ones**, for Google and Auth0. The chatbot can share an Auth0 tenant with other projects: it only adds its own items there. The Claude app cannot, because it needs a setting that covers the whole tenant.

**1. Google.** In a new Google Cloud project:
- Enable the Google Calendar API.
- Set up the OAuth consent screen as External, in testing mode. Add the demo Google account as a test user, add the scope `https://www.googleapis.com/auth/calendar.events.owned`, and add `bedrock-agentcore.us-east-1.amazonaws.com` as an authorized domain.
- Create an OAuth client of type Web application. Leave the redirect URI empty for now.

**2. AWS.** In Secrets Manager, in us-east-1, store a new secret of type "Other", with the key `client_secret` and the Google client secret as its value. Name it `agent-control-demo/google`. Doing this by hand keeps the value out of Terraform's state file.

**3. Auth0.** Create a Machine to Machine application for Terraform. Authorize it for the Management API with read, create, update and delete on `clients`, `resource_servers` and `connections`. For the Claude app, add read and update on `tenant_settings`. These permissions cover the whole tenant, so in a shared one, check that the plan in step 4 only adds items, and delete this application when you finish with the demo. Then set its details in your terminal:

```bash
export AUTH0_DOMAIN=dev-example.us.auth0.com AUTH0_CLIENT_ID=example
```

```bash
read -rs AUTH0_CLIENT_SECRET && export AUTH0_CLIENT_SECRET
```

**4. Build the base.** Copy `infra/base/terraform.tfvars.example` to `terraform.tfvars` in the same folder and fill it in. Leave the rest commented out. Then:

```bash
terraform -chdir=infra/base init && terraform -chdir=infra/base apply
```

**5. Set up the Claude app (optional).** Skip this in a shared tenant.

- In `infra/base/terraform.tfvars`, uncomment `claude_connector`, then apply again. This creates the Claude and portal applications and changes the tenant's default audience.
- In Auth0, open the `agent-control-demo portal` application and copy its client secret.
- In Secrets Manager, store it as in step 2, with the same key `client_secret`. Name it `agent-control-demo/auth0-portal`.
- In `infra/base/terraform.tfvars`, uncomment `auth0_portal`. Fill in the printed `portal_client_id` and the new secret's ARN. Then apply once more to create the consent portal.

```bash
terraform -chdir=infra/base apply
```

**6. Finish the connections.**
- Add the printed `google_redirect_uri` to the Google OAuth client.
- In Auth0, create the demo user in the `agent-control-demo-users` database.
- In Auth0, open each `agent-control-demo` application (chatbot, and claude and portal if you did step 5) and check that this database is the only connection turned on. Otherwise people outside your user list could sign in.
- Copy `.env.example` to `.env`, then add the Anthropic key and the chatbot application's client secret.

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

This removes the calendar tools, so neither the chatbot nor Claude can do anything. The gateway address, the portal and the sign-in settings stay, so Claude's connector does not need adding again.

## Use it from Claude

Do step 5 above and build the demo first. Then, once:

1. Open the `portal_url` printed by the base, sign in as the demo user, and connect Google. A new connection can take five minutes to appear there.
2. In Claude, open Settings, then Connectors, and add a custom connector. Print its address and client ID with the command below.
3. Choose to use your own OAuth client. Enter the client ID, and the client secret of the `agent-control-demo claude` application in Auth0.
4. Connect, and sign in as the **same** demo user.

```bash
terraform -chdir=infra/base output claude
```

Then ask Claude what is on your calendar tomorrow. This is set up for Claude on the web, desktop and mobile. Claude Code signs in differently and is not covered.

| What you see | Likely cause |
|---|---|
| Portal sign-in fails at once | The portal's address is missing from its Auth0 application. Run the base apply again. |
| Claude signs in, then cannot connect | The token is not for this gateway. In Auth0's tenant settings, check that the default audience is `https://agent-control-demo/gateway`. |
| Claude connects but shows no tools | The demo stack is not built. Build it, then reconnect. |
| Claude says Google needs approval | Different users were used in the portal and in Claude, or the approval ran out. Return to the portal. |

## Remove everything

Remove the connector in Claude and destroy the demo, then the base. Last, delete the two secrets by hand.

```bash
terraform -chdir=infra/base destroy
```

## Cost

Nothing here runs by the hour. AgentCore Gateway is charged per call, the model per token, and the two stored secrets cost about $0.40 a month each. Check current AWS prices before relying on this.

## Known limits

- The chatbot runs on one laptop and keeps sessions and conversations in memory. Restarting it signs everyone out.
- Signing out ends the chatbot session. The Auth0 token itself stays valid for up to 10 minutes.
- The gateway address is public and stays up between demos. It refuses calls without a valid Auth0 token, and has no tools while the demo stack is destroyed.
- Destroying the demo does not cancel Google approvals. The person can do that in their Google account.
- Claude can renew its sign-in for up to a day. Blocking the user in Auth0 stops renewal, but a token already issued works for up to 10 minutes.
- The gateway has no per-group rules yet. Every user in the demo database gets both calendar tools.
- The model is called directly with an API key, not yet through the gateway.
- Terraform state is a local file, so keep the `infra/base` folder.

## Tests

```bash
uv run pytest
```

They cover the chatbot only, not Claude's connector or the portal. They run the real app, Claude SDK and gateway code against fake AWS, Auth0 and model servers.

Next steps: the ChatGPT app on the same gateway, Claude and GPT models through the gateway with rules on who may use which, Confluence with a second user, Gmail drafts, a kill switch, and a value report.
