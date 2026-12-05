# 条件单（止盈 / 止损）

2025-12-09 起，USDⓈ-M 合约的条件单从 `/fapi/v1/order` 迁到 **Algo Order** 通道。

```
POST /fapi/v1/algoOrder
GET  /fapi/v1/openAlgoOrders
DELETE /fapi/v1/algoOrder
```

## 参数对照

| `/fapi/v1/order`（旧，已失效） | `/fapi/v1/algoOrder`（现用） |
|---|---|
| `type=STOP_MARKET` | `type=STOP_MARKET` + **`algoType=CONDITIONAL`** |
| `stopPrice=8.9` | **`triggerPrice=8.9`** |
| `newClientOrderId` | `clientAlgoId` |
| 返回 `orderId` | 返回 **`algoId`** |

支持的 `type`：`STOP_MARKET`、`TAKE_PROFIT_MARKET`、`STOP`、`TAKE_PROFIT`、`TRAILING_STOP_MARKET`。

## 两种挂法

### A. 按数量挂（可分批止盈）

```json
{
  "algoType": "CONDITIONAL",
  "symbol": "EVAAUSDT",
  "side": "SELL",
  "positionSide": "LONG",
  "type": "TAKE_PROFIT_MARKET",
  "triggerPrice": "10.30",
  "quantity": "0.3",
  "workingType": "MARK_PRICE"
}
```

### B. 全平（推荐）

```json
{
  "algoType": "CONDITIONAL",
  "symbol": "EVAAUSDT",
  "side": "SELL",
  "positionSide": "LONG",
  "type": "STOP_MARKET",
  "triggerPrice": "8.90",
  "closePosition": "true",
  "workingType": "MARK_PRICE"
}
```

`closePosition=true` 时**不能**再传 `quantity`，也**不能**传 `reduceOnly`（会自动置为 true）。

## 触发方向（记错就报 -2021）

| 意图 | side | positionSide | 触发条件 |
|---|---|---|---|
| 平多·止损 | SELL | LONG | 价格 **≤** triggerPrice |
| 平多·止盈 | SELL | LONG | 价格 **≥** triggerPrice |
| 平空·止损 | BUY | SHORT | 价格 **≥** triggerPrice |
| 平空·止盈 | BUY | SHORT | 价格 **≤** triggerPrice |

## workingType 怎么选

- `MARK_PRICE`（默认推荐）：按标记价触发，薄盘口插针不会误触。
- `CONTRACT_PRICE`：按最新成交价，反应快，但小币 1 分钟插 20% 时容易被扫。

## 完整 curl（可直接改参数用）

```bash
TS=$(date +%s%3N)
# 参数必须按 ASCII 升序：algoType < closePosition < positionSide < recvWindow
#                     < side < symbol < timestamp < triggerPrice < type < workingType
Q="algoType=CONDITIONAL&closePosition=true&positionSide=LONG&recvWindow=5000&side=SELL&symbol=EVAAUSDT&timestamp=$TS&triggerPrice=8.9000&type=STOP_MARKET&workingType=MARK_PRICE"
SIG=$(printf '%s' "$Q" | openssl dgst -sha256 -hmac "$SECRET" -r | cut -d' ' -f1)

curl -s -X POST "https://fapi.binance.com/fapi/v1/algoOrder?$Q&signature=$SIG" \
  -H "X-MBX-APIKEY: $KEY"
```

成功返回：

```json
{"algoId":4000002241042944,"algoType":"CONDITIONAL","orderType":"STOP_MARKET",
 "algoStatus":"NEW","triggerPrice":"8.900000","closePosition":true,
 "workingType":"MARK_PRICE","reduceOnly":true}
```

`algoStatus` 取值：`NEW`（挂单中）→ `TRIGGERED` / `FINISHED` / `CANCELED` / `EXPIRED`。

## 实测：closePosition 单会随仓位自动失效（2026-12-03）

**问题**：手动平仓后，止损/止盈单会不会变成"孤儿单"，下次开仓被误触？

**步骤**：

```
1. 开多 0.7 @ 10.9841
2. 挂 STOP_MARKET @ 9.20  closePosition=true
   → algoId=4000002241089744  algoStatus=NEW
3. 手动市价平仓  SELL 0.7 MARKET
4. 回查 GET /fapi/v1/algoOrder?algoId=...
```

**结果**：

```
algoStatus: "EXPIRED"
GET /fapi/v1/openAlgoOrders → []
```

**结论**：`closePosition=true` 的条件单**不会**变成孤儿单。仓位归零时交易所自动把状态置为 `EXPIRED`。

### 对照组：quantity 版的会残留（同日实测）

```
1. 开多 0.7 @ 11.3250
2. 挂 STOP_MARKET @ 9.20  quantity=0.3  closePosition=false
   → algoId=4000002241095772  algoStatus=NEW  reduceOnly=true
3. 手动市价平掉 0.7
4. GET /openAlgoOrders → 这张单还在，algoStatus 仍是 NEW     ← 孤儿单
```

那么它触发会怎样？继续测（仓位已归零，挂一张 0.5% 下方的止损，等价格跌下去触发）：

```
algoStatus  : NEW → REJECTED
actualOrderId: ""（空）
triggerTime : 有值（说明确实触发了）
持仓        : 无变化，没有开反向仓
```

**结论**：残留单会一直在挂单列表里躺着，直到价格触碰触发价，然后被交易所 **REJECTED**。不亏钱、不开仓，但会污染你的挂单列表，也会让"我还有多少张止损"的判断出错。

### 两种挂法对比

| | `closePosition=true` | `quantity=N` |
|---|---|---|
| 平仓后 | 自动 `EXPIRED` | 残留为 `NEW` |
| 残留单触发 | —（不会残留） | `REJECTED`，无成交 |
| 用途 | 平仓止损/止盈（**推荐**） | 分批止盈 |
| 风险 | 无 | 挂单列表被污染；若用非 reduceOnly 的条件单当入场单，残留会真的开仓 |

**推论**：平仓一律用 `closePosition=true`，交易所会帮你收尾。分批止盈用 quantity 版，但主仓位平掉后要手动 `cancelalgo` 清一遍。

## 结论：OCO 不用自己写（2026-12-03 实测）

同时挂一张止盈、一张止损，两张都 `closePosition=true`，然后等止盈触发：

```
开多 0.7 @ 11.9348
  STOP_MARKET        @ 11.3381  → algoId …128410  NEW
  TAKE_PROFIT_MARKET @ 12.0304  → algoId …130040  NEW

15 秒后止盈触发：
  持仓        → 无
  TP final    → FINISHED
  SL final    → EXPIRED      ← 自动清掉
  剩余挂单    → 0
```

**交易所已经把另一张自动作废了。** 只要两张都是 `closePosition=true`，OCO 是免费的——不需要监听成交去撤单，也不需要轮询。

`bx.py bracket` 就是按这个结论实现的，一条命令开仓 + 双侧保护。

**唯一要防的**：`bracket` 之后如果又手动加仓，`closePosition` 的止损会一次性平掉**全部**仓位（不是只平新加的那部分）。分批建仓请用 quantity 版，并按上面的表清理残留单。

## 统一账户的替代方案

`papi` 不支持条件单，三条路：

1. 用币安 App 手挂（最快）
2. 把资金划到普通 U 本位合约再挂
3. 自己写轮询：每 15–30 秒查 `positionRisk`，触发即发 MARKET 平仓单。注意进程必须常驻，断线即失效
