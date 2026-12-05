#!/usr/bin/env python3
"""
bx.py — 币安 USDⓈ-M 合约最小可用命令行（仅标准库）

凭据从环境变量读取，绝不写进命令行参数（避免进 shell 历史）：
    export BINANCE_KEY=...          # 主网
    export BINANCE_SECRET=...
    export BINANCE_KEY_T=...        # 测试网（缺省回落到主网变量）
    export BINANCE_SECRET_T=...

网络切换（放在子命令之前）：
    python3 bx.py --net testnet price BTCUSDT

子命令：
    time                                    服务器时间与本地偏移
    dual                                    是否双向持仓模式
    price   SYMBOL                          盘口买卖价
    filters SYMBOL                          下单规则（步长/最小名义）
    acct    [--ns fapi|papi]                账户概览 / 余额
    pos     [SYMBOL] [--ns fapi|papi]       持仓
    order   SYMBOL SIDE QTY [--type LIMIT|MARKET] [--price P] [--tif IOC|GTC]
            [--ps LONG|SHORT|BOTH] [--notional U] [--ns fapi|papi]
    algo    SYMBOL SIDE TYPE TRIGGER [--ps LONG|SHORT] [--close] [--qty Q]
            [--wt MARK_PRICE|CONTRACT_PRICE]
    orders  [--ns fapi|papi]                普通挂单
    algoorders                              条件单挂单（Algo）
    cancel  SYMBOL ORDERID [--ns fapi|papi]
    cancelalgo SYMBOL ALGOID
    weight                                  本分钟已用权重/限频余量
    bracket  SYMBOL SIDE --notional U ...   开仓 + 同时挂止盈止损（OCO）
    flatten  SYMBOL                         市价平掉该交易对全部持仓
    trades   SYMBOL [--limit N] [--csv F]   成交明细 / 导出 CSV

自动处理：
    * 参数 ASCII 升序 + 签名，重试时自动刷新 timestamp
    * -1003/-1007 等瞬时错误指数退避重试
    * 每个订单带 newClientOrderId/clientAlgoId；超时重发不会开出第二仓
      （重复时返回 -4116，脚本改为回查原单并返回）
    * 下单前按 exchangeInfo 的 stepSize / minNotional 校数量，提前拦住 -4164

退出码：0 成功；1 交易所返回错误；2 用法/环境错误。
"""
import argparse
import hashlib
import hmac
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

# ---- 中国大陆免 VPN 通道（域前置 / SNI 伪装）----
# 实测结论（2026-12，重庆移动）：DPI 封的是 TLS 握手里的 SNI 字符串 "binance"，不是 IP。
#   同一 IP 18.173.166.124，SNI=aws.amazon.com → 200；SNI=fapi.binance.com → 0.2s RST。
# 做法：连接用 CloudFront 分配域名（*.cloudfront.net，不含 binance），
#      Host 头写 fapi.binance.com —— Host 在 TLS 内层，DPI 读不到。
# DNS 同时被污染（系统 DNS 只回假 IPv6），改用 NextDNS DoH 拿真实 CNAME。
# 开关：BINANCE_FRONT=auto（默认，直连失败自动切）| 1（强制）| 0（关闭）
DOH = os.environ.get("BINANCE_DOH", "https://45.90.28.0/dns-query")
FRONT_MODE = os.environ.get("BINANCE_FRONT", "auto")
_FRONT = {}
_DIRECT_FAILED = set()   # 直连失败的 namespace，切域前置

def _doh_cname(name):
    """问 NextDNS 要真实 CNAME（系统 DNS 已被污染）。失败返回 None。"""
    try:
        import ssl as _ssl
        req = urllib.request.Request(f"{DOH}?name={name}&type=A",
                                     headers={"accept": "application/dns-json"})
        ctx = _ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = _ssl.CERT_NONE
        d = json.loads(urllib.request.urlopen(req, timeout=8, context=ctx).read().decode())
        for a in d.get("Answer", []):
            if a.get("type") == 5:
                return a["data"].rstrip(".")
    except Exception:
        return None
    return None

def front_host(real_host):
    """真实域名 → 可直连的 CloudFront 域名（没有则原样返回）"""
    if real_host in _FRONT:
        return _FRONT[real_host]
    cf = None
    if FRONT_MODE != "0":
        c = _doh_cname(real_host)
        if c and c.endswith("cloudfront.net"):
            cf = c
    _FRONT[real_host] = cf or real_host
    return _FRONT[real_host]

BASES = {
    "main": {
        "fapi": "https://fapi.binance.com",
        "papi": "https://papi.binance.com",
    },
    "testnet": {
        # 测试网只有 U 本位合约，没有统一账户
        "fapi": "https://testnet.binancefuture.com",
        "papi": "https://testnet.binancefuture.com",
    },
}

RETRYABLE = {-1001, -1003, -1006, -1007, -1015, 429, 500, 502, 503, 504}

NET = "main"
_FILTERS = {}
_LAST_HEADERS = {}          # 最近一次响应的限频头（X-MBX-USED-WEIGHT-1M 等）


def set_net(name):
    global NET
    NET = name


def _creds():
    if NET == "testnet":
        key = os.environ.get("BINANCE_KEY_T") or os.environ.get("BINANCE_KEY")
        sec = os.environ.get("BINANCE_SECRET_T") or os.environ.get("BINANCE_SECRET")
    else:
        key = os.environ.get("BINANCE_KEY")
        sec = os.environ.get("BINANCE_SECRET")
    if not key or not sec:
        sys.exit(f"缺少 {NET} 网络的 API 凭据环境变量")
    return key, sec


def _sign(query, secret):
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


def _call_once(method, ns, path, params, signed):
    p = dict(params)                      # 不污染调用方，重试时能干净重签
    headers = {}
    if signed:
        key, sec = _creds()
        p["timestamp"] = int(time.time() * 1000)
        p.setdefault("recvWindow", 5000)
        # 签名串必须与最终发送串逐字节一致：统一用 sorted + urlencode
        query = urllib.parse.urlencode(sorted(p.items()))
        query += "&signature=" + _sign(query, sec)
        headers["X-MBX-APIKEY"] = key
    else:
        query = urllib.parse.urlencode(sorted(p.items()))

    base = BASES[NET][ns]
    real = urllib.parse.urlparse(base).hostname or ""
    tail = path + (("?" + query) if query else "")
    req = urllib.request.Request(base + tail, method=method, headers=headers)
    # 中国大陆：直连失败后自动改走域前置（SNI 用 cloudfront，Host 写真实域名）
    if NET == "main" and (FRONT_MODE == "1" or ns in _DIRECT_FAILED):
        cf = front_host(real)
        if cf != real:
            req = urllib.request.Request("https://" + cf + tail, method=method, headers=headers)
            req.add_header("Host", real)
    with urllib.request.urlopen(req, timeout=20) as r:
        global _LAST_HEADERS
        _LAST_HEADERS = {
            "weight_1m": r.headers.get("X-MBX-USED-WEIGHT-1M"),
            "order_10s": r.headers.get("X-MBX-ORDER-COUNT-10S"),
            "retry_after": r.headers.get("Retry-After"),
        }
        return json.loads(r.read().decode())


def call(method, ns, path, params=None, signed=True, retries=3):
    """带退避重试。网络异常与瞬时错误码都会重试；签名每次重新生成。"""
    params = dict(params or {})
    last = None
    for attempt in range(retries + 1):
        try:
            res = _call_once(method, ns, path, params, signed)
            if isinstance(res, dict) and res.get("code") in RETRYABLE and attempt < retries:
                last = res
                time.sleep(0.5 * 2 ** attempt)
                continue
            return res
        except urllib.error.HTTPError as e:
            body = e.read().decode()
            try:
                res = json.loads(body)
            except json.JSONDecodeError:
                res = {"code": e.code, "msg": body[:300]}
            if res.get("code") in RETRYABLE and attempt < retries:
                last = res
                time.sleep(0.5 * 2 ** attempt)
                continue
            return res
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = {"code": -1, "msg": f"network: {e}"}
            # 自动模式：第一次网络失败就切域前置，不消耗重试次数
            if FRONT_MODE == "auto" and ns not in _DIRECT_FAILED and NET == "main":
                _DIRECT_FAILED.add(ns)
                continue
            if attempt < retries:
                time.sleep(0.5 * 2 ** attempt)
                continue
            return last
    return last or {"code": -1, "msg": "unknown"}


def die_if_error(res):
    if isinstance(res, dict) and "code" in res and res["code"] != 200:
        print(json.dumps(res, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)


def pretty(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cid(prefix="bx"):
    """幂等键：重试时复用同一个，交易所据此拒绝重复下单。"""
    return prefix + uuid.uuid4().hex[:20]


# ---------------------------------------------------------------- 交易规则

def filters(symbol):
    if symbol in _FILTERS:
        return _FILTERS[symbol]
    info = call("GET", "fapi", "/fapi/v1/exchangeInfo", signed=False)
    for s in info.get("symbols", []):
        if s["symbol"] == symbol:
            f = {"qtyPrecision": s["quantityPrecision"], "pricePrecision": s["pricePrecision"]}
            for flt in s["filters"]:
                if flt["filterType"] == "LOT_SIZE":
                    f["stepSize"] = flt["stepSize"]
                    f["minQty"] = flt["minQty"]
                elif flt["filterType"] == "PRICE_FILTER":
                    f["tickSize"] = flt["tickSize"]
                elif flt["filterType"] == "MIN_NOTIONAL":
                    f["minNotional"] = flt["notional"]
                elif flt["filterType"] == "PERCENT_PRICE":
                    f["pctUp"] = flt.get("multiplierUp")
                    f["pctDown"] = flt.get("multiplierDown")
            _FILTERS[symbol] = f
            return f
    sys.exit(f"exchangeInfo 里没有 {symbol}")


def _floor_step(value, step):
    v = float(value)
    s = float(step)
    if s <= 0:
        return v
    return math.floor(v / s + 1e-9) * s


def _fmt(value, step):
    dec = len(step.split(".")[1]) if "." in step else 0
    return f"{value:.{dec}f}"


def prepare(symbol, qty=None, price=None, notional=None):
    """按交易规则修正数量/价格，并做前置校验。"""
    f = filters(symbol)
    if notional and not qty:
        ref = float(price) if price else float(
            call("GET", "fapi", "/fapi/v1/ticker/bookTicker",
                 {"symbol": symbol}, signed=False)["askPrice"])
        step = float(f["stepSize"])
        # 按金额下单向上取整：向下取整会掉到 5U 门槛以下（6U/12.4 会被截成 0.4 枚）
        qty = _fmt(math.ceil(float(notional) / ref / step - 1e-9) * step, f["stepSize"])
    if qty is not None:
        if notional:
            pass                                  # 已在上面格式化
        else:
            qty = _fmt(_floor_step(qty, f["stepSize"]), f["stepSize"])
        if float(qty) < float(f["minQty"]):
            sys.exit(f"数量 {qty} 小于最小下单量 {f['minQty']}")
    if price is not None:
        price = _fmt(_floor_step(price, f["tickSize"]), f["tickSize"])
    # 名义价值校验只对 LIMIT 与显式 --notional 有意义
    return qty, price, f


def check_notional(symbol, qty, price=None):
    f = filters(symbol)
    ref = float(price) if price else float(
        call("GET", "fapi", "/fapi/v1/ticker/bookTicker",
             {"symbol": symbol}, signed=False)["askPrice"])
    mv = float(qty) * ref
    if mv < float(f.get("minNotional", 5)):
        sys.exit(f"名义价值 {mv:.2f}U < 交易所最小值 {f.get('minNotional')}U")


def check_percent(symbol, side, price):
    """限价单离标记价太远会被拒（-4131）。远价目标（止盈/抄底）必须用条件单。"""
    f = filters(symbol)
    up, down = f.get("pctUp"), f.get("pctDown")
    if not up or not down:
        return
    mark = float(call("GET", "fapi", "/fapi/v1/premiumIndex",
                      {"symbol": symbol}, signed=False)["markPrice"])
    px = float(price)
    lo, hi = mark * float(down), mark * float(up)
    bad = (side.upper() == "BUY" and px > hi) or (side.upper() == "SELL" and px < lo)
    if bad:
        sys.exit(f"限价 {px} 超出 PERCENT_PRICE 区间 [{lo:.6g}, {hi:.6g}]（标记价 {mark}）。\n"
                 f"规则是单向的：BUY 不能高于 标记×{up}，SELL 不能低于 标记×{down}。交易所会回 -4131。\n"
                 f"要挂区间外：用条件单（只校验触发价）——\n"
                 f"  algo {symbol} {side.upper()} STOP_MARKET <触发价>        # 突破/止损\n"
                 f"  algo {symbol} {side.upper()} TAKE_PROFIT_MARKET <触发价> --close")


def rate_guard(limit=1000):
    """看一眼本分钟已用权重，接近上限就提醒。"""
    call("GET", "fapi", "/fapi/v1/time", signed=False)
    w = _LAST_HEADERS.get("weight_1m")
    try:
        used = int(w)
    except (TypeError, ValueError):
        return
    if used > limit * 0.8:
        print(f"⚠ 本分钟已用权重 {used}/{limit}，放慢请求", file=sys.stderr)


# ---------------------------------------------------------------- 子命令

def cmd_time(a):
    t = call("GET", "fapi", "/fapi/v1/time", signed=False)["serverTime"]
    off = int(time.time() * 1000) - t
    flag = "" if abs(off) < 5000 else "   ⚠ 超过 5s，签名会失败"
    print(f"net={NET}  serverTime={t}  offset={off}ms{flag}")


def cmd_dual(a):
    res = call("GET", "fapi", "/fapi/v1/positionSide/dual", {})
    die_if_error(res)
    print("双向(对冲)持仓模式" if res.get("dualSidePosition") else "单向持仓模式")


def cmd_price(a):
    b = call("GET", "fapi", "/fapi/v1/ticker/bookTicker",
             {"symbol": a.symbol}, signed=False)
    print(f"{a.symbol}  bid={b['bidPrice']}  ask={b['askPrice']}")


def cmd_filters(a):
    f = filters(a.symbol)
    pretty(f)
    print(f"最小名义价值约 {float(f.get('minNotional', 5))}U", file=sys.stderr)


def cmd_weight(a):
    call("GET", "fapi", "/fapi/v1/time", signed=False)
    h = dict(_LAST_HEADERS)
    print(f"net={NET}  本分钟已用权重 {h.get('weight_1m')}  "
          f"10 秒订单数 {h.get('order_10s')}")
    print("上限参考：/fapi 1200/分钟（按 IP）；持续超限会 429，再超会 418 封 IP 2 分钟到 3 天。")


def cmd_acct(a):
    if a.ns == "papi":
        res = call("GET", "papi", "/papi/v1/balance")
        die_if_error(res)
        for r in res:
            if float(r.get("totalWalletBalance", 0)) or float(r.get("umWalletBalance", 0)):
                print(f"{r['asset']}: 总 {r['totalWalletBalance']} | U本位 {r['umWalletBalance']}"
                      f" | 未实现 {r['umUnrealizedPNL']}")
        return
    d = call("GET", "fapi", "/fapi/v2/account")
    die_if_error(d)
    print(f"canTrade={d['canTrade']} canWithdraw={d['canWithdraw']}")
    print(f"钱包余额 {d['totalWalletBalance']} | 未实现 {d['totalUnrealizedProfit']}"
          f" | 维持保证金 {d['totalMaintMargin']}")
    print(f"可用 {d['availableBalance']}")


def cmd_pos(a):
    path = "/papi/v1/um/positionRisk" if a.ns == "papi" else "/fapi/v2/positionRisk"
    res = call("GET", a.ns, path, {"symbol": a.symbol} if a.symbol else {})
    die_if_error(res)
    rows = [r for r in res if float(r.get("positionAmt", 0)) != 0]
    if not rows:
        print("无持仓")
        return
    for r in rows:
        print(f"{r['symbol']:14} {r.get('positionSide','?'):5} 量 {r['positionAmt']:>12}"
              f" 开仓 {float(r['entryPrice']):.6f} 标记 {float(r['markPrice']):.6f}"
              f" 盈亏 {float(r['unRealizedProfit']):+8.2f}U 杠杆 {r['leverage']}x"
              f" 强平 {r['liquidationPrice']}")


def cmd_order(a):
    typ = a.type.upper()
    qty, price, _ = prepare(a.symbol, a.qty, a.price if typ == "LIMIT" else None, a.notional)
    check_notional(a.symbol, qty, price if typ == "LIMIT" else None)
    p = {
        "symbol": a.symbol,
        "side": a.side.upper(),
        "type": typ,
        "quantity": qty,
        "newClientOrderId": cid(),
    }
    if a.ps:
        p["positionSide"] = a.ps.upper()
    if typ == "LIMIT":
        if not price:
            sys.exit("LIMIT 必须给 --price")
        p["price"] = price
        p["timeInForce"] = a.tif.upper()
        if a.ns == "fapi":
            check_percent(a.symbol, a.side, price)

    path = "/papi/v1/um/order" if a.ns == "papi" else "/fapi/v1/order"
    res = call("POST", a.ns, path, p)
    if res.get("code") == -4116:                     # 重复 clientOrderId：上一次其实成功了
        print("重复订单号，回查原单…", file=sys.stderr)
        res = call("GET", a.ns,
                   "/papi/v1/um/order" if a.ns == "papi" else "/fapi/v1/order",
                   {"symbol": a.symbol, "origClientOrderId": p["newClientOrderId"]})
    die_if_error(res)
    pretty(res)
    print("\n成交与否以 pos 为准：IOC/MARKET 的 executedQty 会滞后为 0。", file=sys.stderr)


def cmd_algo(a):
    if a.ns == "papi":
        sys.exit("统一账户(papi)不支持条件单（-1116）；改用普通合约账户或 App 手挂。")
    price = None
    qty = None
    if not a.close:
        if not a.qty:
            sys.exit("不下 closePosition 就必须给 --qty")
        qty, _, _ = prepare(a.symbol, a.qty, None)
    trigger = _fmt(_floor_step(a.trigger, filters(a.symbol)["tickSize"]),
                   filters(a.symbol)["tickSize"])
    p = {
        "algoType": "CONDITIONAL",
        "symbol": a.symbol,
        "side": a.side.upper(),
        "type": a.type.upper(),
        "triggerPrice": trigger,
        "workingType": a.wt,
        "clientAlgoId": cid("ba"),
    }
    if a.ps:
        p["positionSide"] = a.ps.upper()
    if a.close:
        p["closePosition"] = "true"      # 触发即全平；不能与 quantity / reduceOnly 同传
    else:
        p["quantity"] = qty
    res = call("POST", "fapi", "/fapi/v1/algoOrder", p)
    die_if_error(res)
    pretty(res)


def cmd_orders(a):
    path = "/papi/v1/um/openOrders" if a.ns == "papi" else "/fapi/v1/openOrders"
    res = call("GET", a.ns, path, {})
    die_if_error(res)
    if not res:
        print("（无挂单）")
        return
    for o in res:
        print(f"{o['symbol']:14} {o['type']:20} {o['side']:4} {o.get('positionSide',''):5}"
              f" 价 {o.get('price')} 量 {o.get('origQty')} 已成交 {o.get('executedQty')}")


def cmd_algoorders(a):
    res = call("GET", "fapi", "/fapi/v1/openAlgoOrders", {})
    die_if_error(res)
    if not res:
        print("（无条件单挂单）")
        return
    for o in res:
        print(f"algoId={o['algoId']} {o['symbol']:14} {o['orderType']:20}"
              f" 触发 {o['triggerPrice']} 状态 {o['algoStatus']}"
              f" closePosition={o.get('closePosition')}")


def cmd_cancel(a):
    path = "/papi/v1/um/order" if a.ns == "papi" else "/fapi/v1/order"
    res = call("DELETE", a.ns, path, {"symbol": a.symbol, "orderId": a.order_id})
    die_if_error(res)
    pretty(res)


def cmd_cancelalgo(a):
    res = call("DELETE", "fapi", "/fapi/v1/algoOrder",
               {"symbol": a.symbol, "algoId": a.algo_id})
    die_if_error(res)
    pretty(res)


def cmd_bracket(a):
    """开仓 + 同时挂止盈止损。两张都是 closePosition，互为 OCO（交易所自动清另一张）。"""
    side = a.side.upper()
    dual = call("GET", "fapi", "/fapi/v1/positionSide/dual", {})
    die_if_error(dual)
    hedge = bool(dual.get("dualSidePosition", False))
    if a.ps:
        ps = a.ps.upper()
    else:
        ps = ("LONG" if side == "BUY" else "SHORT") if hedge else "BOTH"
    book = call("GET", "fapi", "/fapi/v1/ticker/bookTicker", {"symbol": a.symbol}, signed=False)
    ask, bid = float(book["askPrice"]), float(book["bidPrice"])
    qty, _, f = prepare(a.symbol, None, None, a.notional)
    check_notional(a.symbol, qty, f"{ask:.{f['pricePrecision']}f}")

    px = ask * 1.01 if side == "BUY" else bid * 0.99
    op = {
        "symbol": a.symbol, "side": side, "type": "LIMIT", "quantity": qty,
        "price": _fmt(_floor_step(px, f["tickSize"]), f["tickSize"]),
        "timeInForce": "IOC", "positionSide": ps, "newClientOrderId": cid(),
    }
    call("POST", "fapi", "/fapi/v1/order", op)
    time.sleep(1.5)

    rows = [p for p in call("GET", "fapi", "/fapi/v2/positionRisk", {"symbol": a.symbol})
            if float(p["positionAmt"]) != 0 and p.get("positionSide") == ps]
    if not rows:
        sys.exit("开仓未成交，未挂保护单")
    entry = float(rows[0]["entryPrice"])
    signed = 1 if side == "BUY" else -1
    sl_px = entry * (1 - signed * a.sl / 100)
    tp_px = entry * (1 + signed * a.tp / 100)
    exit_side = "SELL" if side == "BUY" else "BUY"

    ids = {}
    for tag, typ, trigger in (("止损", "STOP_MARKET", sl_px), ("止盈", "TAKE_PROFIT_MARKET", tp_px)):
        p = {
            "algoType": "CONDITIONAL", "symbol": a.symbol, "side": exit_side,
            "positionSide": ps, "type": typ,
            "triggerPrice": _fmt(_floor_step(trigger, f["tickSize"]), f["tickSize"]),
            "closePosition": "true", "workingType": a.wt, "clientAlgoId": cid("ba"),
        }
        r = call("POST", "fapi", "/fapi/v1/algoOrder", p)
        if r.get("code"):
            print(f"{tag}挂单失败 {r}", file=sys.stderr)
        else:
            ids[tag] = r["algoId"]

    risk = abs(entry - float(_floor_step(sl_px, f["tickSize"]))) * float(qty)
    reward = abs(float(_floor_step(tp_px, f["tickSize"])) - entry) * float(qty)
    print(f"{a.symbol} {ps} {qty} @ {entry}")
    print(f"止损 {ids.get('止损')} @ {_fmt(_floor_step(sl_px, f['tickSize']), f['tickSize'])}"
          f"  (风险 {risk:.2f}U)")
    print(f"止盈 {ids.get('止盈')} @ {_fmt(_floor_step(tp_px, f['tickSize']), f['tickSize'])}"
          f"  (目标 {reward:.2f}U)")
    print(f"盈亏比 {reward / risk:.2f}" if risk else "")


def cmd_flatten(a):
    rows = [p for p in call("GET", "fapi", "/fapi/v2/positionRisk", {"symbol": a.symbol})
            if float(p["positionAmt"]) != 0]
    if not rows:
        print("无持仓")
        return
    for p in rows:
        amt = float(p["positionAmt"])
        r = call("POST", "fapi", "/fapi/v1/order", {
            "symbol": a.symbol,
            "side": "SELL" if amt > 0 else "BUY",
            "type": "MARKET", "quantity": f"{abs(amt):g}",
            "positionSide": p["positionSide"], "newClientOrderId": cid(),
        })
        die_if_error(r)
        print(f"平掉 {a.symbol} {p['positionSide']} {amt} → orderId {r.get('orderId')}")


def cmd_trades(a):
    res = call("GET", "fapi", "/fapi/v1/userTrades",
               {"symbol": a.symbol, "limit": a.limit})
    die_if_error(res)
    if not res:
        print("（无成交）")
        return
    rows = [["time_utc", "side", "qty", "price", "realizedPnl", "commission"]]
    for t in res:
        rows.append([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t["time"] / 1000)),
                     t["side"], t["qty"], t["price"], t["realizedPnl"], t["commission"]])
    if a.csv:
        import csv
        with open(a.csv, "w", newline="") as fh:
            csv.writer(fh).writerows(rows)
        total = sum(float(r[4]) for r in rows[1:])
        print(f"已导出 {len(rows)-1} 条 → {a.csv}  累计已实现 {total:+.4f}U")
        return
    for r in rows[1:]:
        print(f"{r[0]} {r[1]:4} {r[2]:>8} @ {r[3]:>10}  盈亏 {float(r[4]):+8.4f}U  费 {r[5]}")


# ---------------------------------------------------------------- CLI

def main():
    ap = argparse.ArgumentParser(description="Binance USDⓈ-M futures minimal CLI")
    ap.add_argument("--net", default=os.environ.get("BINANCE_NET", "main"),
                    choices=["main", "testnet"], help="主网/测试网")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("time").set_defaults(fn=cmd_time)
    sub.add_parser("dual").set_defaults(fn=cmd_dual)
    sub.add_parser("algoorders").set_defaults(fn=cmd_algoorders)

    p = sub.add_parser("price"); p.add_argument("symbol"); p.set_defaults(fn=cmd_price)
    p = sub.add_parser("filters"); p.add_argument("symbol"); p.set_defaults(fn=cmd_filters)

    p = sub.add_parser("acct"); p.add_argument("--ns", default="fapi", choices=["fapi", "papi"])
    p.set_defaults(fn=cmd_acct)

    p = sub.add_parser("pos"); p.add_argument("symbol", nargs="?", default="")
    p.add_argument("--ns", default="fapi", choices=["fapi", "papi"]); p.set_defaults(fn=cmd_pos)

    p = sub.add_parser("order")
    p.add_argument("symbol"); p.add_argument("side"); p.add_argument("qty", nargs="?", default=None)
    p.add_argument("--type", default="LIMIT")
    p.add_argument("--price"); p.add_argument("--tif", default="GTC")
    p.add_argument("--ps", default="BOTH", help="LONG / SHORT / BOTH（双向模式必填）")
    p.add_argument("--notional", help="按 USDT 金额换算数量（与 qty 二选一）")
    p.add_argument("--ns", default="fapi", choices=["fapi", "papi"])
    p.set_defaults(fn=cmd_order)

    p = sub.add_parser("algo")
    p.add_argument("symbol"); p.add_argument("side"); p.add_argument("type"); p.add_argument("trigger")
    p.add_argument("--ps", default="")
    p.add_argument("--qty"); p.add_argument("--close", action="store_true")
    p.add_argument("--wt", default="MARK_PRICE", choices=["MARK_PRICE", "CONTRACT_PRICE"])
    p.add_argument("--ns", default="fapi", choices=["fapi", "papi"])
    p.set_defaults(fn=cmd_algo)

    p = sub.add_parser("weight", help="本分钟已用权重 / 限频余量")
    p.add_argument("--ns", default="fapi", choices=["fapi", "papi"]); p.set_defaults(fn=cmd_weight)

    p = sub.add_parser("orders")
    p.add_argument("--ns", default="fapi", choices=["fapi", "papi"]); p.set_defaults(fn=cmd_orders)

    p = sub.add_parser("cancel")
    p.add_argument("symbol"); p.add_argument("order_id")
    p.add_argument("--ns", default="fapi", choices=["fapi", "papi"]); p.set_defaults(fn=cmd_cancel)

    p = sub.add_parser("cancelalgo")
    p.add_argument("symbol"); p.add_argument("algo_id"); p.set_defaults(fn=cmd_cancelalgo)

    p = sub.add_parser("bracket", help="开仓并同时挂止盈止损（互为 OCO）")
    p.add_argument("symbol"); p.add_argument("side")
    p.add_argument("--notional", required=True, help="名义金额 USDT")
    p.add_argument("--sl", type=float, default=5, help="止损百分比，默认 5")
    p.add_argument("--tp", type=float, default=10, help="止盈百分比，默认 10")
    p.add_argument("--ps", default="")
    p.add_argument("--wt", default="MARK_PRICE", choices=["MARK_PRICE", "CONTRACT_PRICE"])
    p.set_defaults(fn=cmd_bracket)

    p = sub.add_parser("flatten"); p.add_argument("symbol"); p.set_defaults(fn=cmd_flatten)

    p = sub.add_parser("trades")
    p.add_argument("symbol"); p.add_argument("--limit", default=20); p.add_argument("--csv")
    p.set_defaults(fn=cmd_trades)

    a = ap.parse_args()
    set_net(a.net)
    a.fn(a)


if __name__ == "__main__":
    main()
