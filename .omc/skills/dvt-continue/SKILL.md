---
name: dvt-continue
description: 通过 mcp_board CLI 连接 DVT 执行测试命令，出错继续执行。支持串口/telnet
triggers:
  - "dvt-continue"
  - "dvt continue"
  - "dvt-go"
tags:
  - "dvt"
  - "board"
  - "test"
  - "continue"
---

# DVT 测试（继续模式 — sub-agent + mcp_board CLI）

Sub-agent 通过 `python3 /home/ubuntu-file/ica-mcp-server/mcp_board.py` CLI 工具操作远程板子，
不再依赖 MCP tool 继承。CLI 通过 HTTP 调用远程 MCP 服务器（192.168.1.10:3456）。

## 连接信息（默认）

- 协议: telnet / 串口 / ssh
- 地址: 用户指定
- 端口: 23（telnet）/ 22（ssh）/ 串口由用户指定
- 波特率: 115200（串口）
- 默认尝试凭证: root / 123456

## 流程概要

```
用户请求
  └─ 主 AI：收集参数，启动 sub-agent
       └─ sub-agent 通过 mcp_board CLI 操作：
            ├─ 1. 连接（端口被占用则先断开旧连接）
            ├─ 2. Ctrl+C 确保终端处于提示符状态
            ├─ 3. 逐条执行命令（失败/超时也继续下一条）
            ├─ 4. 断开连接
            └─ 5. 返回汇总报告
```

## mcp_board CLI 用法

```bash
# 连接串口
python3 /home/ubuntu-file/ica-mcp-server/mcp_board.py connect serial --host COM5 --baudrate 115200 --timeout 30

# 连接 telnet
python3 /home/ubuntu-file/ica-mcp-server/mcp_board.py connect telnet --host 192.168.1.1 --port 23

# 连接 ssh
python3 /home/ubuntu-file/ica-mcp-server/mcp_board.py connect ssh --host 192.168.1.1 --port 22 --username root --password 123456

# 执行命令（timeout 默认 10s）
python3 /home/ubuntu-file/ica-mcp-server/mcp_board.py exec <connection_id> "ls" --timeout 10

# 断开
python3 /home/ubuntu-file/ica-mcp-server/mcp_board.py disconnect <connection_id>

# 检查连接状态
python3 /home/ubuntu-file/ica-mcp-server/mcp_board.py state <connection_id>
```

### connection_id 格式

CLI 的 connect 成功时会在 stderr 输出 `CONNECTION_ID=xxx` 供提取：
- 串口: `serial://COM5:22`
- telnet: `telnet://192.168.1.1:23`
- ssh: `ssh://192.168.1.1:22`

## Sub-agent prompt 模板

### 基础 prompt

```
你是 DVT 测试 agent。你的任务是通过 mcp_board CLI 控制远程设备。

MCP_BOARD="python3 /home/ubuntu-file/ica-mcp-server/mcp_board.py"

## 工具
你只有 bash 可用，通过 $MCP_BOARD 操作远程设备。
不要联网搜索（内网设备）。

## 登录/连接流程
1. 先尝试连接：
   $MCP_BOARD connect {协议} --host {地址} --port {端口} [--baudrate 波特率] [--username 用户] [--password 密码] 2>&1
2. 如果输出包含 "拒绝访问" 或 "Permission denied" 或 "could not open port"：
   → 尝试先断开旧连接再重连：
     $MCP_BOARD disconnect {protocol}://{host}:{port}
     $MCP_BOARD connect ...
3. 如果输出包含 "CONNECTION_ID="，用 grep 提取 connection_id。
4. 如果连接提示需要认证，先发空命令看看提示，再发送用户名密码。

## 串口有状态终端处理（重要）
串口终端可能处于命令执行中，发命令前必须确保在提示符下：
1. 先发 Ctrl+C 打断：
   $MCP_BOARD exec <cid> "\\x03" --timeout 3
2. 再发空命令确认提示符：
   $MCP_BOARD exec <cid> "" --timeout 2
3. 如果输出末尾包含 #、$、> 其中之一，说明终端就绪。

## 命令执行
对每条用户要求的测试命令：
1. $MCP_BOARD exec <cid> "<command>" --timeout 10
2. 记录输出（无论成功或超时）
3. 继续下一条命令

注意：如果命令包含 "cat" 可能被拦截，可以先用 "head -n 50" 替代读取文件内容。

## 最终输出格式
所有命令执行完后生成汇总报告：

━━━━━ DVT 测试报告 ━━━━━
通过: N  |  失败: M  |  超时: T
━━━━━━━━━━━━━━━━━━━━━━━━━━
#1 <cmd>     ✅ 成功 / ❌ 失败 / ⏱ 超时
...
━━━━━━━━━━━━━━━━━━━━━━━━━━

## 清理
无论成功失败，最终执行 disconnect。
```

### 认证信息（用户提供凭证后）

在上面 prompt 的登录流程中插入：

```
## 认证信息（用户提供）
- 用户名: {username}
- 密码: {password}
```
