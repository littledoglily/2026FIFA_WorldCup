"""
国家队近期比赛成绩 Spider
数据源：national-football-teams.com（静态 HTML，无需 JS）
采集字段：date, home_team, away_team, home_goals, away_goals, result (W/D/L), competition
输出：data/nt_results/{team_name}.json（每队最近 N 场）
"""

import re
import json
import time
import logging
from pathlib import Path

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

BASE_URL       = "https://www.national-football-teams.com"
DATA_DIR       = Path(__file__).parent.parent.parent.parent / "data" / "nt_results"
REQUEST_DELAY  = 1.0
DEFAULT_RECENT = 5   # 默认取最近 N 场

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,*/*",
    "Referer": "https://www.national-football-teams.com/",
}

# WC 队名 → 网站表格内实际显示的主/客队名称（仅需要映射不同名的球队）
NFT_DISPLAY_NAME: dict[str, str] = {
    "Korea":                  "South Korea",
    "United States":          "USA",
    "Bosnia-and-Herzegovina": "Bosnia & Herzegovina",
}

# WC 2026 参赛球队 → (NFT country_id, NFT slug)
# URL 格式：/country/{id}/{year}/{slug}.html
NFT_TEAMS: dict[str, tuple[int, str]] = {
    "Algeria":                (3,   "Algeria"),
    "Argentina":              (9,   "Argentina"),
    "Australia":              (12,  "Australia"),
    "Austria":                (13,  "Austria"),
    "Belgium":                (20,  "Belgium"),
    "Bosnia-and-Herzegovina": (26,  "Bosnia_Herzegovina"),
    "Brazil":                 (28,  "Brazil"),
    "Canada":                 (36,  "Canada"),
    "Cape Verde":             (37,  "Cape_Verde"),
    "Colombia":               (43,  "Colombia"),
    "Croatia":                (47,  "Croatia"),
    "Curaçao":                (280, "Curacao"),
    "Czechia":                (50,  "Czechia"),
    "DR Congo":               (55,  "Dr_Congo"),
    "Ecuador":                (56,  "Ecuador"),
    "Egypt":                  (57,  "Egypt"),
    "England":                (59,  "England"),
    "France":                 (67,  "France"),
    "Germany":                (71,  "Germany"),
    "Ghana":                  (72,  "Ghana"),
    "Haiti":                  (81,  "Haiti"),
    "Iran":                   (88,  "Iran"),
    "Iraq":                   (89,  "Iraq"),
    "Ivory Coast":            (209, "Ivory_Coast"),
    "Japan":                  (94,  "Japan"),
    "Jordan":                 (95,  "Jordan"),
    "Korea":                  (173, "South_Korea"),
    "Mexico":                 (121, "Mexico"),
    "Morocco":                (125, "Morocco"),
    "Netherlands":            (129, "Netherlands"),
    "New Zealand":            (132, "New_Zealand"),
    "Norway":                 (138, "Norway"),
    "Panama":                 (142, "Panama"),
    "Paraguay":               (144, "Paraguay"),
    "Portugal":               (148, "Portugal"),
    "Qatar":                  (150, "Qatar"),
    "Saudi Arabia":           (161, "Saudi_Arabia"),
    "Scotland":               (162, "Scotland"),
    "Senegal":                (163, "Senegal"),
    "South Africa":           (172, "South_Africa"),
    "Spain":                  (174, "Spain"),
    "Sweden":                 (179, "Sweden"),
    "Switzerland":            (180, "Switzerland"),
    "Tunisia":                (190, "Tunisia"),
    "Turkey":                 (192, "Turkey"),
    "United States":          (200, "Usa"),
    "Uruguay":                (198, "Uruguay"),
    "Uzbekistan":             (201, "Uzbekistan"),
}


class NTResultsSpider:
    """国家队近期比赛成绩爬取器（数据源：national-football-teams.com）"""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    # ── 内部工具 ──────────────────────────────────────────────

    def _get(self, url: str):
        for attempt in range(3):
            try:
                resp = self.session.get(url, timeout=15, allow_redirects=True)
                resp.raise_for_status()
                return resp
            except requests.RequestException as e:
                logger.warning(f"({attempt+1}/3) {url} — {e}")
                time.sleep(5)
        return None

    @staticmethod
    def _parse_score(raw: str) -> tuple[int, int] | None:
        """
        解析比分字符串，例如：
          "1:2cBrazil vs. France"  → (1, 2)
          "2:0(5:4)cFrance vs. Croatia"  → 常规时间 2:0，点球 5:4 → 取常规 (2, 0)
          "0:0cFrance vs. Israel"  → (0, 0)
        """
        m = re.match(r'^(\d+):(\d+)', raw.strip())
        if m:
            return int(m.group(1)), int(m.group(2))
        return None

    @staticmethod
    def _result(team: str, home: str, score: tuple[int, int]) -> str:
        """根据主客队、比分得出该队胜平负（处理 NFT 显示名与 WC 队名不一致的情况）"""
        hg, ag = score
        display = NFT_DISPLAY_NAME.get(team, team)
        is_home = display == home
        if is_home:
            if hg > ag: return "W"
            if hg < ag: return "L"
            return "D"
        else:
            if ag > hg: return "W"
            if ag < hg: return "L"
            return "D"

    def _fetch_year(self, cid: int, slug: str, year: int) -> list[dict]:
        """抓取某年的全部比赛行，按日期升序"""
        url = f"{BASE_URL}/country/{cid}/{year}/{slug}.html"
        resp = self._get(url)
        if resp is None:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        matches = []
        for t in soup.find_all("table"):
            cls = " ".join(t.get("class", []))
            if "matches" not in cls:
                continue
            rows = t.find_all("tr")[1:]   # 跳过表头
            for tr in rows:
                cells = [td.get_text(strip=True) for td in tr.find_all(["th", "td"])]
                if len(cells) < 4 or not re.match(r'\d{4}-\d{2}-\d{2}', cells[0]):
                    continue
                score_raw = cells[3]
                score = self._parse_score(score_raw)
                if score is None:
                    continue
                matches.append({
                    "date":        cells[0],
                    "home_team":   cells[1],
                    "away_team":   cells[2],
                    "home_goals":  score[0],
                    "away_goals":  score[1],
                    "competition": cells[4] if len(cells) > 4 else "",
                    "stadium":     cells[5] if len(cells) > 5 else "",
                })
            break   # 只处理第一个 matches 表
        return matches

    # ── 核心接口 ──────────────────────────────────────────────

    def fetch_recent(self, team_name: str, n: int = DEFAULT_RECENT) -> list[dict]:
        """
        爬取指定队最近 n 场比赛，结果中含 result(W/D/L) 字段
        优先取 2026 年数据，不足则回溯 2025、2024 年
        """
        entry = NFT_TEAMS.get(team_name)
        if entry is None:
            logger.warning(f"未在 NFT_TEAMS 中找到 {team_name}")
            return []

        cid, slug = entry
        all_matches: list[dict] = []

        for year in [2026, 2025, 2024]:
            rows = self._fetch_year(cid, slug, year)
            all_matches = rows + all_matches   # 较新年份追加到前面
            time.sleep(REQUEST_DELAY)
            if len(all_matches) >= n:
                break

        # 最近 n 场（按日期降序后取前 n）
        all_matches.sort(key=lambda x: x["date"], reverse=True)
        recent = all_matches[:n]

        # 补充 result 字段
        for m in recent:
            score = (m["home_goals"], m["away_goals"])
            m["result"] = self._result(team_name, m["home_team"], score)

        logger.info(f"  {team_name}: {len(recent)} 场（最近）")
        return recent

    def crawl_all(self, n: int = DEFAULT_RECENT) -> dict[str, list[dict]]:
        """爬取全部 48 支球队，保存 JSON，返回完整字典"""
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        result: dict[str, list[dict]] = {}

        for i, team in enumerate(NFT_TEAMS, 1):
            logger.info(f"[{i}/{len(NFT_TEAMS)}] {team}")
            matches = self.fetch_recent(team, n)
            result[team] = matches
            out = DATA_DIR / f"{team.replace(' ', '_').replace('/', '-')}.json"
            out.write_text(json.dumps(matches, ensure_ascii=False, indent=2), encoding="utf-8")
            time.sleep(REQUEST_DELAY)

        logger.info(f"✅ 全部 {len(result)} 支球队近期成绩已保存 → {DATA_DIR}")
        return result

    def load(self, team_name: str) -> list[dict]:
        """读本地缓存，不存在则实时爬取"""
        fname = team_name.replace(" ", "_").replace("/", "-")
        cache = DATA_DIR / f"{fname}.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        return self.fetch_recent(team_name)

    def load_all(self) -> dict[str, list[dict]]:
        """读取所有已缓存的球队数据，缺失的实时爬取"""
        result: dict[str, list[dict]] = {}
        missing = []
        for team in NFT_TEAMS:
            fname = team.replace(" ", "_").replace("/", "-")
            cache = DATA_DIR / f"{fname}.json"
            if cache.exists():
                result[team] = json.loads(cache.read_text(encoding="utf-8"))
            else:
                missing.append(team)

        if missing:
            logger.info(f"缓存缺失 {len(missing)} 支球队，开始爬取…")
            for team in missing:
                result[team] = self.fetch_recent(team)
                time.sleep(REQUEST_DELAY)

        return result


# ── CLI ──────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s"
    )

    parser = argparse.ArgumentParser(description="国家队近期成绩爬虫")
    parser.add_argument("--team",  metavar="TEAM",  help="只爬指定球队，如 --team France")
    parser.add_argument("--n",     type=int, default=DEFAULT_RECENT, help="最近 N 场（默认5）")
    parser.add_argument("--all",   action="store_true", help="爬取全部 48 支球队")
    args = parser.parse_args()

    spider = NTResultsSpider()

    if args.team:
        matches = spider.fetch_recent(args.team, args.n)
        print(f"\n{args.team} 最近 {len(matches)} 场：")
        print(f"{'日期':<12} {'主队':<22} {'客队':<22} {'比分':>5}  {'赛事'}")
        print("─" * 85)
        for m in matches:
            score = f"{m['home_goals']}:{m['away_goals']}"
            print(f"{m['date']:<12} {m['home_team']:<22} {m['away_team']:<22} "
                  f"{score:>5} ({m['result']})  {m['competition'][:35]}")

    elif args.all:
        all_data = spider.crawl_all(args.n)
        print(f"\n✅ 共 {len(all_data)} 支球队：")
        for team, matches in sorted(all_data.items()):
            record = "".join(m["result"] for m in matches)
            print(f"  {team:<30} {record}")

    else:
        parser.print_help()
