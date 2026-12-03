import type { Env } from "./env";
import { RelayDO } from "./relay";

export { RelayDO };

/**
 * 公网中转 Worker。
 *
 * - ``/relay``: Test PC 接入点（WebSocket）。Bearer token 预鉴权后按 Header
 *   ``X-TestPC``（或 ``?pc=`` legacy 兜底）声明的身份分到独立的 RelayDO 实例——
 *   多台 Test PC 互不覆盖。
 * - ``/mcp``: 远程 MCP 客户端入口（X-API-Key 鉴权）。Header ``X-TestPC``
 *   选择目标 Test PC（缺省 default）；``X-Client-ID`` 声明客户端身份，
 *   随隧道透传给 Test PC。HTTP 请求经 WS 隧道整包转发。
 */

const DEFAULT_PC = "default";
const PC_RE = /^[A-Za-z0-9_-]{1,64}$/;

/**
 * 校验身份：非空时必须完整匹配 ``[A-Za-z0-9_-]{1,64}``，非法返回 null（调用方回 400），
 * 不得静默删字符或回落；空值回落缺省；``?pc=``（legacy）兜底同样完整校验。
 */
function resolvePc(headerRaw: string, queryRaw: string | null): string | null {
  const header = headerRaw.trim();
  if (header.length > 0) return PC_RE.test(header) ? header : null;
  const query = (queryRaw ?? "").trim();
  if (query.length === 0) return DEFAULT_PC;
  return PC_RE.test(query) ? query : null;
}

function jsonResponse(status: number, message: string): Response {
  return new Response(JSON.stringify({ error: message }), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);
    const stub = (pc: string) => env.RELAY.get(env.RELAY.idFromName(pc));

    // Test PC relay 客户端接入端点（WebSocket 出站连接）。Bearer token 在此预鉴权，
    // 未鉴权不调用 Durable Object；身份 header 非法直接 400。
    if (url.pathname === "/relay") {
      const auth = request.headers.get("Authorization") ?? "";
      const token = auth.startsWith("Bearer ") ? auth.slice(7) : "";
      if (token !== env.RELAY_TOKEN) {
        return jsonResponse(401, "Unauthorized");
      }
      const pc = resolvePc(request.headers.get("x-testpc") ?? "", url.searchParams.get("pc"));
      if (pc === null) {
        return jsonResponse(400, "Invalid X-TestPC");
      }
      return stub(pc).fetch(request);
    }

    // MCP 入口端点（Devin CLI 等客户端），X-API-Key 鉴权后整体转发
    if (url.pathname.startsWith("/mcp")) {
      const key = request.headers.get("X-API-Key") ?? "";
      if (key !== env.MCP_API_KEY) {
        return jsonResponse(401, "Unauthorized");
      }
      const pc = resolvePc(request.headers.get("x-testpc") ?? "", null);
      if (pc === null) {
        return jsonResponse(400, "Invalid X-TestPC");
      }
      return stub(pc).fetch(request);
    }

    return new Response("Not Found", { status: 404 });
  },
} satisfies ExportedHandler<Env>;