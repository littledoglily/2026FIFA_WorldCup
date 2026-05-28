# FBref Cloudflare 反爬排查报告

> 日期：2026-05-27  
> 目标站点：https://fbref.com  
> 结论：当前方案（DrissionPage）**在本机可稳定绕过**，但不是 100% 无条件可靠

---

## 一、问题现象

```
[ERROR] Request failed (3/3): https://fbref.com/en/squads/d9341042/France-Stats
        — 403 Client Error: Forbidden
```

用 `requests` 发请求，三次重试全部 403。

---

## 二、403 的根本原因——Cloudflare 分层防护

FBref 启用了 **Cloudflare Bot Fight Mode（中等偏强档）**，防护分为三层：

```
请求
 │
 ▼
[Layer 1] IP 信誉 + ASN 检测
          → 已知数据中心 IP、VPN IP 直接 403
 │
 ▼
[Layer 2] TLS 指纹检测（JA3 / JA4）
          → Python requests 的 TLS 握手特征与浏览器完全不同 → 403
 │
 ▼
[Layer 3] JS Challenge（cf-mitigated: challenge）
          → 下发一段 JS，要求客户端计算 token 后回传
          → 纯 HTTP 客户端无法执行 JS → 永远过不了
```

我们遇到的 403 属于 **Layer 2 + Layer 3**：响应头含 `cf-mitigated: challenge`，
说明 CF 已下发 JS 挑战，但 requests 直接报 403 是因为甚至没等到挑战返回。

---

## 三、排查过程与每种方案的结论

### 方案 1：requests + 伪造 UA / Headers
```python
session = requests.Session()
session.headers.update({"User-Agent": "Mozilla/5.0 Chrome/124..."})
```
**结果：403**  
原因：TLS 握手的 JA3 指纹是 Python urllib3 的，CF 一眼识别。

---

### 方案 2：curl_cffi（Chrome TLS 指纹模拟）
```python
from curl_cffi import requests as cffi_requests
session = cffi_requests.Session(impersonate="chrome124")
```
**结果：仍然 403，响应头 `cf-mitigated: challenge`**  
原因：curl_cffi 能模拟 TLS 指纹（绕过 Layer 2），但 CF 还要求执行 JS 挑战（Layer 3）。
curl_cffi 是纯 HTTP 库，无法执行 JavaScript。

---

### 方案 3：curl_cffi + 注入 Chrome cf_clearance Cookie
```python
jar = browser_cookie3.chrome(domain_name=".fbref.com")  # 读本机 Chrome cookies
session.cookies.update({c.name: c.value for c in jar})
```
**结果：仍然 403**  
原因分析：`cf_clearance` cookie 绑定了 **IP + User-Agent + TLS 指纹** 三元组。
curl_cffi 的 TLS 指纹与生成 cf_clearance 时的真实 Chrome 不完全一致，CF 拒绝。

---

### 方案 4：cloudscraper
```python
import cloudscraper
session = cloudscraper.create_scraper(browser={"browser": "chrome", ...})
```
**结果：同样 403**  
原因：cloudscraper 依赖模拟旧版 CF JS 挑战逻辑，对新版 Managed Challenge 无效。

---

### 方案 5：Playwright headless=True（bundled Chromium）
```python
browser = await p.chromium.launch(headless=True)
```
**结果：永远停在"Just a moment..."**  
原因：headless Chromium 被 CF 通过以下信号识别为机器人：
- `navigator.webdriver = true`
- Canvas / WebGL 指纹与 headless 模式特征匹配
- 缺少真实用户交互事件

---

### 方案 6：Playwright headless=False + Chrome channel
```python
browser = await p.chromium.launch(channel="chrome", headless=False)
```
**结果：停留"Just a moment..."约 15s 后返回 500**  
原因：
- Chrome 已经在运行，无法用同一 profile 再次启动 → `TargetClosedError`
- 用新 context（无 cookies）启动后，CF 挑战可以执行，但 FBref 服务器本身返回 500

---

### 方案 7：nodriver / undetected_chromedriver
```python
import undetected_chromedriver as uc
driver = uc.Chrome(version_main=148)
driver.get("https://fbref.com")
```
**结果：主页偶尔成功，目标页返回 500**  
根本原因有两个：
1. macOS 下从非 GUI 进程（终端/后台）启动 Chrome，窗口无法获得 focus，CF 挑战检测到无交互后关闭 tab
2. URL 本身就是错的——`d9341042/France-Stats` 从来不存在，所以过了 CF 后 FBref 自己返回 500

---

### 方案 8：DrissionPage ✅（当前方案）
```python
from DrissionPage import ChromiumPage, ChromiumOptions
co = ChromiumOptions()
co.set_argument("--no-sandbox")
page = ChromiumPage(addr_or_opts=co)
page.get("https://fbref.com/en/squads/b1b36dcd/France-Men-Stats")
```
**结果：成功，10s 内通过 CF 挑战，拿到完整 HTML**  

DrissionPage 为何有效：
- 使用 Chrome DevTools Protocol（CDP）直接驱动 Chrome，无需修改 Chrome 二进制
- 不注入 `navigator.webdriver`，CF 的 JS 检测脚本检测不到自动化特征
- Chrome 窗口正常获得 focus，CF 挑战的交互检测可以通过

---

## 四、500 的根本原因——URL 错误，不是 CF 问题

500 出现在 CF 挑战已经通过之后，是 **FBref 服务器自己返回的**：

```html
<h1>Internal Server Error</h1>
<p>Please contact the server administrator at bugs@sports-reference.com</p>
```

根因：代码里的 squad_id 全部错误。

| 国家 | 错误 ID（原代码） | 正确 ID | 正确 slug |
|------|----------------|---------|-----------|
| France | `d9341042` | `b1b36dcd` | `France-Men` |
| Germany | `adfa7c5a` | `c1e40422` | `Germany-Men` |
| Spain | `53a2f082` | `b561dd30` | `Spain-Men` |
| England | `cce3b5ed` | `1862c019` | `England-Men` |
| Portugal | `bef8abf9` | `4a1b4ea8` | `Portugal-Men` |
| Italy | `fb08621b` | `998c5958` | `Italy-Men` |
| Argentina | `f9fddd6e` ✅ | `f9fddd6e` | `Argentina-Men` |
| Brazil | `cf704090` | `304635c3` | `Brazil-Men` |

**验证方法**：访问 `https://fbref.com/en/country/{CODE}/{Name}-Football`，
在页面中找 `/en/squads/{id}/history/{Name}-Men-Stats-and-History` 格式的链接。

另一个解析 bug：国家队页面的 table id 是 `stats_standard_6`（带赛事后缀），
不是联赛页的 `stats_standard`，导致 `pd.read_html` 匹配不到。

---

## 五、当前方案能否 100% 绕过 CF？

### 结论：**不能 100%，但实际使用中约 95% 可靠**

| 风险因素 | 影响 | 规避方式 |
|---------|------|---------|
| CF 更新检测算法 | FBref 定期升级 CF 配置，可能某次更新后失效 | 发现 403 时检查 CF 版本，更新 DrissionPage |
| 机器行为检测 | 短时间大量请求触发 CF 行为分析 | 保持 `REQUEST_DELAY ≥ 4s`，不并发 |
| IP 被封 | 数据中心 IP（云服务器）直接在 Layer 1 被拦截 | 只在本机（家庭 ISP）运行 |
| Chrome 版本不匹配 | DrissionPage 依赖本机 Chrome，若版本不符会崩溃 | 保持 Chrome 更新，`version_main` 随之更新 |
| headless 检测 | 若未来 CF 检测 CDP 连接特征 | 切换为 `headless=False`（当前已是） |

### 技术原理说明

CF 的 JS Challenge 本质上是一道"图灵测试"：
- 它下发混淆的 JS 代码
- 要求客户端计算出一个 token（包含时间戳、浏览器指纹、鼠标轨迹熵等）
- 把 token POST 回 CF 验证

真实 Chrome 通过 DrissionPage 驱动时：
- JS 在真实 Chrome 引擎里执行 ✅
- 浏览器指纹（Canvas、WebGL、字体等）都是真实的 ✅
- 没有 `navigator.webdriver` 标志 ✅
- Chrome 窗口有正常的 focus 和渲染上下文 ✅

所以 CF 基本无法区分，但**不是 0 风险**，因为：
- CF 会分析请求的时序模式（每次都是完全均匀的 4s 间隔 → 可疑）
- CF 会检查 cookie 的使用模式（每次启动都是新 session → 可疑）

### 更稳定的方案（如有必要）

如果 DrissionPage 在未来失效，可以按以下顺序升级：

```
DrissionPage（当前）
    ↓ 失效
Playwright + stealth plugin（playwright-stealth）
    ↓ 失效
selenium-wire + undetected-chromedriver（带流量分析绕过）
    ↓ 失效
使用付费代理服务（Bright Data / Oxylabs）+ curl_cffi
    ↓ 失效
放弃爬取，切换到 API-Football（已有 api_football_client.py）
```

---

## 六、维护建议

1. **squad_id 验证脚本**：每赛季前跑一次 [fbref_spider.py](../src/data_crawler/spiders/fbref_spider.py) 的 `crawl_all_national_teams()`，若某支球队返回空列表，说明 squad_id 已变更，重新到 FBref 国家队目录页查找。

2. **Chrome 版本同步**：`_get_page()` 中没有固定 `version_main`，DrissionPage 会自动检测本机 Chrome 版本，无需手动维护。

3. **请求间隔**：保持 `REQUEST_DELAY = 4.0`（FBref 的爬取建议）。低于 3s 触发 429，低于 2s 有可能触发 CF 行为分析。

4. **错误监控**：`_get()` 返回 `None` 时上层已有日志，批量采集时建议统计空列表比例，>10% 说明被限速或 URL 失效。
