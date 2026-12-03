// cloudflare:workers 运行时 stub —— 仅供 scripts/verify-regressions.mjs 本地验证使用。
// 真实 Worker 运行时由 workerd 提供；此处只提供能让 RelayDO 实例化/驱动的最小实现。
// WebSocketPair / TransformStream 等全局对象在验证脚本中另行注入。
export class DurableObject {
  constructor(ctx, env) {
    this.ctx = ctx;
    this.env = env;
  }
}