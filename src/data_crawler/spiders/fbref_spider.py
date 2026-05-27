"""
FBref Spider
采集五大联赛及主要联赛球员赛季数据
覆盖字段：进球/助攻/xG/传球成功率/扑救率/对抗/空中球等
"""

import time
import logging
import pandas as pd
import requests
from io import StringIO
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

FBREF_BASE = "https://fbref.com/en/comps"
SEASON     = "2024-2025"

# 请求间隔（避免被封，FBref 有速率限制）
REQUEST_DELAY = 4.0

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://fbref.com/",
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

    def __init__(self, season: str = SEASON):
        self.season = season
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    # ── 内部工具 ──────────────────────────────────────────────

    def _get(self, url: str) -> Optional[str]:
        """带重试的 GET 请求"""
        for attempt in range(3):
            try:
                resp = self.session.get(url, timeout=20)
                if resp.status_code == 429:
                    wait = 60 * (attempt + 1)
                    logger.warning(f"Rate limited, waiting {wait}s…")
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
                time.sleep(REQUEST_DELAY)
                return resp.text
            except requests.RequestException as e:
                logger.error(f"Request failed ({attempt+1}/3): {url} — {e}")
                time.sleep(10)
        return None

    def _parse_table(self, html: str, table_id: str) -> Optional[pd.DataFrame]:
        """从 HTML 中提取指定 id 的表格，返回 DataFrame"""
        try:
            # FBref 部分表格藏在注释中，需要先解开
            html = html.replace("<!--", "").replace("-->", "")
            tables = pd.read_html(StringIO(html), attrs={"id": table_id})
            if not tables:
                return None
            df = tables[0]
            # 去除多级列头的第一层（FBref 特有结构）
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = [
                    f"{b}" if str(a).startswith("Unnamed") else f"{a}_{b}"
                    for a, b in df.columns
                ]
            # 删除合计行 / 分组行
            if "Rk" in df.columns:
                df = df[pd.to_numeric(df["Rk"], errors="coerce").notna()]
            return df.reset_index(drop=True)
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
                    "games":          self._to_int(row.get("MP")),
                    "games_starts":   self._to_int(row.get("Starts")),
                    "minutes":        self._to_int(str(row.get("Min", "0")).replace(",", "")),
                    "goals":          self._to_float(row.get("Gls")),
                    "assists":        self._to_float(row.get("Ast")),
                    "xg":             self._to_float(row.get("xG")),
                    "xag":            self._to_float(row.get("xAG")),
                    "goals_per90":    self._to_float(row.get("Gls_Per 90 Minutes", row.get("G/90"))),
                    "assists_per90":  self._to_float(row.get("Ast_Per 90 Minutes", row.get("A/90"))),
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

        df = self._parse_table(html, "stats_passing")
        if df is None:
            return []

        results = []
        for _, row in df.iterrows():
            try:
                results.append({
                    "name":            str(row.get("Player", "")),
                    "squad":           str(row.get("Squad", "")),
                    "passes_completed": self._to_int(row.get("Cmp")),
                    "passes_pct":      self._to_float(row.get("Cmp%")),
                    "key_passes":      self._to_float(row.get("KP")),     # 关键传球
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

        df = self._parse_table(html, "stats_defense")
        if df is None:
            return []

        results = []
        for _, row in df.iterrows():
            try:
                results.append({
                    "name":            str(row.get("Player", "")),
                    "squad":           str(row.get("Squad", "")),
                    "tackles_won":     self._to_int(row.get("TklW")),
                    "tackles_won_pct": self._to_float(row.get("Tkl%")),
                    "interceptions":   self._to_int(row.get("Int")),
                    "clearances":      self._to_int(row.get("Clr")),
                    "aerials_won":     self._to_int(row.get("Won")),       # 空中球赢得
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

        df = self._parse_table(html, "stats_shooting")
        if df is None:
            return []

        results = []
        for _, row in df.iterrows():
            try:
                results.append({
                    "name":                  str(row.get("Player", "")),
                    "squad":                 str(row.get("Squad", "")),
                    "shots_on_target_pct":   self._to_float(row.get("SoT%")),
                    "shots_per90":           self._to_float(row.get("Sh/90")),
                    "shots_on_target_per90": self._to_float(row.get("SoT/90")),
                    "goals_per_shot":        self._to_float(row.get("G/Sh")),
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

        df = self._parse_table(html, "stats_keeper")
        if df is None:
            return []

        results = []
        for _, row in df.iterrows():
            try:
                results.append({
                    "name":             str(row.get("Player", "")),
                    "squad":            str(row.get("Squad", "")),
                    "gk_save_pct":      self._to_float(row.get("Save%")),
                    "gk_clean_sheets":  self._to_int(row.get("CS")),
                    "gk_psxg":          self._to_float(row.get("PSxG")),    # Post-Shot xG
                    "gk_goals_against": self._to_int(row.get("GA")),
                    "gk_sota":          self._to_int(row.get("SoTA")),      # 面对射正次数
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

    # ── 工具函数 ──────────────────────────────────────────────

    @staticmethod
    def _extract_player_id(row) -> str:
        """尝试从行数据中提取 FBref player ID（需要 HTML 原始链接）"""
        # 在 read_html 模式下无法直接拿到 href，返回空字符串
        # 如需精确 ID 可切换 BeautifulSoup 模式
        return ""

    @staticmethod
    def _to_int(val) -> int:
        try:
            return int(float(str(val).replace(",", "")))
        except (ValueError, TypeError):
            return 0

    @staticmethod
    def _to_float(val) -> float:
        try:
            return float(str(val).replace(",", "").replace("%", ""))
        except (ValueError, TypeError):
            return 0.0


# ── 快速测试入口 ──────────────────────────────────────────────
if __name__ == "__main__":
    import json

    spider = FBrefSpider()
    # 先只测试英超（league_id=9），验证字段后再跑全部
    data = spider.crawl_league(9, "Premier League")
    sample = list(data.values())[:3]
    print(json.dumps(sample, ensure_ascii=False, indent=2))
    print(f"\n共 {len(data)} 名球员")
