---
name: agent-heartbeat
description: 给长时间盯盘/轮询的 agent 搭"被叫醒"机制：后台任务退出即唤醒、掉线自动补起、单轮加硬超时、连接复用、断档统计。当用户抱怨"你怎么十分钟才回一次""你刚才是不是睡着了""定时任务老是断"、或者需要 agent 连续几小时每 N 分钟自己醒一次时使用。
---

# Agent 心跳：自己叫醒自己，且别死

> **给 agent 读的**。人看的版本在同目录 `README.md`。
> 环境：python3 标准库 + bash；Linux / proot / Termux 均可，不依赖 cron 或 systemd。

## 何时用我 / 何时别用我

**用我**：用户要你连续几小时盯着某个东西（行情、订单、日志、队列），中间没人给他发消息；或者他抱怨"你怎么半天才回一次""你是不是睡着了"。

**别用我**：
- 一次性的查询 → 直接查就行，别搭进程
- 需要毫秒级反应 → 这套是分钟级，做不到
- 用户要的是"服务器端的持续动作" → 那应该挂在交易所/云上，不是本地脚本

## 落地前必须回答的三个问题

1. **心跳周期多少？** 30 秒 = 每小时 120 轮，3 分钟 = 20 轮。想清楚代价再定。
2. **谁来兜底？** 心跳进程自己死了谁发现？没有守护就别上线。
3. **触发条件是什么？** 每次醒都叫人，还是碰到边界才叫？答案决定它熬夜的还是吵人的。


> 实测场景：手机 proot 里 1 分钟一跳盯 K 线，连续 8 小时。
> 第一版丢了 27 分钟数据，第二版被慢接口拖成 20 分钟一轮，第三版才稳。

## 一、根本约束（先理解这个，方案才有意义）

agent 只在**后台任务退出**时被唤醒。所以"定时唤醒"= **每次睡够 N 秒后退出，让宿主把 agent 叫起来**。

推论（都是坑）：

- 一个永不退出的守护进程 **不会**唤醒 agent —— 它只能保证"有人在跑"，不能保证"agent 在看着"
- 所以需要**两个进程**：`pulse`（短命，负责叫醒）＋ `guard`（长命，负责看护 pulse 并兜底叫醒）
- 唤醒链一旦断在"agent 忘了重启"，就得靠 guard 在 N 秒后补——**这个兜底必须真的存在**

## 二、三件套

```
pulse.py   睡 PULSE 秒 → 抓一次数据 → 写日志 → 退出（退出=叫醒 agent）
guard.py   每 5 秒 ps 一次；pulse 消失超过 MISS_LIMIT → 自己 spawn 一个 pulse，然后退出叫醒 agent
arm.sh     幂等重启：杀掉所有残留 pulse，起一个受追踪的 pulse
```

`scripts/arm.sh` 是模板，直接改 `PY` 变量即可。

### arm.sh 的三个细节

1. **按 /proc 逐进程读 cmdline 判断**，不要用 `pgrep -f "pulse.py"`——它会匹配到自己的 shell，然后把自己杀掉（`kill` 掉的是 pid 外壳，真正的 python 还在跑，或者反过来）。
2. 先 `kill -9` 所有同名进程再起新的，否则会出现两个心跳，通知翻倍。
3. 密钥放 `.env`（chmod 600），用 `.` 引入；别写进命令行参数，会进 shell 历史。

## 三、六条铁律

### ① 每一轮唤醒的第一件事：arm

不是"想起来再做"。把 arm 当成和"说话"绑定的动作。实测里 17 次断档有 6 次是"我当时在做别的事，觉得这条不重要"。

### ② 单轮必须有硬预算（否则慢接口会把心跳拖死）

```python
import signal
class _TO(Exception): pass
def _alarm(sig, frm): raise _TO()

def snap_guarded(reason, budget=30):
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(budget)
    try:
        snap(reason)
    except _TO:
        print(f"{reason} | 接口 {budget}s 未响应，本轮跳过", flush=True)
    finally:
        signal.alarm(0)
```

**没有这一条，一个 200 秒的 read timeout × 3 次重试 = 心跳消失十分钟，而你以为它在看。**

### ③ 连接复用，别每个请求都握手

```python
import http.client, ssl
_c = {"host": None, "conn": None}
def _conn(host):
    if _c["host"] != host or _c["conn"] is None:
        _c["conn"] = http.client.HTTPSConnection(host, 443, timeout=8,
                                                 context=ssl.create_default_context())
        _c["host"] = host
    return _c["conn"]
```

实测：首请求 11.6s，第二个开始 **0.4s**。差 30 倍，直接决定心跳能不能准点。

### ④ guard 的 MISS_LIMIT 必须 > 心跳周期 + 余量

心跳 180 秒时把阈值设成 20 秒 = guard 会一直误判"掉线"，然后不停 spawn 新 pulse，越补越多。
关系式：`MISS_LIMIT ≈ PULSE + 100~150`。

### ⑤ 查不到要写"未知"，不能写"无"

`保护无` 和 `保护未知` 是两个世界。前者让人以为仓位裸奔，后者只是本轮没查到。
**宁可说不知道，也不要给一个看起来像结论的假值。** 同理：价格查不到写 `-1` 之类哨兵值并在日志里标注来源。

### ⑥ 叫醒通知本身也会丢（最隐蔽的一种断档）

实测：pulse 正常打印、正常 `sys.exit(0)`，日志齐全、没有异常——但**宿主没把我叫起来**，5 分钟后 guard 兜底才发现。

这类断档查日志会一无所获（因为进程没出错），只有一条线索：**上一条通知的时间戳，和现在的时间差**。
所以：

- guard 不是"防崩溃的"，是"防叫醒丢失的"，必须常驻
- 每轮醒来第一件事不是看数据，是**算一下距上一条日志多少秒**；超了就说明刚才那一下是丢的
- 别因为"进程看着没问题"就认为机制没问题

## 四、怎么量自己死了多少次

日志一行一条，用间隔统计，比"我感觉还行"可靠：

```python
import re
rows=[]
for line in open('WAKE.log'):
    m = re.match(r'\[(\d\d):(\d\d):(\d\d)\]', line)
    if m: rows.append(int(m[1])*3600 + int(m[2])*60 + int(m[3]))
rows.sort()
gaps = [(rows[i]-rows[i-1], i) for i in range(1, len(rows))]
bad = [g for g in gaps if g[0] > PULSE*1.5]
print(f"心跳 {len(rows)} 条，断档 {len(bad)} 次，累计丢 {sum(g[0]-PULSE for g in bad)//60} 分钟")
```

这个数字要写进交接文档。`196 条心跳 / 14 次断档 / 丢 27 分钟` 比"我一直在盯"诚实得多。

## 五、上线检查清单

- [ ] `arm.sh` 能在有残留进程时正确清场（连起两次，`ps` 只剩一个）
- [ ] 人为 `kill` 掉 pulse，guard 在 MISS_LIMIT 内补起并叫醒我
- [ ] 断网跑一轮，日志出现"降级/跳过"而不是卡住
- [ ] 唤醒后第一条消息里包含：时间、价格来源、数据是否完整
- [ ] 交接文档里写清：心跳周期、guard 寿命、下次要续的时间点
