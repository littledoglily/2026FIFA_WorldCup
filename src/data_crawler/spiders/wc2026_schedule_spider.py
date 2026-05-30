"""
2026 FIFA World Cup 赛程 + 场馆 Spider
数据源：Wikipedia
输出：
  data/wc2026/venues.json   —— 16 个比赛场馆
  data/wc2026/schedule.json —— 完整赛程（含北京时间）
"""

import re
import json
import time
import logging
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

BASE_WIKI  = "https://en.wikipedia.org/wiki"
DATA_DIR   = Path(__file__).parent.parent.parent.parent / "data" / "wc2026"
REQUEST_DELAY = 2.0

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,*/*",
}

BEIJING_TZ = timezone(timedelta(hours=8))

# 2026 WC 共 12 个小组 A-L
GROUPS = list("ABCDEFGHIJKL")

# 淘汰赛阶段关键词 → 标准名称
KNOCKOUT_STAGE_MAP = [
    ("round of 32",    "Round of 32"),
    ("round of 16",    "Round of 16"),
    ("quarter-final",  "Quarterfinal"),
    ("quarterfinal",   "Quarterfinal"),
    ("semi-final",     "Semifinal"),
    ("semifinal",      "Semifinal"),
    ("third place",    "Third place"),
    ("final",          "Final"),          # 放最后，避免误匹配 semi-final
]

# 墨西哥/加拿大城市（其余视为美国）
MEXICO_CITIES = {"Mexico City", "Guadalajara", "Monterrey", "Zapopan", "Guadalupe"}
CANADA_CITIES = {"Toronto", "Vancouver"}


class WC2026ScheduleSpider:
    """2026 世界杯赛程 + 场馆爬取器（数据源：Wikipedia）"""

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
                logger.warning(f"({attempt+1}/3) {url} — {e}")
                time.sleep(5)
        return None

    @staticmethod
    def _to_beijing(date_str: str, time_str: str, tz_offset: int) -> tuple[str, str]:
        """
        date_str  : "2026-06-11"
        time_str  : "1:00 p.m."  /  "8:00 p.m."
        tz_offset : -6
        返回      : (beijing_str, utc_str)  均为 "YYYY-MM-DD HH:MM" 格式
        """
        # "1:00 p.m." → "1:00 PM"
        t = re.sub(r'\s+', ' ', time_str.replace(".", "")).strip().upper()
        for fmt in ("%Y-%m-%d %I:%M %p", "%Y-%m-%d %I:%M%p"):
            try:
                dt_local = datetime.strptime(f"{date_str} {t}", fmt)
                break
            except ValueError:
                continue
        else:
            return "", ""

        local_tz    = timezone(timedelta(hours=tz_offset))
        dt_utc      = dt_local.replace(tzinfo=local_tz).astimezone(timezone.utc)
        dt_beijing  = dt_utc.astimezone(BEIJING_TZ)
        return (
            dt_beijing.strftime("%Y-%m-%d %H:%M"),
            dt_utc.strftime("%Y-%m-%d %H:%M"),
        )

    @staticmethod
    def _parse_box(box, stage: str, group: str | None) -> dict | None:
        """解析一个 <div class="footballbox"> 元素"""
        try:
            # ── 日期（机读）
            date_span = box.find("span", class_="bday")
            date_str  = date_span.get_text(strip=True) if date_span else ""

            # ── 时间 + UTC 时区偏移
            time_local, tz_offset = "", 0
            ftime = box.find("div", class_="ftime")
            if ftime:
                text = ftime.get_text(" ", strip=True)
                t_m  = re.search(r'(\d{1,2}:\d{2}\s*(?:a\.m\.|p\.m\.))', text, re.I)
                tz_m = re.search(r'UTC\s*([−\-+]\d+)', text)
                if t_m:
                    time_local = t_m.group(1).strip()
                if tz_m:
                    tz_offset = int(tz_m.group(1).replace("−", "-"))

            # ── 主队 / 客队
            home_tag = box.find("th", class_="fhome")
            away_tag = box.find("th", class_="faway")
            home = (home_tag.find("span", itemprop="name") or home_tag).get_text(strip=True) if home_tag else ""
            away = (away_tag.find("span", itemprop="name") or away_tag).get_text(strip=True) if away_tag else ""

            # ── 比赛编号（Match N → "M001"）
            score_tag = box.find("th", class_="fscore")
            match_id  = ""
            if score_tag:
                m = re.search(r'Match\s+(\d+)', score_tag.get_text(strip=True), re.I)
                if m:
                    match_id = f"M{int(m.group(1)):03d}"

            # ── 场馆 + 城市（出现在 "Report N" 之后）
            venue, city = "", ""
            box_text   = box.get_text(separator="|", strip=True)
            report_m   = re.search(r'Report\s+\d+', box_text)
            if report_m:
                after = box_text[report_m.end():]
                parts = [p.strip() for p in after.split("|")
                         if p.strip() and p.strip() not in ("]", "[", ",")]
                if len(parts) >= 2:
                    venue = parts[0].rstrip(",").strip()
                    city  = parts[1].lstrip(",").strip()
                elif len(parts) == 1 and "," in parts[0]:
                    venue, city = [x.strip() for x in parts[0].split(",", 1)]

            # ── 时间转换 → 北京时间
            dt_beijing, dt_utc = "", ""
            if date_str and time_local:
                dt_beijing, dt_utc = WC2026ScheduleSpider._to_beijing(
                    date_str, time_local, tz_offset
                )

            return {
                "match_id":          match_id,
                "stage":             stage,
                "group":             group,
                "date":              date_str,
                "time_local":        time_local,
                "tz_offset":         tz_offset,
                "datetime_utc":      dt_utc,
                "datetime_beijing":  dt_beijing,
                "home_team":         home,
                "away_team":         away,
                "venue":             venue,
                "city":              city,
            }
        except Exception as e:
            logger.debug(f"_parse_box error: {e}")
            return None

    # ── 场馆 ──────────────────────────────────────────────────

    def fetch_venues(self) -> list[dict]:
        """从 Wikipedia WC2026 主页爬取 16 个比赛场馆"""
        url = f"{BASE_WIKI}/2026_FIFA_World_Cup"
        logger.info(f"[Venues] {url}")
        resp = self._get(url)
        if resp is None:
            return []

        soup   = BeautifulSoup(resp.text, "html.parser")
        tables = soup.find_all("table", class_=lambda c: c and "wikitable" in c)

        venues = []
        for t in tables:
            rows   = t.find_all("tr")
            if not rows:
                continue
            header = [th.get_text(strip=True) for th in rows[0].find_all(["th", "td"])]
            if "Stadium" not in header and "Capacity" not in header:
                continue

            for row in rows[1:]:
                cells = [td.get_text(strip=True) for td in row.find_all(["th", "td"])]
                if len(cells) < 3:
                    continue

                # 城市（去掉括号注释和换行）
                city_raw = cells[0]
                city     = re.split(r'[\(\n]', city_raw)[0].strip()

                # 场馆名（去掉 [注释] 和括号别名）
                venue_raw = cells[1]
                venue     = re.sub(r'\[.*?\]', '', venue_raw).split("(")[0].strip()
                alt_m     = re.search(r'\(([^)]+)\)', re.sub(r'\[.*?\]', '', venue_raw))
                alt_name  = alt_m.group(1).strip() if alt_m else ""

                # 容量（取数字）
                cap_raw  = cells[2]
                capacity = int(re.sub(r'[^\d]', '', cap_raw)) if re.search(r'\d', cap_raw) else 0

                # 国家推断
                country = "USA"
                if any(c in city for c in MEXICO_CITIES):
                    country = "Mexico"
                elif any(c in city for c in CANADA_CITIES):
                    country = "Canada"

                venues.append({
                    "venue":    venue,
                    "alt_name": alt_name,
                    "city":     city,
                    "country":  country,
                    "capacity": capacity,
                })

        logger.info(f"  ✓ {len(venues)} 个场馆")
        return venues

    # ── 小组赛 ────────────────────────────────────────────────

    def fetch_group_matches(self, group: str) -> list[dict]:
        """爬取单个小组（A-L）的全部比赛"""
        url  = f"{BASE_WIKI}/2026_FIFA_World_Cup_Group_{group}"
        logger.info(f"[Group {group}] {url}")
        resp = self._get(url)
        if resp is None:
            return []

        soup    = BeautifulSoup(resp.text, "html.parser")
        boxes   = soup.find_all("div", class_="footballbox")
        matches = []
        for box in boxes:
            m = self._parse_box(box, stage=f"Group {group}", group=group)
            if m and m.get("home_team"):
                matches.append(m)

        logger.info(f"  ✓ {len(matches)} 场")
        return matches

    # ── 淘汰赛 ────────────────────────────────────────────────

    def fetch_knockout_matches(self) -> list[dict]:
        """爬取淘汰赛全部比赛（Round of 32 → Final）"""
        url  = f"{BASE_WIKI}/2026_FIFA_World_Cup_knockout_stage"
        logger.info(f"[Knockout] {url}")
        resp = self._get(url)
        if resp is None:
            return []

        soup          = BeautifulSoup(resp.text, "html.parser")
        current_stage = "Knockout"
        matches       = []

        for tag in soup.find_all(["h2", "h3", "h4", "div"]):
            if tag.name in ("h2", "h3", "h4"):
                heading = tag.get_text(strip=True).lower()
                for keyword, name in KNOCKOUT_STAGE_MAP:
                    if keyword in heading:
                        current_stage = name
                        break
            elif tag.name == "div" and "footballbox" in " ".join(tag.get("class", [])):
                m = self._parse_box(tag, stage=current_stage, group=None)
                if m and m.get("home_team"):
                    matches.append(m)

        logger.info(f"  ✓ {len(matches)} 场淘汰赛")
        return matches

    # ── 完整爬取 ──────────────────────────────────────────────

    def crawl(self) -> dict:
        """完整流程：场馆 + 小组赛（A-L）+ 淘汰赛 → 写文件"""
        DATA_DIR.mkdir(parents=True, exist_ok=True)

        # 场馆
        venues = self.fetch_venues()
        time.sleep(REQUEST_DELAY)

        # 小组赛
        all_matches: list[dict] = []
        for group in GROUPS:
            all_matches.extend(self.fetch_group_matches(group))
            time.sleep(REQUEST_DELAY)

        # 淘汰赛
        all_matches.extend(self.fetch_knockout_matches())

        # 按 match_id 排序（M001 → M104）
        all_matches.sort(key=lambda x: x.get("match_id") or "M999")

        # 写文件
        venues_path   = DATA_DIR / "venues.json"
        schedule_path = DATA_DIR / "schedule.json"

        venues_path.write_text(
            json.dumps(venues, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        schedule_path.write_text(
            json.dumps(all_matches, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        logger.info(f"✅ 场馆 {len(venues)} 个 → {venues_path}")
        logger.info(f"✅ 赛程 {len(all_matches)} 场 → {schedule_path}")
        return {"venues": venues, "matches": all_matches}

    def load(self) -> dict:
        """读本地缓存，不存在则自动爬取"""
        sp = DATA_DIR / "schedule.json"
        vp = DATA_DIR / "venues.json"
        if sp.exists() and vp.exists():
            return {
                "matches": json.loads(sp.read_text(encoding="utf-8")),
                "venues":  json.loads(vp.read_text(encoding="utf-8")),
            }
        return self.crawl()


# ── CLI ──────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s"
    )

    parser = argparse.ArgumentParser(description="2026 WC 赛程 + 场馆爬虫")
    parser.add_argument("--venues-only", action="store_true", help="只爬场馆")
    parser.add_argument("--group",       metavar="A-L",       help="只爬指定小组，如 --group A")
    args = parser.parse_args()

    spider = WC2026ScheduleSpider()

    if args.venues_only:
        venues = spider.fetch_venues()
        print(f"\n{'场馆':<35} {'城市':<20} {'国家':<8} {'容量':>8}")
        print("─" * 75)
        for v in venues:
            print(f"{v['venue']:<35} {v['city']:<20} {v['country']:<8} {v['capacity']:>8,}")

    elif args.group:
        matches = spider.fetch_group_matches(args.group.upper())
        print(f"\nGroup {args.group.upper()} — {len(matches)} 场")
        print(f"{'编号':<6} {'北京时间':<18} {'主队':<22} {'客队':<22} {'场馆'}")
        print("─" * 90)
        for m in matches:
            print(f"{m['match_id']:<6} {m['datetime_beijing']:<18} "
                  f"{m['home_team']:<22} {m['away_team']:<22} {m['venue']}")

    else:
        result = spider.crawl()
        matches = result["matches"]
        venues  = result["venues"]
        print(f"\n总计：{len(venues)} 个场馆，{len(matches)} 场比赛")
        print(f"\n前5场：")
        print(f"{'编号':<6} {'阶段':<12} {'北京时间':<18} {'主队':<22} {'客队':<22} {'场馆'}")
        print("─" * 100)
        for m in matches[:5]:
            print(f"{m['match_id']:<6} {m['stage']:<12} {m['datetime_beijing']:<18} "
                  f"{m['home_team']:<22} {m['away_team']:<22} {m['venue']}")
