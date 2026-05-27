"""
Transfermarkt Spider
采集球员伤停记录、停赛状态、当前俱乐部状态
对应 README §2.2 状态系数：伤停 -0.5 / 停赛 -0.5
"""

import re
import time
import logging
from dataclasses import dataclass
from typing import Optional

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

TM_BASE = "https://www.transfermarkt.com"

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
WC2026_TEAMS = {
    # 欧洲（UEFA, 16席）
    "Germany":      ("fc-deutschland", 3262),
    "France":       ("frankreich", 3377),
    "Spain":        ("spanien", 3375),
    "England":      ("england", 3316),
    "Portugal":     ("portugal", 3373),
    "Netherlands":  ("niederlande", 3374),
    "Belgium":      ("belgien", 3382),
    "Italy":        ("italien", 3376),
    "Croatia":      ("kroatien", 3584),
    "Switzerland":  ("schweiz", 3383),
    "Serbia":       ("serbien", 3765),
    "Austria":      ("oesterreich", 3372),
    "Denmark":      ("daenemark", 3378),
    "Poland":       ("polen", 3380),
    "Ukraine":      ("ukraine", 3384),
    "Turkey":       ("tuerkei", 3385),
    # 南美（CONMEBOL, 6席）
    "Argentina":    ("argentinien", 3379),
    "Brazil":       ("brasilien", 3370),
    "Uruguay":      ("uruguay", 3388),
    "Colombia":     ("kolumbien", 3386),
    "Ecuador":      ("ecuador", 7790),
    "Chile":        ("chile", 3371),
    # 北中美加勒比（CONCACAF, 6席）
    "USA":          ("vereinigte-staaten", 3387),
    "Mexico":       ("mexiko", 3381),
    "Canada":       ("kanada", 3389),
    "Costa Rica":   ("costa-rica", 3391),
    "Panama":       ("panama", 14533),
    "Jamaica":      ("jamaika", 3398),
    # 亚洲（AFC, 8席）
    "Japan":        ("japan", 3413),
    "South Korea":  ("suedkorea", 3414),
    "Saudi Arabia": ("saudi-arabien", 3416),
    "Australia":    ("australien", 3411),
    "Iran":         ("iran", 3415),
    "Iraq":         ("irak", 3418),
    "Qatar":        ("katar", 14234),
    "China":        ("china", 3417),
    # 非洲（CAF, 9席）
    "Morocco":      ("marokko", 3408),
    "Senegal":      ("senegal", 3407),
    "Nigeria":      ("nigeria", 3403),
    "Cameroon":     ("kamerun", 3404),
    "Egypt":        ("aegypten", 3406),
    "Ghana":        ("ghana", 3405),
    "Tunisia":      ("tunesien", 3409),
    "Algeria":      ("algerien", 3402),
    "South Africa": ("suedafrika", 3412),
    # 大洋洲（OFC, 1席）
    "New Zealand":  ("neuseeland", 3421),
}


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

    # ── 球队名单采集 ──────────────────────────────────────────

    def fetch_squad(self, team_slug: str, team_id: int) -> list[dict]:
        """
        采集球队名单页，获取球员基础信息 + TM ID
        URL: /[team-slug]/kader/verein/[id]
        """
        url = f"{TM_BASE}/{team_slug}/kader/verein/{team_id}"
        logger.info(f"[Squad] {url}")
        soup = self._get(url)
        if soup is None:
            return []

        players = []
        # 名单表格
        table = soup.select_one("table.items")
        if table is None:
            logger.warning(f"未找到名单表格: {url}")
            return []

        for row in table.select("tr.odd, tr.even"):
            try:
                # 球员姓名与链接
                name_tag = row.select_one("td.hauptlink a")
                if name_tag is None:
                    continue
                name = name_tag.text.strip()
                href = name_tag.get("href", "")
                # /messi/profil/spieler/28003  → player_id = 28003
                player_id = int(re.search(r"/spieler/(\d+)", href).group(1))

                # 国籍（旗帜 alt）
                nat_tags = row.select("td.zentriert img.flaggenrahmen")
                nationality = nat_tags[0]["title"] if nat_tags else ""

                # 位置
                pos_tag = row.select_one("td.zentriert")
                position = pos_tag.text.strip() if pos_tag else ""

                # 市场价值
                value_tag = row.select_one("td.rechts.hauptlink a")
                market_value = value_tag.text.strip() if value_tag else ""

                players.append({
                    "name":         name,
                    "tm_player_id": player_id,
                    "nationality":  nationality,
                    "position":     position,
                    "market_value": market_value,
                    "profile_url":  f"{TM_BASE}{href}",
                })
            except (AttributeError, ValueError, TypeError) as e:
                logger.debug(f"Row parse error: {e}")

        logger.info(f"  ✓ {len(players)} players in squad")
        return players

    # ── 伤停信息采集 ──────────────────────────────────────────

    def fetch_player_injuries(self, player_id: int, player_name: str = "") -> PlayerInjuryInfo:
        """
        采集单名球员的伤停历史页
        URL: /spieler/verletzungen/spieler/[id]
        """
        url = f"{TM_BASE}/spieler/verletzungen/spieler/{player_id}"
        logger.info(f"[Injury] {player_name or player_id}  {url}")
        soup = self._get(url)

        info = PlayerInjuryInfo(name=player_name, tm_player_id=player_id)
        if soup is None:
            return info

        # ── 当前伤停/停赛状态（页面顶部 badge）
        status_box = soup.select_one("span.verletzungsbox")
        if status_box:
            status_text = status_box.text.strip().lower()
            if "suspended" in status_text or "gesperrt" in status_text:
                info.injury_status  = "suspended"
                info.suspended      = True
            elif "injured" in status_text or "verletzt" in status_text:
                info.injury_status  = "injured"
            elif "doubtful" in status_text or "fraglich" in status_text:
                info.injury_status  = "doubtful"
            info.injury_description = status_box.text.strip()

        # ── 预计复出日期
        return_tag = soup.select_one("span.verletzung-datum-rueckkehr")
        if return_tag:
            info.return_date = return_tag.text.strip()

        # ── 近5场出场记录（停赛也会显示 0 分钟）
        appearances_table = soup.select_one("table#yw1")
        if appearances_table:
            rows = appearances_table.select("tr.odd, tr.even")[:5]
            for row in rows:
                cells = row.select("td")
                if len(cells) < 5:
                    continue
                try:
                    info.recent_appearances.append({
                        "date":    cells[1].text.strip(),
                        "club":    cells[3].text.strip(),
                        "minutes": self._parse_minutes(cells[4].text.strip()),
                        "goals":   self._parse_int(cells[5].text.strip() if len(cells) > 5 else "0"),
                        "assists": self._parse_int(cells[6].text.strip() if len(cells) > 6 else "0"),
                    })
                except Exception as e:
                    logger.debug(f"Appearance row error: {e}")

        return info

    def fetch_team_injuries(self, team_slug: str, team_id: int) -> list[PlayerInjuryInfo]:
        """
        采集球队当前全部伤停球员列表
        URL: /[team-slug]/sperren-und-verletzte/verein/[id]
        """
        url = f"{TM_BASE}/{team_slug}/sperren-und-verletzte/verein/{team_id}"
        logger.info(f"[Team Injuries] {url}")
        soup = self._get(url)
        if soup is None:
            return []

        results = []
        table = soup.select_one("table.items")
        if table is None:
            return results

        for row in table.select("tr.odd, tr.even"):
            try:
                name_tag = row.select_one("td.hauptlink a")
                if name_tag is None:
                    continue
                name = name_tag.text.strip()
                href = name_tag.get("href", "")
                player_id = int(re.search(r"/spieler/(\d+)", href).group(1))

                # 伤停原因
                reason_tag = row.select("td")[3] if len(row.select("td")) > 3 else None
                reason = reason_tag.text.strip() if reason_tag else ""

                # 是否停赛
                suspended = "suspended" in reason.lower() or "gesperrt" in reason.lower()

                # 预计复出
                return_tag = row.select("td")[-1] if row.select("td") else None
                return_date = return_tag.text.strip() if return_tag else ""

                info = PlayerInjuryInfo(
                    name               = name,
                    tm_player_id       = player_id,
                    injury_status      = "suspended" if suspended else "injured",
                    injury_description = reason,
                    return_date        = return_date,
                    suspended          = suspended,
                )
                results.append(info)
            except Exception as e:
                logger.debug(f"Row parse error: {e}")

        logger.info(f"  ✓ {len(results)} injured/suspended players")
        return results

    # ── 批量采集48支球队 ──────────────────────────────────────

    def crawl_all_wc_teams(self) -> dict[str, list]:
        """
        采集所有世界杯参赛球队：
        - 球队名单
        - 当前伤停停赛球员
        返回 {team_name: {"squad": [...], "injuries": [...]}}
        """
        results = {}
        total_teams = len(WC2026_TEAMS)
        for i, (team_name, (slug, tid)) in enumerate(WC2026_TEAMS.items(), 1):
            logger.info(f"\n[{i}/{total_teams}] 采集 {team_name}")
            squad    = self.fetch_squad(slug, tid)
            injuries = self.fetch_team_injuries(slug, tid)
            results[team_name] = {
                "squad":    squad,
                "injuries": [vars(inj) for inj in injuries],
            }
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
