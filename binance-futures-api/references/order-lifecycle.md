# 一张单的完整生命周期（下单前校验 → 幂等 → 限频 → 对账）

> 这一篇是跟 GitHub 上主流实现（python-binance / hummingbot / 官方文档）对照后补的：
> 它们真正比我强的地方不在"能不能下单"，而在**下单前的本地校验**和**下单后的对账**。

## 1. 下单前：四道闸，缺一道就是一串报错码

从 `/fapi/v1/exchangeInfo` 读，别硬编码（EVAAUSDT 实测，2026-12）：

```json
PRICE_FILTER     tickSize 0.0001   minPrice 0.0001   maxPrice 600
LOT_SIZE         stepSize 0.1      minQty 0.1        maxQty 1300000
MARKET_LOT_SIZE  stepSize 0.1      maxQty 130000
MIN_NOTIONAL     notional 5                        ← 名义 < 5U 直接 -4164
PERCENT_PRICE    multiplierUp 1.15  multiplierDown 0.85
MAX_NUM_ORDERS   limit 200
```

| 闸 | 违反时报错 | 处理 |
|---|---|---|
| `stepSize` | `-1111` 精度过高 | 向下取整到 step，再格式化 |
| `minQty` | `-4003` 数量太小 | 反算：`qty = 可承受亏损 ÷ 止损距离` 后校验 |
| `minNotional` | `-4164` | 名义 = `qty × 现价`，<5U 就加量或放弃 |
| `PERCENT_PRICE` | **`-4131`** | 见下节，这是最坑的一个 |

```bash
S=scripts/bx.py
python3 $S filters EVAAUSDT    # 一次看全，包括 pctUp/pctDown
```

## 2. `-4131`：PERCENT_PRICE 的规则是**不对称**的（很多人以为是"不能挂远价"）

真实规则（2026-12 实测 EVAA，multiplierUp 1.15 / multiplierDown 0.85）：

| 方向 | 限制 | 结果 |
|---|---|---|
| **BUY** | 价格 ≤ 标记价 × 1.15 | 追高买会被拒：标记 0.60 时挂 BUY 5.20 → `-4131` |
| **SELL** | 价格 ≥ 标记价 × 0.85 | 割肉卖会被拒：标记 0.60 时挂 SELL 0.05 → `-4131` |

也就是说：

- **远高于市价的 SELL 限价（止盈）是允许的** —— 5.20 挂 SELL LIMIT 没问题
- **远低于市价的 BUY 限价（抄底）也是允许的** —— 挂 0.10 接货没问题
- 被拦的是**反方向**：想在高位追多、想在低位砸盘

```bash
# 本地先算，别等交易所回 -4131
python3 $S order EVAAUSDT BUY 1 --type LIMIT --price 5.20        # bx.py 会先拦住并给出区间
```

如果确实要挂区间外的单（突破买入/止损），改用条件单，它只校验 `triggerPrice`：

```bash
python3 $S algo EVAAUSDT BUY STOP_MARKET 0.95        # 突破买入
python3 $S algo EVAAUSDT SELL TAKE_PROFIT_MARKET 5.20 --close
```

## 3. 幂等：网络烂的时候，重试等于重复下单

```python
newClientOrderId = "bx" + uuid4().hex[:20]     # 一次逻辑意图，一个固定 id
```

- 超时/断线重试时**复用同一个 id**
- 交易所回 `-4116 Duplicate order` = 上一次其实成功了 → 立刻用 `origClientOrderId` 回查，**不要换 id 重发**
- `bx.py` 已内置：`cid()` 生成、`-4116` 自动回查

这条在国内域前置通道上尤其重要：CloudFront 偶发 0.5~1s 的抖动，没有幂等键就是双倍仓位。

## 4. 限频：429 是警告，418 是封禁

| 头 | 含义 |
|---|---|
| `X-MBX-USED-WEIGHT-1M` | 本分钟已用权重，上限 1200（按 IP） |
| `X-MBX-ORDER-COUNT-10S` | 10 秒下单数，上限 300 |
| `Retry-After` | 被限时还要等几秒 |

```bash
python3 $S weight     # 打印本分钟已用权重
```

- `429` → 读 `Retry-After`，指数退避（0.5s, 1s, 2s…），**不要立刻重试**
- `429` 持续不停 → `418`，IP 被封 2 分钟到 3 天，且是**按 IP 封**，同一出口的其它程序一起死
- 我的一个真实坑：把 `positionRisk` 放进 3 秒循环里轮询，一小时 1200 次，正好顶到上限。**对账查询 ≤ 5s 一次，且只查必要端点。**

## 5. 对账：三份数据必须能对上

```
① 本地意图   我要 15.6 张多单，止损 5.20
② 交易所仓位 /fapi/v2/positionRisk
③ 成交回报   /fapi/v1/userTrades 或 ORDER_TRADE_UPDATE
```

启动时**先对账再交易**，三步：

```python
pos  = positionRisk()        # 交易所实际
ord_ = openOrders()          # 普通挂单
alg  = openAlgoOrders()      # 条件单（裸数组，不是 {"orders": []}）
# 本地若无记录却有仓位 → 以交易所为准，立刻落盘（别用记忆覆盖事实）
```

常见漂移原因（都踩过）：
- 条件单触发后仓位归零，本地还在等"止盈单在不在"
- 市价单 `executedQty` 滞后为 0，要用 `pos` 确认
- 双向持仓下 `positionAmt` 分 `LONG`/`SHORT` 两条，别把两条加起来
- **查不到 ≠ 没有**：接口失败时输出"保护未知"，绝不输出"保护无"

## 6. 时间

- 本机时钟和交易所差 >5s 就 `-1021`；`recvWindow` 最多 60000，别拿来当补丁
- `bx.py time` 会打印 offset，>5s 标红
- 国内走 CloudFront 时，**CloudFront 边缘的 TLS 握手不改变 Binance 侧的 timestamp 校验**，所以校准仍然必要
