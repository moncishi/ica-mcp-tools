// R1/R2/R3 回归验证：用 esbuild 打包 src/ 并 stub "cloudflare:workers"，
// 驱动三种缺陷场景断言。零新依赖，`node scripts/verify-regressions.mjs` 直接运行。
//
// 场景：
//   (a) http_end 早于 http_response_start → tunnelHttp 快速返回 502（不得挂起）
//   (b) 旧 socket 被替换后再 close / 发消息，不影响新连接及其 pending
//   (c) /relay 未鉴权 401（不调用 DO）、X-TestPC 非法 400、chunk 串行写入（有背压）
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
import path from "node:path";
import assert from "node:assert/strict";

const root = path.dirname(fileURLToPath(import.meta.url)); // thirdparty/worker/scripts
const workerRoot = path.resolve(root, "..");

// ---------- 全局假对象（必须在 import 打包产物之前注入） ----------

const wsPairs = []; // { client, server }，按创建顺序

class FakeServerSocket {
  constructor() {
    this.listeners = { message: [], close: [], error: [] };
    this.sent = [];
    this.closed = false;
  }
  accept() {}
  addEventListener(type, fn) {
    this.listeners[type].push(fn);
  }
  send(data) {
    this.sent.push(data);
  }
  close() {
    if (this.closed) return;
    this.closed = true;
    queueMicrotask(() => {
      for (const fn of this.listeners.close) fn();
    });
  }
  emit(type, payload) {
    for (const fn of this.listeners[type]) fn(payload);
  }
}

globalThis.WebSocketPair = class WebSocketPair {
  constructor() {
    const server = new FakeServerSocket();
    this[0] = {}; // 客户端侧，验证脚本无需驱动
    this[1] = server;
    wsPairs.push({ client: this[0], server });
  }
};

// Node 的 undici Response 不允许 101（仅 Worker 运行时合法），包一层：
// 101 返回最小假响应，其余委托真实 Response。
const RealResponse = globalThis.Response;
globalThis.Response = class FakeResponse {
  constructor(body, init = {}) {
    if (init.status === 101) {
      this.status = 101;
      this.ok = true;
      this.headers = init.headers ?? new Headers();
      this.body = null;
      return;
    }
    return new RealResponse(body, init);
  }
};

// TransformStream 假实现：write() 挂起直到测试手动 resolve/reject，
// 用于断言 http_chunk 串行写入以及写失败终止请求。
const streams = [];
globalThis.TransformStream = class FakeTransformStream {
  constructor() {
    this.writeCalls = 0;
    this.aborted = null;
    this.closed = false;
    this.pendingWrites = [];
    this.readable = new ReadableStream({
      start: (c) => {
        this._controller = c;
      },
    });
    this.writable = {
      getWriter: () => ({
        write: (chunk) => {
          this.writeCalls += 1;
          return new Promise((resolve, reject) => {
            this.pendingWrites.push({ resolve, reject, chunk });
          });
        },
        close: () => {
          this.closed = true;
          return Promise.resolve();
        },
        abort: (reason) => {
          this.aborted = reason;
          return Promise.resolve();
        },
      }),
    };
    streams.push(this);
  }
};

// ---------- 打包 src ----------

const result = await build({
  entryPoints: [path.join(workerRoot, "src/index.ts")],
  bundle: true,
  format: "esm",
  platform: "browser",
  alias: { "cloudflare:workers": path.join(root, "stubs/cloudflare-workers.mjs") },
  write: false,
  logLevel: "silent",
});
const mod = await import(
  "data:text/javascript;base64," + Buffer.from(result.outputFiles[0].text).toString("base64")
);

// ---------- 工具 ----------

const env = { RELAY_TOKEN: "secret", MCP_API_KEY: "mcp-secret", RELAY: null };

const b64 = (s) => Buffer.from(s, "utf8").toString("base64");
const tick = () => new Promise((r) => setTimeout(r, 0));

function withTimeout(p, ms, label) {
  return Promise.race([
    p,
    new Promise((_, reject) => setTimeout(() => reject(new Error(`timeout waiting for ${label}`)), ms)),
  ]);
}

function openRelay() {
  return new mod.RelayDO({}, env);
}

async function connect(doObj) {
  const resp = await doObj.fetch(
    new Request("https://relay.test/relay", {
      headers: { Upgrade: "websocket", Authorization: "Bearer secret" },
    })
  );
  assert.equal(resp.status, 101);
  return wsPairs[wsPairs.length - 1].server;
}

// 启动一个转发请求并等它注册到 pending（tunnelHttp 先 await request.arrayBuffer() 再 ws.send）。
// 返回普通对象而不是 tunnel promise：await 它只等注册完成，tunnel 保持 pending 供测试驱动。
async function startTunnel(doObj, path = "/mcp/x") {
  const tunnel = doObj.fetch(new Request(`https://relay.test${path}`, { method: "POST", body: "{}" }));
  await tick();
  return { tunnel };
}

async function relayNamespace() {
  const calls = [];
  return {
    calls,
    ns: {
      idFromName(name) {
        return { name };
      },
      get(id) {
        calls.push(id.name);
        return { fetch: async () => new Response("ok", { status: 200 }) };
      },
    },
  };
}

let failures = 0;
function check(name, fn) {
  return Promise.resolve()
    .then(fn)
    .then(() => console.log(`PASS ${name}`))
    .catch((err) => {
      failures += 1;
      console.error(`FAIL ${name}: ${err.message}`);
    });
}

// ---------- 场景 (a)：响应头前 http_end → 快速 502 ----------

await check("R1: http_end(error) before head -> fast 502, no hang", async () => {
  const doObj = openRelay();
  const server = await connect(doObj);
  const { tunnel } = await startTunnel(doObj);
  const reqMsg = JSON.parse(server.sent[0]);
  server.emit("message", {
    data: JSON.stringify({ type: "http_end", id: reqMsg.id, error: "connection refused" }),
  });
  const resp = await withTimeout(tunnel, 2000, "R1 http_end(error)");
  assert.equal(resp.status, 502);
  assert.equal((await resp.json()).error, "connection refused");
});

await check("R1: http_end without error and no head -> protocol error 502", async () => {
  const doObj = openRelay();
  const server = await connect(doObj);
  const { tunnel } = await startTunnel(doObj);
  const reqMsg = JSON.parse(server.sent[0]);
  server.emit("message", { data: JSON.stringify({ type: "http_end", id: reqMsg.id }) });
  const resp = await withTimeout(tunnel, 2000, "R1 http_end no-error");
  assert.equal(resp.status, 502);
  assert.equal((await resp.json()).error, "relay closed before response head");
});

await check("R1: ws close with in-flight request -> fast 502", async () => {
  const doObj = openRelay();
  const server = await connect(doObj);
  const { tunnel } = await startTunnel(doObj);
  server.emit("close", {});
  const resp = await withTimeout(tunnel, 2000, "dropRelay 502");
  assert.equal(resp.status, 502);
  assert.equal((await resp.json()).error, "relay disconnected");
});

await check("R1: cleanup runs exactly once across http_end + late messages", async () => {
  const doObj = openRelay();
  const server = await connect(doObj);
  const { tunnel } = await startTunnel(doObj);
  const reqMsg = JSON.parse(server.sent[0]);
  server.emit("message", { data: JSON.stringify({ type: "http_end", id: reqMsg.id, error: "err" }) });
  await withTimeout(tunnel, 2000, "http_end");
  const ts = streams[streams.length - 1];
  assert.ok(ts.aborted, "writer aborted on http_end error");
  const abortedOnce = ts.aborted;
  // pending 已删除：迟到消息/close 不得重复触发 writer 清理
  server.emit("message", {
    data: JSON.stringify({ type: "http_chunk", id: reqMsg.id, data: b64("late") }),
  });
  server.emit("close", {});
  await tick();
  assert.equal(ts.aborted, abortedOnce);
  assert.equal(ts.writeCalls, 0);
});

// ---------- 场景 (b)：旧 socket 替换后 close/消息不影响新连接 ----------

await check("R2: replacement rejects old pending; old close/messages ignored", async () => {
  const doObj = openRelay();
  const old1 = await connect(doObj); // 旧连接 ws1
  const { tunnel: tunnel1 } = await startTunnel(doObj, "/mcp/a");
  const req1 = JSON.parse(old1.sent[0]);

  const srv2 = await connect(doObj); // 新连接 ws2 替换 ws1

  // 旧在途请求以确定方式失败（快速 502，reject "replaced by new connection"）
  const r1 = await withTimeout(tunnel1, 2000, "old pending rejected");
  assert.equal(r1.status, 502);
  assert.equal((await r1.json()).error, "replaced by new connection");

  // 新连接上的在途请求
  const { tunnel: tunnel2 } = await startTunnel(doObj, "/mcp/b");
  const req2 = JSON.parse(srv2.sent[0]);
  assert.notEqual(req1.id, req2.id);

  // 旧 socket 事后 close —— 不得把新连接置为离线
  old1.emit("close", {});
  await tick();
  await startTunnel(doObj, "/mcp/c");
  assert.equal(srv2.sent.length, 2, "new connection still forwards requests (not offline)");

  // 旧 socket 消息不得污染新连接的 pending
  old1.emit("message", {
    data: JSON.stringify({ type: "http_response_start", id: req2.id, status: 200, headers: {} }),
  });
  await tick();
  let resolved = false;
  tunnel2.then(() => {
    resolved = true;
  });
  await tick();
  assert.equal(resolved, false, "old socket must not resolve new pending");

  // 当前 socket 正常响应即可 resolve
  srv2.emit("message", {
    data: JSON.stringify({ type: "http_response_start", id: req2.id, status: 200, headers: {} }),
  });
  const r2 = await withTimeout(tunnel2, 2000, "new pending resolves");
  assert.equal(r2.status, 200);
});

// ---------- 场景 (c)：鉴权、身份校验与串行写入 ----------

await check("R3: /relay without Bearer -> 401, DO not called", async () => {
  const { calls, ns } = await relayNamespace();
  const resp = await mod.default.fetch(
    new Request("https://relay.test/relay", { headers: { Upgrade: "websocket" } }),
    { ...env, RELAY: ns },
    {}
  );
  assert.equal(resp.status, 401);
  assert.deepEqual(calls, []);
});

await check("R3: /relay query token no longer accepted -> 401", async () => {
  const { calls, ns } = await relayNamespace();
  const resp = await mod.default.fetch(
    new Request("https://relay.test/relay?token=secret", { headers: { Upgrade: "websocket" } }),
    { ...env, RELAY: ns },
    {}
  );
  assert.equal(resp.status, 401);
  assert.deepEqual(calls, []);
});

await check("R3: /relay bad X-TestPC -> 400, DO not called", async () => {
  const { calls, ns } = await relayNamespace();
  const resp = await mod.default.fetch(
    new Request("https://relay.test/relay", {
      headers: { Upgrade: "websocket", Authorization: "Bearer secret", "X-TestPC": "bad!pc" },
    }),
    { ...env, RELAY: ns },
    {}
  );
  assert.equal(resp.status, 400);
  assert.deepEqual(calls, []);
});

await check("R3: /relay valid header / ?pc= fallback / default routing", async () => {
  const { calls, ns } = await relayNamespace();
  let resp = await mod.default.fetch(
    new Request("https://relay.test/relay", {
      headers: { Upgrade: "websocket", Authorization: "Bearer secret", "X-TestPC": "pc-1" },
    }),
    { ...env, RELAY: ns },
    {}
  );
  assert.equal(resp.status, 200);
  resp = await mod.default.fetch(
    new Request("https://relay.test/relay?pc=legacy_pc", {
      headers: { Upgrade: "websocket", Authorization: "Bearer secret" },
    }),
    { ...env, RELAY: ns },
    {}
  );
  assert.equal(resp.status, 200);
  resp = await mod.default.fetch(
    new Request("https://relay.test/relay", {
      headers: { Upgrade: "websocket", Authorization: "Bearer secret" },
    }),
    { ...env, RELAY: ns },
    {}
  );
  assert.equal(resp.status, 200);
  assert.deepEqual(calls, ["pc-1", "legacy_pc", "default"]);
});

await check("R3: /relay invalid ?pc= (legacy) -> 400", async () => {
  const { calls, ns } = await relayNamespace();
  const resp = await mod.default.fetch(
    new Request("https://relay.test/relay?pc=bad.pc", {
      headers: { Upgrade: "websocket", Authorization: "Bearer secret" },
    }),
    { ...env, RELAY: ns },
    {}
  );
  assert.equal(resp.status, 400);
  assert.deepEqual(calls, []);
});

await check("R3: /mcp no X-API-Key -> 401; bad X-TestPC -> 400", async () => {
  const { calls, ns } = await relayNamespace();
  let resp = await mod.default.fetch(new Request("https://relay.test/mcp", {}), { ...env, RELAY: ns }, {});
  assert.equal(resp.status, 401);
  resp = await mod.default.fetch(
    new Request("https://relay.test/mcp", {
      headers: { "X-API-Key": "mcp-secret", "X-TestPC": "bad pc!" },
    }),
    { ...env, RELAY: ns },
    {}
  );
  assert.equal(resp.status, 400);
  assert.deepEqual(calls, []);
});

await check("R3: http_chunk writes are serialized (respect backpressure)", async () => {
  const doObj = openRelay();
  const server = await connect(doObj);
  const { tunnel } = await startTunnel(doObj);
  const reqMsg = JSON.parse(server.sent[0]);
  server.emit("message", {
    data: JSON.stringify({
      type: "http_response_start",
      id: reqMsg.id,
      status: 200,
      headers: { "content-type": "text/event-stream" },
    }),
  });
  await withTimeout(tunnel, 2000, "head");
  const ts = streams[streams.length - 1];
  // 连续两条 chunk：第一条未完成时第二条不得发起 write
  server.emit("message", { data: JSON.stringify({ type: "http_chunk", id: reqMsg.id, data: b64("chunk-1") }) });
  server.emit("message", { data: JSON.stringify({ type: "http_chunk", id: reqMsg.id, data: b64("chunk-2") }) });
  await tick();
  assert.equal(ts.writeCalls, 1, "second chunk must wait for first write");
  ts.pendingWrites[0].resolve();
  await tick();
  assert.equal(ts.writeCalls, 2, "second write issued after first completes");
  ts.pendingWrites[1].resolve();
  // 正常收尾：http_end 关闭 writer
  server.emit("message", { data: JSON.stringify({ type: "http_end", id: reqMsg.id }) });
  await tick();
  assert.equal(ts.closed, true);
});

await check("R3: chunk write failure terminates the request", async () => {
  const doObj = openRelay();
  const server = await connect(doObj);
  const { tunnel } = await startTunnel(doObj);
  const reqMsg = JSON.parse(server.sent[0]);
  server.emit("message", {
    data: JSON.stringify({
      type: "http_response_start",
      id: reqMsg.id,
      status: 200,
      headers: { "content-type": "text/plain" },
    }),
  });
  await withTimeout(tunnel, 2000, "head");
  const ts = streams[streams.length - 1];
  server.emit("message", { data: JSON.stringify({ type: "http_chunk", id: reqMsg.id, data: b64("boom") }) });
  await tick();
  ts.pendingWrites[0].reject(new Error("disk full"));
  await tick();
  assert.ok(ts.aborted, "writer aborted on write failure");
  // 已终态：迟到消息不得再触碰 writer
  server.emit("message", {
    data: JSON.stringify({ type: "http_chunk", id: reqMsg.id, data: b64("late") }),
  });
  await tick();
  assert.equal(ts.writeCalls, 1);
});

if (failures > 0) {
  console.error(`\n${failures} regression check(s) FAILED`);
  process.exit(1);
}
console.log("\nAll regression checks passed.");
process.exit(0); // 强制退出：未收尾的隧道留有长超时 timer，正常结束需显式退出