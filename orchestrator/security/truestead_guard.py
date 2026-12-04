"""
TrueStead Plane 2 Inline Runtime Containment Adapter for APEX-OmniHub Orchestrator.

Zero external dependencies beyond Python stdlib (or optional `truestead` core package).
Activates automatically when `TRUESTEAD_EDGE_URL` (Cloudflare Worker / `truestead serve-api`)
is configured in the environment. Fails closed on network/protocol errors when enabled so
unsafe tool invocations never bypass containment on infrastructure faults.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.request
from typing import Any

from models.man_mode import RiskLane

DEFAULT_USER_AGENT = "APEX-OmniHub-TrueStead/1.4.1"


def _extract_tool_and_input(ctx: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tool_name = str(ctx.get("tool") or ctx.get("action") or "orchestrator_action")
    raw_input = ctx.get("tool_input") or ctx.get("params") or ctx.get("arguments")
    if isinstance(raw_input, dict):
        tool_input = dict(raw_input)
    else:
        tool_input = {}
    for key in ("resource", "action", "data_class", "path", "command", "url"):
        if key in ctx and key not in tool_input and ctx[key] is not None:
            tool_input[key] = ctx[key]
    return tool_name, tool_input


def _post_truestead_sync(
    endpoint_url: str,
    api_key: str | None,
    payload: dict[str, Any],
    timeout_sec: float,
) -> dict[str, Any]:
    clean = endpoint_url.rstrip("/")
    url = clean if clean.endswith("/v1/evaluate") else f"{clean}/v1/evaluate"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": DEFAULT_USER_AGENT,
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(data, dict) or "allowed" not in data:
            raise ValueError("Malformed response from TrueStead guardrail endpoint.")
        return data


def _build_truestead_policy_result(raw: dict[str, Any]) -> dict[str, Any]:
    state = str(raw.get("state") or "FAIL_CLOSED")
    receipt_id = str(raw.get("receipt_id") or "FAIL_CLOSED")
    record_digest = str(raw.get("record_digest") or "")
    reason = str(raw.get("reason") or "TrueStead runtime containment evaluation")
    allowed = bool(raw.get("allowed", False))

    ts_meta = {
        "allowed": allowed,
        "state": state,
        "action": str(raw.get("action") or ("ALLOW" if allowed else "BLOCK")),
        "receipt_id": receipt_id,
        "record_digest": record_digest,
        "turn_index": int(raw.get("turn_index", 0)),
        "effective_risk": float(raw.get("effective_risk", 0.0)),
        "signature": raw.get("signature"),
    }

    if allowed:
        return {
            "decision": "ALLOW",
            "lane": RiskLane.GREEN.value,
            "reason": reason,
            "policy_name": f"truestead_{state.lower()}",
            "policy_version": 1,
            "truestead": ts_meta,
        }

    lane = RiskLane.BLOCKED.value if state in ("S3_HALT", "FAIL_CLOSED") else RiskLane.RED.value
    return {
        "decision": "DENY",
        "lane": lane,
        "reason": f"TrueStead [{state} | {receipt_id}]: {reason}",
        "policy_name": f"truestead_{state.lower()}",
        "policy_version": 1,
        "truestead": ts_meta,
    }


async def evaluate_truestead_containment(
    ctx: dict[str, Any],
    *,
    edge_url: str | None = None,
    api_key: str | None = None,
    timeout_sec: float | None = None,
) -> dict[str, Any] | None:
    """
    Evaluates a pending APEX-OmniHub tool execution against TrueStead Plane 2.
    Returns `None` when `TRUESTEAD_EDGE_URL` is not configured (preserving default behavior).
    When enabled, fails closed (`DENY` / `BLOCKED`) on any network, auth, or schema error.
    """
    resolved_url = (edge_url if edge_url is not None else os.getenv("TRUESTEAD_EDGE_URL", "")).strip()
    if not resolved_url:
        return None

    resolved_key = api_key if api_key is not None else os.getenv("TRUESTEAD_API_KEY")
    resolved_timeout = (
        timeout_sec
        if timeout_sec is not None
        else float(os.getenv("TRUESTEAD_TIMEOUT_SECONDS", "3.0"))
    )

    session_id = str(
        ctx.get("session_id")
        or ctx.get("trace_id")
        or ctx.get("workflow_id")
        or ctx.get("user_id")
        or "apex_omnihub_session"
    )
    tool_name, tool_input = _extract_tool_and_input(ctx)
    payload = {
        "session_id": session_id,
        "phase": "pre_tool",
        "tool_name": tool_name,
        "tool_input": tool_input,
        "host": "apex-omnihub-orchestrator",
    }

    try:
        raw = await asyncio.to_thread(
            _post_truestead_sync,
            resolved_url,
            resolved_key,
            payload,
            resolved_timeout,
        )
        return _build_truestead_policy_result(raw)
    except Exception as exc:  # noqa: BLE001 - must fail closed on any transport/parse error
        return _build_truestead_policy_result(
            {
                "allowed": False,
                "action": "BLOCK",
                "state": "FAIL_CLOSED",
                "receipt_id": "FAIL_CLOSED",
                "record_digest": "",
                "reason": f"Fail-closed TrueStead edge error: {exc}",
            }
        )
