---
name: binance-futures-api
description: 用 HTTP 接口操作币安 USDⓈ-M 合约（下单、平仓、止盈止损、查持仓、查资金费率、限频/权重、订单过滤器预检）。当用户要给币安写脚本、调试签名报错（-1022 / -2015 / -4120 / -1116 / -4061）、把交易搬家到命令行、或者问"为什么我的 API 挂不上单"、国内直连超时/被墙（本 skill 内置域前置方案）时使用。
---

# 币安 USDⓈ-M 合约 API

> **给 agent 读的**。人看的版本在同目录 `README.md`。
> 环境要求：Python 3.8+，只用标准库，无第三方依赖。
> 全文按"你会怎么失败"组织，不按接口分类组织。

## 何时用我 / 何时别用我

**用我**：需要读或改币安 U 本位合约的真实持仓、下单、挂止盈止损、查费率/盘口；或者撞到币安报错码需要定位。

**别用我**：
- 用户在问行情判断、该不该买 → 这不是 API 问题，别拿工具冒充判断
- 需要现货、币本位、其他交易所 → 这里没有，直说没有
- 需要高频（毫秒级）→ 免 VPN 通道是运营商缝隙，1 分钟一次没问题，高频请走代理 + WebSocket

## 自检三步（每次会话开始，按顺序跑，任何一步失败后面全错）

```bash
S=scripts/bx.py
python3 $S time    # 时钟偏移 >5s 会标红，签名必失败
python3 $S acct    # 账户模式（fapi 还是 papi）
python3 $S dual    # 单向还是双向持仓 —— 双向模式下所有单必须带 positionSide
```

## 铁律（每条对应一次真实损失）

1. **查不到 ≠ 没有。** 接口超时时输出「保护未知」，永远不要输出「保护无」。
2. **成交以 `pos` 为准。** 市价单的 `executedQty` 会滞后为 0，别信它。
3. **重试必须复用 `clientOrderId`。** 换 id 重发就是双倍仓位。
4. **发单前先本地校验**：stepSize / tickSize / minNotional / PERCENT_PRICE 区间。等交易所报错是最慢的路。
5. **不确定就只读。** 下单是不可撤销的资金动作，读接口最多浪费一次请求。



> 端点行为实测于 2026-12-03。币安合约 API 变更频繁（条件单在 2025-12 刚整体迁过一轮），
> 使用前先跑 `bx.py time` 和 `bx.py acct` 自检；报错码对不上时以官方文档为准。

## 先看这条：直连超时 ≠ 死路

国内直连 `fapi.binance.com` 会 12 秒超时，**先别上代理**。实测（2026-12）封的是 TLS SNI 里的
`binance` 字样，不是 IP：同一 CloudFront IP，SNI 换 `aws.amazon.com` 返回 200，换 `fapi.binance.com`
0.2 秒被 RST。所以走域前置即可，`bx.py` 已内置：

```bash
export BINANCE_FRONT=1      # 强制走域前置，省掉 12 秒直连超时
python3 scripts/bx.py pos
```

三步判别法（DNS 污染 / 封 IP / 只封 SNI）、DoH 配置、失效后的回落方案，见
`references/china-access.md`。**绝不能用公开 CORS 代理**，它们能看到 API Key。

## 能力边界

只有币安 U 本位合约；没有现货、币本位、回测、多交易所。与同类项目的对比见 `README.md`。

## 开工前必须确认的三件事

按顺序跑，任何一步失败都会让后面全部报错：

1. **账户模式**——`acct` 成功 = 普通合约（fapi）；报 `-2015` 但 `papi` 能读 = 统一账户。
2. **持仓模式**——`dual`。双向模式（hedge）下所有订单**必须**带 `positionSide=LONG|SHORT`，缺了报 `-4061`。
3. **交易对精度**——`GET /fapi/v1/exchangeInfo` 里的 `LOT_SIZE.stepSize`（数量步长）和 `MIN_NOTIONAL.notional`（通常 5 USDT）。数量不是步长整数倍会被拒。

## 六个会浪费一小时的坑

### 1. 条件单不在 `/fapi/v1/order` 了

2025-12-09 起，`STOP / STOP_MARKET / TAKE_PROFIT / TAKE_PROFIT_MARKET / TRAILING_STOP_MARKET` 全部迁到：

```
POST /fapi/v1/algoOrder
```

老代码会收到 `-4120 Order type not supported for this endpoint`。三个必改参数：

| 旧 | 新 |
|---|---|
| `stopPrice` | `triggerPrice` |
| — | `algoType=CONDITIONAL`（必填） |
| 返回值 `orderId` | 返回值 `algoId` |

查挂单 `GET /fapi/v1/openAlgoOrders`，撤单 `DELETE /fapi/v1/algoOrder`。

### 2. 统一账户（papi）没有条件单

`POST /papi/v1/um/order` 传任何条件单类型都返回 `-1116 Invalid orderType`，换 key 也没用——是通道不支持。要么用 App 手挂，要么把账户切回普通 U 本位合约。

### 3. 签名不是"格式对就行"，是"逐字节一致"

```
query = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
signature = HMAC_SHA256(secret, query).hexdigest()
url = f"{base}{path}?{query}&signature={signature}"
```

发出去的串必须和签名用的串**完全相同**。最常见的两个错：

- **排序漏了**：`symbol=...&recvWindow=...` 这种手写顺序必挂，必须 `sorted()`（ASCII 升序）。
- **参数写了两遍**：比如 `?symbol=X&recvWindow=5000&symbol=X&timestamp=...`，字符串对不上，报 `-1022`。

`timestamp` 必须是毫秒，与服务器差异 >5s 也会 `-1022`。先跑 `bx.py time` 看 offset。

### 4. 下单返回的 `executedQty` 不可信

IOC / MARKET 单常常返回 `executedQty: "0"`、`status: "NEW"`，但仓已经开了。**判断成交永远回查持仓**：

```
GET /fapi/v2/positionRisk?symbol={SYMBOL}
```

### 5. `closePosition=true` 的使用边界

用于 `STOP_MARKET / TAKE_PROFIT_MARKET` 时：

- 触发即平掉该方向**全部**仓位
- **不能**同时传 `quantity`，**不能**同时传 `reduceOnly`
- 双向模式下：平多要 `side=SELL + positionSide=LONG`；平空要 `side=BUY + positionSide=SHORT`

### 6. `-2015` 有四种含义

`Invalid API-key, IP, or permissions` 不等于 key 错了。排查顺序：

1. key/secret **搞反了**（把 secret 当 key 用）——先互换试一次，成本极低
2. 开了 IP 白名单，出口 IP 不在名单里（错误信息里会带 `request ip: x.x.x.x`）
3. 没勾对应权限（普通合约 / 统一账户是两套权限）
4. key 已被删

## 推荐工作流

```
1. bx.py time          → 时间差 < 5000ms，否则后面全白搭
2. bx.py acct          → 确认 fapi 可用 + canTrade=true
3. bx.py dual          → 记住是不是双向模式
4. GET exchangeInfo    → 拿到该 symbol 的 stepSize / minNotional
5. 下单 → 立刻 bx.py pos 回查
6. 挂条件单 → bx.py algoorders 确认 algoStatus=NEW
```

## 报错速查

详情见 [错误码与排查](references/errors.md)，端点清单见 [端点表](references/endpoints.md)，条件单细节见 [条件单](references/conditional-orders.md)。

| 码 | 含义 | 先查 |
|---|---|---|
| `-1022` | 签名不对 | 参数排序 / 重复参数 / 时间戳 |
| `-2015` | key / IP / 权限 | key 与 secret 是否互换、白名单 |
| `-4120` | 该端点不支持此订单类型 | 条件单要用 `/fapi/v1/algoOrder` |
| `-1116` | 订单类型非法 | 是不是在 papi 上挂条件单 |
| `-4061` | 缺 positionSide | 双向持仓模式 |
| `-4164` | 名义价值太小 | 通常 < 5 USDT |
| `-2021` | 会立即触发 | 止损价方向反了 |

## 安全底线

- 密钥只从环境变量读，**不接受**用户粘贴在对话里；一旦贴过就建议作废重建。
- API key 关掉提现权限；不需要提现的一律不勾。
- 先用 `testnet.binancefuture.com`（GitHub 登录，独立密钥）验证逻辑。
- 下单前把「数量、方向、positionSide、触发价」四项打印出来给用户确认一次。
