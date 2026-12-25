# Control over AI models: design

Approved December 25, 2026. The connections, rules and chatbot change are built. The per-person usage limit is not, and
the tests below are not all done. Of the four unknowns, three are settled: AWS names a model call `<target>___POST:/v1/messages`,
the existing gateway accepts models, and the chatbot does not send people to sign in again when the key is wrong. Tool use
works, but thinking did not appear in the test, so that part is still open.

## The problem, before this change

The gateway controls what the agent can do in the calendar. It does not control the AI model. The chatbot calls
Claude directly with a key kept on the laptop, so there is no rule for who may use which model, and the kill switch
does not cover model calls.

## The proposal

Send model calls through the same gateway, with the same sign-in, rules and kill switch.

```mermaid
flowchart LR
  P[Signed-in person] --> C[Chatbot]
  C -->|their sign-in token| G[AgentCore Gateway]
  G -->|asks first| R[Rules and kill switch]
  G -->|as that person| K[Google Calendar]
  G -->|key held in AWS| S[Claude Sonnet 5.6]
  G -->|key held in AWS| O[Claude Opus 5.6]
```

The chatbot stops holding a Claude key. It sends the person's sign-in token, and the gateway adds the key.

## Who may use what

| Model | Who | Price per million tokens, in / out |
|---|---|---|
| Claude Sonnet 5.6, the default | Everyone signed in | $2 / $10 |
| Claude Opus 5.6 | People given the `model:advanced` permission in Auth0 | $4 / $20 |
| Anything else | Nobody | |

- Each model is its own gateway target, listing that one model. AWS rules apply to a target, not to a model inside
  it, so two models behind one target could not have different rules.
- The Opus rule reads the permission from the sign-in token. A changed permission takes effect at the next sign-in,
  and tokens last ten minutes.
- The chatbot offers only the models a person may use. That is a convenience. The gateway makes the decision.
- This changes the default. Today everyone gets Opus 5.6.
- GPT models could be added later the same way, as another target with its own rule.
- A refused person is told so. The chatbot never swaps in another model without saying.

## Kill switch

| Command | Effect |
|---|---|
| `stop advanced` (new) | Nobody can use Opus. Sonnet and the calendar keep working. |
| `stop models` (new) | No model calls at all. |
| `stop booking` | As today. |
| `stop everything` | As today. The rule covers every action on the gateway, so it should also cover models. To be proven. |
| `resume` | Removes every stop, as today. |

A stop blocks the next call. An answer already being written may still finish.

## Spending

Two limits, because neither is enough alone:

1. **Per person, at the gateway:** 60,000 tokens a minute. At Opus output prices that is at most about $1.20 a
   minute. AWS says these limits are approximate and let calls through if the limit service fails, so they
   smooth out heavy use. They are not a security control or a budget.
2. **Total, at Anthropic:** a separate Claude workspace for this gateway's key, with a monthly spend limit.

## What changes

| Where | Change |
|---|---|
| Claude Console, by hand | A workspace with a spend limit, and a new key used only by the gateway |
| AWS Secrets Manager, by hand | That key, under the existing `agent-control-demo/` prefix, so Terraform never sees it |
| `base` stack | The key's connection, the `model:advanced` permission, and role checks turned on in Auth0 |
| Auth0, by hand | Giving a person the permission |
| `demo` stack | Two model targets, two allow rules, one usage limit. Destroying the demo also turns off the models. |
| Chatbot | Uses the gateway for models, adds a model menu, and explains "not allowed", "paused" and "too much use". `ANTHROPIC_API_KEY` is removed. |
| Kill switch | The two new stops |

**AWS permissions to widen, which need separate approval:**

- The gateway's role, and the boundary that caps it: read this one API key (`GetResourceApiKey`).
- GitHub's role: create, read, update and delete API key connections named `agent-control-demo-*`, and usage limits
  on this gateway.
- GitHub's role: use AWS Cloud Control (`cloudformation:CreateResource` and its read, update and delete partners).
  The main AWS plugin for Terraform cannot make usage limits yet, and the one that can works this way. AWS cannot
  limit these by name, but each request still needs the narrower permissions above. If this is too wide, leave out
  the per-person limit and rely on the monthly one.

## Cost

Nothing hourly. The model tokens cost the same as today.

- One stored secret: about $0.40 a month.
- Gateway and rule checks: about $0.06 for 1,000 questions, at two model calls each.

## What it does not stop

- **Someone with their own Claude key.** The control holds only while the gateway has the only company key. After the
  change is proven, the key now on the laptop must be revoked.
- **The Claude app and ChatGPT.** They choose their own models. Only their calendar actions pass through this gateway.
- **What people type.** Checking prompts and answers for sensitive content is a separate feature.

## Other options

| Option | Why not |
|---|---|
| A list of allowed models inside the chatbot | Anyone holding the key can go around it |
| A separate model gateway such as LiteLLM | A second system to run and secure, with its own rules and kill switch |
| One ready-made target for all Claude models | Simpler, but the rules could not tell Sonnet from Opus |
| Claude through Amazon Bedrock | No key to store, but separate pricing and model access. It could replace the Anthropic target later without changing the rules' shape. |

## Checked, and still unknown

**Checked without touching the cloud**

- Terraform accepts the targets, key connection, Auth0 permission and usage limit (`terraform validate`).
- The Claude library sends the person's token to the gateway address and no API key, tested against a pretend
  gateway. A refusal comes back as a clear error and is not retried.

**To settle first, in this order, before changing the chatbot**

1. The exact name AWS gives a model call in a rule. Its page shows `/inference/v1/...` in one example, and other
   published examples leave out `/inference`.
2. Whether the calendar gateway, which was created for tools, accepts model targets without being replaced.
3. Whether Claude's thinking, tool use and version header pass through unchanged. The header may need to be allowed
   by name.
4. Whether a bad stored key looks different from an expired sign-in. Otherwise people could be sent to sign in again
   and again.

If 1 or 2 fails, stop and come back with a new design.

## Tests that prove it

1. A person without the permission uses Sonnet and books an event.
2. The same person asks the gateway for Opus directly, skipping the chatbot, and is refused.
3. After getting the permission and signing in again, the same request works.
4. A model on neither list is refused.
5. `stop advanced`: Opus is refused, Sonnet still works.
6. `stop models`, then `stop everything`: both models are refused, and `resume` brings them back.
7. Steady heavy use is slowed. This needs several minutes of traffic, so agree its cost first.
8. The laptop has no Claude key, and the chatbot still works.

Results on December 25, 2026:

- **Passed:** 2, 3, 4, 5 and 8.
- **Partly done:** 1, because Sonnet read the calendar but was not asked to book. 6, because `stop models` and `resume`
  worked, but `stop everything` was not tried against a direct model call.
- **Not done:** 7, because the usage limit is not built.

## Order of work

1. Approve this design.
2. Create the workspace, key and secret by hand.
3. Approve the wider AWS permissions, then review the Terraform plan.
4. Build the targets and settle the four unknowns.
5. Change the chatbot and kill switch, then run the tests.
6. Revoke the old key, and update the project documents.

## Sources

- [Inference targets](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-targets-inference.html)
  and [provider targets](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-target-inference-provider.html)
- [How rules name actions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-scope.html)
- [Usage limits and how exact they are](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-rate-limits-enforcement.html)
- [AgentCore prices](https://aws.amazon.com/bedrock/agentcore/pricing/)
- [Auth0 role checks](https://auth0.com/docs/get-started/apis/enable-role-based-access-control-for-apis)
- [Claude workspaces](https://platform.claude.com/docs/en/manage-claude/workspaces)
