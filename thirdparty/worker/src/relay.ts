import { DurableObject } from "cloudflare:workers";
import type { Env } from "./env";

/**
 * RelayDO 持有 Test PC 的 WebSocket 长连接（Test PC 主动出站连入，因此无需
 * 公网 IP / 端口映射），并把公网 /mcp 的 HTTP 请求经 WS 隧道转发给 Test PC
 * 上的本地 FastMCP 服务，流式回传响应（SSE 分块转发）。
 *
 * Worker 完全不感知 MCP 协议：工具列表、会话、协议升级都由 Test PC 端的
 * 本地服务决定，Worker 只做 "HTTP over WebSocket" 的透明中转。
 *
 * 隧道消息协议（JSON）：
 *   Worker → Test PC: {type:"http_request", id, method, path, headers, body(base64)}
 *   Test PC → Worker: {type:"http_response_start", id, status, headers}
 *                      {type:"http_chunk", id, data(base64)}   （可多条，≤64KB/条）
 *                      {type:"http_end", id, error|null}
 *   双向心跳: {type:"ping"} → {type:"pong"}
 */

export const TUNNEL_TIMEOUT_MS = 600_000; // 单请求上限：覆盖工具 300s 超时 + 余量
const KEEPALIVE_INTERVAL_MS = 15_000; // SSE 空闲时注入注释行，防长连接被静默回收
const CHUNK_B64_CHARS = 87_600; // 64KB 二进制 ≈ 87.6K base64 字符（客户端分块上限）

interface PendingHttp {
  head: { status: number; headers: Record<string, string> } | null;
  resolveHead: (head: { status: number; headers: Record<string, string> }) => void;
  rejectHead: (err: Error) => void;
  writer: WritableStreamDefaultWriter<Uint8Array>;
  timer: ReturnType<typeof setTimeout>;
  keepAliveTimer: ReturnType<typeof setInterval> | null;
  lastChunkAt: number;
  writeQueue: Promise<unknown>; // 串行写入链：尊重 WritableStream 背压
}

const FORWARD_REQUEST_HEADERS = [
  "content-type",
  "accept",
  "mcp-session-id",
  "x-mcp-token",
  "x-client-id", // Remote PC 身份：透传给 Test PC（日志/审计/未来归属隔离）
] as const;

function pickForwardHeaders(headers: Headers): Record<string, string> {
  const out: Record<string, string> = {};
  for (const name of FORWARD_REQUEST_HEADERS) {
    const value = headers.get(name);
    if (value) out[name] = value;
  }
  return out;
}

function normalizeHeaders(raw: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (raw && typeof raw === "object") {
    for (const [k, v] of Object.entries(raw)) {
      if (typeof v === "string") out[k] = v;
    }
  }
  return out;
}

function b64encode(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

function b64decode(b64: string): Uint8Array {
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

function isSSE(head: { headers: Record<string, string> }): boolean {
  return (head.headers["content-type"] ?? "").includes("text/event-stream");
}

export class RelayDO extends DurableObject<Env> {
  private ws: WebSocket | null = null;
  private pending = new Map<string, PendingHttp>();

  async fetch(request: Request): Promise<Response> {
    const upgrade = (request.headers.get("Upgrade") ?? "").toLowerCase();
    if (upgrade === "websocket") {
      return this.acceptRelay(request);
    }
    return this.tunnelHttp(request);
  }

  /** Test PC relay 客户端接入（WebSocket 升级） */
  private async acceptRelay(request: Request): Promise<Response> {
    const auth = request.headers.get("Authorization") ?? "";
    const token = auth.startsWith("Bearer ") ? auth.slice(7) : "";
    if (token !== this.env.RELAY_TOKEN) {
      return new Response("Unauthorized", { status: 401 });
    }

    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);
    server.accept();

    // 新连接替换旧连接：旧连接的在途请求以确定方式失败，并显式关闭旧 socket
    const prev = this.ws;
    if (prev && prev !== server) {
      this.failPending(new Error("replaced by new connection"));
      try {
        prev.close(1000, "replaced by new connection");
      } catch {
        // 旧 socket 可能正被远端关闭；失效已由 failPending 完成
      }
    }
    this.ws = server;

    server.addEventListener("message", (event) => this.onMessage(server, String(event.data)));
    server.addEventListener("close", () => this.onSocketClosed(server));
    server.addEventListener("error", () => this.onSocketClosed(server));

    return new Response(null, { status: 101, webSocket: client });
  }

  /** 普通 HTTP 请求：经 WS 隧道转发给 Test PC，流式回传响应 */
  private async tunnelHttp(request: Request): Promise<Response> {
    const ws = this.ws;
    if (!ws) {
      return new Response(JSON.stringify({ error: "relay offline: Test PC 未连接" }), {
        status: 503,
        headers: { "content-type": "application/json" },
      });
    }

    const url = new URL(request.url);
    const id = crypto.randomUUID();
    const body = b64encode(new Uint8Array(await request.arrayBuffer()));

    const { readable, writable } = new TransformStream<Uint8Array, Uint8Array>();
    const writer = writable.getWriter();

    const headPromise = new Promise<{ status: number; headers: Record<string, string> }>(
      (resolve, reject) => {
        const timer = setTimeout(() => {
          this.finalize(id, new Error(`relay timeout after ${TUNNEL_TIMEOUT_MS}ms`));
        }, TUNNEL_TIMEOUT_MS);
        this.pending.set(id, {
          head: null,
          resolveHead: resolve,
          rejectHead: reject,
          writer,
          timer,
          keepAliveTimer: null,
          lastChunkAt: Date.now(),
          writeQueue: Promise.resolve(),
        });
      }
    );

    ws.send(
      JSON.stringify({
        type: "http_request",
        id,
        method: request.method,
        path: url.pathname + url.search,
        headers: pickForwardHeaders(request.headers),
        body,
      })
    );

    let head: { status: number; headers: Record<string, string> };
    try {
      head = await headPromise;
    } catch (err) {
      const message = err instanceof Error ? err.message : "relay error";
      return new Response(JSON.stringify({ error: message }), {
        status: 502,
        headers: { "content-type": "application/json" },
      });
    }

    return new Response(readable, { status: head.status, headers: head.headers });
  }

  private onMessage(server: WebSocket, raw: string): void {
    if (server !== this.ws) return; // 只处理当前 socket 的消息，旧 socket 不得污染新连接
    let msg: Record<string, unknown>;
    try {
      msg = JSON.parse(raw);
    } catch {
      return; // 忽略无法解析的消息
    }

    const type = msg.type;
    if (type === "ping") {
      server.send(JSON.stringify({ type: "pong" }));
      return;
    }
    if (type === "pong") return;

    const id = typeof msg.id === "string" ? msg.id : "";
    const p = this.pending.get(id);
    if (!p) return;

    switch (type) {
      case "http_response_start": {
        if (p.head) return; // 只认第一条响应头
        const head = { status: Number(msg.status) || 502, headers: normalizeHeaders(msg.headers) };
        p.head = head;
        p.resolveHead(head);
        if (isSSE(head)) {
          p.keepAliveTimer = setInterval(() => {
            const cur = this.pending.get(id);
            if (!cur) return;
            if (Date.now() - cur.lastChunkAt >= KEEPALIVE_INTERVAL_MS) {
              cur.lastChunkAt = Date.now();
              cur.writeQueue = cur.writeQueue
                .then(() => cur.writer.write(new TextEncoder().encode(":\n\n")))
                .catch((err) => {
                  this.finalize(id, err instanceof Error ? err : new Error("keep-alive write failed"));
                });
            }
          }, KEEPALIVE_INTERVAL_MS);
        }
        break;
      }
      case "http_chunk": {
        if (!p.head) return; // 响应头未到前的数据不可信，丢弃
        if (typeof msg.data !== "string" || msg.data.length > CHUNK_B64_CHARS) return;
        p.lastChunkAt = Date.now();
        const chunk = b64decode(msg.data);
        p.writeQueue = p.writeQueue
          .then(() => p.writer.write(chunk))
          .catch((err) => {
            this.finalize(id, err instanceof Error ? err : new Error("chunk write failed"));
          });
        break;
      }
      case "http_end": {
        this.finalize(id, msg.error ? new Error(String(msg.error)) : null);
        break;
      }
    }
  }

  /** socket 的 close/error 只清理由该 socket 持有的当前连接 */
  private onSocketClosed(server: WebSocket): void {
    if (this.ws !== server) return;
    this.dropRelay();
  }

  /** 终态清理：pending、timeout/keep-alive timer、writer 收尾只执行一次 */
  private finalize(id: string, err: Error | null): void {
    const p = this.pending.get(id);
    if (!p) return;
    this.pending.delete(id);
    clearTimeout(p.timer);
    if (p.keepAliveTimer) clearInterval(p.keepAliveTimer);
    const fail = err ?? (p.head === null ? new Error("relay closed before response head") : null);
    if (fail) {
      p.rejectHead(fail); // head 已 resolve 时为 no-op
      p.writer.abort(fail).catch(() => {});
    } else {
      p.writer.close().catch(() => {});
    }
  }

  /** 把所有在途请求判失败（替换/断开） */
  private failPending(err: Error): void {
    for (const id of Array.from(this.pending.keys())) {
      this.finalize(id, err);
    }
  }

  /** WS 断开：清空连接并把所有在途请求判失败 */
  private dropRelay(): void {
    this.ws = null;
    this.failPending(new Error("relay disconnected"));
  }
}