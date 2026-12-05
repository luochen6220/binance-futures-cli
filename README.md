# 给 AI agent 用的两个能力包

这不是给人手敲命令的 CLI 教程，是**给 agent 装的能力**。

装上去之后，agent 能做的事从"会聊天"变成：

- 在国内没有 VPN 的网络里，直接读币安合约的持仓、费率、盘口
- 自己下单、挂止盈止损、平仓，并且**在发出去之前就拦住会报错的参数**
- 撞到 `-1106` / `-4120` / `-4130` / `4164` 这类报错时，知道改哪一行，而不是瞎试
- 连续几小时自己醒、自己看、自己记，断线能自己补起来

人只需要说"看一下仓位""挂个止损""盯着"，不用告诉他接口叫什么。

---

## 里面是什么

| 目录 | 给谁 | 怎么被用 |
|---|---|---|
| `binance-futures-api/` | agent | 读 `SKILL.md` 作为指令；执行 `scripts/bx.py` 里的子命令 |
| `agent-heartbeat/` | agent | 读 `SKILL.md` 搭叫醒/守护机制；`scripts/arm.sh` 是模板 |

每个目录里都有两份东西，作用不同：

- **`SKILL.md`** —— 写给 agent 的执行说明（触发条件、自检顺序、铁律、调用约定）。agent 读这个。
- **`README.md`** —— 写给人看的：这东西能做什么、边界在哪、有什么风险。你读这个。

---

## 为什么 agent 需要它，而不是自己摸索

agent 直接调币安 API 会死在三个地方，这三个都不是"查文档就能解决"的：

**一、网络。** 国内直连 `fapi.binance.com` 12 秒超时，agent 会以为"接口挂了"，然后开始编造数据。这里的解法是把连接指向不封的域名、把真实域名放进 `Host` 头——不知道这个，agent 只能报"网络不可用"。

**二、报错语义。** `-4130`（同方向只能有一张 closePosition 单）和 `-4164`（名义价值不足 5U）看起来都是"下单失败"，处置方式完全相反。没有这张表，agent 会反复重试同一条错误。

**三、状态漂移。** 条件单触发后会自动 `EXPIRED`，仓位归零；agent 如果只看自己的记忆，会以为保护还在。这里的铁律是**查不到就写"未知"，永远不写"无"**。

---

## 怎么装（不绑定任何框架）

这套东西**没有框架依赖**：知识全在 Markdown 里，工具是一个纯命令行脚本。三条路，按你的框架选：

**① 有 skills / prompts 目录的**（读 `SKILL.md` + YAML 头部的框架，如 Claude Code；这个约定正被越来越多框架支持）

```bash
git clone https://github.com/luochen6220/binance-futures-cli.git
cp -r binance-futures-cli/binance-futures-api  <你的 skills 目录>/
cp -r binance-futures-cli/agent-heartbeat       <你的 skills 目录>/
```

**② 只有系统提示的**（自建 agent、ChatGPT/自定义 GPT、任何能塞 prompt 的地方）

把 `SKILL.md` 的正文直接贴进系统提示或工具说明里。头部那段 `--- name/description ---` 是给支持 YAML 的框架用的，别的框架当成注释忽略即可。

**③ 只能调命令行 / 函数工具的**

`scripts/bx.py` 是一个独立的命令行程序，任何能执行 shell 的 agent 都能用：

```bash
python3 bx.py pos                       # 输出一行持仓
python3 bx.py order BTCUSDT BUY --notional 6 --type MARKET --ps LONG
```

不需要 Python 包、不需要装依赖，也不需要联网注册任何服务。

**环境变量（三种方式都要）**

```bash
export BINANCE_KEY=...
export BINANCE_SECRET=...
export BINANCE_FRONT=1     # 国内必开
```

根目录还有一份 `AGENTS.md`，是给"读仓库根文件"类框架（Codex、Cursor、各类 coding agent）看的入口。

## agent 和人，各看哪一半

**agent 读**：`SKILL.md` → 「何时用我 / 何时别用我」→「自检三步」→「铁律」→ 参考文档

**人读**：`binance-futures-api/README.md`（能力、限制、风险清单）、`agent-heartbeat/README.md`（为什么轮询不可靠、实测数字）

---

## 边界（写清楚，免得被当成万能）

- 只有币安，没有别的交易所；只有 U 本位合约，没有现货和币本位
- 没有回测、没有策略、没有网格。这里提供的是**执行能力**，不是买卖建议
- 免 VPN 通道是利用"只封域名不封 IP"的缝隙，随时可能失效；失效就走代理
- **真钱**。默认没有单笔上限、没有亏损熔断，第一次请用 `--net testnet`

---

## 许可

MIT，盈亏自负。
