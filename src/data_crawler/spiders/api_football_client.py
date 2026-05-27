"""
API-Football Client (via RapidAPI)
用于世界杯开赛后采集：
  - 近期比赛球员数据（进球/助攻/评分）
  - 球员赛季统计
  - 实时赛况（比分/事件）
  - 球员伤停状态

文档: https://www.api-football.com/documentation-v3
"""

import time
import logging
from dataclasses import dataclass, field
from typing import Optional, Any

import requests

logger = logging.getLogger(__name__)

RAPIDAPI_HOST = "api-football-v1.p.rapidapi.com"
BASE_URL      = f"https://{RAPIDAPI_HOST}/v3"

# 2026 FIFA World Cup 赛事 ID（RapidAPI 中的 league_id，世界杯每届不同，赛前需确认）
WC2026_LEAGUE_ID = 1   # FIFA World Cup（ID 每届一致）
WC2026_SEASON    = 2026

# 主要联赛 ID（采集球员赛季数据用）
LEAGUE_IDS = {
    "Premier League":    39,
    "La Liga":           140,
    "Bundesliga":        78,
    "Serie A":           135,
    "Ligue 1":           61,
    "Eredivisie":        88,
    "Primeira Liga":     94,
    "MLS":               253,
    "Brasileirao":       71,
    "Argentine Primera": 128,
    "Saudi Pro League":  307,
    "J1 League":         98,
}

REQUEST_DELAY  = 1.5   # 免费版 10 req/min，商业版可调低
MAX_RETRIES    = 3


@dataclass
class PlayerFixtureStats:
    """单场比赛球员统计"""
    player_id:      int   = 0
    player_name:    str   = ""
    fixture_id:     int   = 0
    date:           str   = ""
    home_team:      str   = ""
    away_team:      str   = ""
    minutes_played: int   = 0
    rating:         float = 0.0    # Sofascore-style 评分
    goals:          int   = 0
    assists:        int   = 0
    shots_total:    int   = 0
    shots_on:       int   = 0
    passes_total:   int   = 0
    passes_accuracy: float = 0.0   # %
    tackles:        int   = 0
    interceptions:  int   = 0
    saves:          int   = 0      # GK
    yellow_cards:   int   = 0
    red_cards:      int   = 0
    substituted_in: int   = 0      # 第几分钟换入
    substituted_out: int  = 0      # 第几分钟换出


@dataclass
class PlayerSeasonSummary:
    """球员赛季汇总（来自 API-Football /players 端点）"""
    player_id:       int   = 0
    name:            str   = ""
    nationality:     str   = ""
    age:             int   = 0
    height:          str   = ""
    weight:          str   = ""
    injured:         bool  = False
    photo_url:       str   = ""
    league:          str   = ""
    team:            str   = ""
    appearances:     int   = 0
    lineups:         int   = 0
    minutes:         int   = 0
    goals:           int   = 0
    assists:         int   = 0
    rating:          float = 0.0
    shots_total:     int   = 0
    shots_on:        int   = 0
    passes_total:    int   = 0
    passes_key:      int   = 0
    passes_accuracy: float = 0.0
    tackles_total:   int   = 0
    interceptions:   int   = 0
    duels_won:       int   = 0
    duels_total:     int   = 0
    dribbles_success: int  = 0
    yellow_cards:    int   = 0
    red_cards:       int   = 0
    saves:           int   = 0     # GK
    goals_conceded:  int   = 0     # GK
    penalties_scored: int  = 0


class APIFootballClient:
    """API-Football 封装客户端"""

    def __init__(self, api_key: str):
        if not api_key:
            raise ValueError("API key is required. Get one at https://rapidapi.com/api-sports/api/api-football/")
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update({
            "X-RapidAPI-Key":  api_key,
            "X-RapidAPI-Host": RAPIDAPI_HOST,
        })
        self._request_count = 0

    # ── 核心请求 ──────────────────────────────────────────────

    def _get(self, endpoint: str, params: dict = None) -> Optional[dict]:
        """带速率控制的 GET 请求"""
        url = f"{BASE_URL}/{endpoint}"
        for attempt in range(MAX_RETRIES):
            try:
                resp = self.session.get(url, params=params or {}, timeout=15)

                # 速率限制处理
                if resp.status_code == 429:
                    wait = 65
                    logger.warning(f"Rate limit hit, sleeping {wait}s…")
                    time.sleep(wait)
                    continue

                resp.raise_for_status()
                data = resp.json()

                # API 层面的错误（{"errors": {...}}）
                if data.get("errors"):
                    logger.error(f"API error: {data['errors']}")
                    return None

                self._request_count += 1
                time.sleep(REQUEST_DELAY)
                return data

            except requests.RequestException as e:
                logger.error(f"Request failed ({attempt+1}/{MAX_RETRIES}): {url} — {e}")
                time.sleep(5 * (attempt + 1))
        return None

    def _paginate(self, endpoint: str, params: dict) -> list[dict]:
        """自动翻页，返回全部 response 列表"""
        all_responses = []
        page = 1
        while True:
            params["page"] = page
            data = self._get(endpoint, params)
            if data is None:
                break
            results = data.get("response", [])
            all_responses.extend(results)
            paging = data.get("paging", {})
            if page >= paging.get("total", 1):
                break
            page += 1
        return all_responses

    # ── 球员数据接口 ──────────────────────────────────────────

    def get_player_season_stats(
        self,
        player_id: int,
        season: int = 2025,
        league_id: int = None,
    ) -> list[PlayerSeasonSummary]:
        """
        获取球员赛季统计（支持多联赛）
        GET /players?id={player_id}&season={season}
        """
        params = {"id": player_id, "season": season}
        if league_id:
            params["league"] = league_id

        responses = self._paginate("players", params)
        results = []

        for item in responses:
            player_info = item.get("player", {})
            for stats in item.get("statistics", []):
                s = PlayerSeasonSummary(
                    player_id       = player_info.get("id", 0),
                    name            = player_info.get("name", ""),
                    nationality     = player_info.get("nationality", ""),
                    age             = player_info.get("age", 0),
                    height          = player_info.get("height", ""),
                    weight          = player_info.get("weight", ""),
                    injured         = player_info.get("injured", False),
                    photo_url       = player_info.get("photo", ""),
                    league          = stats.get("league", {}).get("name", ""),
                    team            = stats.get("team", {}).get("name", ""),
                    appearances     = stats.get("games", {}).get("appearences", 0) or 0,
                    lineups         = stats.get("games", {}).get("lineups", 0) or 0,
                    minutes         = stats.get("games", {}).get("minutes", 0) or 0,
                    rating          = float(stats.get("games", {}).get("rating") or 0),
                    goals           = stats.get("goals", {}).get("total", 0) or 0,
                    assists         = stats.get("goals", {}).get("assists", 0) or 0,
                    shots_total     = stats.get("shots", {}).get("total", 0) or 0,
                    shots_on        = stats.get("shots", {}).get("on", 0) or 0,
                    passes_total    = stats.get("passes", {}).get("total", 0) or 0,
                    passes_key      = stats.get("passes", {}).get("key", 0) or 0,
                    passes_accuracy = float(stats.get("passes", {}).get("accuracy") or 0),
                    tackles_total   = stats.get("tackles", {}).get("total", 0) or 0,
                    interceptions   = stats.get("tackles", {}).get("interceptions", 0) or 0,
                    duels_won       = stats.get("duels", {}).get("won", 0) or 0,
                    duels_total     = stats.get("duels", {}).get("total", 0) or 0,
                    dribbles_success = stats.get("dribbles", {}).get("success", 0) or 0,
                    yellow_cards    = stats.get("cards", {}).get("yellow", 0) or 0,
                    red_cards       = stats.get("cards", {}).get("red", 0) or 0,
                    saves           = stats.get("goals", {}).get("saves", 0) or 0,
                    goals_conceded  = stats.get("goals", {}).get("conceded", 0) or 0,
                    penalties_scored = stats.get("penalty", {}).get("scored", 0) or 0,
                )
                results.append(s)

        return results

    def get_team_squad(self, team_id: int) -> list[dict]:
        """
        获取球队大名单
        GET /players/squads?team={team_id}
        """
        data = self._get("players/squads", {"team": team_id})
        if data is None:
            return []
        squads = data.get("response", [])
        if not squads:
            return []
        return squads[0].get("players", [])

    def get_player_recent_fixtures(
        self,
        player_id: int,
        last_n: int = 10,
        league_id: int = None,
        season: int = 2025,
    ) -> list[PlayerFixtureStats]:
        """
        获取球员近 N 场比赛统计（对应 README §2.2 近10场进球+助攻）
        GET /fixtures/players?player={player_id}&fixture={fixture_id}
        注意：此端点需按 fixture 维度查询，这里先获取球队近期赛程再逐场查
        """
        # Step 1: 获取球员所属球队近期比赛列表
        fixtures = self._get_player_fixtures(player_id, season, league_id, last_n)
        results = []
        for fix in fixtures:
            fixture_id = fix.get("fixture", {}).get("id")
            if not fixture_id:
                continue
            stats = self._get_fixture_player_stats(fixture_id, player_id)
            if stats:
                results.append(stats)
        return results

    def _get_player_fixtures(
        self,
        player_id: int,
        season: int,
        league_id: int = None,
        last_n: int = 10,
    ) -> list[dict]:
        """通过 /fixtures 获取球员参与的近期比赛"""
        params = {
            "player": player_id,
            "season": season,
            "last":   last_n,
        }
        if league_id:
            params["league"] = league_id
        data = self._get("fixtures", params)
        if data is None:
            return []
        return data.get("response", [])

    def _get_fixture_player_stats(
        self,
        fixture_id: int,
        player_id: int,
    ) -> Optional[PlayerFixtureStats]:
        """获取单场比赛中指定球员的统计数据"""
        data = self._get("fixtures/players", {
            "fixture": fixture_id,
            "player":  player_id,
        })
        if data is None:
            return None

        responses = data.get("response", [])
        for team_data in responses:
            for player_data in team_data.get("players", []):
                if player_data.get("player", {}).get("id") != player_id:
                    continue
                stats = player_data.get("statistics", [{}])[0]
                games  = stats.get("games", {})
                goals  = stats.get("goals", {})
                shots  = stats.get("shots", {})
                passes = stats.get("passes", {})
                tackles = stats.get("tackles", {})
                cards  = stats.get("cards", {})
                sub    = stats.get("substitutes", {})

                return PlayerFixtureStats(
                    player_id       = player_id,
                    fixture_id      = fixture_id,
                    minutes_played  = games.get("minutes") or 0,
                    rating          = float(games.get("rating") or 0),
                    goals           = goals.get("total") or 0,
                    assists         = goals.get("assists") or 0,
                    saves           = goals.get("saves") or 0,
                    shots_total     = shots.get("total") or 0,
                    shots_on        = shots.get("on") or 0,
                    passes_total    = passes.get("total") or 0,
                    passes_accuracy = float(passes.get("accuracy") or 0),
                    tackles         = tackles.get("total") or 0,
                    interceptions   = tackles.get("interceptions") or 0,
                    yellow_cards    = cards.get("yellow") or 0,
                    red_cards       = cards.get("red") or 0,
                    substituted_in  = sub.get("in") or 0,
                    substituted_out = sub.get("out") or 0,
                )
        return None

    # ── 世界杯赛事接口 ────────────────────────────────────────

    def get_wc_fixtures(self, season: int = WC2026_SEASON) -> list[dict]:
        """
        获取2026世界杯全部赛程
        GET /fixtures?league={WC2026_LEAGUE_ID}&season={season}
        """
        data = self._get("fixtures", {
            "league": WC2026_LEAGUE_ID,
            "season": season,
        })
        if data is None:
            return []
        logger.info(f"世界杯赛程: {len(data.get('response', []))} 场")
        return data.get("response", [])

    def get_wc_live_fixtures(self) -> list[dict]:
        """获取世界杯进行中的比赛（实时）"""
        data = self._get("fixtures", {
            "league": WC2026_LEAGUE_ID,
            "live":   "all",
        })
        if data is None:
            return []
        return data.get("response", [])

    def get_fixture_events(self, fixture_id: int) -> list[dict]:
        """
        获取比赛事件（进球/换人/红黄牌）
        GET /fixtures/events?fixture={fixture_id}
        """
        data = self._get("fixtures/events", {"fixture": fixture_id})
        if data is None:
            return []
        return data.get("response", [])

    def get_fixture_lineups(self, fixture_id: int) -> list[dict]:
        """获取首发阵容"""
        data = self._get("fixtures/lineups", {"fixture": fixture_id})
        if data is None:
            return []
        return data.get("response", [])

    def get_injuries(self, league_id: int, season: int = 2025) -> list[dict]:
        """
        获取联赛全部伤停球员
        GET /injuries?league={league_id}&season={season}
        """
        params = {"league": league_id, "season": season}
        responses = self._paginate("injuries", params)
        logger.info(f"League {league_id} injuries: {len(responses)}")
        return responses

    # ── 批量工具 ──────────────────────────────────────────────

    def batch_player_season_stats(
        self,
        player_ids: list[int],
        season: int = 2025,
    ) -> dict[int, PlayerSeasonSummary]:
        """
        批量获取球员赛季统计
        返回 {player_id: PlayerSeasonSummary}
        """
        results = {}
        total = len(player_ids)
        for i, pid in enumerate(player_ids, 1):
            logger.info(f"[{i}/{total}] player_id={pid}")
            stats_list = self.get_player_season_stats(pid, season)
            if stats_list:
                results[pid] = stats_list[0]   # 取主联赛数据
        return results

    @property
    def requests_made(self) -> int:
        return self._request_count


# ── 快速测试 ──────────────────────────────────────────────────
if __name__ == "__main__":
    import os, json

    API_KEY = os.getenv("API_FOOTBALL_KEY", "your_key_here")
    client  = APIFootballClient(API_KEY)

    # 测试：获取 Mbappe (player_id=278) 赛季数据
    stats = client.get_player_season_stats(player_id=278, season=2025)
    for s in stats:
        print(json.dumps(vars(s), ensure_ascii=False, indent=2))

    print(f"\n共发起 {client.requests_made} 次 API 请求")
