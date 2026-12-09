"""Start and stop the Postgres service on Railway, so the database only runs when it is needed.

Railway bills memory by the minute. The project token is scoped to one environment; it is read
from `RAILWAY_API_TOKEN` and never logged. Without all four settings `from_env` returns None and
the rest of mmscan behaves as before.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

import httpx

log = logging.getLogger("mmscan.railway")

ENDPOINT = "https://backboard.railway.com/graphql/v2"
RUNNING = {"SUCCESS", "DEPLOYING", "INITIALIZING", "BUILDING"}

_LATEST = (
    "query deployments($input: DeploymentListInput!, $first: Int) "
    "{ deployments(input: $input, first: $first) { edges { node { id status } } } }"
)
_REDEPLOY = "mutation deploymentRedeploy($id: String!) { deploymentRedeploy(id: $id) { id } }"
_STOP = "mutation deploymentStop($id: String!) { deploymentStop(id: $id) }"
_DEPLOY = (
    "mutation environmentTriggersDeploy($input: EnvironmentTriggersDeployInput!) "
    "{ environmentTriggersDeploy(input: $input) }"
)


class RailwayError(Exception):
    pass


class RailwayControl:
    def __init__(
        self,
        token: str,
        project_id: str,
        environment_id: str,
        service_id: str,
        transport: httpx.BaseTransport | None = None,
    ):
        self._token = token
        self._ids = {
            "projectId": project_id,
            "environmentId": environment_id,
            "serviceId": service_id,
        }
        self._transport = transport

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> RailwayControl | None:
        names = (
            "RAILWAY_API_TOKEN",
            "RAILWAY_PROJECT_ID",
            "RAILWAY_ENVIRONMENT_ID",
            "MMSCAN_DB_SERVICE_ID",
        )
        values = [(env.get(n) or "").strip() for n in names]
        return cls(*values) if all(values) else None

    def _call(self, query: str, variables: dict) -> dict:
        try:
            with httpx.Client(transport=self._transport, timeout=30) as client:
                resp = client.post(
                    ENDPOINT,
                    json={"query": query, "variables": variables},
                    headers={"Project-Access-Token": self._token},
                )
            resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise RailwayError(f"Railway API call failed: {type(e).__name__}") from None
        if body.get("errors"):
            message = "; ".join(str(e.get("message")) for e in body["errors"])
            raise RailwayError(f"Railway API refused the call: {message}")
        return body.get("data") or {}

    def latest(self) -> dict | None:
        data = self._call(_LATEST, {"input": self._ids, "first": 1})
        edges = (data.get("deployments") or {}).get("edges") or []
        return edges[0]["node"] if edges else None

    def is_running(self) -> bool:
        latest = self.latest()
        return bool(latest) and latest["status"] in RUNNING

    def start(self) -> None:
        """Start Postgres unless it is already running."""
        latest = self.latest()
        if latest and latest["status"] in RUNNING:
            return
        log.info("starting the Postgres service")
        if latest:
            try:
                self._call(_REDEPLOY, {"id": latest["id"]})
                return
            except RailwayError as e:
                log.warning("%s; deploying the service instead", e)
        self._call(_DEPLOY, {"input": self._ids})

    def stop(self) -> None:
        """Stop Postgres if it is running."""
        latest = self.latest()
        if latest and latest["status"] in RUNNING:
            log.info("stopping the Postgres service")
            self._call(_STOP, {"id": latest["id"]})
