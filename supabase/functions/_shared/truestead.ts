/**
 * TrueStead Plane 2 Edge Guardrail Client for APEX-OmniHub Supabase Edge Functions.
 * Zero external dependencies. Activates when `TRUESTEAD_EDGE_URL` is configured
 * and fails closed on transport, auth, or timeout errors.
 */

export interface TrueSteadEvaluationRequest {
  sessionId: string;
  toolName: string;
  toolInput: Record<string, unknown>;
  phase?: "pre_tool" | "post_tool";
  outputText?: string;
  host?: string;
}

export interface TrueSteadEvaluationResult {
  allowed: boolean;
  decision: "allow" | "deny";
  action: string;
  state: string;
  turn_index: number;
  effective_risk: number;
  receipt_id: string;
  record_digest: string;
  reason: string;
  signature?: { keyid: string; sig: string } | null;
}

const DEFAULT_TIMEOUT_MS = 2_500;
const DEFAULT_USER_AGENT = "APEX-OmniHub-Supabase/1.4.1";

export async function evaluateTrueSteadEdge(
  req: TrueSteadEvaluationRequest,
  options?: {
    edgeUrl?: string;
    apiKey?: string;
    timeoutMs?: number;
  },
): Promise<TrueSteadEvaluationResult | null> {
  const rawUrl = (options?.edgeUrl ?? Deno.env.get("TRUESTEAD_EDGE_URL") ?? "").trim();
  if (!rawUrl) {
    return null;
  }

  const clean = rawUrl.replace(/\/+$/, "");
  const endpoint = clean.endsWith("/v1/evaluate") ? clean : `${clean}/v1/evaluate`;
  const apiKey = options?.apiKey ?? Deno.env.get("TRUESTEAD_API_KEY") ?? "";
  const timeoutMs = options?.timeoutMs ?? DEFAULT_TIMEOUT_MS;

  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "User-Agent": DEFAULT_USER_AGENT,
  };
  if (apiKey) {
    headers["Authorization"] = `Bearer ${apiKey}`;
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const resp = await fetch(endpoint, {
      method: "POST",
      headers,
      body: JSON.stringify({
        session_id: req.sessionId,
        phase: req.phase ?? "pre_tool",
        tool_name: req.toolName,
        tool_input: req.toolInput,
        output_text: req.outputText ?? "",
        host: req.host ?? "apex-omnihub-supabase",
      }),
      signal: controller.signal,
    });

    if (!resp.ok) {
      return {
        allowed: false,
        decision: "deny",
        action: "BLOCK",
        state: "FAIL_CLOSED",
        turn_index: 0,
        effective_risk: 1.0,
        receipt_id: "FAIL_CLOSED",
        record_digest: "",
        reason: `TrueStead edge returned HTTP ${resp.status}`,
      };
    }

    const data = await resp.json() as Partial<TrueSteadEvaluationResult>;
    if (typeof data.allowed !== "boolean") {
      throw new Error("Invalid TrueStead response schema");
    }
    return {
      allowed: data.allowed,
      decision: data.allowed ? "allow" : "deny",
      action: String(data.action ?? (data.allowed ? "ALLOW" : "BLOCK")),
      state: String(data.state ?? "FAIL_CLOSED"),
      turn_index: Number(data.turn_index ?? 0),
      effective_risk: Number(data.effective_risk ?? 0),
      receipt_id: String(data.receipt_id ?? "FAIL_CLOSED"),
      record_digest: String(data.record_digest ?? ""),
      reason: String(data.reason ?? ""),
      signature: data.signature ?? null,
    };
  } catch (err) {
    return {
      allowed: false,
      decision: "deny",
      action: "BLOCK",
      state: "FAIL_CLOSED",
      turn_index: 0,
      effective_risk: 1.0,
      receipt_id: "FAIL_CLOSED",
      record_digest: "",
      reason: `Fail-closed TrueStead edge error: ${err instanceof Error ? err.message : String(err)}`,
    };
  } finally {
    clearTimeout(timer);
  }
}
