# ICA MCP Tools 使用指南

## 1. 快速开始

### 1.1 安装依赖

```bash
cd /home/ubuntu-file/ica-mcp-server
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]' -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 1.2 配置

编辑 `config/mcp-server.config.json`：

```json
{
  "port": 3456,
  "plugin_scan_path": "./extensions/"
}
```

### 1.3 启动服务器

```bash
.venv/bin/python -m mcp_tools.server
```

服务器默认监听 `0.0.0.0:3456`，使用 streamable-http 传输。

### 1.4 在 Claude Code 中注册

在 `~/.claude/settings.json` 或项目的 `.claude/settings.json` 中添加：

```json
{
  "mcpServers": {
    "personal-tools": {
      "type": "url",
      "url": "http://192.168.1.10:3456/mcp"
    }
  }
}
```

---

## 2. 远程板卡工具（Remote Board）

通过 SSH 或串口连接远程设备，执行命令和传输文件。

### 2.1 SSH 工具

| 工具名 | 功能 |
|--------|------|
| `ssh_connect` | 建立 SSH 连接并返回 `connection_id` |
| `ssh_disconnect` | 关闭 SSH 连接 |
| `ssh_execute` | 在已连接设备上执行命令 |
| `ssh_upload` | 通过 SFTP 上传文件，不可用时回退到传统 SCP |
| `ssh_download` | 通过 SFTP 下载文件，不可用时回退到传统 SCP |
| `ssh_relay_upload` | Windows 从 Ubuntu 拉取文件后转发到开发板 |

```
# 连接设备
ssh_connect(host="192.168.1.20", port=22, username="root", password="password")
# → connection_id: "ssh://192.168.1.20:22"

# 执行命令
ssh_execute(connection_id="ssh://192.168.1.20:22", command="uname -a")

# 上传/下载文件
ssh_upload(connection_id="ssh://192.168.1.20:22", local_path="./a.txt", remote_path="/tmp/a.txt")
ssh_download(connection_id="ssh://192.168.1.20:22", remote_path="/etc/hostname", local_path="./hostname")

# 断开
ssh_disconnect(connection_id="ssh://192.168.1.20:22")
```

### 2.2 串口工具

| 工具名 | 功能 |
|--------|------|
| `serial_connect` | 打开串口并返回 `connection_id` |
| `serial_disconnect` | 关闭串口 |
| `serial_send` | 向串口写入 UTF-8 文本，不等待响应 |
| `serial_read` | 在指定超时时间内读取串口缓冲区 |

```
# 打开串口
serial_connect(port="/dev/ttyUSB0", baudrate=115200)
# → connection_id: "serial:///dev/ttyUSB0:115200"

# 写入命令（显式两阶段：先 send，再 read）
serial_send(connection_id="serial:///dev/ttyUSB0:115200", text="help\n")
serial_read(connection_id="serial:///dev/ttyUSB0:115200", timeout=5)

# 关闭
serial_disconnect(connection_id="serial:///dev/ttyUSB0:115200")
```

---

## 3. 配置参考

`config/mcp-server.config.json`：

```json
{
  "port": 3456,
  "plugin_scan_path": "./extensions/"
}
```

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `port` | int | 3456 | 服务器监听端口 |
| `plugin_scan_path` | string | "./extensions/" | 插件扫描目录 |

配置文件不存在时全部使用代码内默认值。

---

## 4. 测试

```bash
# 运行所有测试
.venv/bin/pytest

# 运行并查看覆盖率
.venv/bin/pytest --cov=mcp_tools --cov-report=term-missing
```

---

## 5. 故障排除

### 5.1 连接被拒绝

```
httpx.ConnectError
```

**原因**：MCP 服务未启动，或 `MCP_URL` 端口/路径不对

**解决**：确认 `python -m mcp_tools.server` 已运行，`MCP_URL` 指向 `http://localhost:3456/mcp`

### 5.2 串口读取为空

**原因**：`serial_send` 只写入不等待响应，需要显式调用 `serial_read`

**解决**：发送后调用 `serial_read`，并留出足够的 `timeout`
