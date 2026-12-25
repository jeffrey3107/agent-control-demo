"""The kill switch: adds or removes a "forbid" rule that AWS checks before every agent action.

A forbid rule beats every permit rule, so nothing the chatbot, Claude or the model does can get past it.
Runs with your own AWS sign-in, never the agent's.

    uv run python -m app.killswitch status
    uv run python -m app.killswitch stop everything
    uv run python -m app.killswitch stop booking
    uv run python -m app.killswitch stop models
    uv run python -m app.killswitch stop advanced
    uv run python -m app.killswitch resume
"""

import argparse
import sys
import time

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.config import load

WAIT_SECONDS = 60

# {gateway} becomes this gateway's ARN. AWS accepts "every action" only without naming a gateway, which is
# safe here because these rules are attached to this one alone.
RULES = {
    "everything": "forbid(principal, action, resource is AgentCore::Gateway);",
    "booking": (
        'forbid(principal, action == AgentCore::Action::"calendar___create_event", '
        'resource == AgentCore::Gateway::"{gateway}");'
    ),
    "models": (
        'forbid(principal, action in [AgentCore::Action::"model-standard___POST:/v1/messages", '
        'AgentCore::Action::"model-advanced___POST:/v1/messages"], '
        'resource == AgentCore::Gateway::"{gateway}");'
    ),
    "advanced": (
        'forbid(principal, action == AgentCore::Action::"model-advanced___POST:/v1/messages", '
        'resource == AgentCore::Gateway::"{gateway}");'
    ),
}


class SwitchError(Exception):
    pass


class KillSwitch:
    def __init__(self, control, gateway_url: str, sleep=time.sleep):
        self._control = control
        self._sleep = sleep
        gateway_id = gateway_url.split("://")[-1].split(".")[0]
        gateway = control.get_gateway(gatewayIdentifier=gateway_id)
        rules = gateway.get("policyEngineConfiguration") or {}
        self._arn = gateway["gatewayArn"]
        self._engine = rules.get("arn", "").split("/")[-1]
        self._enforced = rules.get("mode") == "ENFORCE"

    def active(self) -> list[str]:
        """The stops now in force."""
        self._check()
        return [n for n, p in self._stops().items() if p["status"] == "ACTIVE" and self._on(p)]

    def stop(self, what: str) -> None:
        self._check()
        old = self._stops().get(what)
        if old and old["status"] == "ACTIVE" and self._on(old):
            return
        if old:  # Left over from a failed or unfinished attempt.
            self._remove(what, old["policyId"])
        made = self._control.create_policy(
            policyEngineId=self._engine,
            name=f"stop_{what}",
            description="Kill switch. Remove with: python -m app.killswitch resume",
            definition={"cedar": {"statement": RULES[what].replace("{gateway}", self._arn)}},
            enforcementMode="ACTIVE",
            validationMode="IGNORE_ALL_FINDINGS",  # AWS warns about rules that block everyone. This one should.
        )
        self._wait(what, lambda p: p and p["status"] == "ACTIVE", made["policyId"])

    def resume(self) -> list[str]:
        """Removes every stop, and returns the ones removed."""
        found = self._stops() if self._engine else {}
        for what, policy in found.items():
            self._remove(what, policy["policyId"])
        return list(found)

    def _check(self) -> None:
        if not self._engine or not self._enforced:
            raise SwitchError(
                "The gateway is not enforcing rules, so a stop would do nothing. "
                "To stop the agent now, destroy the demo stack instead."
            )

    @staticmethod
    def _on(policy: dict) -> bool:
        return policy.get("enforcementMode", "ACTIVE") == "ACTIVE"

    def _stops(self) -> dict[str, dict]:
        found, more = {}, {}
        while True:
            page = self._control.list_policies(policyEngineId=self._engine, **more)
            for policy in page["policies"]:
                what = policy["name"].removeprefix("stop_")
                if policy["name"].startswith("stop_") and what in RULES:
                    found[what] = policy
            if not page.get("nextToken"):
                return found
            more = {"nextToken": page["nextToken"]}

    def _remove(self, what: str, policy_id: str) -> None:
        self._control.delete_policy(policyEngineId=self._engine, policyId=policy_id)
        self._wait(what, lambda p: p is None, policy_id)

    def _wait(self, what: str, done, policy_id: str) -> None:
        for _ in range(WAIT_SECONDS):
            policy = self._stops().get(what)
            if done(policy):
                return
            if policy and policy["status"].endswith("_FAILED"):
                detail = self._control.get_policy(policyEngineId=self._engine, policyId=policy_id)
                reasons = "; ".join(detail.get("statusReasons") or []) or policy["status"]
                raise SwitchError(f"AWS did not apply the change to '{what}': {reasons}")
            self._sleep(1)
        raise SwitchError(f"AWS did not confirm the change to '{what}' within {WAIT_SECONDS} seconds.")


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.killswitch", description="Stop or resume the agent.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("stop").add_argument("what", choices=RULES)
    commands.add_parser("resume")
    options = parser.parse_args(arguments)

    settings = load()
    started = time.perf_counter()
    try:
        switch = KillSwitch(
            boto3.client("bedrock-agentcore-control", region_name=settings.aws_region), settings.gateway_url
        )
        if options.command == "stop":
            switch.stop(options.what)
            print(f"STOPPED: {options.what}. AWS confirmed in {time.perf_counter() - started:.1f} seconds.")
        elif options.command == "resume":
            removed = ", ".join(switch.resume()) or "nothing was stopped"
            print(f"RUNNING ({removed}). AWS confirmed in {time.perf_counter() - started:.1f} seconds.")
        else:
            print("STOPPED: " + ", ".join(stops) if (stops := switch.active()) else "RUNNING")
    except (SwitchError, ClientError, BotoCoreError) as error:
        print(f"NOT CHANGED OR NOT CONFIRMED. {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
