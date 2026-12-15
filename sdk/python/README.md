# WuxianKit Python SDK

`wuxiankit.py`：给本机 AI 应用用的 WuxianKit 客户端，也是写本机扩展的库。单文件，只用标准库，Python 3.10 起。旁边的 `wuxiankit_lab.py` 是状态层的预览（`wuxiankit.lab`，见下面「状态层预览」）。

它经无限工坊的守护进程连到游戏里的 WuxianKit：调用能力、合成提案并等结果、读事件；`Client.open` 启动一个声明过的应用，`Client.app` 加入一个在运行的应用（WuxianKit `ARCHITECTURE.md` 第 10 节），逐个交出唤醒。心跳、重载后重读状态、守护进程重启后续上、断线退避、按游标补读都由它做。

## 放进项目

从无限工坊仓库的 `sdk/python/wuxiankit.py` 复制一份到自己的项目，直接 `import wuxiankit`。MIT 许可，文件头里有许可证全文。本机扩展不用复制：工坊启动它时把这个文件所在的文件夹放进 `PYTHONPATH`。

前提：无限工坊在运行，游戏里装了 WuxianKit 0.7.0 或更新版本。守护进程的地址和令牌在 `%WUXIAN_HOME%\state\daemon.json`，没设 `WUXIAN_HOME` 时在 `%LOCALAPPDATA%\WuxianWorkshop\state\daemon.json`；`Client("路径")` 可以另指。

## 基本用法

```python
from wuxiankit import Client, WuxianError

kit = Client()
me = kit.call("sense.character")                       # 读取类：直接返回结果
p = kit.call("chat.send", {"channel": "guild", "text": "晚上好", "_title": "打个招呼"})
p = kit.propose([("tune.cvar.set", {"name": "autoLootDefault", "value": "1"}),
                 ("tune.binding.set", {"key": "CTRL-M", "value": "TOGGLEWORLDMAP"})], title="两项设置")
end = kit.wait(p["id"], timeout=120)                   # done / declined / expired / failed / undone；超时带 timeout=True
ans = kit.events(["kit.proposal", "kit.ready"], since=-1, wait=25)   # {events, next, truncated, session}
```

调用的回答最多 16 MB：`kit.call("cocreate.payload", {...})` 一次取回。`most=` 给一个更小的上限（字节数；超过时调用报错，不传数据）。`timeout_ms` 只管第一段，之后只要还有新段就一直等；`most` 不超过 256 KB 的调用几秒内回来，客户端也只等这么久。

出错是 `WuxianError(reason, code, status)`：`code` 是守护进程的错误码（`link_down` 游戏没连上、`call_failed` 能力拒绝了、`bad_request`……），或客户端自己的 `no_daemon`（无限工坊没开，或回答到一半断了、端口上回的不是 HTTP）、`timeout`、`bad_answer`、`no_proposal`、`not_started`（应用没能启动）。

## 应用：声明、启动、加入

三件事分开：

- 声明：应用是什么（标题、听哪些来源、节奏、控制、技能）。本机扩展写在清单的 `apps` 里，由工坊替它声明；插件用 `WuxianKit:App`；独立的程序自己调一次 `kit.call("kit.app.declare", {"app": ..., ...})`。声明是整份的：没给的字段取默认值。
- 启动：`kit.open(id, minutes=None, lease=None)`，回状态 `{on, ends, lease, next, ...}`。在运行的续上。玩家挡住了等启动不了的情形抛 `WuxianError`，`code` 是 `not_started`；没有这个应用是 `call_failed`。
- 加入：`kit.app(id, since=None, wait=None, yield_timeouts=False)`。只加入，不声明也不启动：应用没在运行，流立刻结束，`app.ended` 是原因。

游标是 WuxianKit 的条目编号。`since=N` 从条目 N 之后接着听：应用在这期间发过的唤醒里的条目先合成一个 `reason` 为 `catchup` 的唤醒交出；不给就从应用上一次唤醒结束的地方开始，听到了还在攒的条目跟它的下一次唤醒来。`app.cursor` 是已经交出或越过的最后一个条目的编号：存下来，下次启动传给 `since`，中间的不丢也不重复。

## 陪玩式：长时间运行的本机进程

听游戏动态，按玩家在游戏里下的指令调整，自己决定说什么：

```python
from wuxiankit import Client

kit = Client()
kit.call("kit.app.declare", {"app": "companion", "title": "无限陪玩", "hear": ["game:*"], "me": True,
                             "controls": ["mute", "unmute", "less", "more"], "lease": 600, "minutes": 720})
kit.open("companion")
app = kit.app("companion", since=load_cursor())        # 上次存的 app.cursor；第一次是 None

muted, chatty = False, 1.0
while app.ended is None:
    wake = app.get(timeout=5)                          # 最多等 5 秒，顺便刷新状态行
    show_status(*app.state)                            # ("connected", "") 或 ("waiting", 原因)
    if wake is None:
        continue
    for item in wake["items"]:
        if item["source"] == "control":                # 玩家在游戏里点的按钮、/wk companion 少说
            cmd = item["cmd"]
            if cmd in ("mute", "unmute"):
                muted = cmd == "mute"
            elif cmd == "less":
                chatty = max(0.25, chatty / 2)
            elif cmd == "more":
                chatty = min(2.0, chatty * 2)
        elif item["source"] == "game" and not muted:   # {kind, topic, data, me}
            speak(director(item["kind"], item["data"], item.get("me"), chatty))
    save_cursor(app.cursor)
print("应用停了：", app.ended)                        # player、left、expired、forgotten……
```

心跳（`kit.app.status`）和 `wuxian listen` 同一规则（`beat_rule(lease)`）：链路连着（`online`）时每 max(30, 租期/3) 秒；链路待命（`standby`，没有会话）时等到距上次 租期 − max(90, 租期/3) 秒才发（租期 600 秒：连着每 200 秒，待命 400 秒），免得只为心跳开一次会话。由本机扩展的程序驱动（`driver` 为 `local`）的应用，游戏里的 WuxianKit 和 WoWBridge 都在 0.10.3 及以上时由游戏自己保活，待命时不发心跳（`carried`）。链路状态读守护进程的 `GET /api/status`（`kit.link_state()`），读不到就照连着算。

`app` 不会因为无限工坊没开、游戏没连上而抛异常：它按 1、2、5、10 秒退避重试，`app.state` 说明在等什么。玩家停了应用（`/wk` 窗口里的应用卡片、`stop` 指令），`app.ended` 就是原因，循环结束。程序退出时 `app.close(stop=True)` 顺便在游戏里停掉它；`close()` 只是不再听，应用到租期（`lease`）自己停。

陪玩做成本机扩展时不用自己听：应用写进清单的 `apps`，反应快的事交给清单里的反射（`reactions`）和绑定了能力的控制（`controls` 的 `call`），工坊在应用运行期间替它做。见下一节和 `extension_guide`。

## 本机扩展：给无限工坊加能力

本机扩展是游戏外的一个文件夹（清单 `wuxian-extension.json`），和 WuxianKit 在游戏里的扩展同一个模型：能力（读取 `see`、存储 `keep`、指引 `point`）、来源、选项、说明、应用。无限工坊启动它、经 stdin / stdout 和它说话（JSON-RPC，一行一个对象；stderr 是日志），Agent 把它的能力当工具 `wk_<扩展>_<能力>` 用。

```python
from wuxiankit import Extension, ExtensionError

ext = Extension()                                      # id 取 WUXIAN_EXTENSION，标题等取清单
volume = ext.option("volume", kind="number", default=80, min=0, max=100, title="音量")
said = ext.source("said", title="说完一句", doc="Each line spoken: {text, seconds}.")

@ext.point("say", title="说一句", doc="Speaks text aloud; returns {seconds}.", args={"text": "string", "mood": "calm|happy?"})
def say(text, mood="calm"):                            # 参数按名字传；没给的可选参数不传
    if not text.strip():
        raise ExtensionError("text is empty")          # 执行失败（code 1），消息给 Agent 看
    seconds = 0.0
    for part in sentences(text):
        if ext.cancelled():                            # 工坊不等这次调用了：停下
            break
        seconds += speak(part, mood, volume.get())
    said.emit({"text": text, "seconds": seconds})
    return {"seconds": seconds}

ext.run(setup=load_model)                              # setup 在回答 initialize 之前跑；print 自动进 stderr
```

- 声明在导入时就按工坊的规则检查：能力名（小写字母、数字、下划线，可以用点分段，工具名 `wk_<扩展>_<能力>` 不超过 48 个字符）、参数写法、超时、选项（最多 16 个，`option.max`）。不合规是 `ValueError`。检查的代码是工坊 `local/validate.py` 的副本，夹在文件里两行 `shared` 标记之间。
- 能力抛异常（`sys.exit` 也算）或返回的不是 JSON（集合、`NaN`、孤立代理字符、嵌套太深），这次调用照样回答：执行失败（code 1），堆栈进日志。`emit`、`ext.report` 的数据不是 UTF-8 能写的 JSON 时当场抛 `TypeError` / `ValueError`，`initialize` 之前攒下的也一样。
- 能力在线程里并发跑，同时最多 8 个（`Extension(workers=...)`），再来的调用答「忙」（code 2，`busy`）；扩展内部自己加锁。
- `ext.caller`：能力里看谁在调，`{by, id?, app?, chain?}`。`by` 是 `agent`（工具调用）、`extension`（另一个本机扩展 `id`）、`workshop`（反射，或应用 `app` 的唤醒附注）、`player`（玩家按了应用 `app` 的控制）。
- `ext.cancelled()`：工坊不再等这次调用（超时了，或问的人走了）时为真；长活在步骤之间问一下。`ext.remaining()`：工坊还等多少秒，不知道时是 `None`。
- `ext.call("sense.bags")` 经工坊调别的能力（读取、存储、指引三类），失败抛 `ExtensionError`：`.code`、`.message`、`.reason`（协议的一个词：`timeout`、`down`、`starting`、`failed`、`bad_args`、`no_capability`、`busy`、`paused`、`cancelled`、`not_allowed`、`needs_approval`、`loop`）。
- `ext.on_options(fn)` 在玩家改了选项后调用。
- `ext.on_link(fn)` 在工坊说游戏又能收到东西时调用（登录、重载界面、窗口回来、待命时开了一次会话），`fn(info)` 的 `info` 是 `{state: "up", session}`。来得很勤：只用它去问先前放弃再问的东西。
- `ext.data`：扩展自己存东西的文件夹（`Path`，用到时建）。工坊在环境变量 `WUXIAN_EXTENSION_DATA` 里给它（`<工坊目录>\state\extensions\<扩展>\data`），在扩展的文件夹之外：更新扩展不丢，打扩展包也不带上。手动运行、没有这个变量时按 `WUXIAN_HOME` 算出同一个位置；测试里把 `WUXIAN_EXTENSION_DATA` 指到临时文件夹。
- 来源只有反射听得到（清单里应用自己的，或 Agent 用 `reaction_set` 设的）；应用的 `hear` 只收游戏里的来源。
- 选项在无限工坊 App 的扩展页改，也能在游戏的 `/wk` 窗口里改（开关、数字、选择；文字只在 App 里改）：都经 `on_options` 到这里。

### 本机程序驱动的应用：`@ext.app`

应用默认由 Agent 照技能运行。清单里 `"driver": "local"` 的应用（不用 `prompt`，`start`、`requires` 也不用写）由扩展自己的程序运行：

```python
@ext.app("cocreate")                                   # 清单 apps 里 driver 为 local 的那个应用
def wake(w):                                           # {app, seq, reason, items, skipped, after, next, state?, notes?}
    if w["reason"] in ("open", "catchup") or any(i.get("kind") == "snapshot" for i in w["items"]):
        sync()                                         # 抛的错进日志，下一个唤醒照样来
        ext.report("cocreate", "1794938824:Horde", "done", step="submit", text="审核后发布")
```

程序只登记函数，应用由无限工坊开着：扩展在运行、游戏在线（扩展框架 0.7.0 起）时，工坊声明并打开应用、发心跳，把唤醒经请求 `wake` 送来；函数在这个应用自己的线程里一个接一个地跑，上一个返回了工坊才发下一个，没有时限。每次工坊把应用开起来先来一个 `reason` 为 `open` 的唤醒（没有条目，`status` 是那时的状态）；`catchup` 是没人读时攒下的条目（重载、掉线、重启之后）。处理到哪由工坊记着：函数返回了才算，进程在唤醒里退出的，下次启动同样的条目再来一遍。玩家在卡片上停的，跨重载、跨登录一直停着，只有玩家点「开始」才重开；别的原因结束的工坊 5 秒后再开；WuxianKit 不让开的，按 5、10、20、40、60 秒重试，连续 5 次之后每 15 分钟一次，登录、重载或 WuxianKit 声明的内容变了（`kit.changed`）马上再试；扩展进程停了，工坊把应用停掉。`@ext.app` 登记的应用和清单里 `driver` 为 `local` 的必须是同一批，否则扩展不启动。控件绑定的能力、反射、唤醒附注照常。

`ext.report(app, key, state, step=None, text=None, done=None, total=None, retry=None, data=None)` 把一件事的进度报给游戏：`key` 是这件事的名字（不超过 64 字节，同 key 的新上报替换旧的），`state` 是 `run`、`done`、`failed`、`retry`，`step` 是应用自己的步骤名（小写字母、数字、下划线，不超过 24），`text` 一行给玩家看的文字（不超过 200 字节），`done` / `total` 是数，`retry` 是准备重试的 Unix 时刻，`data` 是给插件的小对象（JSON 不超过 4,096 字节）。应用卡片显示最新一条的 `text`，属于这个扩展的游戏插件用 `ext:OnReport(app, fn)` 收。游戏不在时工坊按 key 留最新的（每个应用 16 个），回来后补送并标 `late`。不合格的上报在 Python 里是 `ValueError`。

测试用 `ExtensionTest(ext, setup=..., options=..., answers=...)`：不起进程，在内存里按协议 `initialize`、`call`（可以带 `caller=`、`deadline_ms=`）、`ping`，收 `event`，给扩展发出的 `call` 回假答；`start` / `cancel` / `result` 测取消，`check_description()` 给出工坊会挑的毛病（含 `@ext.app` 与清单里 `driver` 为 `local` 的应用对不上：这时 `initialize` 直接抛 `AssertionError`，工坊不会启动这样的扩展）；`t.wake("cocreate", items=[...], reason="catchup")` 把一个唤醒直接交给 `@ext.app` 的函数（在当前线程里，函数的返回值和异常原样出来；不开应用、不连守护进程），`t.reports` 是它用 `ext.report` 报出的上报，按顺序。

完整的标准（清单的 `apps`、`adds`、`pass`，批准，协议，开发循环，规矩）是无限工坊的 `extension_guide`（仓库里 `src/wuxianworkshop/data/local-extension.md`）。

## Agent 式：听到就想，想好就提案

```python
kit.open("guild")                                      # 应用由 WuxianKit 自带，或由某个扩展的清单声明
app = kit.app("guild")

for wake in app:                                       # 一直等到下一个唤醒；应用停了循环就结束
    facts = (wake.get("notes") or {}).get("facts")     # 本机扩展 facts 给这次唤醒加的附注（没有就是 None）
    for item in wake["items"]:
        if item["source"] == "player":                 # 玩家 /wk guild <一句话>
            note(item["text"])
        elif item["source"] == "chat" and item.get("why") in ("mention", "question") and not item.get("self"):
            text = think(item["plain"], item["sender"], facts)
            if text:
                p = kit.call("chat.send", {"channel": "guild", "text": text, "reply": item["id"], "stale": 3})
                print(item["id"], kit.wait(p["id"])["state"])
```

说话、改游戏只经发送和更改类的提案：玩家点「执行」，或玩家自己勾了免确认的类别。`kit.wait` 等提案时不发心跳，最长等的时间要比租期的三分之一短（默认租期 600 秒、心跳 200 秒一次）。它主要等 `kit.proposal` 事件，没有事件时每 60 秒（`ASK_EVERY`）问一次游戏；链路待命时不问（每问一次都要先开会话），界面重载了才马上问。

`kit.app(..., wait=60)`：每次 `next` 最多等 60 秒，没等到循环就停（应用照常在跑，再迭代就接着等）；加 `yield_timeouts=True` 则交出 `None`。

## 唤醒与条目

唤醒（事件 `app.<id>`）：`{app, seq, reason, items, skipped, after, next, state?, pace?, quiet?, notes?}`。

- `reason`：`item`（不汇总，到了就发）、`urgent`、`full`、`batch`、`idle`，以及补读时合成的 `catchup`；`@ext.app` 的函数另会收到无限工坊合成的 `open`（见上）。
- `after`、`next`：这次唤醒覆盖编号在 `after` 之后、到 `next` 为止的条目；`seq` 是应用这次运行的第几个唤醒。
- `skipped`：单个事件太大时去掉的条目数，可以用 `kit.call("kit.app.recent", {"app": ..., "since": id})` 回看。
- `notes`：`{<扩展 id>: 结果}`，本机扩展用清单的 `adds` 给这个应用的唤醒加的附注；失败的那一份是 `{error, reason}`，唤醒照常到。
- 已经交出过的条目（编号不大于游标）不再交出，全部重复的唤醒整个丢掉；流发现中间缺了（唤醒的 `after` 比游标大、守护进程重启、事件环丢了事件）就用 `kit.app.recent` 补读到应用的唤醒到过的地方，一次最多 100 条。

条目都带 `id`、`time`、`source`：

| source | 字段 |
|---|---|
| `chat` | 聊天消息的全部字段（`channel`、`text`、`plain`、`sender`、`self`、`mention`、`why`……）；`id` 用作回复的 `reply` |
| `game` | `kind`、`topic`、`data`、`me?` |
| `bus` | `topic`、`data` |
| `addon` | `data` |
| `control` | `cmd` |
| `player` | `text` |

声明的字段（`hear`、`digest`、`pace`、`urgent`、`controls`、`say`、`me`、`lease`、`minutes`、`options`、`prompt`）、核心的三档节奏、`kit.app` 事件与 `why` 的取值见 WuxianKit `ARCHITECTURE.md` 第 10 节。

## 状态层预览：wuxiankit.lab

同一文件夹里的 `wuxiankit_lab.py`，只用标准库，不依赖 `wuxiankit.py`；`from wuxiankit import lab`（或 `wuxiankit.lab`）第一次用到时才载入，`import wuxiankit_lab as lab` 是同一个模块。复制 SDK 到自己项目时两个文件一起复制。**预览**：游戏一侧在 WuxianKit 的实验室开关后面，能力现在叫 `lab.state.*`、`lab.sm.*`，0.11 起叫 `kit.state.*`、`kit.sm.*`，名字只在 `lab.PREFIX` 一处拼。

| 名字 | 是什么 |
|---|---|
| `lab.state.Mirror(prefixes, call)` | 游戏状态树若干前缀的只读副本。`feed(记录或条目)`、`feed_event(kit.state 事件的数据)`、`resync()`、`tick()`；`get(path)`（可以读到格里面的字段）、`snapshot(prefix)`、`on(prefix, fn)`、`when(cond, fn)`、`wait(cond, timeout)` 都在本机回答 |
| `lab.state.follow(ext 或 client, prefixes)` | 接好线的镜像：扩展听来源 `state`（`@ext.on("state:<前缀>")`）、用 `ext.call` 读；`Client` 读总线事件 `kit.state`。自带每 0.25 秒一次的 `tick` 线程 |
| `lab.state.Cond(spec)` | 条件：叶子 `{"path": …, "eq" / "ne" / "has" / "among" / "match" / "gt" / "lt" / "near"+"within" / "changed" / "note": …}`，组合 `{"all": […]}`、`{"any": […]}`、`{"none": 条件}`；`Cond.wire(spec)` 是游戏的能力收的写法 |
| `lab.state.Tree()` | 本进程自己的状态树（本机机器写它；测试里的游戏） |
| `lab.sm.Machine(spec)` | 本机的机器，语义同游戏里的：`enter` / `exit` / `on` / `every` / `after` / `when` / `activity`（生成器），自己的线程加信箱，一次一条；状态只在本机的 `m.tree` |
| `lab.sm.Executor(store, machine, keys=, pulse=, release=)` | 执行器的纯逻辑：按 `pub.keys`、`pub.pulse.n` 对齐；`keys` 空（`{}`、`[]`、没有这一格都算）、心跳 3 秒没变、机器不在跑、游戏重载时调 `release(原因)`。两次 run 之间不按上一次留下的键；新 run 的第一个脉冲即使和上一次的一模一样也算新的；整枝重读带回来的脉冲不打 |
| `lab.Game(call, events=None)`、`lab.Game.of(ext 或 client)` | 各能力一个方法，答复就是游戏答的：`get(path)` 是 `{value, seq}` 或 `{none: true, seq}`，`get(prefix=…)` 是 `{tree, seq}`（`cell(path)`、`branch(prefix)` 只给值和那一枝）；`changes`、`watch(prefixes, seconds, who)`、`machines`、`status`、`pause` / `cancel` / `post`（答 `{run, phase}`）、`resume`（提案）。`wait(cond, timeout)`、`wait_end(machine, run, timeout)` 把游戏自己的等待看到结束：要有 `events`（`Client.events`），先订 `kit.state.waited` 再发起（游戏只发给在听的人）；没有（本机扩展听不到总线事件）时直接报 `RuntimeError`，不反复问游戏（每次调用占一个信箱槽位），改用镜像的 `wait`、`machine(名字).wait_end()`，它们只在本机回答；界面重载答 `{ok: False, reload: True}`；`block=False` 给能力的原样答复 |
| `lab.FakeGame(t)`、`lab.FakeClock()` | 测试用：假的游戏状态树与能力，答复和条目的形状同 WuxianKit（配 `ExtensionTest`，或单独当 `Mirror` 的 `call`），假时钟；`game.begin(机器, 状态, pub=…)` / `game.finish(机器, 阶段)` 按游戏的写法写一次 run 的第一批和最后一批；`game.take(镜像、机器、执行器)` 把被测代码自己建的接管过来（停掉 `follow` 的线程、换成假时钟），之后 `game.advance(秒)` 推时钟并替它们 tick；`FakeGame(page=2, cut_bytes=50)` 让 `changes` 每页最多 2 条、超过 50 字节的值截成 `{cut: true, bytes}`，不用造大数据就能测分页和截值 |

镜像怎么保持正确：

- 来源 `state` 的条目就是记录本身，外加核心给的 `id`、`source`、`time` 和 `epoch`（界面会话）、`prev`（这一个听条目上发的前一条的序号，第一条是 0）。
- 序号是整棵树的，只听几个前缀时序号天然有空缺，所以缺口按 `prev` 判断：没见过 `prev` 就是确定的缺口，先用 `changes(since)` 补读、再收这一条，副本按顺序走过漏掉的记录。别的监听者听了更宽的前缀时，工坊把听条目合并，`prev` 按合并后的条目数，镜像会看到一个自己不该有的 `prev`：这样的补读查不到东西，之后改成最多每 2 秒核对一次，连续没查到就拉长到 10 秒。不带 `prev` 的来路（总线事件 `kit.state`、手喂的记录）一直按这种「可能的缺口」处理。
- 最后一条记录丢了、后面再没有记录时 `prev` 看不出来，要等这个听条目的下一条记录。续租只续租，不顺手补读：每次调用游戏都占一个信箱槽位。
- 条目有大小限制：文字超过 500 字节被截断（末尾是 `…`）、表超过 6 层被去掉，整条超过 1,700 字节时文字先截到 120 字节、还超就把表全部去掉，并带 `cut = true`。镜像遇到这样的记录（`lab.may_be_cut`）先给这一格做记号，下一次 `tick` 用 `lab.state.get` 读（一起来的几条只读一次，同一格至少隔 1 秒），通知出去的记录带 `reread: True`；`mirror.rereads` 是次数；先来了这一格完整的记录就不再读。
- 空表在线上是 `[]`（Lua 的空表分不出列表和字典）。条件和执行器把 `{}`、`[]` 当成同一个空表；副本里存的是线上来的 `[]`。
- 镜像的 `watch` 请求 12 小时（43200 秒，WuxianKit 允许的最长），按答复里的 `seconds`（游戏实际批的秒数）用掉 80% 时续一次（每 9.6 小时一次调用）；答复没有 `seconds` 的旧版 WuxianKit 只批 600 秒，照旧每 8 分钟续一次。读失败后按 1、2、5、10、30、60 秒重试，再失败就每 15 分钟一次（链路连着时除外：待命时每次调用都要先开会话）；收到记录、`kit.ready`（`Client` 的镜像）或链路连上就马上重读。`Client` 的镜像听到 `kit.ready` 会立刻核对一次，界面重载不用等续约才发现。`watch` 带自己的名字 `who`，租约是它自己的：默认 `mirror.<进程号>.<序号>`，`follow(ext, …)` 给的是 `<扩展编号>.<序号>`；要和别人共用一份就自己传 `who=`。镜像关掉时不退租，等它到期。
- `more`、`lost`、`reset`、`epoch` 变了：当场读；`lost` / `reset` / 新 `epoch` 整枝重读（`watch` → 各前缀 `get` → `changes`），和旧副本不一样的格以带 `resync: true` 的记录通知订阅者。
- `changes` 一次最多回约 192 KB（`lab.ANSWER_BYTES`）：答复带 `more: true` 时从这一页的 `seq` 接着读，直到没有 `more`，每页一次调用。单个值超过约 192 KB 时 `changes` 和 `get(path)` 都只回 `{cut: true, bytes}`（`lab.cut_mark`）：镜像不把它当值，给这一格做记号，下一次 `tick` 用 `get(prefix=这一格)` 读整个值。
- `epoch` 变了（界面重载）：副本里还没结束的机器先在本机以 `phase = "failed"`、`end = {reason: "reload"}` 结束（记录带 `reload: true`），`on_sync` 收到 `{reload: True, ended: [...]}`。
- 游戏不在：`mirror.stale`、`mirror.error`，按 1、2、5、10、30、60 秒重试；重试等待中收到新 `epoch` 的记录（游戏重载回来了）就当场再读，每个 `epoch` 只提前一次。
- `mirror.close()` 之后镜像不再收记录、不再读游戏、不再续租（`follow` 挂在扩展上的听条目还在，收到的丢掉）。

游戏问不了的时候（`follow` 给扩展接的线：initialize 还没答完）镜像什么都不问，也不算失败。

测试在 `tests/sdk/test_lab_cond.py`、`test_lab_mirror.py`、`test_lab_machine.py`、`test_lab_executor.py`、`test_lab_game.py`（按游戏真实的答复与条目），除几个线程连通测试外全用假时钟。和真的扩展框架对过的在 `tests/daemon/test_state_kit.py`、`test_state_process.py`：环境变量 `WUXIAN_KIT` 指向 WuxianKit 仓库时才跑，没有就跳过。

## 测试

工坊仓库的 `tests/sdk/`：`test_extension.py` 本机扩展（内存里与真子进程）；`test_protocol.py` 协议第 2 版（版本协商、`cancel`、`ping`、`busy`、`reason`）；`test_sdk.py` 客户端与应用流，假的守护进程（`http.server`）加可注入的时钟，`Client(clock=..., sleep=...)`，不用真等；`test_apps.py` 心跳规则、`most`、`@ext.app` 与请求 `wake`（一个应用一次一个、各在自己的线程）、`ext.report` 与 `t.reports`；`test_validate_sync.py` 核对文件里那段共用检查和工坊的 `local/validate.py` 一字不差，`driven_problem`（应用与清单对不对得上）和工坊 `local/manifest.py` 的同名函数逐个用例结论相同。改了 `local/validate.py` 跑 `python scripts/sync_sdk_validate.py` 同步进来，`--check` 只核对。
