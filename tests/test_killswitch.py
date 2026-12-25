"""Runs the real kill switch against a fake AWS that takes a moment to apply each change."""

import pytest

from app import killswitch
from app.killswitch import KillSwitch, SwitchError

URL = "https://demo-abc123.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp"
ARN = "arn:aws:bedrock-agentcore:us-east-1:111122223333:gateway/demo-abc123"


class FakeAws:
    def __init__(self, mode="ENFORCE", fail=False):
        self.policies = [{"policyId": "p0", "name": "allow_calendar", "status": "ACTIVE"}]
        self.mode = mode
        self.fail = fail
        self.created = []

    def get_gateway(self, gatewayIdentifier):
        assert gatewayIdentifier == "demo-abc123"
        engine = {
            "arn": "arn:aws:bedrock-agentcore:us-east-1:111122223333:policy-engine/eng-1",
            "mode": self.mode,
        }
        return {"gatewayArn": ARN, **({"policyEngineConfiguration": engine} if self.mode else {})}

    def list_policies(self, policyEngineId, nextToken=None):
        """One rule per page, to prove the switch reads every page."""
        assert policyEngineId == "eng-1"
        at = int(nextToken or 0)
        more = {"nextToken": str(at + 1)} if at + 1 < len(self.policies) else {}
        return {"policies": [dict(p) for p in self.policies[at : at + 1]], **more}

    def create_policy(self, **kwargs):
        assert kwargs["name"] not in [p["name"] for p in self.policies]
        self.created.append(kwargs)
        policy = {"policyId": f"p{len(self.created)}", "name": kwargs["name"], "status": "CREATING"}
        self.policies.append({**policy, "enforcementMode": kwargs["enforcementMode"]})
        return policy

    def delete_policy(self, policyEngineId, policyId):
        next(p for p in self.policies if p["policyId"] == policyId)["status"] = "DELETING"

    def get_policy(self, policyEngineId, policyId):
        return {"statusReasons": ["Not allowed."]}

    def tick(self, seconds):
        self.policies = [p for p in self.policies if p["status"] != "DELETING"]
        for policy in self.policies:
            if policy["status"] == "CREATING":
                policy["status"] = "CREATE_FAILED" if self.fail else "ACTIVE"

    def names(self):
        return [p["name"] for p in self.policies]


def switch(aws):
    return KillSwitch(aws, URL, sleep=aws.tick)


def test_stop_and_resume_leave_the_normal_rule_alone():
    aws = FakeAws()
    switch(aws).stop("everything")
    assert switch(aws).active() == ["everything"]
    assert aws.created[0]["definition"]["cedar"]["statement"].startswith(
        "forbid(principal, action, resource is"
    )
    assert aws.created[0]["enforcementMode"] == "ACTIVE"

    assert switch(aws).resume() == ["everything"]
    assert switch(aws).active() == []
    assert aws.names() == ["allow_calendar"]


def test_stop_booking_names_only_that_tool_on_this_gateway():
    aws = FakeAws()
    switch(aws).stop("booking")
    rule = aws.created[0]["definition"]["cedar"]["statement"]
    assert "calendar___create_event" in rule and ARN in rule and "list_events" not in rule


def test_stopping_twice_adds_one_rule():
    aws = FakeAws()
    switch(aws).stop("everything")
    switch(aws).stop("everything")
    assert len(aws.created) == 1


@pytest.mark.parametrize("mode", ["LOG_ONLY", None])
def test_never_claims_a_stop_that_would_do_nothing(mode):
    aws = FakeAws(mode=mode)
    with pytest.raises(SwitchError, match="not enforcing"):
        switch(aws).stop("everything")
    with pytest.raises(SwitchError, match="not enforcing"):
        switch(aws).active()
    assert aws.created == []


def test_a_failed_stop_is_reported_and_can_be_tried_again():
    aws = FakeAws(fail=True)
    with pytest.raises(SwitchError, match="Not allowed"):
        switch(aws).stop("everything")
    assert switch(aws).active() == []
    aws.fail = False
    switch(aws).stop("everything")
    assert switch(aws).active() == ["everything"]


def test_a_stop_aws_never_confirms_is_not_called_done(monkeypatch):
    monkeypatch.setattr(killswitch, "WAIT_SECONDS", 3)
    with pytest.raises(SwitchError, match="did not confirm"):
        KillSwitch(FakeAws(), URL, sleep=lambda s: None).stop("everything")


def test_model_stops_leave_the_calendar_alone():
    aws = FakeAws()
    switch(aws).stop("advanced")
    switch(aws).stop("models")
    advanced, both = (c["definition"]["cedar"]["statement"] for c in aws.created)
    assert "model-advanced" in advanced and "model-standard" not in advanced
    assert "model-advanced" in both and "model-standard" in both
    assert all(ARN in rule and "calendar" not in rule for rule in (advanced, both))
    assert sorted(switch(aws).resume()) == ["advanced", "models"]
