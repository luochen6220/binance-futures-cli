# AGENTS.md

给任何读取仓库根文件的 agent（Codex / Cursor / 各类 coding agent）的入口。

本仓库有两个能力包，都是纯 Markdown + 纯命令行脚本，无框架依赖：

| 目录 | 读这个 | 干什么 |
|---|---|---|
| `binance-futures-api/` | `SKILL.md` | 查/改币安 U 本位合约持仓、下单、挂条件单；国内免 VPN |
| `agent-heartbeat/` | `SKILL.md` | 搭"到点自己醒 + 掉线自动补起"的长时间值守 |

## 用之前必须知道的

- 工具是 `binance-futures-api/scripts/bx.py`，零依赖，直接 `python3 bx.py <子命令>`
- 需要 `BINANCE_KEY` / `BINANCE_SECRET`；国内再设 `BINANCE_FRONT=1`
- **这是真钱工具**：默认没有单笔上限、没有亏损熔断。第一次请 `--net testnet`
- 发单前先跑 `python3 bx.py time`（时钟偏移 >5s 签名必失败）

## 三条铁律（详细见各 SKILL.md）

1. 查不到 ≠ 没有。接口失败时输出「保护未知」，不要输出「保护无」
2. 成交以 `pos` 为准，别信市价单的 `executedQty`
3. 重试必须复用 `clientOrderId`，换 id 重发就是双倍仓位
