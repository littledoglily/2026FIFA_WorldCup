"""
Player Parser
将来自 FBref / Transfermarkt / API-Football 的原始数据
标准化 → 计算状态系数（README §2.2）→ 输出统一 PlayerRecord
"""

import logging
from dataclasses import dataclass, field, asdict
from typing import Optional

logger = logging.getLogger(__name__)

# ── 状态系数规则（直接对应 README §2.2）─────────────────────
COEF_INJURED    = -0.50   # 伤停缺阵
COEF_SUSPENDED  = -0.50   # 停赛
COEF_HOT_FORM   = +0.15   # 近3场 进球+助攻 ≥ 2
COEF_COLD_FORM  = -0.10   # 近5场 0 进 0 助
COEF_DEBUT_MULT =  0.90   # 首秀心理系数（乘法）
BASE_COEF       =  1.00

# ── 位置标准化映射 ────────────────────────────────────────────
# FBref → 标准位置组
POSITION_MAP = {
    "GK":   "GK",
    "DF":   "CB",   # 默认中后卫，可由分析员细分
    "DF,MF": "FB",
    "MF,DF": "FB",
    "MF":   "MF",
    "MF,FW": "MF",
    "FW,MF": "FW",
    "FW":   "FW",
}

# 位置权重（对应 README §2.2 各位置权重）
POSITION_WEIGHT = {
    "GK": 0.12,
    "CB": 0.22,
    "FB": 0.14,
    "MF": 0.28,
    "FW": 0.24,
}


@dataclass
class PlayerRecord:
    """
    标准化球员记录 — 系统内部统一数据格式
    直接对应 PostgreSQL players 表结构（待建时可直接映射）
    """
    # ── 身份信息
    name:              str   = ""
    fbref_id:          str   = ""    # FBref player ID
    tm_player_id:      int   = 0     # Transfermarkt ID
    api_football_id:   int   = 0     # API-Football player ID
    nationality:       str   = ""    # 3字母国家码 e.g. "FRA"
    position_raw:      str   = ""    # 原始位置字符串 e.g. "MF,FW"
    position:          str   = ""    # 标准位置组: GK/CB/FB/MF/FW
    position_weight:   float = 0.0   # 位置在阵容中的权重
    squad:             str   = ""    # 俱乐部
    league:            str   = ""    # 联赛

    # ── 进攻数据（前锋/中场）
    goals:             float = 0.0
    assists:           float = 0.0
    xg:                float = 0.0
    xag:               float = 0.0
    goals_per90:       float = 0.0
    assists_per90:     float = 0.0
    shots_on_target_pct: float = 0.0

    # ── 传球数据（中场/边后卫）
    passes_pct:        float = 0.0
    key_passes:        float = 0.0
    passes_per90:      float = 0.0

    # ── 防守数据（后卫）
    tackles_won_pct:   float = 0.0
    aerials_won_pct:   float = 0.0
    interceptions:     int   = 0
    clearances:        int   = 0

    # ── 门将数据
    gk_save_pct:       float = 0.0
    gk_clean_sheets:   int   = 0
    gk_psxg:           float = 0.0

    # ── 出场数据
    games:             int   = 0
    games_starts:      int   = 0
    minutes:           int   = 0
    rating:            float = 0.0   # API-Football 评分

    # ── 状态数据（由 parser 计算）
    goals_last3:       float = 0.0   # 近3场进球
    assists_last3:     float = 0.0   # 近3场助攻
    goals_last5:       float = 0.0   # 近5场进球
    assists_last5:     float = 0.0   # 近5场助攻
    form_last3:        float = 0.0   # 近3场 进球+助攻（热度判断）
    form_last5:        float = 0.0   # 近5场 进球+助攻（冷度判断）

    # ── 伤停停赛
    injury_status:     str   = "fit"   # fit / injured / doubtful / suspended
    injury_description: str  = ""
    return_date:       str   = ""

    # ── 最终状态系数（战力模型核心输入）
    state_coef:        float = 1.0    # 0.5 ~ 1.2

    # ── 数据来源追踪
    source_fbref:      bool  = False
    source_tm:         bool  = False
    source_api:        bool  = False


class PlayerParser:
    """
    数据标准化 + 状态系数计算
    输入：来自三个数据源的原始 dict
    输出：PlayerRecord
    """

    # ── 标准化入口 ────────────────────────────────────────────

    def from_fbref(self, raw: dict) -> PlayerRecord:
        """将 FBref raw dict 转为 PlayerRecord"""
        rec = PlayerRecord(
            name             = raw.get("name", ""),
            fbref_id         = raw.get("player_id", ""),
            nationality      = raw.get("nationality", ""),
            position_raw     = raw.get("position", ""),
            squad            = raw.get("squad", ""),
            league           = raw.get("league", ""),
            games            = raw.get("games", 0),
            games_starts     = raw.get("games_starts", 0),
            minutes          = raw.get("minutes", 0),
            goals            = raw.get("goals", 0.0),
            assists          = raw.get("assists", 0.0),
            xg               = raw.get("xg", 0.0),
            xag              = raw.get("xag", 0.0),
            goals_per90      = raw.get("goals_per90", 0.0),
            assists_per90    = raw.get("assists_per90", 0.0),
            shots_on_target_pct = raw.get("shots_on_target_pct", 0.0),
            passes_pct       = raw.get("passes_pct", 0.0),
            key_passes       = raw.get("key_passes", 0.0),
            tackles_won_pct  = raw.get("tackles_won_pct", 0.0),
            aerials_won_pct  = raw.get("aerials_won_pct", 0.0),
            interceptions    = raw.get("interceptions", 0),
            clearances       = raw.get("clearances", 0),
            gk_save_pct      = raw.get("gk_save_pct", 0.0),
            gk_clean_sheets  = raw.get("gk_clean_sheets", 0),
            gk_psxg          = raw.get("gk_psxg", 0.0),
            source_fbref     = True,
        )
        rec.position       = self._normalize_position(rec.position_raw)
        rec.position_weight = POSITION_WEIGHT.get(rec.position, 0.20)
        return rec

    def merge_transfermarkt(self, rec: PlayerRecord, tm_data: dict) -> PlayerRecord:
        """将 Transfermarkt 伤停信息合并到已有 PlayerRecord"""
        rec.tm_player_id        = tm_data.get("tm_player_id", rec.tm_player_id)
        rec.injury_status       = tm_data.get("injury_status", rec.injury_status)
        rec.injury_description  = tm_data.get("injury_description", rec.injury_description)
        rec.return_date         = tm_data.get("return_date", rec.return_date)
        rec.source_tm           = True
        return rec

    def merge_api_football(self, rec: PlayerRecord, api_data: dict) -> PlayerRecord:
        """将 API-Football 数据（赛季统计 + 近期比赛）合并到 PlayerRecord"""
        rec.api_football_id = api_data.get("api_football_id", rec.api_football_id)
        rec.rating          = api_data.get("rating", rec.rating)

        # 用 API 数据补充 FBref 缺失字段
        if rec.goals == 0 and api_data.get("goals", 0):
            rec.goals = float(api_data["goals"])
        if rec.assists == 0 and api_data.get("assists", 0):
            rec.assists = float(api_data["assists"])
        if rec.passes_pct == 0 and api_data.get("passes_accuracy", 0):
            rec.passes_pct = float(api_data["passes_accuracy"])

        # 近期比赛数据（关键：驱动状态系数）
        recent_fixtures: list[dict] = api_data.get("recent_fixtures", [])
        if recent_fixtures:
            last3 = recent_fixtures[:3]
            last5 = recent_fixtures[:5]
            rec.goals_last3   = sum(f.get("goals", 0) for f in last3)
            rec.assists_last3 = sum(f.get("assists", 0) for f in last3)
            rec.goals_last5   = sum(f.get("goals", 0) for f in last5)
            rec.assists_last5 = sum(f.get("assists", 0) for f in last5)
            rec.form_last3    = rec.goals_last3 + rec.assists_last3
            rec.form_last5    = rec.goals_last5 + rec.assists_last5

        rec.source_api = True
        return rec

    # ── 状态系数计算（README §2.2 核心逻辑）────────────────────

    def compute_state_coef(self, rec: PlayerRecord, is_debut: bool = False) -> PlayerRecord:
        """
        计算球员状态系数 state_coef（0.5 ~ 1.2）
        规则直接来自 README §2.2:
          - 伤停缺阵:              -0.5（用替补系数替代，此处标记）
          - 停赛:                  -0.5
          - 近3场 进球+助攻 ≥ 2:   +0.15（状态火热）
          - 近5场 0 进 0 助:       -0.10（状态下滑）
          - 首秀（首次参加该级别比赛）: ×0.9
        """
        coef = BASE_COEF

        status = rec.injury_status.lower()

        # 伤停 / 停赛 → 直接返回 0.5（用替补顶替）
        if status in ("injured",):
            rec.state_coef = 0.5
            logger.debug(f"{rec.name}: 伤停 → coef=0.5")
            return rec

        if status in ("suspended",):
            rec.state_coef = 0.5
            logger.debug(f"{rec.name}: 停赛 → coef=0.5")
            return rec

        # 状态火热：近3场 进球+助攻 ≥ 2
        if rec.form_last3 >= 2:
            coef += COEF_HOT_FORM
            logger.debug(f"{rec.name}: 火热(form3={rec.form_last3}) +{COEF_HOT_FORM}")

        # 状态下滑：近5场 0 进 0 助（仅对前锋/中场有意义）
        if rec.form_last5 == 0 and rec.position in ("FW", "MF"):
            coef += COEF_COLD_FORM
            logger.debug(f"{rec.name}: 下滑(form5=0) {COEF_COLD_FORM}")

        # 首秀修正（乘法）
        if is_debut:
            coef *= COEF_DEBUT_MULT
            logger.debug(f"{rec.name}: 首秀 ×{COEF_DEBUT_MULT}")

        # 值域限制 [0.5, 1.2]
        rec.state_coef = round(max(0.5, min(1.2, coef)), 3)
        logger.debug(f"{rec.name}: 最终 state_coef={rec.state_coef}")
        return rec

    # ── 阵容战力贡献分计算 ───────────────────────────────────

    def compute_squad_power_contribution(
        self,
        lineup: list[PlayerRecord],
        max_score: float = 30.0,
    ) -> dict:
        """
        计算11人首发阵容的战力贡献（对应 README §2.1 主力阵容状态维度，满分30分）
        返回: {"total_score": float, "players": [{name, position, coef, contribution}]}
        """
        # 按位置归组
        position_groups: dict[str, list[PlayerRecord]] = {}
        for player in lineup:
            pos = player.position or "MF"
            position_groups.setdefault(pos, []).append(player)

        total_weight_used = sum(
            POSITION_WEIGHT.get(pos, 0.2) * len(players)
            for pos, players in position_groups.items()
        )

        player_details = []
        weighted_coef_sum = 0.0
        total_weight = 0.0

        for pos, players in position_groups.items():
            pw = POSITION_WEIGHT.get(pos, 0.2)
            per_player_weight = pw / len(players) if players else pw
            for p in players:
                contribution = per_player_weight * p.state_coef
                weighted_coef_sum += contribution
                total_weight += per_player_weight
                player_details.append({
                    "name":         p.name,
                    "position":     p.position,
                    "state_coef":   p.state_coef,
                    "pos_weight":   round(per_player_weight, 4),
                    "contribution": round(contribution, 4),
                    "injury_status": p.injury_status,
                })

        # 标准化：满分=1.0时对应max_score分
        avg_coef = weighted_coef_sum / total_weight if total_weight > 0 else 1.0
        total_score = round(avg_coef * max_score, 2)

        return {
            "total_score":      total_score,          # 0 ~ 30 分
            "max_score":        max_score,
            "avg_state_coef":   round(avg_coef, 4),
            "players":          player_details,
        }

    # ── 批量处理 ─────────────────────────────────────────────

    def process_fbref_batch(self, raw_list: list[dict]) -> list[PlayerRecord]:
        """批量处理 FBref 原始数据"""
        records = []
        for raw in raw_list:
            if not raw.get("name"):
                continue
            rec = self.from_fbref(raw)
            rec = self.compute_state_coef(rec)
            records.append(rec)
        logger.info(f"FBref batch processed: {len(records)} players")
        return records

    def to_dict(self, rec: PlayerRecord) -> dict:
        """PlayerRecord → dict（用于 JSON 序列化 / DB 写入）"""
        return asdict(rec)

    # ── 工具函数 ─────────────────────────────────────────────

    @staticmethod
    def _normalize_position(raw_pos: str) -> str:
        """
        标准化位置字符串
        FBref: "MF,FW" → "FW"
        Transfermarkt: "Attacking Midfield" → "MF"
        """
        raw = raw_pos.strip().upper()

        # FBref 格式直接查表
        if raw in POSITION_MAP:
            return POSITION_MAP[raw]

        # 包含匹配
        if "GK" in raw or "GOALKEEPER" in raw:
            return "GK"
        if "BACK" in raw or "DEFENDER" in raw:
            return "CB"
        if "WINGER" in raw or "WING" in raw or "WIDE" in raw:
            return "FB"
        if "FORWARD" in raw or "STRIKER" in raw or "ATTACKER" in raw:
            return "FW"
        if "MIDFIELD" in raw:
            return "MF"

        # 多位置取第一个
        first = raw.split(",")[0].strip()
        return POSITION_MAP.get(first, "MF")


# ── 快速测试 ──────────────────────────────────────────────────
if __name__ == "__main__":
    import json

    parser = PlayerParser()

    # 模拟 FBref 原始数据
    mock_fbref = {
        "name": "Kylian Mbappé",
        "nationality": "FRA",
        "position": "FW",
        "squad": "Real Madrid",
        "league": "La Liga",
        "games": 32,
        "games_starts": 30,
        "minutes": 2720,
        "goals": 28.0,
        "assists": 7.0,
        "xg": 22.5,
        "xag": 5.8,
        "goals_per90": 0.93,
        "assists_per90": 0.23,
        "shots_on_target_pct": 51.2,
        "passes_pct": 82.3,
    }

    # 模拟 API-Football 近期数据
    mock_api = {
        "api_football_id": 278,
        "rating": 7.8,
        "recent_fixtures": [
            {"goals": 2, "assists": 1},   # 近1场
            {"goals": 0, "assists": 0},   # 近2场
            {"goals": 1, "assists": 0},   # 近3场（form_last3 = 4 ≥ 2 → 火热）
            {"goals": 0, "assists": 0},
            {"goals": 0, "assists": 0},
        ],
    }

    rec = parser.from_fbref(mock_fbref)
    rec = parser.merge_api_football(rec, mock_api)
    rec = parser.compute_state_coef(rec)

    print(json.dumps(parser.to_dict(rec), ensure_ascii=False, indent=2))
    print(f"\n状态系数: {rec.state_coef}  (预期: 1.15 = 1.00 + 0.15)")
