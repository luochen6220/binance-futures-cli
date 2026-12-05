# 中国大陆访问币安 API（不挂 VPN）

> 实测于 2026-12-04，重庆移动 4G/校园网出口。结论：**能通，靠域前置**。
> 别信"国内必须全程 VPN"的说法，也别信各种"备用域名"清单——那些九成是仿冒站。

## 一、先搞清楚被封的是哪一层

按这个顺序测，三层里必然有答案：

```bash
# 1) DNS 层：系统解析给什么
getent hosts fapi.binance.com
#   被污染特征：只回 IPv6（2001::xxxx），或同一个假 IP 服务多个无关域名

# 2) 换个没被污染的解析器拿真实地址
curl -s -H 'accept: application/dns-json' "https://45.90.28.0/dns-query?name=fapi.binance.com&type=A"
#   NextDNS 实测可直连；Cloudflare/Google 的 DoH 在国内基本被墙

# 3) IP 层 vs SNI 层：**这一步决定方案**
curl -s -m 6 --resolve fapi.binance.com:443:<真实IP> https://fapi.binance.com/fapi/v1/time
curl -s -m 6 --connect-to aws.amazon.com:443:<真实IP>   https://aws.amazon.com/
```

**判别表：**

| 直连真实 IP（SNI=binance） | 同一 IP 换 SNI=aws.amazon.com | 结论 |
|---|---|---|
| RST / 超时 | 200 | **只封 SNI**，域前置可用 |
| RST / 超时 | 同样失败 | 封 IP，只能换出口或中转 |
| 200 | — | 只是 DNS 污染，写 hosts 即可 |

实测数据（2026-12-04）：

```
fapi.binance.com → d2ukl3c6tymv7q.cloudfront.net → 18.173.166.124
SNI=aws.amazon.com    @18.173.166.124 → HTTP 200   ✅
SNI=fapi.binance.com  @18.173.166.124 → 0.2s RST   ❌   ← 封的是 SNI 字符串
```

## 二、域前置的具体做法

连接用 CloudFront 分配域名（`*.cloudfront.net`，不含 binance 字样），
HTTP `Host` 头写 `fapi.binance.com`——Host 在 TLS 内层，DPI 读不到。

```bash
curl -H "Host: fapi.binance.com" \
  https://d2ukl3c6tymv7q.cloudfront.net/fapi/v1/ticker/price?symbol=EVAAUSDT
# → {"price":"2.624500","symbol":"EVAAUSDT",...}
```

**注意格式**：直接访问 `https://<cloudfront域名>/fapi/...` 会返回 502
（CloudFront 按 Host 找源站）。必须补 `Host` 头，是 `Host` 而不是 URL。

签名接口同样可用（`/fapi/v2/positionRisk`、`/fapi/v2/balance`、
`/fapi/v1/openAlgoOrders` 全部 200），签名仍在本地算，key 不经过任何第三方。

## 三、bx.py 里的实现

`scripts/bx.py` 内置了这条通道，环境变量控制：

```bash
export BINANCE_FRONT=auto   # 默认：先直连，网络失败自动切域前置
export BINANCE_FRONT=1      # 强制前置（国内建议，省掉 12s 直连超时）
export BINANCE_FRONT=0      # 关闭
export BINANCE_DOH=https://45.90.28.0/dns-query   # 换解析器
```

实现要点：
- `_doh_cname()` 问 DoH 要 CNAME，取 `*.cloudfront.net` 作为连接目标；
- `_call_once()` 在 `ns in _DIRECT_FAILED` 时改 URL 并补 `Host` 头；
- `call()` 遇到网络异常时自动加入 `_DIRECT_FAILED` 并立刻重试（不消耗重试次数）；
- CloudFront 分配域名会变，所以每次进程启动重新解析，不要写死。

## 四、坑与边界

- **时间戳**：域前置链路延迟 1.5~2s（首连 9s），本机时钟漂移会导致 `-1021`。
  先跑 `bx.py time` 看偏移，必要时把 `recvWindow` 提到 10000。
- **别高频刷**：SNI 白名单是运营商侧的临时缝隙，不是官方通道。
  1 分钟一次心跳没问题，别拿它跑毫秒级策略。
- **可能失效**：CloudFront 换分配域名、或白名单收紧都会断。
  代码里保留直连优先 + 失败回落，断了自己会切回直连（有 VPN 时直接通）。
- **仿冒域名黑名单**：`binance2.com`（返回中文 HTML 假站）、`binancezh.cc`、
  `bian.4url.cn`（只代理网页 /bapi，合约 404）。**这些上面绝不要输入 API Key。**
- **公开中转（corsproxy/corsfix/allorigins 等）不能用**：它们能看到
  `X-MBX-APIKEY` 请求头，等于交出账户。只能用自己的机器做中转。

## 五、兜底：读不到币安时的价格源

Gate 的公开接口国内可直连，且有 EVAAUSDT 合约：

```bash
curl -s "https://api.gateio.ws/api/v4/futures/usdt/tickers?contract=EVAA_USDT"
# → last / mark_price / funding_rate / total_size
```

跨所价差在崩盘币上可达 5~10%，**只能当参考，不能用来判断止盈止损是否触发**。
（做法：主源失败时回落另一个交易所的只读接口，并在输出里强制标注数据来源，别让降级数据冒充真实行情。）
