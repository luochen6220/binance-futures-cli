# 币安合约 API 错误码与排查

实测记录（2026-12，USDⓈ-M 合约）。只列真正会遇到的。

## -1022 Signature for this request is not valid

签名串和发送串不一致。按概率排查：

| 原因 | 现象 | 修法 |
|---|---|---|
| 参数没按 ASCII 升序 | 手写的 `symbol=...&side=...` | 用 `sorted(params.items())` 统一生成 |
| 同一参数出现两次 | URL 里 `symbol` 出现两遍 | 签名前先清空默认参数 |
| `timestamp` 不是毫秒 | 用了秒级时间戳 | `int(time.time()*1000)` |
| 本地时间漂移 > 5s | 隔一会儿就失败 | 先 GET `/fapi/v1/time`，加 `recvWindow=5000` |
| secret 抄错 | 一直 -1022，换端点也一样 | 重新复制；注意 `0/O`、`l/I/1` |
| 用了 GET 发下单 | POST 接口被当 GET 调 | 检查 method |

**注意**：`-1022` 说明 key 是存在的、签名校验走到了。如果 key 不存在会返回 `-2015`。用这个区别可以快速判断"是 key 错还是签名错"。

## -2015 Invalid API-key, IP, or permissions

四种可能，按顺序排除：

1. **key / secret 搞反**。先互换试一次，30 秒能排除。
2. **IP 白名单**。错误信息带 `request ip: 185.248.184.161` 就是这条。
3. **权限没勾**。「普通 U 本位合约」和「统一账户」是两套权限，勾了后者不代表前者可用。
4. **key 被删**。

## -4120 Order type not supported for this endpoint

条件单打到了 `/fapi/v1/order`。2025-12-09 起必须走：

```
POST /fapi/v1/algoOrder
```

同时 `stopPrice` → `triggerPrice`，并补 `algoType=CONDITIONAL`。

## -1116 Invalid orderType

在**统一账户** `POST /papi/v1/um/order` 上传条件单类型时的固定报错。papi 通道不支持条件委托，换 key 无效。

## -4061 Order's position side does not match user's setting

双向持仓模式（`dualSidePosition=true`）下缺 `positionSide`。补 `LONG` 或 `SHORT`。

## -2021 Order would immediately trigger

止损/止盈的触发价放错边了：

- `STOP_MARKET` 卖出（平多）：触发价必须 **低于** 现价
- `STOP_MARKET` 买入（平空）：触发价必须 **高于** 现价
- `TAKE_PROFIT_MARKET` 卖出（平多）：触发价必须 **高于** 现价

## -4164 Order's notional must be no smaller than 5

名义价值不足。数量 × 价格 < 5 USDT。注意数量还要满足 `stepSize`（EVAA 是 0.1）。

## -1102 Mandatory parameter 'symbol' was not sent

用 `orderId` 查单时也必须带 `symbol`。常见于"我只想查这一单"。

## -1106 Parameter 'reduceOnly' sent when not required

双向持仓模式（`dualSidePosition=true`）下**不需要也不该传** `reduceOnly`：方向已由
`positionSide` 决定，平仓要么反向 `side`（`SELL` 平 `LONG` / `BUY` 平 `SHORT`），
要么用 `closePosition=true` 的条件单。先 `bx.py dual` 确认模式，别凭直觉带参数。

## -4509 挂 closePosition 前没有对应持仓

`closePosition=true` 的条件单（止损/止盈）要求**该方向先有持仓**。空仓时挂会报 `-4509`。
顺序永远是「先开仓 → 再挂 closePosition 保护单」，别提前挂。

## -4130 同方向只能有一张 closePosition 单

同一 `positionSide` 下已有一张**未成交**的 `closePosition=true` 条件单时，再挂同向第二张
会被拒（`-4130`）。要「止损 + 止盈」两段保护，用一张 `STOP_MARKET` + 一张 `TAKE_PROFIT_MARKET`
（类型不同），它们互为 OCO，交易所自动清掉另一张；同类型挂两张才会撞 `-4130`。

## -4131 Order is outside the PERCENT_PRICE filter

限价单价格超出 `PERCENT_PRICE` 区间（默认 标记价 ×[0.85, 1.15]）。规则**单向**：
`BUY` 不能高于 标记×multiplierUp，`SELL` 不能低于 标记×multiplierDown。
区间外的单（远价止盈/突破买入）改用条件单 `algo`，它只校验 `triggerPrice`。
详见 `order-lifecycle.md` 第 2 节。

## 诊断顺序（30 秒版）

```
1. bx.py time          → offset 是否 < 5000ms
2. 把 key/secret 互换  → 排除搞反
3. bx.py acct          → -2015 还是正常
4. GET /fapi/v1/time 时间戳手拼一次 → 看是否 -1022
5. 看报错码落在上面哪一节
```
