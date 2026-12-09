import json

import httpx
import pytest

from mmscan.railway import RailwayControl, RailwayError

ENV = {
    "RAILWAY_API_TOKEN": "tok",
    "RAILWAY_PROJECT_ID": "p1",
    "RAILWAY_ENVIRONMENT_ID": "e1",
    "MMSCAN_DB_SERVICE_ID": "s1",
}


def control(status, calls, *, redeploy_fails=False):
    """A control whose fake Railway reports `status` for the newest deployment."""

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append((req.headers.get("Project-Access-Token"), body["query"], body["variables"]))
        q = body["query"]
        if "deployments(" in q:
            node = {"id": "d9", "status": status}
            return httpx.Response(200, json={"data": {"deployments": {"edges": [{"node": node}]}}})
        if "deploymentRedeploy" in q and redeploy_fails:
            return httpx.Response(200, json={"errors": [{"message": "cannot redeploy"}]})
        return httpx.Response(200, json={"data": {"ok": True}})

    return RailwayControl("tok", "p1", "e1", "s1", transport=httpx.MockTransport(handler))


def test_from_env_needs_every_setting():
    assert RailwayControl.from_env(ENV) is not None
    for missing in ENV:
        assert RailwayControl.from_env({k: v for k, v in ENV.items() if k != missing}) is None
    assert RailwayControl.from_env({**ENV, "RAILWAY_API_TOKEN": "  "}) is None


@pytest.mark.parametrize(
    "status,running",
    [("SUCCESS", True), ("DEPLOYING", True), ("INITIALIZING", True), ("REMOVED", False),
     ("SLEEPING", False), ("CRASHED", False)],
)  # fmt: skip
def test_is_running_by_status(status, running):
    assert control(status, []).is_running() is running


def test_start_redeploys_a_stopped_deployment_with_the_project_token():
    calls = []
    control("REMOVED", calls).start()
    token, query, variables = calls[-1]
    assert token == "tok" and "deploymentRedeploy" in query and variables == {"id": "d9"}
    assert variables != {} and calls[0][2]["input"] == {
        "projectId": "p1", "environmentId": "e1", "serviceId": "s1",
    }  # fmt: skip


def test_start_does_nothing_when_already_running():
    calls = []
    control("SUCCESS", calls).start()
    assert not any("deploymentRedeploy" in c[1] for c in calls)


def test_start_falls_back_to_a_service_deploy_when_redeploy_is_refused():
    calls = []
    control("REMOVED", calls, redeploy_fails=True).start()
    assert "environmentTriggersDeploy" in calls[-1][1]
    assert calls[-1][2]["input"] == {"projectId": "p1", "environmentId": "e1", "serviceId": "s1"}


def test_stop_stops_only_a_running_deployment():
    calls = []
    control("SUCCESS", calls).stop()
    assert "deploymentStop" in calls[-1][1] and calls[-1][2] == {"id": "d9"}
    calls.clear()
    control("REMOVED", calls).stop()
    assert not any("deploymentStop" in c[1] for c in calls)


def test_api_errors_raise_without_leaking_the_token():
    def handler(req):
        return httpx.Response(200, json={"errors": [{"message": "Not Authorized"}]})

    c = RailwayControl("secret-token", "p", "e", "s", transport=httpx.MockTransport(handler))
    with pytest.raises(RailwayError) as e:
        c.is_running()
    assert "Not Authorized" in str(e.value) and "secret-token" not in str(e.value)
