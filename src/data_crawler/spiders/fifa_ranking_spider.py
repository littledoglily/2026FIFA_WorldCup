"""
FIFA 排名 Spider
数据源：football-ranking.com（镜像 FIFA 官方排名，每日更新）
采集字段：rank, country_name, country_code, points, previous_points, previous_rank, rank_change
输出：data/fifa_ranking/rankings.json
"""

import re
import json
import time
import logging
from pathlib import Path

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

BASE_URL  = "https://football-ranking.com"
DATA_DIR  = Path(__file__).parent.parent.parent.parent / "data" / "fifa_ranking"
TOTAL_PAGES   = 5
REQUEST_DELAY = 2.0

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    "Referer": "https://football-ranking.com/",
}

# FIFA 三字母代码 → FBREF_NATIONAL_TEAMS / WC2026_TEAMS 队名映射
# 只包含2026世界杯参赛球队
FIFA_CODE_TO_NAME: dict[str, str] = {
    "MEX": "Mexico",
    "RSA": "South Africa",
    "KOR": "Korea",
    "CZE": "Czechia",
    "CAN": "Canada",
    "BIH": "Bosnia-and-Herzegovina",
    "QAT": "Qatar",
    "SUI": "Switzerland",
    "BRA": "Brazil",
    "MAR": "Morocco",
    "HAI": "Haiti",
    "SCO": "Scotland",
    "USA": "United States",
    "PAR": "Paraguay",
    "AUS": "Australia",
    "TUR": "Turkey",
    "GER": "Germany",
    "CUW": "Curaçao",
    "CIV": "Ivory Coast",
    "ECU": "Ecuador",
    "NED": "Netherlands",
    "JPN": "Japan",
    "SWE": "Sweden",
    "TUN": "Tunisia",
    "BEL": "Belgium",
    "EGY": "Egypt",
    "IRN": "Iran",
    "NZL": "New Zealand",
    "ESP": "Spain",
    "CPV": "Cape Verde",
    "KSA": "Saudi Arabia",
    "URU": "Uruguay",
    "FRA": "France",
    "SEN": "Senegal",
    "IRQ": "Iraq",
    "NOR": "Norway",
    "ARG": "Argentina",
    "ALG": "Algeria",
    "AUT": "Austria",
    "JOR": "Jordan",
    "POR": "Portugal",
    "COD": "DR Congo",
    "UZB": "Uzbekistan",
    "COL": "Colombia",
    "ENG": "England",
    "CRO": "Croatia",
    "GHA": "Ghana",
    "PAN": "Panama",
}


class FIFARankingSpider:
    """FIFA 世界排名爬取器（数据源：football-ranking.com）"""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    # ── 内部工具 ──────────────────────────────────────────────

    def _get(self, url: str):
        for attempt in range(3):
            try:
                resp = self.session.get(url, timeout=15)
                resp.raise_for_status()
                return resp
            except requests.RequestException as e:
                logger.warning(f"请求失败 ({attempt+1}/3): {url} — {e}")
                time.sleep(5)
        return None

    @staticmethod
    def _parse_row(cells: list[str]) -> dict | None:
        """解析一行表格数据，返回排名 dict 或 None"""
        if len(cells) < 5:
            return None
        # 格式："France(FRA)" 或 "Korea Republic(KOR)"
        m = re.match(r'^(.+?)\(([A-Z]{2,3})\)\s*$', cells[1])
        if not m:
            return None
        try:
            rank      = int(cells[0])
            prev_rank = int(cells[4])
            return {
                "rank":            rank,
                "country_name":    m.group(1).strip(),
                "country_code":    m.group(2),
                "points":          float(cells[2].replace(",", "")),
                "previous_points": float(cells[3].replace(",", "")),
                "previous_rank":   prev_rank,
                "rank_change":     prev_rank - rank,   # 正数=排名上升
            }
        except (ValueError, TypeError):
            return None

    # ── 核心爬取 ──────────────────────────────────────────────

    def _fetch_page(self, page: int) -> list[dict]:
        """抓取单页排名，返回该页所有球队数据"""
        url = (
            f"{BASE_URL}/fifa-world-rankings"
            if page == 1
            else f"{BASE_URL}/fifa-rankings?page={page}"
        )
        logger.info(f"[page {page}/{TOTAL_PAGES}] {url}")

        resp = self._get(url)
        if resp is None:
            return []

        soup  = BeautifulSoup(resp.text, "html.parser")
        table = soup.find("table")
        if table is None:
            logger.warning(f"第{page}页未找到表格")
            return []

        rows = []
        for tr in table.find_all("tr")[1:]:   # 跳过表头
            cells = [td.get_text(strip=True) for td in tr.find_all("td")]
            entry = self._parse_row(cells)
            if entry:
                rows.append(entry)
        return rows

    def fetch_all(self) -> list[dict]:
        """爬取全部 5 页，返回约 210 支球队排名列表"""
        all_rankings: list[dict] = []
        for page in range(1, TOTAL_PAGES + 1):
            rows = self._fetch_page(page)
            all_rankings.extend(rows)
            logger.info(f"  ✓ 第{page}页 {len(rows)} 条，累计 {len(all_rankings)} 条")
            if page < TOTAL_PAGES:
                time.sleep(REQUEST_DELAY)
        return all_rankings

    def crawl(self) -> list[dict]:
        """完整流程：爬取 → 保存 → 返回"""
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        rankings = self.fetch_all()
        if not rankings:
            logger.error("未获取到任何排名数据")
            return []

        out_path = DATA_DIR / "rankings.json"
        out_path.write_text(
            json.dumps(rankings, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
        logger.info(f"✅ {len(rankings)} 支球队排名 → {out_path}")
        return rankings

    # ── 查询接口 ──────────────────────────────────────────────

    def load(self) -> list[dict]:
        """读取本地缓存，不存在则自动爬取"""
        cache = DATA_DIR / "rankings.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        return self.crawl()

    def get_wc_rankings(self, rankings: list[dict] | None = None) -> dict[str, dict]:
        """
        返回 48 支世界杯参赛球队的排名信息。
        key = FBREF_NATIONAL_TEAMS / WC2026_TEAMS 中使用的队名（英文）
        """
        if rankings is None:
            rankings = self.load()

        result: dict[str, dict] = {}
        for entry in rankings:
            code = entry["country_code"]
            name = FIFA_CODE_TO_NAME.get(code)
            if name:
                result[name] = entry
        return result

    def get_rank(self, team_name: str, rankings: list[dict] | None = None) -> int:
        """返回指定球队当前排名，未找到返回 999"""
        wc = self.get_wc_rankings(rankings)
        return wc.get(team_name, {}).get("rank", 999)

    def get_points(self, team_name: str, rankings: list[dict] | None = None) -> float:
        """返回指定球队当前 FIFA 积分，未找到返回 0.0"""
        wc = self.get_wc_rankings(rankings)
        return wc.get(team_name, {}).get("points", 0.0)


# ── CLI ──────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s"
    )

    parser = argparse.ArgumentParser(description="FIFA 排名爬虫")
    parser.add_argument("--wc-only", action="store_true",
                        help="只显示48支世界杯球队排名")
    args = parser.parse_args()

    spider   = FIFARankingSpider()
    rankings = spider.crawl()

    if args.wc_only:
        wc = spider.get_wc_rankings(rankings)
        print(f"\n{'队名':<28} {'排名':>4}  {'积分':>8}  {'上期排名':>6}  {'变化':>4}")
        print("─" * 60)
        for name, r in sorted(wc.items(), key=lambda x: x[1]["rank"]):
            change = f"+{r['rank_change']}" if r['rank_change'] > 0 else str(r['rank_change'])
            print(f"{name:<28} {r['rank']:>4}  {r['points']:>8.2f}  "
                  f"{r['previous_rank']:>6}  {change:>4}")
        print(f"\n共 {len(wc)}/48 支世界杯球队")
    else:
        print(f"\n共爬取 {len(rankings)} 支球队排名")
        print(f"第1名: {rankings[0]['country_name']} "
              f"({rankings[0]['country_code']}) — {rankings[0]['points']} 分")
