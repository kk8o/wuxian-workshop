# MCP 进程热替换：设计方案

2026-12-06 · 状态：实施中

## 问题

Agent 按会话启动 `wuxian mcp`（stdio）。这个进程只跑启动时的代码：App 更新、源码改动之后，它的工具还是旧的。现状靠「过期检测 + 提示」：

- `mcp/server.py` 的 `freshness()`：版本低于守护进程，或包内 `*.py` 的个数 / 最新修改时间变了，就算 stale；
- `Reporter` 每 20 秒 `POST /api/mcp/report`，守护进程 `access.agents_seen()` 记 stale，`compat.agent_item()` 变成 App 横幅「Agent 连接 · 运行的是旧版本 · 请在 Agent 中重启会话」。

桌面版 Claude 没有 /mcp 重连，只能重启会话；源码安装每改一个文件，所有开着的会话都要重启。横幅也不说是哪个进程——12-06 的横幅就是一份 `.mcp.json` 指向 11-14 的旧工作区，重启只会再起一个旧进程。

## 目标

1. 代码变了，开着的 Agent 会话不重启就用上新工具。
2. 需要人处理时，横幅说清是哪个进程、该怎么办；「重启会话」不再是默认办法。

## 两个方向

| | 甲：stdio ⇄ 守护进程 `/mcp` 转发 | 乙：stdio 监工 + 子工作进程（选用） |
|---|---|---|
| 新代码何时生效 | 守护进程（App）重启后。源码安装改 `mcp/*.py`，App 不重启就还是旧的 | 文件一变、手上没有调用就换 |
| 守护进程没启动 | `tools/list` 要么拉起守护进程（违反 11-14 的决定），要么另存一份工具清单 | 与现在相同：工作进程照旧，第一个要用的工具才启动守护进程 |
| 每会话的状态 | HTTP 的 Presence 按客户端名 + 版本记，两个 Claude Code 会话合成一个；本会话注册的本机扩展（extension_set 的权限）要另传会话身份 | 工作进程照旧按进程记；注册过的本机扩展经交接文件传给下一个工作进程 |
| 协议转换 | stdio ⇄ streamable HTTP 两个时代：握手时代的 Mcp-Session-Id、GET 流、守护进程重启后重新握手；2026-07-28 的 listen 流 | 只认 JSON-RPC 行：在途请求的 id、`initialize`、`subscriptions/listen` |
| 进程数 | 一个 | 两个（监工几 MB，工作进程与现在相同） |
| 打包版（Velopack） | 同下 | 同下 |

选乙：它不改任何工具的行为，守护进程没启动时与现在一致，源码改动立刻生效；甲要改写的东西（会话身份、协议转换、离线清单）都是新风险。

## 乙的设计

### 进程

- `wuxian mcp`：监工（`mcp/front.py`），只用标准库，极少改动。它起一个工作进程 `wuxian mcp --worker`，把客户端的 stdin 逐行转给工作进程、工作进程的 stdout 逐行转回，stderr 照转。
- `wuxian mcp --worker`：就是原来的 stdio 服务端（`server.main`），多两件事：服务端建好后在 stderr 打一行 `wuxian-mcp-worker ready`；从环境变量认出自己的监工。
- `wuxian mcp --direct`：不要监工，照旧单进程（排查、测试用）。

### 什么时候换

监工每 2 秒看一次代码指纹（源码：包内 `*.py` 的个数与最新修改时间；打包版：exe 的大小与修改时间）。指纹变了、下一次看还是它（批量改文件时不换到一半），而且：

- 没有在途请求（开着的 `subscriptions/listen` 不算），
- 工作进程没有在等客户端回答的请求，

就换。正在等的 `wk_wait`、`versions_wait` 不会被打断，等它们答完再换。

### 怎么换

1. 起新工作进程，等它打出 ready（最多 90 秒）。代码导入不了、建不起服务端，就到不了这一步。
2. 握手时代：把客户端当初的 `initialize` 换成监工自己的 id 发给它，回答不转给客户端；再发 `notifications/initialized`。
3. 2026-07-28：每个请求自带协议信封，无需重放；开着的 `subscriptions/listen` 原样（原 id）重发，新进程的确认不转给客户端。
4. 关掉旧工作进程的 stdin（5 秒不退就结束它）。
5. 告诉客户端列表变了：listen 流上按它订阅的类别发 `tools/resources/prompts/list_changed`（带 subscriptionId）；握手时代直接发这三条通知。客户端随即重新列工具。

换的过程中客户端新来的请求留在管道里，换完再转，不会丢。

### 失败与崩溃

- 新代码起不来：旧工作进程照用；失败原因写进监工的 `state.json`（`failed {stamp, at, error}`），工作进程的报告带上它，App 显示「新代码无法启动」。代码再变时再试。
- 工作进程自己退出（崩溃）：在途请求答一个错误（「工作进程在这次调用中退出，请重试」），立刻起新的、照上面重放；起不来监工也退出，与现在崩溃的表现一致。
- 客户端关 stdin：监工关工作进程的 stdin，一起退出。监工被强行结束时，工作进程读到 stdin 结束，自己退出。

### 每会话的状态放在哪

| 状态 | 位置 |
|---|---|
| 客户端身份、协议、握手 | 监工记下 `initialize`，新进程重放；2026-07-28 每个请求自带 |
| listen 订阅 | 监工记下，新进程重发 |
| 在途的 wk_wait / versions_wait | 不换：等它们答完 |
| 本会话注册的本机扩展（Presence.own） | 工作进程写进监工目录的 `presence.json`，下一个工作进程启动时读回 |
| Presence 记录（首次时间、调用数） | 同上，随 `presence.json` 交接 |
| 扩展框架工具表 | 不交接：新进程向守护进程重取（etag） |

监工目录：系统临时目录下 `wuxian-mcp-<pid>-*`，监工退出时删除。工作进程从 `WUXIAN_MCP_FRONT`（`<协议> <监工 pid> <启动时间>`）与 `WUXIAN_MCP_DIR` 认出监工。

### 报告与判定

工作进程的报告（`/api/mcp/report`）：

- `pid` 用监工的（会话的那个进程），另带 `worker`（工作进程 pid）——换进程后守护进程里还是同一行；同一 pid 里只认 `started` 更新的工作进程的报告。
- 新字段：`front {version, pid, started, swaps, failed}`、`where {package, executable, pythonpath}`。

守护进程按报告判一个进程（`access.agent_state`）：

| 判定 | 条件 | App 的说法 |
|---|---|---|
| `renewing` 待替换 | 有监工，源码变了 | 不提示（几秒内自动换） |
| `code_error` 新代码无法启动 | 有监工，源码变了，监工记了失败 | 修好代码后自动替换 |
| `elsewhere` 代码来自别处 | 有监工，源码没变，版本却低于 App | 检查 Agent 的 MCP 配置：它启动的是 `where.package` |
| `stale` 需重启 | 没有监工（旧版启动的进程）或监工协议过旧，且版本低于 App 或源码变了 | 在 Agent 中重启该会话一次，之后自动更新 |

横幅只为后三种出现，并说出进程：客户端、pid、版本、代码位置（包路径；有 PYTHONPATH 时一并写出）。旧版进程不报 `where`，只有客户端、pid、版本。

`status.mcp`（Agent 自己看到的）：`renewing` 时 `stale: false`、带 `renewing: true`；`code_error` / `elsewhere` / `stale` 各自的 `why` 与 `action`。

### 监工自己的过期

监工的代码只在 `FRONT`（监工与工作进程之间的约定）变了时才需要换：工作进程把环境变量里的监工协议与自己代码里的 `FRONT` 比，低了就判 `stale`（重启会话）。其余对 `front.py` 的改动不影响已开着的监工。

## 打包版（Velopack）的限制

打包版的 `wuxian.exe` 在 `WuxianWorkshop.App\current\` 里。Velopack 应用更新时要替换整个 `current`，在其中运行的进程（监工在内）会被结束，Agent 那边这个 MCP 服务器就断了。本方案管的是「进程还在、代码变了」：源码安装的改动与快进，以及打包版里没被结束的情况。打包版跨更新存活需要监工放在安装目录之外（例如 App 把一个只含监工的小程序放到 `%LOCALAPPDATA%\WuxianWorkshop\bin\`，接入 Agent 时写那条路径），另立一项。

## 测试

- `tests/daemon/test_mcp_front.py`：用假工作进程（一个小 Python 脚本，按行回显并记下收到的消息）测转发、在途时不换、换后重放 initialize 与 listen、吞掉私有回答与确认、发 list_changed、新进程起不来时保留旧的并记失败、崩溃时答错误并重起。
- 真工作进程端到端：SDK 客户端（legacy 与 2026-07-28 各一）经监工连真 `wuxian mcp`，改一个 `.py` 的修改时间，客户端收到 list_changed 且再列工具成功。
- `access` / `compat`：四种判定、横幅文字点出进程。

## 实测

本机改一个 `.py` 后，已开着的 Claude Code 会话不重启就拿到新工具（记录在交接笔记里）。
