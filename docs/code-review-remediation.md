# Code Review Remediation Plan

本文档是本轮代码审查的修复契约与验收清单。它只覆盖已确认的问题，不借机重构无关代码；工作区已有未提交改动必须保留。

## 范围与约束

- 重点目录：`src/mcp_tools/`、`thirdparty/worker/`、`extensions/sc_board/`。
- Python 命令统一使用 `./winvenv/Scripts/python.exe`。
- 不部署 Worker、不访问真实板卡、不修改真实配置或密钥。
- 不改变既定约定：单服务实例、连接状态全局共享、安装包内置 relay token。
- 本地服务 `0.0.0.0` + 空 token 是当前明确的调试模式，本轮不改变该安全策略。
- Ruff 既有基线不做全量清理；只要求本次新增代码不引入新的明确告警。

## 修复项

### R1 Worker：响应头前结束导致请求永久挂起（P1）

**现象**：Test PC 无法连接本地 MCP 时只回 `http_end(error)`；Worker 删除 pending 并清除 timer，却不 reject 尚未完成的 `headPromise`。

**实现要求**：

- `http_end` 在尚未收到 `http_response_start` 时必须 reject head promise。
- 无 error 但缺响应头时也按协议错误处理。
- pending、timeout、keep-alive、writer 在所有终态只清理一次。

**验收**：本地连接失败应快速返回 502，不得等待 600 秒或永久挂起。

### R2 Worker：旧 WebSocket 关闭误杀新连接（P1）

**实现要求**：

- close/error 事件只能清理由该 socket 持有的当前连接。
- 新 Test PC 连接替换旧连接时，旧连接必须被明确关闭或失效。
- pending 请求的失败行为必须确定，不允许旧 socket 的消息污染新连接。

**验收**：重连后旧 socket 再触发 close，不得把新 socket 置为离线。

### R3 Worker：鉴权、身份校验与流背压（P2）

**实现要求**：

- `/relay` 在调用 Durable Object 前完成 Bearer token 鉴权。
- 不再接受 URL query 中的 token。
- `X-TestPC` 非空时必须完整匹配 `[A-Za-z0-9_-]+` 并限制合理长度；非法值返回 400，不能静默删字符或回落到其他 PC。
- 响应 chunk 写入必须串行并尊重 `WritableStream` 背压；写失败应终止并清理请求。
- 删除 Worker 中未使用的运行时依赖，但不得联网安装新包。

**验收**：未鉴权请求不调用 DO；非法身份不路由；大响应不会无界并发排队。

### R4 SSH：命令 timeout 失效（P1）

**实现要求**：

- deadline 到达且 exit status 未就绪时关闭 channel，并返回 `ExecuteResult(timed_out=True)`。
- 不得在超时路径调用可能永久阻塞的 `recv_exit_status()`。
- 保留超时前已读取的 stdout/stderr。

**验收**：模拟永不退出的 channel，`execute(..., timeout=0.02)` 必须在有界时间内返回。

### R5 Relay Client：协议校验、资源关闭与依赖（P2）

**实现要求**：

- 将消息字段解析、headers 转换和严格 base64 解码纳入统一异常处理；只要有合法 request id，就回 `http_end(error)`。
- handler task 的异常必须被消费或记录，不能产生 “Task exception was never retrieved”。
- relay 客户端退出或取消时关闭 `httpx.AsyncClient`。
- `pyproject.toml` 显式声明与 `additional_headers` API 兼容的 `websockets` 直接依赖。
- 保持现有断线重连、分块大小和本地 token 覆盖行为。

### R6 GUI：旧日志线程引用新进程（P2）

**实现要求**：启动进程后把 `Popen` 实例捕获到线程局部变量；旧 pump 线程不得访问或关闭后续赋给 `self.proc` 的新进程 stdout。

### R7 sc_board：`file_pull` 非原子落盘（P2）

**实现要求**：

- staging 文件必须创建在最终目标同一目录/卷，使用不冲突的 `.part` 名称。
- 下载、校验全部成功后使用 `os.replace()` 原子替换目标。
- 失败时删除 `.part`，保留既有目标文件。
- work_dir 内的绝对 `local_name`、相对嵌套路径都必须正确工作，不能绕过 staging。

### R8 sc_board：ReverseTunnel 停止竞态与连接泄漏（P2）

**实现要求**：

- watchdog 获取锁后再次检查 stop event，停止后不得重连。
- `stop()` 有界 join watchdog，并清空敏感密码。
- `_connect_transport()` 失败时关闭局部 transport。
- start/stop/status 的既有返回契约保持不变。

## 子代理文件边界

| 代理 | 可修改文件 |
| --- | --- |
| Worker | `thirdparty/worker/src/*.ts`、`thirdparty/worker/package*.json`、Worker 新增测试文件 |
| Python Core | `src/mcp_tools/relay_client.py`、`src/mcp_tools/tools/remote_board/ssh.py`、`src/mcp_tools/gui.py`、`pyproject.toml`、对应 Python 测试 |
| sc_board | `extensions/sc_board/__init__.py`、`extensions/sc_board/tunnel.py`、对应测试 |

三个代理不得修改本文件、配置样例、安装器、架构/使用文档或彼此负责的文件。

## 最终验收

- [x] R1：早期 `http_end` 快速结束请求
- [x] R2：旧 WS close 不影响新连接
- [x] R3：relay 预鉴权、身份拒绝、写入有背压
- [x] R4：SSH 真正按 timeout 返回
- [x] R5：Relay Client 异常闭环、资源关闭、直接依赖完整
- [x] R6：GUI pump 绑定创建时的进程
- [x] R7：`file_pull` 同卷原子替换且失败无残留
- [x] R8：隧道停止后不重连且无 transport 泄漏
- [x] `./winvenv/Scripts/python.exe -m pytest` 全量通过
- [x] `npm run typecheck` 通过
- [x] Worker 回归测试通过（若受现有依赖限制无法自动运行，必须记录可复现的验证脚本和原因）
- [x] `git diff --check` 通过

## 执行记录

- 2026-11-09：完成代码审查并建立本修复契约。
- 子代理模型：项目自定义 profile `deepseek-v4-flash-fixer`，固定 `deepseek-v4-flash`。
- 当前会话创建 profile 后无法热加载；三次派发均在启动阶段被拒绝，未产生代码改动。用户选择重载会话后再严格按该 profile 派发，不回退到其他模型。
- 2026-11-09（执行）：三个 `deepseek-v4-flash-fixer` 子代理并行完成 R1-R8 修复（Worker: R1/R2/R3，Python Core: R4/R5/R6，sc_board: R7/R8），随后集成验证全部通过：`pytest` 227 passed + 22 skipped；`npm run typecheck` 通过；Worker 回归脚本 `thirdparty/worker/scripts/verify-regressions.mjs` 13/13 通过（`npm run test:regression`，无新依赖，esbuild 打包 + stub `cloudflare:workers`）；改动文件 ruff 无新增告警（残余 20 条均为既有基线）；`git diff --check` 通过。全部验收项已验证，未提交 git。
