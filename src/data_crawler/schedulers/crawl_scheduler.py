"""
Crawl Scheduler
统一协调三个数据源的采集流程
支持：全量采集 / 增量更新 / 单队采集
输出：标准化 PlayerRecord 列表，可直接写入 JSON 或后续入库
"""

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from src.data_crawler.spiders.fbref_spider import FBrefSpider, LEAGUES
from src.data_crawler.spiders.transfermarkt_spider import TransfermarktSpider, WC2026_TEAMS
from src.data_crawler.spiders.api_football_client import APIFootballClient, LEAGUE_IDS
from src.data_crawler.parsers.player_parser import PlayerParser, PlayerRecord

logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)

# 输出目录（JSON 中间文件，待入库前暂存）
DATA_DIR = Path(__file__).parent.parent.parent.parent / "data"


class CrawlScheduler:
    """
    爬虫调度器
    按阶段执行：
      Phase A — 赛前全量采集（FBref 联赛数据 + TM 伤停 + API 赛季统计）
      Phase B — 赛中增量更新（每场开赛前刷新伤停/停赛状态）
      Phase C — 赛后数据同步（更新 form 数据，校准模型参数）
    """

    def __init__(self, api_football_key: str = ""):
        self.parser  = PlayerParser()
        self.fbref   = FBrefSpider()
        self.tm      = TransfermarktSpider()
        self.api_key = api_football_key
        self._api: Optional[APIFootballClient] = None

        DATA_DIR.mkdir(parents=True, exist_ok=True)

    @property
    def api(self) -> Optional[APIFootballClient]:
        if self._api is None and self.api_key:
            self._api = APIFootballClient(self.api_key)
        return self._api

    # ── Phase A：赛前全量采集 ─────────────────────────────────

    def run_full_crawl(self, leagues: dict = None) -> list[dict]:
        """
        全量采集入口（Phase 1 第2-3周使用）
        1. FBref 采集所有联赛球员赛季数据
        2. TM 采集48队伤停状态
        3. API-Football 采集近期出场（如有key）
        4. 三源合并 + 计算状态系数
        输出 JSON 存至 data/players_YYYYMMDD.json
        """
        logger.info("=" * 60)
        logger.info("Phase A: 全量数据采集开始")
        logger.info("=" * 60)

        target_leagues = leagues or LEAGUES

        # Step 1: FBref
        logger.info("\n[Step 1/3] FBref 联赛数据采集")
        fbref_raw = self.fbref.crawl_all_leagues() if leagues is None else self._crawl_selected_leagues(target_leagues)
        logger.info(f"FBref: {len(fbref_raw)} 名球员")

        # Step 2: TM 伤停（48队全量）
        logger.info("\n[Step 2/3] Transfermarkt 伤停状态采集")
        tm_injuries = self._crawl_tm_injuries()
        # 构建 {name → injury_dict} 索引
        injury_index = self._build_injury_index(tm_injuries)
        logger.info(f"TM: {len(injury_index)} 名伤停/停赛球员")

        # Step 3: API-Football（可选，需要 API Key）
        api_stats = {}
        if self.api:
            logger.info("\n[Step 3/3] API-Football 近期数据采集")
            api_stats = self._crawl_api_recent(fbref_raw)
            logger.info(f"API: {len(api_stats)} 名球员近期数据")
        else:
            logger.info("\n[Step 3/3] 跳过 API-Football（未配置 API Key）")

        # Step 4: 合并 + 解析
        logger.info("\n[Step 4/4] 数据合并 & 状态系数计算")
        records = self._merge_all(fbref_raw, injury_index, api_stats)
        logger.info(f"合并后: {len(records)} 名球员")

        # 保存 JSON
        output = self._save_json(records, "players")
        logger.info(f"\n✅ 全量采集完成，已保存: {output}")
        return records

    # ── Phase B：赛前增量更新（每场前刷新伤停）────────────────

    def run_pre_match_update(self, team_names: list[str]) -> list[dict]:
        """
        赛前增量更新：仅刷新参赛两队的伤停状态
        在每场比赛开踢前 2 小时运行
        """
        logger.info(f"Phase B: 赛前更新 - {', '.join(team_names)}")

        updated = []
        for team in team_names:
            if team not in WC2026_TEAMS:
                logger.warning(f"未知球队: {team}")
                continue
            slug, tid = WC2026_TEAMS[team]
            injuries  = self.tm.fetch_team_injuries(slug, tid)
            squad     = self.tm.fetch_squad(slug, tid)

            for player in squad:
                inj_data = next(
                    (vars(i) for i in injuries if i.name == player["name"]),
                    {"injury_status": "fit", "injury_description": "", "return_date": ""},
                )
                player.update(inj_data)
                updated.append(player)

        output = self._save_json(updated, f"pre_match_{'_vs_'.join(team_names)}")
        logger.info(f"✅ 赛前更新完成: {output}")
        return updated

    # ── Phase C：赛后数据同步 ─────────────────────────────────

    def run_post_match_sync(self, fixture_id: int) -> list[dict]:
        """
        赛后同步：更新参赛球员的 form 数据（近期比赛统计）
        需要 API-Football Key
        """
        if not self.api:
            logger.error("赛后同步需要 API-Football Key")
            return []

        logger.info(f"Phase C: 赛后同步 fixture_id={fixture_id}")
        events    = self.api.get_fixture_events(fixture_id)
        lineups   = self.api.get_fixture_lineups(fixture_id)
        player_ids = self._extract_player_ids(lineups)

        updated = []
        for pid in player_ids:
            stats = self.api.get_player_season_stats(pid, season=2026)
            if stats:
                updated.append(vars(stats[0]))

        output = self._save_json(updated, f"post_match_{fixture_id}")
        logger.info(f"✅ 赛后同步完成: {output} ({len(updated)} 名球员)")
        return updated

    # ── 内部方法 ──────────────────────────────────────────────

    def _crawl_selected_leagues(self, leagues: dict) -> list[dict]:
        """采集指定联赛"""
        all_players = {}
        for league_name, league_id in leagues.items():
            data = self.fbref.crawl_league(league_id, league_name)
            all_players.update(data)
        return list(all_players.values())

    def _crawl_tm_injuries(self) -> dict[str, list]:
        """采集48队伤停，返回 {team: [injury_dict]}"""
        results = {}
        for team_name, (slug, tid) in WC2026_TEAMS.items():
            try:
                injuries = self.tm.fetch_team_injuries(slug, tid)
                results[team_name] = [vars(i) for i in injuries]
            except Exception as e:
                logger.error(f"{team_name} 伤停采集失败: {e}")
                results[team_name] = []
        return results

    def _build_injury_index(self, tm_injuries: dict) -> dict[str, dict]:
        """构建 {球员姓名 → injury_dict} 索引，用于与 FBref 数据合并"""
        index = {}
        for team_injuries in tm_injuries.values():
            for inj in team_injuries:
                name = inj.get("name", "")
                if name:
                    index[name] = inj
        return index

    def _crawl_api_recent(self, fbref_players: list[dict]) -> dict[int, dict]:
        """从 API-Football 获取 FBref 球员的近期比赛数据"""
        if not self.api:
            return {}
        # 此处需要 FBref → API-Football ID 映射（实际项目中维护映射表）
        # 简化：按名字+球队匹配，实际建议维护一张 id_mapping.json
        logger.warning("API-Football ID 映射尚未建立，跳过近期比赛数据采集")
        return {}

    def _merge_all(
        self,
        fbref_raw: list[dict],
        injury_index: dict[str, dict],
        api_stats: dict,
    ) -> list[dict]:
        """三源合并，输出 PlayerRecord dict 列表"""
        results = []
        for raw in fbref_raw:
            name = raw.get("name", "")
            if not name:
                continue

            # 1. FBref → PlayerRecord
            rec = self.parser.from_fbref(raw)

            # 2. 合并 TM 伤停（名字模糊匹配）
            inj_data = self._fuzzy_match_injury(name, injury_index)
            if inj_data:
                rec = self.parser.merge_transfermarkt(rec, inj_data)

            # 3. 合并 API-Football（若有映射）
            api_id = raw.get("api_football_id", 0)
            if api_id and api_id in api_stats:
                rec = self.parser.merge_api_football(rec, api_stats[api_id])

            # 4. 计算状态系数
            rec = self.parser.compute_state_coef(rec)

            results.append(self.parser.to_dict(rec))

        return results

    @staticmethod
    def _fuzzy_match_injury(name: str, injury_index: dict) -> Optional[dict]:
        """
        简单模糊匹配球员姓名（不同数据源姓名格式可能不同）
        e.g. "K. Mbappé" vs "Kylian Mbappé"
        """
        # 精确匹配
        if name in injury_index:
            return injury_index[name]

        # 姓氏匹配（取最后一个词）
        last_name = name.split()[-1].lower()
        for inj_name, inj_data in injury_index.items():
            if last_name in inj_name.lower():
                return inj_data

        return None

    @staticmethod
    def _extract_player_ids(lineups: list[dict]) -> list[int]:
        """从 API-Football 首发数据中提取 player_id 列表"""
        ids = []
        for team in lineups:
            for player in team.get("startXI", []):
                pid = player.get("player", {}).get("id")
                if pid:
                    ids.append(pid)
            for player in team.get("substitutes", []):
                pid = player.get("player", {}).get("id")
                if pid:
                    ids.append(pid)
        return list(set(ids))

    def _save_json(self, records: list, prefix: str) -> Path:
        """保存 JSON 中间文件"""
        date_str = datetime.now().strftime("%Y%m%d_%H%M")
        path = DATA_DIR / f"{prefix}_{date_str}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, indent=2, default=str)
        logger.info(f"已保存: {path} ({len(records)} records, {path.stat().st_size // 1024} KB)")
        return path


# ── CLI 入口 ──────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="2026 FIFA WC 数据采集调度器")
    parser.add_argument(
        "--mode",
        choices=["full", "pre_match", "post_match", "test"],
        default="test",
        help="采集模式",
    )
    parser.add_argument(
        "--teams",
        nargs="+",
        default=["France", "Germany"],
        help="赛前更新的球队名（--mode pre_match 使用）",
    )
    parser.add_argument(
        "--fixture-id",
        type=int,
        default=0,
        help="赛后同步的比赛ID（--mode post_match 使用）",
    )
    parser.add_argument(
        "--api-key",
        default=os.getenv("API_FOOTBALL_KEY", ""),
        help="API-Football Key（可通过环境变量 API_FOOTBALL_KEY 设置）",
    )
    args = parser.parse_args()

    scheduler = CrawlScheduler(api_football_key=args.api_key)

    if args.mode == "full":
        scheduler.run_full_crawl()
    elif args.mode == "pre_match":
        scheduler.run_pre_match_update(args.teams)
    elif args.mode == "post_match":
        if not args.fixture_id:
            print("请指定 --fixture-id")
        else:
            scheduler.run_post_match_sync(args.fixture_id)
    elif args.mode == "test":
        # 仅测试 FBref 英超数据
        logger.info("测试模式：仅采集 FBref 英超数据")
        spider   = FBrefSpider()
        raw_data = spider.crawl_league(9, "Premier League")
        records  = PlayerParser().process_fbref_batch(list(raw_data.values()))
        print(f"\n采集到 {len(records)} 名英超球员")
        # 打印前3名
        for r in records[:3]:
            print(f"  {r.name} ({r.position}) — 进球:{r.goals} 助攻:{r.assists} 系数:{r.state_coef}")
