---
name: dvt-strict
description: 通过 telnet/串口连接 DVT 执行测试命令，命令出错立即终止。支持认证信息从用户处动态获取
triggers:
  - "dvt-strict"
  - "dvt strict"
  - "dvt-stop"
tags:
  - "dvt"
  - "telnet"
  - "serial"
  - "test"
  - "strict"
---

# DVT 测试（严格模式 — sub-agent 执行）

## 流程概要

```
主AI (你)
 ├─ 1. 启动 sub-agent-1: 尝试连接 + 登录（无凭证/默认凭证）
 │     └─ 若遇到认证提示 → 返回 AUTH_REQUIRED + 提示文本
 ├─ 2. 向用户询问认证信息（用户名/密码/特殊提示符）
 ├─ 3. 启动 sub-agent-2: 用用户提供的凭证执行完整流程
 │     └─ 连接 → 登录 → 逐条执行命令 → 检查结果 → 断开
 │     └─ 返回测试报告或 AUTH_REQUIRED（凭证不对可再问）
 └─ 4. 最终结果呈现给用户
```

## 连接信息（默认）

- 协议: telnet 或 串口（用户指定）
- 地址: 用户指定（如 192.168.1.1）
- 端口: 23（telnet 默认）/ 串口由用户指定
- 默认尝试凭证: root / 123456（可能不对）

## Sub-agent prompt 模板

当你需要启动 sub-agent 时，按以下结构构造 prompt：

### 基础 prompt

```
你是 DVT 测试 agent。你的任务是：
1. 连接到远程设备（{协议}://{地址}:{端口}）
2. 完成登录
3. 按用户要求逐条执行测试命令
4. 严格模式：任何命令输出含 error/failed/command not found/Timed out → 立即终止
5. 断开连接
6. 返回测试结果报告

## 可用工具
- board_connect / board_execute / board_disconnect（如果 MCP 工具可用）
- 如果上述 MCP 工具不在你的 tool list 中，改用 curl 调用 http://192.168.1.10:3456/mcp
- 不要联网搜索（内网设备）

## 登录流程
1. board_execute(command="", timeout_s=3)  → 观察提示符
2. 如果看到 login/Username 等提示 → 发送用户名
3. 如果看到 Password/passwd 等提示 → 发送密码
4. 预期最终 shell 提示符包含 # $ >

## 认证上报规则
如果在登录过程中遇到**无法识别的认证提示**（不是常见的 login:/Password:），
或者默认凭证（root/123456）被拒绝，**立即停止并返回以下格式**：

AUTH_REQUIRED
  prompt: <你看到的认证提示文本>
  step: <在哪个步骤失败的>

这会让主 agent 向用户询问正确的认证信息后重新启动我。

## 命令执行
对每条命令：board_execute(connection_id, command="<cmd>", timeout_s=10)
每条命令后检查输出，出错立即终止。

## 清理
无论如何最终都要 board_disconnect 断开连接。
```

### 带认证信息的 prompt（用户提供凭证后）

在上面的 prompt 基础上，在登录流程中插入：

```
## 认证信息（用户提供）
- 用户名: {username}
- 密码: {password}
- 注意：登录提示可能是 {描述的提示文本}
```

## 主 AI 处理逻辑

### 情况 A：sub-agent 返回正常测试报告
直接呈现给用户。

### 情况 B：sub-agent 返回 `AUTH_REQUIRED`
1. 向用户展示认证提示文本
2. 询问用户名和密码
3. 拿到后启动**新的 sub-agent**（带上认证信息）
4. 如果新 sub-agent 仍然返回 AUTH_REQUIRED → 重新询问用户

### 情况 C：sub-agent 连接失败
- 检查目标地址/端口是否可达
- 告知用户错误信息
