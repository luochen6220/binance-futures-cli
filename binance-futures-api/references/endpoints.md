# 端点速查

两个域名，权限不通用：

| 命名空间 | Base | 用途 |
|---|---|---|
| `fapi` | `https://fapi.binance.com` | 普通 U 本位合约 |
| `papi` | `https://papi.binance.com` | 统一账户（Portfolio Margin） |

## 公开（不需签名）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/fapi/v1/time` | 服务器时间，用于校时 |
| GET | `/fapi/v1/exchangeInfo` | 交易规则：stepSize、minNotional、orderTypes |
| GET | `/fapi/v1/klines?symbol=&interval=&limit=` | K 线，interval 取 1m/15m/1h/1d |
| GET | `/fapi/v1/ticker/24hr?symbol=` | 24h 行情 |
| GET | `/fapi/v1/ticker/bookTicker?symbol=` | 买一卖一 |
| GET | `/fapi/v1/depth?symbol=&limit=` | 盘口深度（limit 上限 1000，200 会报错） |
| GET | `/fapi/v1/premiumIndex?symbol=` | 标记价 / 指数价 / **当前资金费率** / 下次结算时间 |
| GET | `/fapi/v1/fundingRate?symbol=&limit=` | 历史资金费率 |
| GET | `/futures/data/openInterestHist?symbol=&period=15m&limit=` | 持仓量历史（**看币本位，不要看 U 本位**） |
| GET | `/futures/data/globalLongShortAccountRatio` | 全体账户多空比 |
| GET | `/futures/data/topLongShortPositionRatio` | 大户持仓多空比 |

## 私有 — 普通合约 fapi

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/fapi/v2/account` | 账户：canTrade、余额、可用 |
| GET | `/fapi/v2/positionRisk` | 持仓，可带 `symbol` |
| GET | `/fapi/v1/positionSide/dual` | 是否双向持仓 |
| POST | `/fapi/v1/positionSide/dual?dualSidePosition=true` | 切换持仓模式 |
| POST | `/fapi/v1/leverage?symbol=&leverage=` | 改杠杆 |
| POST | `/fapi/v1/order` | **仅 LIMIT / MARKET** |
| GET | `/fapi/v1/openOrders` | 普通挂单 |
| DELETE | `/fapi/v1/order?symbol=&orderId=` | 撤单 |
| POST | `/fapi/v1/algoOrder` | **条件单**（STOP / TP / TRAILING） |
| GET | `/fapi/v1/openAlgoOrders` | 条件单挂单 |
| DELETE | `/fapi/v1/algoOrder?symbol=&algoId=` | 撤条件单 |
| GET | `/fapi/v1/userTrades` | 成交明细 |

## 私有 — 统一账户 papi

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/papi/v1/balance` | 余额（含 `umWalletBalance` = U 本位钱包） |
| GET | `/papi/v1/um/positionRisk` | U 本位持仓 |
| POST | `/papi/v1/um/order` | 下单，**仅 LIMIT / MARKET** |
| GET | `/papi/v1/um/openOrders` | 挂单 |
| DELETE | `/papi/v1/um/order` | 撤单 |
| — | 条件单 | **不支持** |

## 判断该用哪个

```bash
curl -s "https://fapi.binance.com/fapi/v2/account?$Q&signature=$SIG" -H "X-MBX-APIKEY: $K"
# 200 → 普通合约
# {"code":-2015} → 试 papi
curl -s "https://papi.binance.com/papi/v1/balance?$Q&signature=$SIG" -H "X-MBX-APIKEY: $K"
# 有数组 → 统一账户
```
