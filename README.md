# Agent control demo

A chatbot, and the Claude app, that work in Google Calendar **as the signed-in person**, through Amazon Bedrock AgentCore Gateway.

This is step one of a larger demo about controlling AI agents in a company. It proves one thing: a person signs in with Auth0, approves Google Calendar once, and the agent creates an event for them without the chatbot, Claude or the model ever seeing a Google token.

**Status:** the chatbot works end to end. On December 24, 2026, a demo user signed in with Auth0, approved Google Calendar, and the chatbot created a real event through the gateway. The kill switch was then tried with that user signed in: AWS confirmed `stop everything` in about 9 seconds, the chatbot reported that actions were paused, and booking worked again after `resume`. The Claude app's sign-in is written but has not been tried.

The architecture document, presentation, workplan and diagrams are in [docs](docs/README.md).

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

List events and create events on the person's own calendar. This holds for the chatbot and Claude alike. AWS checks every action against rules before it runs, and refuses anything the rules do not name. The tool definition in [openapi/calendar.json](openapi/calendar.json) has no way to delete, edit or invite people.

## Set up once

You need Terraform 1.5.7 or later, [uv](https://docs.astral.sh/uv/), an AWS account, an [Anthropic API key](https://platform.claude.com/), and **demo accounts, not work or personal ones**, for Google and Auth0. The chatbot can share an Auth0 tenant with other projects: it only adds its own items there. The Claude app cannot, because it needs a setting that covers the whole tenant.

**1. Google.** In a new Google Cloud project:
- Enable the Google Calendar API.
- Set up the OAuth consent screen as External, in testing mode. Add the demo Google account as a test user, add the scope `https://www.googleapis.com/auth/calendar.events.owned`, and add `bedrock-agentcore.us-east-1.amazonaws.com` as an authorized domain.
- Create an OAuth client of type Web application. Leave the redirect URI empty for now.

**2. AWS.** In Secrets Manager, in us-east-1, store a new secret of type "Other", with the key `client_secret` and the Google client secret as its value. Name it `agent-control-demo/google`. Doing this by hand keeps the value out of Terraform's state file.

**3. Auth0.** Create a Machine to Machine application for Terraform. Authorize it for the Management API with read, create, update and delete on `clients`, `resource_servers` and `connections`. For the Claude app, add read and update on `tenant_settings`. These permissions cover the whole tenant, so in a shared one, check that the plan in step 4 only adds items, and delete this application when you finish with the demo.

**4. Let GitHub build it.** GitHub runs Terraform, so no AWS key or Auth0 secret is kept on your computer. Push this folder to a **private** repository, then create the one-time AWS access from your own computer. It lets only this repository's `main` branch sign in to AWS, and only change or delete things named `agent-control-demo`.

```bash
gh api repos/OWNER/agent-control-demo/actions/oidc/customization/sub --jq .sub_claim_prefix
```

```bash
terraform -chdir=infra/github init && terraform -chdir=infra/github apply -var github_repo=VALUE_FROM_ABOVE
```

In the repository's Settings, under Secrets and variables, then Actions, add:

| Kind | Name | Value |
|---|---|---|
| Secret | `AUTH0_CLIENT_SECRET` | The `terraform` application's secret |
| Variable | `AUTH0_DOMAIN`, `AUTH0_CLIENT_ID` | The same application's domain and client ID |
| Variable | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET_ARN` | From steps 1 and 2 |
| Variable | `AWS_ROLE_ARN`, `STATE_BUCKET`, `PERMISSIONS_BOUNDARY` | Printed by the command above |

Then open Actions, choose **Infrastructure**, and click **Run workflow** with `base` and `plan`. Read the plan, then run it again with `base` and `build`. A build stops if it would delete anything.

**5. Set up the Claude app (optional).** Skip this in a shared tenant. GitHub's access does not cover it yet, so run it from your computer with `terraform.tfvars` filled in from the example, and with `AUTH0_DOMAIN`, `AUTH0_CLIENT_ID` and `AUTH0_CLIENT_SECRET` set in your terminal.

- Uncomment `claude_connector`, then run the command below. This creates the Claude and portal applications and changes the tenant's default audience.
- In Auth0, open the `agent-control-demo portal` application and copy its client secret.
- In Secrets Manager, store it as in step 2, with the same key `client_secret`. Name it `agent-control-demo/auth0-portal`.
- Uncomment `auth0_portal`. Fill in the printed `portal_client_id` and the new secret's ARN. Then run the command again to create the consent portal.

```bash
terraform -chdir=infra/base init -backend-config="bucket=STATE_BUCKET" && terraform -chdir=infra/base apply
```

**6. Finish the connections.**
- Add the printed `google_redirect_uri` to the Google OAuth client.
- In Auth0, open Authentication, then Database, then `agent-control-demo-users`, and turn on **Disable Sign Ups**. Without this, anyone could create an account. Terraform does not check it.
- In Auth0, create the demo user in the `agent-control-demo-users` database.
- In Auth0, open each `agent-control-demo` application (chatbot, and claude and portal if you did step 5) and check that this database is the only connection turned on. Otherwise people outside your user list could sign in.
- Copy `.env.example` to `.env`, then add the Anthropic key and the chatbot application's client secret.

## Run a demo

In GitHub, open Actions, choose **Infrastructure**, and run it with `demo` and `build`. Then, on your computer:

```bash
terraform -chdir=infra/demo init -backend-config="bucket=STATE_BUCKET" && terraform -chdir=infra/demo output -raw app_env > .env.demo
```

```bash
uv run python -m app
```

Open http://localhost:8100. When finished, run the workflow with `demo` and `destroy`.

This removes the calendar tools, so neither the chatbot nor Claude can do anything. The gateway address, the portal and the sign-in settings stay, so Claude's connector does not need adding again.

## Kill switch

This stops the agent at the gateway, whichever app it runs in. It uses your own AWS sign-in, not the agent's.

```bash
uv run python -m app.killswitch stop everything
```

| Command | Effect |
|---|---|
| `stop everything` | Every agent action is refused |
| `stop booking` | Creating events is refused. Listing them still works |
| `resume` | Removes every stop |
| `status` | Shows what is stopped |

It works by adding a "forbid" rule, which beats every rule that allows something. The command reports success only after AWS confirms the rule is active, and prints how long that took. It refuses to run if the gateway is not enforcing rules, rather than claim a stop that would do nothing.

It does not stop the chatbot's model from talking, because the model is not called through the gateway yet. It does not undo events already created, and a request already in progress may finish.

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

Remove the connector in Claude. Run `uv run python -m app.killswitch resume`, because a stop left in place blocks the removal. In GitHub, run the workflow with `demo` and `destroy`, then `base` and `destroy`. Then remove GitHub's access from your computer. AWS refuses to delete the state bucket until you empty it. Last, delete the stored secrets and the Auth0 `terraform` application by hand.

```bash
terraform -chdir=infra/github destroy -var github_repo=VALUE_FROM_STEP_4
```

## Cost

Nothing here runs by the hour. AgentCore Gateway is charged per call and per rule check, the model per token, and the two stored secrets cost about $0.40 a month each. Check current AWS prices before relying on this.

## Known limits

- The chatbot runs on one laptop and keeps sessions and conversations in memory. Restarting it signs everyone out.
- Signing out ends the chatbot session. The Auth0 token itself stays valid for up to 10 minutes.
- The gateway address is public and stays up between demos. It refuses calls without a valid Auth0 token, and has no tools while the demo stack is destroyed.
- Destroying the demo does not cancel Google approvals. The person can do that in their Google account.
- Claude can renew its sign-in for up to a day. Blocking the user in Auth0 stops renewal, but a token already issued works for up to 10 minutes.
- Anyone who can change the gateway in AWS, or push to `main`, can remove the kill switch. Stopping them takes separate AWS permissions.
- There are no per-group rules yet. Every user in the demo database gets both calendar tools.
- The model is called directly with an API key, not yet through the gateway.
- Anyone who can push to the `main` branch can use the workflow's AWS and Auth0 access. Keep the repository private, with no one else able to push.
- The Auth0 access covers the whole tenant, not only this demo.
- The state of `infra/github` is a local file, so keep that folder.

## Tests

```bash
uv run pytest
```

They cover the chatbot and the kill switch command, not Claude's connector or the portal. They run the real app, Claude SDK and gateway code against fake AWS, Auth0 and model servers.

Next steps: the ChatGPT app on the same gateway, Claude and GPT models through the gateway with rules on who may use which, Confluence with a second user, Gmail drafts, and a value report.
