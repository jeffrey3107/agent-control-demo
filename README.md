# Agent control demo

A chatbot, and the Claude app, that work in Google Calendar **as the signed-in person**, through Amazon Bedrock AgentCore Gateway.

This is step one of a larger demo about controlling AI agents in a company. It proves one thing: a person signs in with Auth0, approves Google Calendar once, and the agent creates an event for them without the chatbot, Claude or the model ever seeing a Google token.

**Status:** the chatbot works end to end. On December 24, 2026, a demo user signed in with Auth0, approved Google Calendar, and the chatbot created a real event through the gateway. The kill switch was then tried with that user signed in: AWS confirmed `stop everything` in about 9 seconds, the chatbot reported that actions were paused, and booking worked again after `resume`. On December 25, `stop booking` was tried the same way: events could still be listed, booking was refused, and the same chat booked after `resume`. The calendar tools were then destroyed in 38 seconds and rebuilt in 66 from aws-terraform, and the next booking worked without a new Google approval. Destroying the base stack has not been tried. Later that day a signed-in user without the advanced permission called the models through the gateway: Sonnet answered, and Opus and an unlisted model were refused. Given the permission, the same user could use Opus. `stop advanced` (confirmed in 17 seconds) refused Opus while Sonnet and the calendar kept working, and `stop models` (11 seconds) refused both. After `resume` (6 seconds each time) the gateway allowed both again. The last question of that test failed because the gateway refused the sign-in at least 30 seconds before its 10 minutes were up. The chatbot now asks for a new sign-in 90 seconds early. That was then seen working live: it asked for a new sign-in and the gateway refused no calls, though the exact second was not recorded. The Claude app's sign-in is written but has not been tried.

The architecture document, presentation, workplan and diagrams are in [docs](docs/README.md).

The project is split over three repositories. `aws-terraform` is private, because its deployment logs show live account details. Its code and setup steps are in the public copy:

| Repository | What it holds |
|---|---|
| [aws-terraform-public](https://github.com/jeffrey3107/aws-terraform-public) | Infrastructure, without the deployment workflow |
| [aws-images](https://github.com/jeffrey3107/aws-images) | How container images are built |
| **agent-control-demo** (this one) | The chatbot, its kill switch, tests and documents |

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

List events and create events on the person's own calendar. This holds for the chatbot and Claude alike. AWS checks every action against rules before it runs, and refuses anything the rules do not name. The tool definition in [aws-terraform](https://github.com/jeffrey3107/aws-terraform-public/blob/main/agent-control-demo/tools/calendar.json) has no way to delete, edit or invite people.

## Which model people can use

Model calls go through the same gateway, with the person's own sign-in. The gateway adds the Claude key, so the chatbot has none.

| Model | Who |
|---|---|
| Claude Sonnet 5.6 | Everyone signed in |
| Claude Opus 5.6 | People given the `model:advanced` permission |
| Any other | Nobody |

To give someone Opus: in Auth0, open User Management, then Users, then the person, then Permissions. Assign `model:advanced` from the `agent-control-demo gateway` API. It takes effect the next time they sign in. After it is removed, a token already issued works for up to 10 minutes.

The chatbot's menu shows only the models a person was given, but the gateway makes the decision. The [design](docs/design/model-control.md) explains why it is built this way.

## Set up once

1. Follow [the setup in aws-terraform](https://github.com/jeffrey3107/aws-terraform-public/tree/main/agent-control-demo#set-up-once). It covers Google, Auth0, AWS and the first build.
2. Install [uv](https://docs.astral.sh/uv/).
3. Copy `.env.example` to `.env`, then add the chatbot application's client secret from Auth0. The Claude key does not go here. It stays in AWS.

## Run a demo

Build the calendar tools and models: in the Actions of the private repository you deploy from, choose **Agent control demo** and run it with `demo` and `build`. Then, with both repositories side by side on your computer, copy the settings here. They hold no secrets. Repeat this only if they change.

```bash
terraform -chdir=../aws-terraform/agent-control-demo/demo init -backend-config="bucket=STATE_BUCKET" && terraform -chdir=../aws-terraform/agent-control-demo/demo output -raw app_env > .env.demo
```

```bash
uv run python -m app
```

Open http://localhost:8100. When finished, run the workflow again with `demo` and `destroy`.

## Container image

Every push builds the chatbot's image with the recipe in [aws-images](https://github.com/jeffrey3107/aws-images), starts it with made-up settings, and checks that the page opens. The recipe is pinned to an exact commit in [check.yml](.github/workflows/check.yml), so a change there reaches this project only when that line is updated.

The image is not stored or deployed anywhere yet. Demos run the chatbot directly on a laptop.

## Kill switch

This stops the agent at the gateway, whichever app it runs in. It uses your own AWS sign-in, not the agent's.

```bash
uv run python -m app.killswitch stop everything
```

| Command | Effect |
|---|---|
| `stop everything` | Every agent action and model call is refused |
| `stop booking` | Creating events is refused. Listing them still works |
| `stop models` | Every model call is refused, so the chatbot cannot answer. Calendar rules do not change |
| `stop advanced` | Opus is refused. Sonnet and the calendar still work |
| `resume` | Removes every stop |
| `status` | Shows what is stopped |

It works by adding a "forbid" rule, which beats every rule that allows something. The command reports success only after AWS confirms the rule is active, and prints how long that took. It refuses to run if the gateway is not enforcing rules, rather than claim a stop that would do nothing.

It does not control the model the Claude app uses, or anyone with their own Claude key. It does not undo events already created, and a request or answer already in progress may finish. The `booking`, `models` and `advanced` stops need the demo stack to be built, because AWS checks that what they name exists.

## Use it from Claude

Do step 5 of [the setup](https://github.com/jeffrey3107/aws-terraform-public/tree/main/agent-control-demo#set-up-once) and build the demo first. Then, once:

1. Open the `portal_url` printed by the base, sign in as the demo user, and connect Google. A new connection can take five minutes to appear there.
2. In Claude, open Settings, then Connectors, and add a custom connector. Print its address and client ID with the command below.
3. Choose to use your own OAuth client. Enter the client ID, and the client secret of the `agent-control-demo claude` application in Auth0.
4. Connect, and sign in as the **same** demo user.

```bash
terraform -chdir=../aws-terraform/agent-control-demo/base output claude
```

Then ask Claude what is on your calendar tomorrow. This is set up for Claude on the web, desktop and mobile. Claude Code signs in differently and is not covered.

| What you see | Likely cause |
|---|---|
| Portal sign-in fails at once | The portal's address is missing from its Auth0 application. Run the base apply again, from aws-terraform. |
| Claude signs in, then cannot connect | The token is not for this gateway. In Auth0's tenant settings, check that the default audience is `https://agent-control-demo/gateway`. |
| Claude connects but shows no tools | The demo stack is not built. Build it, then reconnect. |
| Claude says Google needs approval | Different users were used in the portal and in Claude, or the approval ran out. Return to the portal. |

## Remove everything

Remove the connector in Claude, then run `uv run python -m app.killswitch resume`, because a stop left in place blocks the removal. Then follow [the removal steps in aws-terraform](https://github.com/jeffrey3107/aws-terraform-public/tree/main/agent-control-demo#remove-everything).

## Cost

Nothing here runs by the hour. AgentCore Gateway is charged per call and per rule check, the model per token, and each stored secret about $0.40 a month. Check current AWS prices before relying on this.

## Known limits

- The chatbot runs on one laptop and keeps sessions and conversations in memory. Restarting it signs everyone out.
- Signing out ends the chatbot session. The Auth0 token itself stays valid for up to 10 minutes.
- The gateway address is public and stays up between demos. It refuses calls without a valid Auth0 token, and has no tools while the demo stack is destroyed.
- Destroying the demo does not cancel Google approvals. The person can do that in their Google account.
- Claude can renew its sign-in for up to a day. Blocking the user in Auth0 stops renewal, but a token already issued works for up to 10 minutes.
- Anyone who can change the gateway in AWS, or push to `main` in aws-terraform, can remove the kill switch. Stopping them takes separate AWS permissions.
- There are no per-group calendar rules yet. Every user in the demo database gets both calendar tools.
- There is no usage limit for each person yet. The Claude workspace's monthly spend limit is the cap.
- A wrong or expired Claude key shows as "The model could not answer". Check the key in Secrets Manager and the Claude Console.
- Access to AWS and Auth0 belongs to aws-terraform, and [its limits](https://github.com/jeffrey3107/aws-terraform-public/tree/main/agent-control-demo#known-limits) are listed there. This repository has none.

## Tests

```bash
uv run pytest
```

They cover the chatbot and the kill switch command, not Claude's connector or the portal. They run the real app, Claude SDK and gateway code against fake AWS, Auth0 and model servers.

Next steps: the ChatGPT app and GPT models on the same gateway, Confluence with a second user, Gmail drafts, and a value report.
