# 别用轮询发现成交：用户数据流（WebSocket）

> 血的教训：我 2026-12-05 凌晨用"每 2~5 分钟查一次"的轮询盯一个合约，
> 手机休眠把进程冻住的 28 分钟里，价格从 0.725 冲到 1.215（+68%），一跳都没看到。
> 轮询能"对账"，不能"发现"。

## 1. 两种东西别混

| 用途 | 手段 | 频率 |
|---|---|---|
| **发现**（成交、爆仓、强平预警） | WebSocket 用户数据流，事件推 | 实时 |
| **对账**（仓位/挂单和本地不一致时修正） | REST 轮询 | ≥5s，只查必要端点 |

轮询做到 1 分钟一次已经到极限：`/fapi/v2/positionRisk` 权重 5，60 次/小时 = 300 权重，占 1200 的四分之一；再密就顶限频。

## 2. 用户数据流的正确姿势

```bash
# 1) 拿 listenKey（有效期 60 分钟）
curl -X POST -H "X-MBX-APIKEY: $KEY" https://fapi.binance.com/fapi/v1/listenKey

# 2) 连（合约是 fstream，现货是 stream）
wss://fstream.binance.com/ws/<listenKey>

# 3) 每 30 分钟续期（不续就静默失效，这是最常见的"为什么收不到推送"）
curl -X PUT -H "X-MBX-APIKEY: $KEY" https://fapi.binance.com/fapi/v1/listenKey
```

关键事件：

| 事件 | 用途 |
|---|---|
| `ORDER_TRADE_UPDATE` | 下单/成交/撤单/条件单触发，`X` 字段是状态（`NEW`/`FILLED`/`CANCELED`/`EXPIRED`） |
| `ACCOUNT_UPDATE` | 仓位和余额变动，`a.P` 是持仓数组（双向持仓会有 LONG/SHORT 两条） |
| `MARGIN_CALL` | 保证金预警，**这是唯一能在强平前叫你的东西** |
| `listenKeyExpired` | 续期失败，立刻重建 |

实现参考（都做得比我好，直接抄结构）：
- `sammchardy/python-binance`（7.2k★）：`ThreadedWebsocketManager` + 自动重连
- `oliver-zehentleitner/unicorn-binance-websocket-api`（700★）：多路复用、断线重连、`listenKey` 自动续期

## 3. 这个环境（国内 + 域前置）能不能跑 WS？—— 未验证，别当已有能力

域前置对 TLS 有效，但 WebSocket 要先做 `Upgrade: websocket` 握手，
CloudFront 会不会转发这个 Upgrade、以及 `Sec-WebSocket-*` 头和 `Host` 头冲突怎么处理，**我没实测过**。

判定方法（30 秒能出结果）：

```bash
# 用 curl 手工发握手，看回 101 还是 400/403
curl -i -s -m 8 --http1.1 \
  -H "Host: fstream.binance.com" \
  -H "Upgrade: websocket" -H "Connection: Upgrade" \
  -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" \
  -H "Sec-WebSocket-Version: 13" \
  https://<cloudfront-域名>/ws/<listenKey>
```

- 回 `101 Switching Protocols` → 可走，接着用 `websockets` 库（`host=` 参数写真实域名做 SNI/ Host 分离）
- 回 `400/403/426` → 不可走，走下面的兜底

## 4. 兜底：轮询也要按"事件"设计，不要按"心跳"设计

如果 WS 走不通，轮询必须满足三条，否则等于没盯：

1. **只查一个端点**：`/fapi/v2/positionRisk`（自带 `markPrice` 和 `unRealizedProfit`），别一次查五个
2. **单轮硬预算**：`signal.alarm(20)`，超时就跳过本轮并记录，绝不让一次 200 秒的读超时拖死整个循环
3. **触界即刻退出**：价格碰到预设的上/下界（如止盈、强平预警线）立即返回，而不是等下一个周期

```python
if mk >= HI or mk <= LO:      # HI/LO 就是"必须立刻处理"的两条线
    notify(f"触界 {mk}")
    break
```

## 5. 断线重连的三条纪律

- **指数退避**：1s → 2s → 4s → … → 60s 封顶，不要死循环重连（会被全局限频）
- **用事件 id 去重**：`E`（事件时间）+ `T`（交易 id）组合去重，重连后可能收到重复推送
- **断线期间用 REST 补账**：`GET /fapi/v1/userTrades?startTime=<断线时刻>`，别指望推送会补发
