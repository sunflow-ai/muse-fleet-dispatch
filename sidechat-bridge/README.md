# sidechat-bridge 中继脚本

sidechat 中继：把多个 Muse / Hark 账号的浏览器会话，接到各自的 side chat 里，让你在一个聊天栏里跟每个账号说话、收它们的回复。**只转发，不回话**——中继不替任何账号回答。

## 它是什么

派发台（Dispatch）管的是“人在控制台上操作账号”；这套脚本管的是“账号在 side chat 里跟你说话”：

- **发消息**：`send.py` 把你的话发进某台机器的浏览器（经 web-auto daemon 的 `/api/chat`），再拿 DOM 对账确认真发出去了、真回了。
- **收回复**：`reconcile.py check` 每 30 秒轮询各台机器的 DOM 对话记录，找出还没投递的新回复；`sidechat-decide.py` 决定这次要不要唤醒主 agent 去投递（10 分钟内同一批不重复唤醒）。
- **投递互斥**：`claim-delivery.py` 是两条投递路径（对账投递、看门狗补传）之间的互斥锁，同一条回复只投一次。
- **校验**：`verify-relay.py` 校验 side chat 里用户的话是不是真到了机器的 DOM 里；`verify-replies.py` 校验 side chat 里显示的回复是不是真的是机器说的话（句子覆盖率 ≥75% 才算数）。
- **管理**：`ctl.py` 查状态、点按钮（带点击效果验证，点完没气泡就改发文字）、打断、等回复；`history.py` 读某台机器的最近对话记录。

中继只说四类话：固定确认（“已转给某某。”）、转交原文、更正、文字记录。除此之外它一个字都不自己编。

## 它需要什么才能跑

- 跑着的 **Dispatch 网关 + web-auto daemon**（见仓库主 README），以及到 252 的 ssh（默认用 `~/workspace/bin/ssh252`，可用 `BRIDGE_SSH252` 环境变量改）。
- 一个**能进 side chat 的 Muse 环境**：这一点要说清楚——这些脚本本身**不会**往 side chat 里发消息。它们只做判断和输出 JSON（哪台机器有新回复、投给哪个 side chat）。真正把回复贴进 side chat 的是主 agent：调度器（hook / cron）每 30 秒跑 `reconcile.py check` + `sidechat-decide.py`，有投递时唤醒主 agent，主 agent 按 payload 把原文贴进对应的 side chat。没有这套 Muse 运行时（side chat + 调度器 + 主 agent），光拷这套脚本是收不到回复的。
- Python 3.11+，只要标准库，不用装任何依赖。

## 配置

```bash
cp machines.example.json machines.json   # machines.json 已在 .gitignore 里，不会进仓库
```

`machines.json` 里填你自己的东西：

- `machines`：要进 side chat 的机器，每台给 `daemon_base`（它的 daemon 地址）和 `chat_id`（它的 side chat id）。
- `extra_machines`：能用 send/history/ctl 操作、但没有 side chat 的机器（对账不轮询它们）。
- `daemon_base_default`：没写 daemon_base 的机器默认走的 daemon。

没有 `machines.json` 时脚本用内置的占位配置（agent-alpha / agent-beta / agent-gamma / agent-delta，地址是 TEST-NET 文档地址，什么都连不上），只够跑测试。

## 各文件是干什么的

| 文件 | 干什么 |
| --- | --- |
| `common.py` | 共享：读配置、机器—daemon 路由、游标文件加锁读写、经 ssh252 在 252 上跑脚本 |
| `send.py` | 发消息进机器浏览器，等回复，DOM 对账后给 verdict（delivered / failed / empty） |
| `send-tunnel.py` | 同 send.py，但 daemon 地址用 `--base` 直接指定（走 SSH 隧道端口时用） |
| `reconcile.py` | `check`：轮询新回复；`advance`：投递后推进游标 |
| `sidechat-decide.py` | 读 check 的输出，决定 wake 还是 silent（去重：10 分钟内同一批不重复唤醒） |
| `claim-delivery.py` | 投递互斥锁（TTL 600 秒，与 10 分钟重唤醒窗口一致） |
| `ctl.py` | `status` / `click` / `interrupt` / `wait`：状态、点按钮、打断、等回复 |
| `history.py` | 读某台机器的最近对话记录 |
| `history-tunnel.py` | 同 history.py，但 daemon 地址用 `--base` 指定 |
| `verify-relay.py` | 校验：side chat 里用户的话是不是真到了机器的 DOM 里 |
| `verify-replies.py` | 校验：side chat 里显示的回复是不是真的是机器说的（≥75% 句子覆盖率） |
| `format_transcript.py` | 把 history.py 的 JSON 排成对话记录文本 |
| `tests/` | pytest 测试（全部 mock，不碰真机器、不发真消息） |

## 基本用法

```bash
# 发消息（默认不打断，按顺序排队）
python3 send.py --machine agent-alpha --text "你好" --timeout 300

# 对账：看哪些机器有新回复（只读，不推进游标）
python3 reconcile.py check
# 投递后推进游标（version / last_msg_id 从 check 的输出里取）
python3 reconcile.py advance --machine agent-alpha --version V --last-msg-id ID

# 决定要不要唤醒主 agent 去投递（check 的输出 + 已唤醒状态文件）
python3 sidechat-decide.py check-out.json woken-state.json 0

# 查状态 / 点按钮 / 打断
python3 ctl.py status --machine agent-alpha
python3 ctl.py click --machine agent-alpha --text "确认" --wait 60
python3 ctl.py interrupt --machine agent-alpha
```

跑测试：

```bash
python3 -m pytest tests/ -q
```

## 诚实说明

这是从作者自己的舰队里抽出来的代码，读的时候会看到不少“某次事故后加的判断”（比如流回传了上一轮的旧回复、点击返回 200 但页面上根本没气泡）。读者要按自己的机器、daemon 地址、side chat 配置改 `machines.json`，再按自己的调度器接 `reconcile.py check` + `sidechat-decide.py`。这里不承诺“拷过去就能跑”——没有 side chat 环境和主 agent，它只是一套判断和发消息的工具。
