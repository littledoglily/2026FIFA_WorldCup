"""
FBref Spider
采集五大联赛及主要联赛球员赛季数据
覆盖字段：进球/助攻/xG/传球成功率/扑救率/对抗/空中球等
"""

import json
import time
import logging
import pandas as pd
import requests
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# ── 目标联赛配置 ──────────────────────────────────────────────
# FBref 联赛 ID 对照表（覆盖48支世界杯球队主力球员所在联赛）
LEAGUES = {
    # 欧洲五大联赛
    "Premier League":       9,
    "La Liga":              12,
    "Bundesliga":           20,
    "Serie A":              11,
    "Ligue 1":              13,
    # 其他欧洲联赛
    "Eredivisie":           23,
    "Primeira Liga":        32,
    # 美洲联赛
    "MLS":                  22,
    "Brasileirao":          24,
    "Argentine Primera":    21,
    # 亚洲 & 中东
    "Saudi Pro League":     70,
    "J1 League":            25,
}

FBREF_BASE        = "https://fbref.com/en/comps"   # 联赛统计用
FBREF_SQUADS_BASE = "https://fbref.com/en/squads"  # 国家队/俱乐部页用
SEASON            = "2024-2025"

# 请求间隔（FBref Cloudflare 限速，低于 3s 容易 429/403）
REQUEST_DELAY = 4.0

# 爬取结果输出根目录（data/country/ 和 data/league/ 子目录）
DATA_DIR = Path(__file__).parent.parent.parent.parent / "data"

# CF cookie 缓存文件（方案B：cookie 复用，避免每次启动浏览器）
COOKIE_CACHE_PATH = DATA_DIR / ".fbref_cookies.json"

# 尽量模拟真实浏览器，减少 403
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Accept-Language":  "en-US,en;q=0.9",
    "Accept-Encoding":  "gzip, deflate, br",
    "Connection":       "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest":   "document",
    "Sec-Fetch-Mode":   "navigate",
    "Sec-Fetch-Site":   "none",
    "Sec-Fetch-User":   "?1",
    "Referer":          "https://www.google.com/",  # 来自搜索引擎更真实
    "DNT":              "1",
}


@dataclass
class PlayerSeasonStats:
    """球员赛季统计（对应 README §2.2 战力模型所需字段）"""
    # 基础信息
    name:              str  = ""
    player_id:         str  = ""   # FBref player ID（fbref/players/xxxxxx）
    nationality:       str  = ""
    position:          str  = ""   # GK/DF/MF/FW
    squad:             str  = ""
    league:            str  = ""
    age:               Optional[int] = None
    # 出场数据
    games:             int  = 0    # 出场场次
    games_starts:      int  = 0    # 首发场次
    minutes:           int  = 0    # 上场分钟数
    # 进攻数据（前锋/中场）
    goals:             float = 0.0
    assists:           float = 0.0
    xg:                float = 0.0   # 期望进球
    xag:               float = 0.0  # 期望助攻
    shots_on_target_pct: float = 0.0  # 射正率 %
    goals_per90:       float = 0.0
    assists_per90:     float = 0.0
    # 传球数据（中场/边后卫）
    passes_completed:  int   = 0
    passes_pct:        float = 0.0   # 传球成功率 %
    key_passes:        float = 0.0   # 关键传球/90min
    # 防守数据（后卫）
    tackles_won:       int   = 0
    tackles_won_pct:   float = 0.0   # 抢断成功率 %
    aerials_won:       int   = 0
    aerials_won_pct:   float = 0.0   # 空中球胜率 %
    clearances:        int   = 0
    interceptions:     int   = 0
    # 门将数据（GK）
    gk_save_pct:       float = 0.0   # 扑救率 %
    gk_clean_sheets:   int   = 0
    gk_psxg:           float = 0.0   # Post-Shot xG（衡量扑救质量）
    # 状态系数（后续由 parser 填充）
    form_last3:        float = 0.0   # 近3场 进球+助攻
    form_last5:        float = 0.0   # 近5场 进球+助攻
    injury_status:     str  = "fit"  # fit / injured / suspended
    state_coef:        float = 1.0   # 最终状态系数 0.5~1.2


class FBrefSpider:
    """FBref 数据采集器"""

    # FBref 启用了 Cloudflare JS Challenge，纯 HTTP 客户端无法通过。
    # 使用 DrissionPage（CDP 直驱 Chrome，无需 WebDriver 补丁）绕过 CF 挑战。
    # 首次调用 _get 时惰性初始化，Chrome 窗口在整个 spider 生命周期内保持开启。

    def __init__(self, season: str = SEASON):
        self.season = season
        self._page = None   # DrissionPage.ChromiumPage，惰性初始化

    def __del__(self):
        self._close_browser()

    def _close_browser(self):
        try:
            if self._page is not None:
                self._page.quit()
                self._page = None
        except Exception:
            pass

    def _get_page(self):
        """获取或（重）建 DrissionPage browser。
        不使用屏幕外参数：CF JS Challenge 依赖 document.hasFocus()，
        屏幕外窗口在 macOS 无法获得 focus，会导致 CF 不放行。
        浏览器仅在 cookie 缓存过期时才启动，CF 自动过关（约 10s），无需人工操作。
        """
        from DrissionPage import ChromiumPage, ChromiumOptions  # type: ignore
        if self._page is None:
            co = ChromiumOptions()
            co.set_argument("--no-sandbox")
            self._page = ChromiumPage(addr_or_opts=co)
            logger.info("DrissionPage browser started (CF cookie expired, auto-challenge)")
        return self._page

    # ── Cookie 缓存（方案B）────────────────────────────────────

    def _load_cookie_cache(self) -> Optional[dict]:
        """读取 CF cookie 缓存。缓存不存在或已过期返回 None。"""
        if not COOKIE_CACHE_PATH.exists():
            return None
        try:
            data = json.loads(COOKIE_CACHE_PATH.read_text(encoding="utf-8"))
            expires_at = datetime.fromisoformat(data["expires_at"])
            if datetime.now() >= expires_at:
                logger.info("Cookie cache expired, will re-challenge via browser")
                return None
            remaining = int((expires_at - datetime.now()).total_seconds() / 60)
            logger.debug(f"Cookie cache valid ({remaining} min remaining)")
            return data
        except Exception as e:
            logger.warning(f"Cookie cache read error: {e}")
            return None

    def _save_cookie_cache(self, page, extended: bool = False) -> None:
        """DrissionPage 通过 CF / 登录后，把 cookies 写入缓存文件。

        extended=True  登录态缓存：有效期 48h，下次启动无需重新登录
        extended=False 匿名缓存：有效期取 cf_clearance 真实过期时间，否则 25 分钟
        """
        try:
            cookies_raw = page.cookies()
            cookie_dict = {}
            cf_expires = None
            for c in cookies_raw:
                name  = c.get("name", "")
                value = c.get("value", "")
                if name:
                    cookie_dict[name] = value
                if name == "cf_clearance":
                    exp = c.get("expires", 0)
                    if exp and exp > 0:
                        cf_expires = datetime.fromtimestamp(exp)

            if extended:
                # 登录态：固定 48h，足够完成全联赛采集而无需再次登录
                expires_at = datetime.now() + timedelta(hours=48)
            else:
                expires_at = cf_expires or (datetime.now() + timedelta(minutes=25))

            ua = page.run_js("return navigator.userAgent") or HEADERS["User-Agent"]

            COOKIE_CACHE_PATH.write_text(json.dumps({
                "cookies":       cookie_dict,
                "user_agent":    ua,
                "expires_at":    expires_at.isoformat(),
                "saved_at":      datetime.now().isoformat(),
                "authenticated": extended,
            }, ensure_ascii=False, indent=2), encoding="utf-8")

            label = "authenticated, 48h" if extended else f"until {expires_at.strftime('%H:%M')}"
            logger.info(f"Cookie cache saved ({label})")
        except Exception as e:
            logger.warning(f"Cookie cache save failed: {e}")

    def _is_logged_in(self, page) -> bool:
        """检测当前 DrissionPage session 是否已登录 FBref。
        FBref 登录后页面顶部含 /en/users/logout/ 链接；未登录则无此链接。
        """
        try:
            html = page.html or ""
            return "/en/users/logout/" in html
        except Exception:
            return False

    def login(self, timeout: int = 300) -> bool:
        """交互式 FBref 登录。
        打开 Chrome 登录页，等待用户完成后保存 48h cookie 缓存。

        用法（一次性设置，后续采集自动复用）：
            spider = FBrefSpider()
            spider.login()

        或命令行：
            python -m src.data_crawler.spiders.fbref_spider --login
        """
        page = self._get_page()
        page.get("https://fbref.com/en/users/signin/")

        # 等待 CF 挑战（如有）
        for _ in range(6):
            if "Just a moment" not in page.title and "请稍候" not in page.title:
                break
            time.sleep(5)

        print()
        print("=" * 60)
        print("  FBref 登录  —  获取 xG / Expected 数据权限")
        print("=" * 60)
        print("  1. Chrome 窗口已打开 FBref 登录页")
        print("  2. 在窗口中输入账号密码并完成登录")
        print("  3. 登录成功后回到此终端，按 Enter 继续")
        print(f"  （{timeout}s 内未操作将自动超时）")
        print("=" * 60)

        import select, sys as _sys
        try:
            # 等待用户按 Enter，最长 timeout 秒
            ready, _, _ = select.select([_sys.stdin], [], [], timeout)
            if not ready:
                logger.warning("Login timeout — 未在规定时间内完成登录")
                return False
            _sys.stdin.readline()   # 消费 Enter
        except Exception:
            input()  # fallback（Windows 不支持 select）

        # 验证是否真的登录了
        page.wait.doc_loaded()
        if not self._is_logged_in(page):
            logger.warning("⚠️  未检测到登录态（/en/users/logout/ 不存在）")
            logger.warning("   请确认已正确登录，然后重新运行 --login")
            return False

        self._save_cookie_cache(page, extended=True)
        print()
        print("  ✅ 登录成功！Cookie 已缓存 48h，采集过程中无需再次登录")
        print("  现在可运行：python -m src.data_crawler.spiders.fbref_spider --league la_liga")
        print()
        return True

    # ── 内部工具 ──────────────────────────────────────────────

    def _get_cffi(self, url: str, cache: dict) -> Optional[str]:
        """方案B Phase-1：用 curl_cffi + 缓存 cookie 直接请求，无需启动浏览器。
        成功返回 HTML；被 CF 拦截或请求失败返回 None（触发方案A兜底）。
        """
        try:
            from curl_cffi import requests as cffi_requests  # type: ignore
            session = cffi_requests.Session(impersonate="chrome124")
            session.headers.update({**HEADERS, "User-Agent": cache["user_agent"]})
            for name, value in cache["cookies"].items():
                session.cookies.set(name, value, domain=".fbref.com")

            resp = session.get(url, timeout=20)
            if resp.status_code != 200:
                logger.debug(f"curl_cffi: HTTP {resp.status_code}")
                return None

            html = resp.text
            # CF challenge 有英文版和中文版，检测任意一个即视为缓存失效
            CF_SIGNALS = ["Just a moment", "请稍候", "challenge-running", "ray ID"]
            if any(s in html for s in CF_SIGNALS) or \
               resp.headers.get("cf-mitigated", "") == "challenge":
                logger.info("curl_cffi: CF challenge detected (cookie stale), switching to browser")
                return None

            logger.debug(f"[cookie cache hit] {url} ({len(html)} bytes)")
            return html
        except Exception as e:
            logger.debug(f"curl_cffi error: {e}")
            return None

    def _wait_for_table_data(self, page, timeout: int = 15) -> str:
        """等待 FBref 统计表格的数据单元格被 JS 填充完毕后返回 HTML。

        FBref 页面结构分两阶段：
          1. HTML 骨架（table + th）立即可用
          2. td 内的数字由 JS 异步注入（包括 xG / Expected 列）

        轮询检测：找一个 data-stat="goals" 的 td，等其文本非空，
        说明数据注入已完成，此时 xG 列也应该就绪。
        """
        POLL_INTERVAL = 1.5
        steps = int(timeout / POLL_INTERVAL)
        for i in range(steps):
            html = page.html
            # 用简单字符串匹配：stats 表格里 goals td 有数字内容
            if 'data-stat="goals"' in html:
                import re as _re
                # 找第一个有内容的 goals td
                goals_cells = _re.findall(
                    r'<td[^>]*data-stat="goals"[^>]*>(\d+)</td>', html
                )
                if goals_cells:
                    # goals 数据已到位；再等 1s 让 xG 列也完成注入
                    time.sleep(1.0)
                    logger.debug(f"Table data ready after ~{(i+1)*POLL_INTERVAL:.1f}s")
                    return page.html
            time.sleep(POLL_INTERVAL)
        # 超时：返回当前 HTML，让解析层决定是否有足够字段
        logger.warning(f"_wait_for_table_data: timeout {timeout}s，以当前 HTML 继续")
        return page.html

    def _get_drission(self, url: str) -> Optional[str]:
        """方案A Phase-2（兜底）：屏幕外 Chrome 通过 CF 挑战，成功后更新 cookie 缓存。"""
        for attempt in range(3):
            try:
                page = self._get_page()
                page.get(url)
                # 等待 CF JS 挑战自动通过（最多 30s）
                for _ in range(6):
                    title = page.title
                    if "Just a moment" not in title and "请稍候" not in title:
                        break
                    time.sleep(5)
                if "Internal Server Error" in page.title:
                    logger.error(f"FBref 500: {url}")
                    return None
                page.wait.doc_loaded()
                # 等待 FBref 统计页 JS 渲染完成：
                # Expected(xG) 列组是异步注入的，轮询直到出现或最多等 15s
                html = self._wait_for_table_data(page)
                time.sleep(REQUEST_DELAY)
                # CF 通过后缓存 cookie，下次请求免启动浏览器
                self._save_cookie_cache(page, extended=self._is_logged_in(page))
                logger.debug(f"[browser fetch] {url} ({len(html)} bytes)")
                return html
            except Exception as e:
                logger.error(f"DrissionPage failed ({attempt+1}/3): {url} — {e}")
                self._close_browser()
                time.sleep(10)
        return None

    def _get(self, url: str) -> Optional[str]:
        """两阶段 HTTP 获取：
        Phase 1  curl_cffi + cookie 缓存  →  无浏览器，毫秒级
        Phase 2  屏幕外 Chrome（兜底）    →  cookie 过期时自动触发，对用户不可见
        """
        cache = self._load_cookie_cache()
        if cache:
            html = self._get_cffi(url, cache)
            if html:
                return html
            logger.info("Cookie cache miss → fallback to off-screen browser")
        return self._get_drission(url)

    def _parse_table(self, html: str, table_id: str) -> Optional[pd.DataFrame]:
        """从 HTML 中提取指定 id 的表格，返回 DataFrame。

        国家队页面的 table id 带赛事后缀（如 stats_standard_6），
        精确匹配失败时自动 fallback 到前缀匹配（stats_standard_*）。
        """
        import re as _re
        # FBref 部分表格藏在注释中，需要先解开
        html = html.replace("<!--", "").replace("-->", "")

        def _to_df(tables):
            if not tables:
                return None
            df = tables[0]
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = [
                    f"{b}" if str(a).startswith("Unnamed") else f"{a}_{b}"
                    for a, b in df.columns
                ]
            if "Rk" in df.columns:
                df = df[pd.to_numeric(df["Rk"], errors="coerce").notna()]
            return df.reset_index(drop=True)

        try:
            # 先精确匹配
            tables = pd.read_html(StringIO(html), attrs={"id": table_id})
            df = _to_df(tables)
            if df is not None:
                return df
        except Exception:
            pass

        # fallback：在 <table> 标签上做前缀匹配
        # 适用于国家队页（table id = stats_standard_6 等赛事后缀变体）
        try:
            matches = _re.findall(
                rf'<table[^>]*id="({_re.escape(table_id)}_\w+)"',
                html
            )
            if matches:
                actual_id = matches[0]
                logger.debug(f"Table id fallback: {table_id} → {actual_id}")
                tables = pd.read_html(StringIO(html), attrs={"id": actual_id})
                return _to_df(tables)
        except Exception as e:
            logger.error(f"Table parse error [{table_id}]: {e}")
        return None

    # ── 各类型统计表采集 ─────────────────────────────────────

    def fetch_standard_stats(self, league_id: int, league_name: str) -> list[dict]:
        """标准统计：出场、进球、助攻、xG"""
        url = f"{FBREF_BASE}/{league_id}/stats/players/{self.season.replace('-', '-')}-Stats"
        logger.info(f"[Standard] {league_name}  {url}")
        html = self._get(url)
        if html is None:
            return []
        self._save_raw(html, f"league/{self._slug(league_name)}", "raw_standard.html")

        df = self._parse_table(html, "stats_standard")
        if df is None:
            return []

        results = []
        col = df.columns.tolist()

        for _, row in df.iterrows():
            try:
                results.append({
                    "name":           str(row.get("Player", "")),
                    "player_id":      self._extract_player_id(row),
                    "nationality":    str(row.get("Nation", ""))[-3:],  # 取3字母国家码
                    "position":       str(row.get("Pos", "")),
                    "squad":          str(row.get("Squad", "")),
                    "league":         league_name,
                    "age":            self._to_int(row.get("Age")),
                    # FBref MultiIndex 拍平后列名带 group 前缀，如 "Playing Time_MP"
                    "games":          self._to_int(self._col(row, "Playing Time_MP", "MP")),
                    "games_starts":   self._to_int(self._col(row, "Playing Time_Starts", "Starts")),
                    "minutes":        self._to_int(str(self._col(row, "Playing Time_Min", "Min") or "0").replace(",", "")),
                    "goals":          self._to_float(self._col(row, "Performance_Gls", "Gls")),
                    "assists":        self._to_float(self._col(row, "Performance_Ast", "Ast")),
                    # xG/xAG 在标准统计页可能缺失（部分联赛/赛季无数据）
                    "xg":             self._to_float(self._col(row, "Expected_xG", "xG")),
                    "xag":            self._to_float(self._col(row, "Expected_xAG", "xAG")),
                    "goals_per90":    self._to_float(self._col(row, "Per 90 Minutes_Gls", "Gls_Per 90 Minutes", "G/90")),
                    "assists_per90":  self._to_float(self._col(row, "Per 90 Minutes_Ast", "Ast_Per 90 Minutes", "A/90")),
                })
            except Exception as e:
                logger.debug(f"Row parse error: {e}")
        logger.info(f"  ✓ {len(results)} players")
        return results

    def fetch_passing_stats(self, league_id: int, league_name: str) -> list[dict]:
        """传球统计：传球成功率、关键传球"""
        url = f"{FBREF_BASE}/{league_id}/passing/players/{self.season}-Stats"
        logger.info(f"[Passing]  {league_name}  {url}")
        html = self._get(url)
        if html is None:
            return []
        self._save_raw(html, f"league/{self._slug(league_name)}", "raw_passing.html")

        df = self._parse_table(html, "stats_passing")
        if df is None:
            return []

        results = []
        for _, row in df.iterrows():
            try:
                results.append({
                    "name":            str(row.get("Player", "")),
                    "squad":           str(row.get("Squad", "")),
                    # 传球完成数/成功率在 "Total" 组下
                    "passes_completed": self._to_int(self._col(row, "Total_Cmp", "Cmp")),
                    "passes_pct":      self._to_float(self._col(row, "Total_Cmp%", "Cmp%")),
                    "key_passes":      self._to_float(row.get("KP")),     # 无 group 前缀
                    "passes_into_final_third": self._to_int(row.get("1/3")),
                })
            except Exception as e:
                logger.debug(f"Row parse error: {e}")
        logger.info(f"  ✓ {len(results)} players")
        return results

    def fetch_defense_stats(self, league_id: int, league_name: str) -> list[dict]:
        """防守统计：抢断、空中球、拦截（后卫必需）"""
        url = f"{FBREF_BASE}/{league_id}/defense/players/{self.season}-Stats"
        logger.info(f"[Defense]  {league_name}  {url}")
        html = self._get(url)
        if html is None:
            return []
        self._save_raw(html, f"league/{self._slug(league_name)}", "raw_defense.html")

        df = self._parse_table(html, "stats_defense")
        if df is None:
            return []

        results = []
        for _, row in df.iterrows():
            try:
                results.append({
                    "name":            str(row.get("Player", "")),
                    "squad":           str(row.get("Squad", "")),
                    # 抢断在 "Tackles" 组下
                    "tackles_won":     self._to_int(self._col(row, "Tackles_TklW", "TklW")),
                    # Tkl% 在 "Challenges" 组下（进攻性对抗胜率）
                    "tackles_won_pct": self._to_float(self._col(row, "Challenges_Tkl%", "Tkl%")),
                    "interceptions":   self._to_int(row.get("Int")),       # 无 group 前缀
                    "clearances":      self._to_int(row.get("Clr")),       # 无 group 前缀
                    # 空中球在 misc stats 页，defense 表中不存在，保留字段但值为 0
                    "aerials_won":     self._to_int(row.get("Won")),
                    "aerials_won_pct": self._to_float(row.get("Won%")),
                })
            except Exception as e:
                logger.debug(f"Row parse error: {e}")
        logger.info(f"  ✓ {len(results)} players")
        return results

    def fetch_shooting_stats(self, league_id: int, league_name: str) -> list[dict]:
        """射门统计：射正率（前锋必需）"""
        url = f"{FBREF_BASE}/{league_id}/shooting/players/{self.season}-Stats"
        logger.info(f"[Shooting] {league_name}  {url}")
        html = self._get(url)
        if html is None:
            return []
        self._save_raw(html, f"league/{self._slug(league_name)}", "raw_shooting.html")

        df = self._parse_table(html, "stats_shooting")
        if df is None:
            return []

        results = []
        for _, row in df.iterrows():
            try:
                results.append({
                    "name":                  str(row.get("Player", "")),
                    "squad":                 str(row.get("Squad", "")),
                    # 射门统计在 "Standard" 组下
                    "shots_on_target_pct":   self._to_float(self._col(row, "Standard_SoT%", "SoT%")),
                    "shots_per90":           self._to_float(self._col(row, "Standard_Sh/90", "Sh/90")),
                    "shots_on_target_per90": self._to_float(self._col(row, "Standard_SoT/90", "SoT/90")),
                    "goals_per_shot":        self._to_float(self._col(row, "Standard_G/Sh", "G/Sh")),
                })
            except Exception as e:
                logger.debug(f"Row parse error: {e}")
        logger.info(f"  ✓ {len(results)} players")
        return results

    def fetch_goalkeeper_stats(self, league_id: int, league_name: str) -> list[dict]:
        """门将统计：扑救率、Clean Sheet、PSxG（门将必需）"""
        url = f"{FBREF_BASE}/{league_id}/keepers/players/{self.season}-Stats"
        logger.info(f"[GK]       {league_name}  {url}")
        html = self._get(url)
        if html is None:
            return []
        self._save_raw(html, f"league/{self._slug(league_name)}", "raw_goalkeeper.html")

        df = self._parse_table(html, "stats_keeper")
        if df is None:
            return []

        results = []
        for _, row in df.iterrows():
            try:
                results.append({
                    "name":             str(row.get("Player", "")),
                    "squad":            str(row.get("Squad", "")),
                    # 门将统计在 "Performance" 组下
                    "gk_save_pct":      self._to_float(self._col(row, "Performance_Save%", "Save%")),
                    "gk_clean_sheets":  self._to_int(self._col(row, "Performance_CS", "CS")),
                    # PSxG 在高级门将统计页(stats_keeper_adv)，标准页没有此列
                    "gk_psxg":          self._to_float(self._col(row, "PSxG")),
                    "gk_goals_against": self._to_int(self._col(row, "Performance_GA", "GA")),
                    "gk_sota":          self._to_int(self._col(row, "Performance_SoTA", "SoTA")),
                })
            except Exception as e:
                logger.debug(f"Row parse error: {e}")
        logger.info(f"  ✓ {len(results)} players")
        return results

    # ── 主入口：采集指定联赛全部统计 ─────────────────────────

    def crawl_league(self, league_id: int, league_name: str) -> dict:
        """
        采集单个联赛所有统计类型，返回合并后的 dict
        key = (name, squad)，value = 合并后的字段
        """
        standard  = self.fetch_standard_stats(league_id, league_name)
        passing   = self.fetch_passing_stats(league_id, league_name)
        defense   = self.fetch_defense_stats(league_id, league_name)
        shooting  = self.fetch_shooting_stats(league_id, league_name)
        gk        = self.fetch_goalkeeper_stats(league_id, league_name)

        # 以 (name, squad) 为 key 合并
        merged: dict[tuple, dict] = {}

        for record in standard:
            key = (record["name"], record["squad"])
            merged[key] = record

        for sub_list in [passing, defense, shooting, gk]:
            for record in sub_list:
                key = (record["name"], record.get("squad", ""))
                if key in merged:
                    merged[key].update({
                        k: v for k, v in record.items()
                        if k not in ("name", "squad") and v not in (0, 0.0, "", None)
                    })

        # 保存合并后的解析结果
        self._save_parsed(list(merged.values()), f"league/{self._slug(league_name)}", "players.json")
        return merged

    def crawl_all_leagues(self) -> list[dict]:
        """采集全部配置联赛，返回扁平化球员列表"""
        all_players: dict[tuple, dict] = {}
        for league_name, league_id in LEAGUES.items():
            logger.info(f"\n{'='*50}\n联赛: {league_name} (ID={league_id})\n{'='*50}")
            league_data = self.crawl_league(league_id, league_name)
            # 按 (name, squad) 去重合并（球员可能同时在两个联赛有数据）
            for key, data in league_data.items():
                if key not in all_players:
                    all_players[key] = data
                else:
                    # 已存在则合并非零字段
                    all_players[key].update({
                        k: v for k, v in data.items()
                        if v not in (0, 0.0, "", None)
                    })
        result = list(all_players.values())
        logger.info(f"\n✅ 总计采集 {len(result)} 名球员")
        return result

    # ── 国家队专项方法 ────────────────────────────────────────

    def fetch_national_team_squad(self, team_name: str) -> list[dict]:
        """
        从 FBref 国家队页面采集球员数据（含国际赛出场/进球/助攻）
        这是"谁在这支国家队踢球"的权威来源

        返回格式与 fetch_standard_stats 一致，可直接与联赛数据合并
        """
        if team_name not in FBREF_NATIONAL_TEAMS:
            logger.warning(f"未配置 FBref ID: {team_name}，跳过")
            return []

        squad_id, slug = FBREF_NATIONAL_TEAMS[team_name]

        if self._is_placeholder_id(squad_id):
            logger.warning(
                f"[{team_name}] FBref squad_id={squad_id!r} 尚未验证，"
                f"请到 https://fbref.com/en/search/search.fcgi?search={slug} 确认后更新"
            )
            return []

        # 国家队页用 /en/squads/，联赛统计页用 /en/comps/
        url = f"{FBREF_SQUADS_BASE}/{squad_id}/{slug}-Stats"
        logger.info(f"[NT Squad] {team_name}  {url}")
        html = self._get(url)
        if html is None:
            return []

        # 保存原始网页
        self._save_raw(html, f"country/{self._slug(team_name)}", "raw.html")

        df = self._parse_table(html, "stats_standard")
        if df is None:
            return []

        results = []
        for _, row in df.iterrows():
            try:
                results.append({
                    "name":        str(row.get("Player", "")),
                    "nationality": team_name,
                    "position":    str(row.get("Pos", "")),
                    "squad":       str(row.get("Squad", "")),
                    "league":      str(row.get("Comp", "")),
                    "age":         self._to_int(row.get("Age")),
                    "nt_caps":     self._to_int(row.get("MP")),
                    "nt_goals":    self._to_float(row.get("Gls")),
                    "nt_assists":  self._to_float(row.get("Ast")),
                    "nt_minutes":  self._to_int(str(row.get("Min", "0")).replace(",", "")),
                    "data_source": f"fbref_nt_{squad_id}",
                })
            except Exception as e:
                logger.debug(f"NT row error: {e}")

        logger.info(f"  ✓ {len(results)} players for {team_name}")
        # 保存解析结果
        self._save_parsed(results, f"country/{self._slug(team_name)}", "players.json")
        return results

    def crawl_all_national_teams(self) -> dict[str, list[dict]]:
        """
        采集所有已配置国家队的 FBref 国家队页数据
        返回 {team_name: [player_dict, ...]}，跳过占位符 ID 的球队
        """
        result: dict[str, list[dict]] = {}
        total = len(FBREF_NATIONAL_TEAMS)
        for i, team_name in enumerate(FBREF_NATIONAL_TEAMS, 1):
            logger.info(f"[{i}/{total}] 国家队: {team_name}")
            players = self.fetch_national_team_squad(team_name)
            if players:
                result[team_name] = players
        logger.info(f"✅ 已采集 {len(result)} 支国家队国际赛数据")
        return result

    def filter_by_wc_nations(self, league_data: list[dict]) -> list[dict]:
        """
        从联赛数据中过滤出48支参赛国球员
        nationality 字段来自 FBref，格式为 3 字母代码（如 "fr FRA"）
        """
        WC_NATIONS = {
            "FRA", "GER", "ESP", "ENG", "POR", "NED", "BEL", "ITA",
            "CRO", "SUI", "SRB", "AUT", "DEN", "POL", "UKR", "TUR",
            "ARG", "BRA", "URU", "COL", "ECU", "CHI",
            "USA", "MEX", "CAN", "CRC", "PAN", "JAM",
            "JPN", "KOR", "KSA", "AUS", "IRN", "IRQ", "QAT", "CHN",
            "MAR", "SEN", "NGA", "CMR", "EGY", "GHA", "TUN", "ALG", "RSA",
            "NZL",
        }
        filtered = []
        for player in league_data:
            nat_raw = str(player.get("nationality", "")).upper().strip()
            nat_code = nat_raw[-3:] if len(nat_raw) >= 3 else ""
            if nat_code in WC_NATIONS:
                filtered.append(player)
        logger.info(f"WC 国籍过滤: {len(league_data)} → {len(filtered)} 名球员")
        return filtered

    # ── 工具函数 ──────────────────────────────────────────────

    @staticmethod
    def _col(row, *keys):
        """按优先级依次尝试多个列名，返回第一个有效值（非 None/NaN）。
        用于处理 FBref MultiIndex 拍平后列名带 group 前缀的情况。
        """
        for k in keys:
            v = row.get(k)
            if v is not None and str(v) not in ("nan", "NaN", ""):
                return v
        return None

    @staticmethod
    def _extract_player_id(row) -> str:
        return ""

    @staticmethod
    def _is_placeholder_id(squad_id: str) -> bool:
        """已知占位符 ID 集合，真实 ID 需到 FBref 确认后从此集合移除"""
        PLACEHOLDERS = {
            "f3b4f130", "f2e0a4af", "7c24e2a6", "4da0e3e7", "67fc6cce",
            "0b51c08c", "f678a1bd", "caefd1e6", "b6f1e8e5", "5b4a6e3d",
            "5e3abee1", "efb2e1e2", "8a6b5e4c", "5e7c2a1b", "7f95e09f",
            "9c2e8d3a", "2e4b6c8d", "a3b2c1d0", "7e6d5c4b", "1a2b3c4d",
            "9f8e7d6c", "5b4a3c2d", "2c3d4e5f", "6a7b8c9d", "4e5f6a7b",
            "8c9d0e1f", "0a1b2c3d", "3e4f5a6b",
        }
        return squad_id in PLACEHOLDERS

    @staticmethod
    def _to_int(val) -> int:
        try:
            return int(float(str(val).replace(",", "")))
        except (ValueError, TypeError):
            return 0

    @staticmethod
    def _to_float(val) -> float:
        import math
        try:
            result = float(str(val).replace(",", "").replace("%", ""))
            # NaN/Inf 不是合法 JSON，统一归零
            return 0.0 if math.isnan(result) or math.isinf(result) else result
        except (ValueError, TypeError):
            return 0.0

    # ── 存储辅助 ──────────────────────────────────────────────

    @staticmethod
    def _slug(name: str) -> str:
        """名称 → 目录名（小写 + 空格换下划线）"""
        return name.lower().replace(" ", "_")

    def _save_raw(self, html: str, subdir: str, filename: str) -> None:
        """保存原始网页 HTML 到 data/{subdir}/{filename}"""
        path = DATA_DIR / subdir
        path.mkdir(parents=True, exist_ok=True)
        (path / filename).write_text(html, encoding="utf-8")
        logger.debug(f"Raw HTML → {path / filename}")

    def _save_parsed(self, data: list, subdir: str, filename: str) -> None:
        """保存解析结果 JSON 到 data/{subdir}/{filename}"""
        path = DATA_DIR / subdir
        path.mkdir(parents=True, exist_ok=True)
        (path / filename).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.info(f"Parsed JSON → {path / filename}  ({len(data)} records)")


# ── FBref 国家队页面 ID ───────────────────────────────────────
# URL 格式: https://fbref.com/en/squads/{squad_id}/{slug}-Stats
# squad_id 通过访问 https://fbref.com/en/country/{CODE}/{Name}-Football 中的
#   history 链接确认（格式: /en/squads/{id}/history/{slug}-Stats-and-History）
# 标记 ✓ = 已通过 FBref 国家队目录页自动验证；? = 占位符，需人工确认
FBREF_NATIONAL_TEAMS: dict[str, tuple[str, str]] = {
    # A组  ✓ 2026-05-29
    "Mexico":               ("b009a548", "Mexico-Men"),                      
    "South Africa":         ("506f1741", "South-Africa-Men"),
    "Korea":                ("473f0fbf", "Korea-Republic-Men"),
    "Czechia":              ("2740937c", "Czechia-Men"),
    # B组  ✓ 2026-05-29
    "Canada":                       ("9c6d90a0", "Canada-Men"),
    "Bosnia-and-Herzegovina":       ("6c5ef1c3", "Bosnia-and-Herzegovina-Men"),
    "Qatar":                        ("9b696ed1", "Qatar-Men"),
    "Switzerland":                  ("81021a70", "Switzerland-Men"),
    # C组  ✓ 2026-05-29
    "Brazil":                       ("304635c3", "Brazil-Men"),
    "Morocco":                      ("af41ccda", "Morocco-Men"),
    "Haiti":                        ("61828292", "Haiti-Men"),
    "Scotland":                     ("602d3994", "Scotland-Men"),
    # D组  ✓ 2026-05-29
    "United States":                ("0f66725b", "United-States-Men"),
    "Paraguay":                     ("d2043442", "Paraguay-Men"),
    "Australia":                    ("b90bf4f9", "Australia-Men"),
    "Turkey":                       ("ac6bcf92", "Turkey-Men"),
    # E组  ✓ 2026-05-29
    "Germany":                      ("c1e40422", "Germany-Men"),
    "Curaçao":                      ("e0f5893a", "Curacao-Men"),
    "Ivory Coast":                  ("24772b12", "Cote-dIvoire-Men"),
    "Ecuador":                      ("123acaf8", "Ecuador-Men"),
    # F组  ✓ 2026-05-29
    "Netherlands":                  ("5bb5024a", "Netherlands-Men"),
    "Japan":                        ("ffcf1690", "Japan-Men"),
    "Sweden":                       ("296f69e7", "Sweden-Men"),
    "Tunisia":                      ("a7c7562a", "Tunisia-Men"),
    # G组  ✓ 2026-05-29
    "Belgium":                      ("361422b9", "Belgium-Men"),
    "Egypt":                        ("b8889750", "Egypt-Men"),
    "Iran":                         ("6a08f71e", "IR-Iran-Men"),
    "New Zealand":                  ("259855f0", "New-Zealand-Men"),
    # H组  ✓ 2026-05-29
    "Spain":                        ("b561dd30", "Spain-Men"),
    "Cape Verde":                   ("31fa6fa6", "Cape-Verde-Men"),
    "Saudi Arabia":                 ("6e84edac", "Saudi-Arabia-Men"),
    "Uruguay":                      ("870e020f", "Uruguay-Men"),
    # I组  ✓ 2026-05-29
    "France":                       ("b1b36dcd", "France-Men"), 
    "Senegal":                      ("9ab5c684", "Senegal-Men"),
    "Iraq":                         ("ec843efd", "Iraq-Men"), 
    "Norway":                       ("599eba19", "Norway-Men"),
    # J组  ✓ 2026-05-29
    "Argentina":                    ("f9fddd6e", "Argentina-Men"),
    "Algeria":                      ("1e2dba57", "Algeria-Men"),
    "Austria":                      ("d5121f10", "Austria-Men"),
    "Jordan":                       ("3e22f0fa", "Jordan-Men"),
    # K组  ✓ 2026-05-29
    "Portugal":                     ("4a1b4ea8", "Portugal-Men"),
    "DR Congo":                     ("9be9f315", "Congo-DR-Men"),
    "Uzbekistan":                   ("cd389e75", "Uzbekistan-Men"),
    "Colombia":                     ("ab73cfe5", "Colombia-Men"),
    # L组  ✓ 2026-05-29
    "England":                      ("1862c019", "England-Men"),
    "Croatia":                      ("7b08e376", "Croatia-Men"),
    "Ghana":                        ("9349828d", "Ghana-Men"),
    "Panama":                       ("6061a82d", "Panama-Men")
}


# ── 快速测试入口 ──────────────────────────────────────────────
if __name__ == "__main__":
    import argparse, json

    parser = argparse.ArgumentParser(description="FBref Spider CLI")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--login",
        action="store_true",
        help="交互式登录 FBref，保存 48h cookie（获取 xG 数据必须先执行一次）",
    )
    group.add_argument(
        "--league",
        metavar="SLUG_OR_ALL",
        help="采集指定联赛 (如 la_liga / premier_league) 或 all 采集全部",
    )
    group.add_argument(
        "--check-login",
        action="store_true",
        help="检查当前 cookie 缓存是否处于登录态",
    )
    args = parser.parse_args()

    spider = FBrefSpider()

    if args.login:
        ok = spider.login()
        import sys; sys.exit(0 if ok else 1)

    if args.check_login:
        cache = spider._load_cookie_cache()
        if cache is None:
            print("❌ 无有效 cookie 缓存")
        elif cache.get("authenticated"):
            from datetime import datetime
            exp = datetime.fromisoformat(cache["expires_at"])
            remaining_h = int((exp - datetime.now()).total_seconds() / 3600)
            print(f"✅ 已登录，缓存剩余约 {remaining_h}h（到 {exp.strftime('%Y-%m-%d %H:%M')}）")
        else:
            print("⚠️  有 cookie 缓存但未登录（仅 CF 匿名 cookie），xG 可能缺失")
            print("   运行 --login 完成登录后再采集")
        import sys; sys.exit(0)

    if args.league:
        slug = args.league.lower().replace(" ", "_")
        league_map = {n.lower().replace(" ", "_"): (n, i) for n, i in LEAGUES.items()}
        if slug == "all":
            spider.crawl_all_leagues()
        elif slug in league_map:
            name, lid = league_map[slug]
            data = spider.crawl_league(lid, name)
            print(f"✅ {name}: {len(data)} 名球员")
        else:
            print(f"未知联赛 slug: {slug}")
            print(f"可用: {list(league_map.keys())}")
        import sys; sys.exit(0)

    # 默认：测试英超（快速验证）
    print("用法: python -m src.data_crawler.spiders.fbref_spider --login")
    print("      python -m src.data_crawler.spiders.fbref_spider --league la_liga")
    print("      python -m src.data_crawler.spiders.fbref_spider --league all")
    print("      python -m src.data_crawler.spiders.fbref_spider --check-login")
