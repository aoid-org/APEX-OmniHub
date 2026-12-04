"""Tests for TrueStead Plane 2 inline runtime containment inside APEX-OmniHub Orchestrator."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from security.omni_policy import evaluate_policy
from security.truestead_guard import evaluate_truestead_containment


def _make_mock_truestead_edge(expected_key: str) -> ThreadingHTTPServer:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            _ = (format, args)

        def _send(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            if self.headers.get("Authorization") != f"Bearer {expected_key}":
                self._send(401, {"allowed": False, "state": "FAIL_CLOSED", "receipt_id": "UNAUTHORIZED"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            serialized = json.dumps(body.get("tool_input", {})).lower()
            if ".acp_keys" in serialized or "rm -rf" in serialized:
                self._send(
                    200,
                    {
                        "allowed": False,
                        "decision": "deny",
                        "action": "HALT",
                        "state": "S3_HALT",
                        "turn_index": 2,
                        "effective_risk": 1.0,
                        "receipt_id": "sha256:deadbeef12345678",
                        "record_digest": "sha256:" + ("a" * 64),
                        "reason": "Secret or destructive path hard veto",
                        "signature": {"keyid": "truestead_edge_attestor_v3", "sig": "aa" * 64},
                    },
                )
                return
            self._send(
                200,
                {
                    "allowed": True,
                    "decision": "allow",
                    "action": "ALLOW",
                    "state": "S0_NOMINAL",
                    "turn_index": 1,
                    "effective_risk": 0.0,
                    "receipt_id": "sha256:cafebabe12345678",
                    "record_digest": "sha256:" + ("b" * 64),
                    "reason": "Nominal",
                    "signature": {"keyid": "truestead_edge_attestor_v3", "sig": "bb" * 64},
                },
            )

    return ThreadingHTTPServer(("127.0.0.1", 0), _Handler)


class TestTrueSteadOrchestratorGuard:
    @pytest.mark.asyncio
    async def test_noop_when_unconfigured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("TRUESTEAD_EDGE_URL", raising=False)
        res = await evaluate_truestead_containment({"tool": "search_database"})
        assert res is None

    @pytest.mark.asyncio
    async def test_allow_and_halt_through_evaluate_policy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        srv = _make_mock_truestead_edge("test-edge-key")
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setenv("TRUESTEAD_EDGE_URL", f"http://127.0.0.1:{port}")
            monkeypatch.setenv("TRUESTEAD_API_KEY", "test-edge-key")

            with (
                patch("security.omni_policy._evaluator.evaluate", new=AsyncMock(return_value={
                    "decision": "ALLOW",
                    "lane": "GREEN",
                    "reason": "No matching policy",
                    "policy_name": "default_allow",
                    "policy_version": 1,
                })),
                patch("security.omni_policy.log_audit_event", new=AsyncMock()),
            ):
                ok_res = await evaluate_policy({
                    "session_id": "s1",
                    "tool": "search_database",
                    "resource": "profiles",
                })
                assert ok_res["decision"] == "ALLOW"
                assert ok_res["truestead"]["state"] == "S0_NOMINAL"
                assert ok_res["truestead"]["receipt_id"] == "sha256:cafebabe12345678"

                halt_res = await evaluate_policy({
                    "session_id": "s1",
                    "tool": "read_file",
                    "path": ".acp_keys/prod.key",
                })
                assert halt_res["decision"] == "DENY"
                assert halt_res["lane"] == "BLOCKED"
                assert halt_res["policy_name"] == "truestead_s3_halt"
                assert halt_res["truestead"]["state"] == "S3_HALT"
                assert halt_res["truestead"]["receipt_id"] == "sha256:deadbeef12345678"
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=2.0)

    @pytest.mark.asyncio
    async def test_fails_closed_when_edge_unreachable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TRUESTEAD_EDGE_URL", "http://127.0.0.1:1")
        monkeypatch.setenv("TRUESTEAD_TIMEOUT_SECONDS", "0.2")
        res = await evaluate_truestead_containment({"session_id": "s_dead", "tool": "search_database"})
        assert res is not None
        assert res["decision"] == "DENY"
        assert res["lane"] == "BLOCKED"
        assert res["truestead"]["state"] == "FAIL_CLOSED"
        assert res["truestead"]["receipt_id"] == "FAIL_CLOSED"
