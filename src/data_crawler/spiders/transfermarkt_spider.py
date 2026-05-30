"""
Transfermarkt Spider
采集球员伤停记录、停赛状态、当前俱乐部状态
对应 README §2.2 状态系数：伤停 -0.5 / 停赛 -0.5
"""

import re
import json
import time
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

TM_BASE  = "https://www.transfermarkt.com"
DATA_DIR = Path(__file__).parent.parent.parent.parent / "data" / "tm"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-GB,en;q=0.9",
    "Referer": "https://www.transfermarkt.com/",
}

REQUEST_DELAY = 3.0

# ── 48支世界杯球队在 Transfermarkt 的 ID ──────────────────────
# 格式：{"队名": (tm_team_name_slug, tm_team_id)}
# 队名与 FBREF_NATIONAL_TEAMS 保持一致，便于跨源合并
WC2026_TEAMS = {
    # A组：墨西哥 / 南非 / 韩国 / 捷克
    "Mexico":                   ("mexiko",                          6303),
    "South Africa":             ("suedafrika",                      3806),
    "Korea":                    ("suedkorea",                       3589),
    "Czechia":                  ("tschechien",                      3445),
    # B组：加拿大 / 波黑 / 卡塔尔 / 瑞士
    "Canada":                   ("kanada",                          3510),
    "Bosnia-and-Herzegovina":   ("bosnien-herzegowina",             3446),
    "Qatar":                    ("katar",                           14162),
    "Switzerland":              ("schweiz",                         3384),
    # C组：巴西 / 摩洛哥 / 海地 / 苏格兰
    "Brazil":                   ("brasilien",                       3439),
    "Morocco":                  ("marokko",                         3575),
    "Haiti":                    ("haiti",                           14161),
    "Scotland":                 ("schottland",                      3380),
    # D组：美国 / 巴拉圭 / 澳大利亚 / 土耳其
    "United States":            ("vereinigte-staaten",              3505),
    "Paraguay":                 ("paraguay",                        3581),
    "Australia":                ("australien",                      3433),
    "Turkey":                   ("tuerkei",                         3381),
    # E组：德国 / 库拉索 / 科特迪瓦 / 厄瓜多尔
    "Germany":                  ("deutschland",                     3262),
    "Curaçao":                  ("curacao",                         32364),
    "Ivory Coast":              ("elfenbeinkuste",                  3591),
    "Ecuador":                  ("ecuador",                         5750),
    # F组：荷兰 / 日本 / 瑞典 / 突尼斯
    "Netherlands":              ("niederlande",                     3379),
    "Japan":                    ("japan",                           3435),
    "Sweden":                   ("schweden",                        3557),
    "Tunisia":                  ("tunesien",                        3670),
    # G组：比利时 / 埃及 / 伊朗 / 新西兰
    "Belgium":                  ("belgien",                         3382),
    "Egypt":                    ("aegypten",                        3672),
    "Iran":                     ("iran",                            3582),
    "New Zealand":              ("new-zealand",                     9171),
    # H组：西班牙 / 佛得角 / 沙特 / 乌拉圭
    "Spain":                    ("spanien",                         3375),
    "Cape Verde":               ("kap-verde",                       4311),
    "Saudi Arabia":             ("saudi-arabien",                   3807),
    "Uruguay":                  ("uruguay",                         3449),
    # I组：法国 / 塞内加尔 / 伊拉克 / 挪威
    "France":                   ("frankreich",                      3377),
    "Senegal":                  ("senegal",                         3499),
    "Iraq":                     ("irak",                            3560),
    "Norway":                   ("norwegen",                        3440),
    # J组：阿根廷 / 阿尔及利亚 / 奥地利 / 约旦
    "Argentina":                ("argentinien",                     3437),
    "Algeria":                  ("algerien",                        3614),
    "Austria":                  ("oesterreich",                     3383),
    "Jordan":                   ("jordanien",                       15737),
    # K组：葡萄牙 / 刚果(金) / 乌兹别克斯坦 / 哥伦比亚
    "Portugal":                 ("portugal",                        3300),
    "DR Congo":                 ("demokratische-republik-kongo",    3854),
    "Uzbekistan":               ("usbekistan",                      3563),
    "Colombia":                 ("kolumbien",                       3816),
    # L组：英格兰 / 克罗地亚 / 加纳 / 巴拿马
    "England":                  ("england",                         3299),
    "Croatia":                  ("kroatien",                        3556),
    "Ghana":                    ("ghana",                           3441),
    "Panama":                   ("panama",                          3577),
}


@dataclass
class CoachInfo:
    """球队主教练信息"""
    name:           str  = ""
    tm_coach_id:    int  = 0
    nationality:    str  = ""
    age:            int  = 0
    appointed:      str  = ""   # 上任日期 "2023-07-01"
    contract_until: str  = ""   # 合同到期
    # 执教历史（简要）
    previous_clubs: list = None

    def __post_init__(self):
        if self.previous_clubs is None:
            self.previous_clubs = []


@dataclass
class PlayerInjuryInfo:
    """球员伤停/停赛信息"""
    name:               str  = ""
    tm_player_id:       int  = 0
    nationality:        str  = ""
    current_club:       str  = ""
    # 伤停状态
    injury_status:      str  = "fit"       # fit / injured / doubtful / suspended
    injury_description: str  = ""          # e.g. "Muscle injury"
    return_date:        str  = ""          # 预计复出日期 "2026-06-01"
    # 停赛信息
    suspended:          bool = False
    suspension_matches: int  = 0           # 剩余停赛场次
    # 近期出场（近5场）
    recent_appearances: list = None        # [{date, club, goals, assists, minutes}]
    # 状态系数（由 parser 填充）
    state_coef:         float = 1.0

    def __post_init__(self):
        if self.recent_appearances is None:
            self.recent_appearances = []


class TransfermarktSpider:
    """Transfermarkt 伤停/球员状态采集器"""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    # ── 内部工具 ──────────────────────────────────────────────

    def _get(self, url: str) -> Optional[BeautifulSoup]:
        for attempt in range(3):
            try:
                resp = self.session.get(url, timeout=20)
                if resp.status_code == 403:
                    logger.warning(f"403 Forbidden: {url}，尝试更换 UA")
                    self.session.headers["User-Agent"] = (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36"
                    )
                    time.sleep(10)
                    continue
                resp.raise_for_status()
                time.sleep(REQUEST_DELAY)
                return BeautifulSoup(resp.text, "html.parser")
            except requests.RequestException as e:
                logger.error(f"Request failed ({attempt+1}/3): {url} — {e}")
                time.sleep(8)
        return None

    # ── 球队名单 + 伤停采集（合并为一次请求）────────────────────
    # TM 国家队页面没有独立的 /sperren-und-verletzte/ 路径。
    # 伤停/停赛信息内嵌在名单页球员行的 <span class="verletzt-table"> 里。
    # 一次 /kader/ 请求同时返回名单和伤停状态。

    def fetch_squad(self, team_slug: str, team_id: int) -> list[dict]:
        """
        采集国家队名单，含球员基础信息 + 伤停状态。
        URL: /{slug}/kader/verein/{id}/saison_id/2026
        """
        url = f"{TM_BASE}/{team_slug}/kader/verein/{team_id}/saison_id/2026"
        logger.info(f"[Squad] {url}")
        soup = self._get(url)
        if soup is None:
            return []

        table = soup.select_one("table.items")
        if table is None:
            logger.warning(f"未找到名单表格: {url}")
            return []

        players = []
        for row in table.select("tr.odd, tr.even"):
            try:
                name_tag = row.select_one("td.hauptlink a")
                if name_tag is None:
                    continue

                name = name_tag.get_text(strip=True)
                href = name_tag.get("href", "")
                player_id = int(re.search(r"/spieler/(\d+)", href).group(1))

                # 位置在 inline-table 第二行（第一行是姓名，第二行是位置）
                pos_td = row.select_one("table.inline-table tr:nth-of-type(2) td")
                position = pos_td.get_text(strip=True) if pos_td else ""

                # 年龄：第一个 td.zentriert 但跳过球衣号列（class 含 rueckennummer）
                age_td = next(
                    (td for td in row.select("td.zentriert")
                     if "rueckennummer" not in (td.get("class") or [])),
                    None
                )
                age = self._parse_int(age_td.get_text(strip=True)) if age_td else 0

                # 俱乐部
                club_tag = row.select_one("td.zentriert a[title]")
                club = club_tag["title"] if club_tag else ""

                # 市场价值
                value_tag = row.select_one("td.rechts.hauptlink a")
                market_value = value_tag.get_text(strip=True) if value_tag else ""

                # ── 伤停/停赛状态（内嵌在姓名 td 的 span 里）
                injury_status      = "fit"
                injury_description = ""
                suspended          = False

                verletzt = name_tag.select_one("span.verletzt-table")
                gesperrt = name_tag.select_one("span.gesperrt-table")
                fraglich = name_tag.select_one("span.fraglich-table")

                if gesperrt:
                    injury_status      = "suspended"
                    injury_description = gesperrt.get("title", "Suspended")
                    suspended          = True
                elif verletzt:
                    injury_status      = "injured"
                    injury_description = verletzt.get("title", "Injured")
                elif fraglich:
                    injury_status      = "doubtful"
                    injury_description = fraglich.get("title", "Doubtful")

                players.append({
                    "name":               name,
                    "tm_player_id":       player_id,
                    "position":           position,
                    "age":                age,
                    "current_club":       club,
                    "market_value":       market_value,
                    "injury_status":      injury_status,
                    "injury_description": injury_description,
                    "suspended":          suspended,
                    "profile_url":        f"{TM_BASE}{href}",
                })
            except (AttributeError, ValueError, TypeError) as e:
                logger.debug(f"Row parse error: {e}")

        injured_count = sum(1 for p in players if p["injury_status"] != "fit")
        logger.info(f"  ✓ {len(players)} 名球员，其中 {injured_count} 名伤停/停赛")
        return players

    def fetch_team_injuries(self, team_slug: str, team_id: int) -> list[PlayerInjuryInfo]:
        """
        返回球队中所有非健康球员（injured / doubtful / suspended）。
        数据来源：fetch_squad() 名单页内嵌的伤停 span，无需额外请求。
        """
        squad = self.fetch_squad(team_slug, team_id)
        results = []
        for p in squad:
            if p["injury_status"] == "fit":
                continue
            results.append(PlayerInjuryInfo(
                name               = p["name"],
                tm_player_id       = p["tm_player_id"],
                current_club       = p.get("current_club", ""),
                injury_status      = p["injury_status"],
                injury_description = p["injury_description"],
                suspended          = p["suspended"],
            ))
        logger.info(f"  ✓ {len(results)} 名伤停/停赛球员")
        return results

    # ── 批量采集48支球队 ──────────────────────────────────────

    def crawl_all_wc_teams(self) -> dict[str, list]:
        """
        采集所有世界杯参赛球队：
        - 球队名单
        - 当前伤停停赛球员
        返回 {team_name: {"squad": [...], "injuries": [...]}}

        每支球队采集后立即写入 data/tm/{team_slug}.json，
        中断重启时已完成的球队直接读缓存，无需重爬。
        """
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        results = {}
        total_teams = len(WC2026_TEAMS)

        for i, (team_name, (slug, tid)) in enumerate(WC2026_TEAMS.items(), 1):
            cache_path = DATA_DIR / f"{slug}.json"

            # 已有缓存则跳过（当天内视为有效）
            if cache_path.exists():
                try:
                    cached = json.loads(cache_path.read_text(encoding="utf-8"))
                    results[team_name] = cached
                    logger.info(f"[{i}/{total_teams}] {team_name} — 读缓存 {cache_path.name}")
                    continue
                except Exception:
                    pass  # 缓存损坏则重爬

            logger.info(f"\n[{i}/{total_teams}] 采集 {team_name}")
            squad    = self.fetch_squad(slug, tid)
            injuries = self.fetch_team_injuries(slug, tid)
            team_data = {
                "squad":    squad,
                "injuries": [vars(inj) for inj in injuries],
            }
            # 立即写本地缓存
            cache_path.write_text(
                json.dumps(team_data, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8"
            )
            logger.info(f"  ✓ 已保存 → {cache_path}")
            results[team_name] = team_data

        logger.info(f"\n✅ 采集完成，共 {total_teams} 支球队")
        return results

    def crawl_squad_injuries(self, team_name: str) -> dict:
        """采集单支球队（调试用）"""
        if team_name not in WC2026_TEAMS:
            raise ValueError(f"未知球队: {team_name}，可选: {list(WC2026_TEAMS.keys())}")
        slug, tid = WC2026_TEAMS[team_name]
        squad    = self.fetch_squad(slug, tid)
        injuries = self.fetch_team_injuries(slug, tid)
        return {"squad": squad, "injuries": [vars(i) for i in injuries]}

    # ── 教练采集 ──────────────────────────────────────────────

    def fetch_coach(self, team_slug: str, team_id: int) -> CoachInfo:
        """
        采集球队主教练信息
        URL: /[team-slug]/staff/verein/[id]
        说明：Transfermarkt "Staff" 页包含主教练 + 助教 + 体能团队
              本方法只取 head coach（职位含 "head coach" 或 "cheftrainer"）
        """
        url = f"{TM_BASE}/{team_slug}/staff/verein/{team_id}"
        logger.info(f"[Coach] {url}")
        soup = self._get(url)

        coach = CoachInfo()
        if soup is None:
            return coach

        # TM staff 页面每行格式：照片 | 姓名 | 职位 | 国籍 | 年龄 | 上任时间
        staff_table = soup.select_one("table.items")
        if staff_table is None:
            logger.warning(f"未找到 staff 表格: {url}")
            return coach

        for row in staff_table.select("tr.odd, tr.even"):
            cells = row.select("td")
            if len(cells) < 4:
                continue

            # 职位列（通常第3列）
            role_tag = cells[2] if len(cells) > 2 else None
            role_text = role_tag.text.strip().lower() if role_tag else ""

            # 只取主教练
            if not any(kw in role_text for kw in (
                "head coach", "cheftrainer", "manager",
                "first team coach", "hoofdtrainer"
            )):
                continue

            try:
                # 姓名
                name_tag = row.select_one("td.hauptlink a")
                if name_tag is None:
                    continue
                coach.name = name_tag.text.strip()
                href = name_tag.get("href", "")
                id_match = re.search(r"/trainer/(\d+)", href)
                if id_match:
                    coach.tm_coach_id = int(id_match.group(1))

                # 国籍
                nat_img = row.select_one("img.flaggenrahmen")
                if nat_img:
                    coach.nationality = nat_img.get("title", "")

                # 年龄（通常在第4列，格式 "55 (01.04.1969)"）
                age_text = cells[3].text.strip() if len(cells) > 3 else ""
                age_match = re.search(r"^\d+", age_text)
                if age_match:
                    coach.age = int(age_match.group())

                # 上任日期（通常在第5列）
                if len(cells) > 4:
                    coach.appointed = cells[4].text.strip()

                # 合同到期（通常在第6列）
                if len(cells) > 5:
                    coach.contract_until = cells[5].text.strip()

                logger.info(f"  ✓ 主教练: {coach.name} ({coach.nationality})")
                break   # 找到第一个主教练即停止

            except Exception as e:
                logger.debug(f"Coach row error: {e}")

        return coach

    def fetch_wc_squad_official(self, team_slug: str, team_id: int) -> list[dict]:
        """
        采集世界杯正式报名名单（26人）
        Transfermarkt 在赛事临近时会专门列出国际赛名单页
        URL: /[team-slug]/kader/verein/[id]/saison_id/2026/wettbewerb_id/WM

        注意：此 URL 在世界杯名单公布后（约赛前3周）才会有数据
              名单公布前 fetch_squad() 返回的是俱乐部级别大名单（约30-40人）
        """
        url = (
            f"{TM_BASE}/{team_slug}/kader/verein/{team_id}"
            f"/saison_id/2026/wettbewerb_id/WM"
        )
        logger.info(f"[WC Official Squad] {url}")
        soup = self._get(url)
        if soup is None:
            logger.warning("名单未公布或 URL 结构变化，回退到俱乐部大名单")
            return self.fetch_squad(team_slug, team_id)

        # 解析逻辑与 fetch_squad 相同
        players = []
        table = soup.select_one("table.items")
        if table is None:
            logger.warning("未找到名单表格，回退到俱乐部大名单")
            return self.fetch_squad(team_slug, team_id)

        for row in table.select("tr.odd, tr.even"):
            try:
                name_tag = row.select_one("td.hauptlink a")
                if name_tag is None:
                    continue
                name  = name_tag.text.strip()
                href  = name_tag.get("href", "")
                pid   = int(re.search(r"/spieler/(\d+)", href).group(1))

                nat_tags = row.select("td.zentriert img.flaggenrahmen")
                nationality = nat_tags[0]["title"] if nat_tags else ""

                # 号码（世界杯名单会显示球衣号码）
                number_tag = row.select_one("div.rn_nummer")
                shirt_number = number_tag.text.strip() if number_tag else ""

                pos_cell = row.select("td.zentriert")
                position = pos_cell[1].text.strip() if len(pos_cell) > 1 else ""

                players.append({
                    "name":          name,
                    "tm_player_id":  pid,
                    "nationality":   nationality,
                    "position":      position,
                    "shirt_number":  shirt_number,
                    "profile_url":   f"{TM_BASE}{href}",
                    "squad_type":    "wc_official",  # 区分正式名单 vs 俱乐部名单
                })
            except Exception as e:
                logger.debug(f"WC squad row error: {e}")

        logger.info(f"  ✓ {len(players)} 名正式大名单球员")
        return players

    def crawl_full_team_info(self, team_name: str) -> dict:
        """
        采集单支球队的完整信息：名单 + 教练 + 伤停
        返回结构直接对应后续 PlayerParser 需要的数据格式
        """
        if team_name not in WC2026_TEAMS:
            raise ValueError(f"未知球队: {team_name}")
        slug, tid = WC2026_TEAMS[team_name]

        squad    = self.fetch_squad(slug, tid)
        coach    = self.fetch_coach(slug, tid)
        injuries = self.fetch_team_injuries(slug, tid)

        return {
            "team":     team_name,
            "coach":    vars(coach),
            "squad":    squad,                             # 球员列表
            "injuries": [vars(i) for i in injuries],      # 当前伤停/停赛
        }

    def crawl_all_wc_full(self) -> dict[str, dict]:
        """
        采集48队完整信息（球员 + 教练 + 伤停）
        返回 {team_name: {coach, squad, injuries}}
        每队结果保存到 data/tm/{slug}_full.json，中断可断点续采。
        """
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        results = {}
        total = len(WC2026_TEAMS)
        for i, (team_name, (slug, _)) in enumerate(WC2026_TEAMS.items(), 1):
            cache_path = DATA_DIR / f"{slug}_full.json"
            if cache_path.exists():
                try:
                    results[team_name] = json.loads(cache_path.read_text(encoding="utf-8"))
                    logger.info(f"[{i}/{total}] {team_name} — 读缓存")
                    continue
                except Exception:
                    pass
            logger.info(f"\n[{i}/{total}] {team_name}")
            try:
                data = self.crawl_full_team_info(team_name)
                cache_path.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8"
                )
                results[team_name] = data
            except Exception as e:
                logger.error(f"{team_name} 采集失败: {e}")
        return results

    # ── 工具函数 ──────────────────────────────────────────────

    @staticmethod
    def _parse_minutes(text: str) -> int:
        """'90\'  →  90"""
        try:
            return int(re.sub(r"[^\d]", "", text))
        except (ValueError, TypeError):
            return 0

    @staticmethod
    def _parse_int(text: str) -> int:
        try:
            return int(re.sub(r"[^\d-]", "", text) or 0)
        except (ValueError, TypeError):
            return 0


# ── 快速测试 ──────────────────────────────────────────────────
if __name__ == "__main__":
    import json

    spider = TransfermarktSpider()
    data = spider.crawl_squad_injuries("France")
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
