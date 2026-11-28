"""Send the harness's model calls to Salesforce Agentforce (Agent API).

With ``--agentforce`` the live factorial issues each pattern's call sequence
against an activated Agentforce agent instead of Amazon Bedrock: one Agent
API session and one message per model call. The orchestration stays
client-side, exactly as in the Bedrock factorial, so the two platforms are
exercised the same way. The agent applies its own topics and instructions to
every message, which the harness cannot see or control; the Agent API reports
no token counts, so tokens are recorded as zero.

Configuration comes ONLY from the environment: AGENTFORCE_DOMAIN,
AGENTFORCE_AGENT_ID, AGENTFORCE_CLIENT_ID, AGENTFORCE_CLIENT_SECRET.
"""
from __future__ import annotations

import os
import threading
import time
import uuid

from anchor.factorial import harness as H

API_BASE = "https://api.salesforce.com/einstein/ai-agent/v1"
FALLBACK = "Sorry, it looks like something has gone wrong"


class AgentforceError(RuntimeError):
    def __init__(self, status):
        code = status if isinstance(status, str) else f"HTTP{status}"
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class AgentforceModel:
    def __init__(self):
        self._domain = os.environ["AGENTFORCE_DOMAIN"].rstrip("/")
        self._agent = os.environ["AGENTFORCE_AGENT_ID"]
        self._lock, self._token, self._token_at = threading.Lock(), None, 0.0

    def _headers(self) -> dict:
        import requests
        with self._lock:
            if self._token is None or time.time() - self._token_at > 900:
                r = requests.post(f"{self._domain}/services/oauth2/token", timeout=30, data={
                    "grant_type": "client_credentials", "client_id": os.environ["AGENTFORCE_CLIENT_ID"],
                    "client_secret": os.environ["AGENTFORCE_CLIENT_SECRET"]})
                if r.status_code != 200:
                    raise AgentforceError(r.status_code)
                self._token, self._token_at = r.json()["access_token"], time.time()
            return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    def invoke(self, model_id, system, user, region=None) -> H.ModelReply:
        import requests
        h = self._headers()
        r = requests.post(f"{API_BASE}/agents/{self._agent}/sessions", headers=h, timeout=60, json={
            "externalSessionKey": str(uuid.uuid4()), "instanceConfig": {"endpoint": self._domain},
            "streamingCapabilities": {"chunkTypes": ["Text"]}, "bypassUser": True})
        if r.status_code >= 300:
            raise AgentforceError(r.status_code)
        sid = r.json()["sessionId"]
        try:
            m = requests.post(f"{API_BASE}/sessions/{sid}/messages", headers=h, timeout=120, json={
                "message": {"sequenceId": 1, "type": "Text", "text": system + "\n\n" + user}})
            if m.status_code >= 300:
                raise AgentforceError(m.status_code)
            text = " ".join(x.get("message", "") for x in m.json().get("messages", []) if x.get("message"))
            if text.strip().startswith(FALLBACK):
                # The agent sometimes answers HTTP 200 with its generic error text (probably once the
                # org's hourly model allowance is spent). That is a failed call, not a reply.
                raise AgentforceError("AgentFallback")
        finally:
            try:
                requests.delete(f"{API_BASE}/sessions/{sid}", timeout=30,
                                headers={**h, "x-session-end-reason": "UserRequest"})
            except requests.RequestException:
                pass
        return H.ModelReply(text, 0, 0)
