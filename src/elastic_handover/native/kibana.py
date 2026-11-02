"""Minimal Kibana API client for Agent Builder and Workflows (Kibana 9.5 public APIs).

Authenticates with the `ehr_native` API key (schemas/elasticsearch/native-role.json). The key is
never logged; errors carry the HTTP status and Kibana's message only.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from elastic_handover.config import Settings, get_settings

TERMINAL = {"completed", "failed", "cancelled", "timed_out", "skipped"}
PAUSED = {"waiting", "waiting_for_input"}


class KibanaError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"Kibana API {status}: {message}")
        self.status = status


class Kibana:
    def __init__(self, settings: Settings | None = None, client: httpx.Client | None = None):
        if client is None:
            base, key = (settings or get_settings()).kibana_connection()
            client = httpx.Client(
                base_url=base, headers={"Authorization": f"ApiKey {key}", "kbn-xsrf": "true"}, timeout=120
            )
        self.http = client

    def _call(self, method: str, path: str, **kw: Any) -> Any:
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise ConnectionError(f"Kibana unreachable: {type(exc).__name__}") from exc
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", r.text)
            except ValueError:
                msg = r.text
            raise KibanaError(r.status_code, str(msg)[:500])
        return r.json() if r.content else None

    # ----------------------------------------------------------------- Agent Builder

    def upsert_agent(self, agent: dict) -> str:
        """Create or update; returns "created" | "updated" | "unchanged"."""
        try:
            cur = self._call("GET", f"/api/agent_builder/agents/{agent['id']}")
        except KibanaError as e:
            if e.status != 404:
                raise
            self._call("POST", "/api/agent_builder/agents", json=agent)
            return "created"
        body = {k: v for k, v in agent.items() if k != "id"}
        # Compare what the agent does; Kibana adds server-side fields (owner, ACL entries, timestamps).
        same = all(cur.get(k) == body[k] for k in ("name", "description", "labels") if k in body) and all(
            cur.get("configuration", {}).get(k) == v for k, v in body["configuration"].items()
        )
        if same:
            return "unchanged"
        self._call("PUT", f"/api/agent_builder/agents/{agent['id']}", json=body)
        return "updated"

    def get_agent(self, agent_id: str) -> dict:
        return self._call("GET", f"/api/agent_builder/agents/{agent_id}")

    # ----------------------------------------------------------------- Workflows

    def upsert_workflow(self, workflow_id: str, yaml_text: str) -> str:
        try:
            cur = self._call("GET", f"/api/workflows/workflow/{workflow_id}")
        except KibanaError as e:
            if e.status != 404:
                raise
            self._call("POST", "/api/workflows/workflow", json={"id": workflow_id, "yaml": yaml_text})
            return "created"
        if cur.get("yaml") == yaml_text:
            return "unchanged"
        self._call("PUT", f"/api/workflows/workflow/{workflow_id}", json={"yaml": yaml_text})
        return "updated"

    def get_workflow(self, workflow_id: str) -> dict:
        return self._call("GET", f"/api/workflows/workflow/{workflow_id}")

    def run_workflow(self, workflow_id: str, inputs: dict, metadata: dict | None = None) -> str:
        body: dict[str, Any] = {"inputs": inputs}
        if metadata:
            body["metadata"] = metadata
        r = self._call("POST", f"/api/workflows/workflow/{workflow_id}/run", json=body)
        return r["workflowExecutionId"]

    def execution(self, execution_id: str, outputs: bool = False) -> dict:
        params = {"includeOutput": "true", "includeInput": "true"} if outputs else {}
        return self._call("GET", f"/api/workflows/executions/{execution_id}", params=params)

    def wait(self, execution_id: str, timeout_s: float = 600, poll_s: float = 4) -> dict:
        """Poll until the execution pauses (approval wait) or ends; returns it with step outputs."""
        deadline = time.monotonic() + timeout_s
        while True:
            e = self.execution(execution_id)
            if e.get("status") in TERMINAL | PAUSED:
                return self.execution(execution_id, outputs=True)
            if time.monotonic() > deadline:
                raise TimeoutError(f"workflow execution {execution_id} still {e.get('status')} after {timeout_s}s")
            time.sleep(poll_s)

    def resume(self, execution_id: str, input: dict) -> None:
        self._call("POST", f"/api/workflows/executions/{execution_id}/resume", json={"input": input})

    def cancel(self, execution_id: str) -> None:
        self._call("POST", f"/api/workflows/executions/{execution_id}/cancel")
