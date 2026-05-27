"""
FBref Spider 功能测试
运行: python -m tests.test_fbref_spider
      python -m tests.test_fbref_spider --target nt       # 只测国家队页
      python -m tests.test_fbref_spider --target league   # 只测联赛页
      python -m tests.test_fbref_spider --target filter   # 只测国籍过滤（离线）
"""

import sys
import json
import argparse
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

sys.path.insert(0, ".")
from src.data_crawler.spiders.fbref_spider import FBrefSpider, FBREF_NATIONAL_TEAMS


def _ok(label: str):
    print(f"  ✅ {label}")

def _fail(label: str, reason: str):
    print(f"  ❌ {label}: {reason}")
    return False

# ── 测试1：国家队页（France，ID 已验证）────────────────────────

def test_national_team(spider: FBrefSpider, team: str = "France") -> bool:
    print(f"\n{'─'*50}")
    print(f"[Test 1] 国家队页抓取 — {team}")
    print(f"{'─'*50}")

    players = spider.fetch_national_team_squad(team)

    if not players:
        return _fail("返回结果", "列表为空，可能是网络问题或 squad_id 失效")

    _ok(f"抓取到 {len(players)} 名球员")

    # 验证字段完整性
    first = players[0]
    required_fields = ["name", "nationality", "position", "squad", "league",
                       "nt_caps", "nt_goals", "nt_assists", "nt_minutes"]
    missing = [f for f in required_fields if f not in first]
    if missing:
        return _fail("字段检查", f"缺少字段: {missing}")
    _ok(f"字段完整: {required_fields}")

    # 验证数据质量
    named = [p for p in players if p["name"].strip()]
    if len(named) < 5:
        return _fail("数据质量", f"有效球员名过少（{len(named)}）")
    _ok(f"有效姓名: {len(named)} 名")

    # 打印前3名样本
    print(f"\n  {'姓名':<25} {'俱乐部':<20} {'位置':<6} {'国际帽':<6} {'国际球'}")
    print(f"  {'─'*70}")
    for p in players[:5]:
        print(f"  {p['name']:<25} {p['squad']:<20} {p['position']:<6} "
              f"{p['nt_caps']:<6} {p['nt_goals']}")

    # 保存原始样本
    with open(f"data/test_nt_{team.lower()}.json", "w", encoding="utf-8") as f:
        json.dump(players[:10], f, ensure_ascii=False, indent=2)
    _ok(f"样本已保存 → data/test_nt_{team.lower()}.json")

    return True


# ── 测试2：联赛页（英超，league_id=9）────────────────────────

def test_league_standard(spider: FBrefSpider) -> bool:
    print(f"\n{'─'*50}")
    print("[Test 2] 联赛标准统计抓取 — Premier League")
    print(f"{'─'*50}")

    # 只抓标准统计（速度最快）
    players = spider.fetch_standard_stats(9, "Premier League")

    if not players:
        return _fail("返回结果", "列表为空")
    _ok(f"抓取到 {len(players)} 名球员")

    # 验证关键字段
    first = players[0]
    required = ["name", "nationality", "position", "squad", "league",
                "games", "goals", "assists", "xg"]
    missing = [f for f in required if f not in first]
    if missing:
        return _fail("字段检查", f"缺少: {missing}")
    _ok(f"字段完整")

    # 找出进球前5名
    top5 = sorted(players, key=lambda p: p.get("goals", 0), reverse=True)[:5]
    print(f"\n  英超进球榜 Top5:")
    print(f"  {'姓名':<25} {'球队':<20} {'进球':<5} {'助攻':<5} {'xG'}")
    print(f"  {'─'*65}")
    for p in top5:
        print(f"  {p['name']:<25} {p['squad']:<20} "
              f"{p['goals']:<5} {p['assists']:<5} {p['xg']}")

    with open("data/test_league_premier.json", "w", encoding="utf-8") as f:
        json.dump(top5, f, ensure_ascii=False, indent=2)
    _ok("样本已保存 → data/test_league_premier.json")

    return True


# ── 测试3：国籍过滤（离线，不发请求）────────────────────────

def test_filter_offline(spider: FBrefSpider) -> bool:
    print(f"\n{'─'*50}")
    print("[Test 3] 国籍过滤（离线测试）")
    print(f"{'─'*50}")

    # 模拟联赛数据（含参赛国 & 非参赛国球员）
    mock_players = [
        {"name": "Mbappé",    "nationality": "fr FRA"},   # 法国 ✓
        {"name": "Salah",     "nationality": "eg EGY"},   # 埃及 ✓
        {"name": "Kane",      "nationality": "eng ENG"},  # 英格兰 ✓
        {"name": "Player X",  "nationality": "cy CYP"},   # 塞浦路斯 ✗
        {"name": "Player Y",  "nationality": "lu LUX"},   # 卢森堡 ✗
        {"name": "Messi",     "nationality": "ar ARG"},   # 阿根廷 ✓
        {"name": "Vinicius",  "nationality": "br BRA"},   # 巴西 ✓
        {"name": "Son",       "nationality": "kr KOR"},   # 韩国 ✓
    ]

    filtered = spider.filter_by_wc_nations(mock_players)
    expected_names = {"Mbappé", "Salah", "Kane", "Messi", "Vinicius", "Son"}
    result_names   = {p["name"] for p in filtered}

    if result_names != expected_names:
        return _fail("过滤结果",
                     f"期望={expected_names}，实际={result_names}")
    _ok(f"过滤正确: 8 → {len(filtered)} 名（排除塞浦路斯/卢森堡）")

    # 边界：短国籍码
    edge_cases = [
        {"name": "A", "nationality": "FRA"},    # 无前缀，直接3字母
        {"name": "B", "nationality": ""},       # 空
        {"name": "C", "nationality": "zz ZZZ"}, # 不存在国家
    ]
    edge_filtered = spider.filter_by_wc_nations(edge_cases)
    assert len(edge_filtered) == 1 and edge_filtered[0]["name"] == "A", \
        f"边界测试失败: {edge_filtered}"
    _ok("边界测试通过（纯3字母码 / 空 / 未知国）")

    return True


# ── 测试4：占位符检测 ────────────────────────────────────────

def test_placeholder_detection() -> bool:
    print(f"\n{'─'*50}")
    print("[Test 4] 占位符 ID 检测（离线）")
    print(f"{'─'*50}")

    # 已验证的应该不是占位符
    verified = {
        "France": "d9341042",
        "Germany": "adfa7c5a",
        "Argentina": "f9fddd6e",
    }
    for team, sid in verified.items():
        assert not FBrefSpider._is_placeholder_id(sid), \
            f"{team} 被误判为占位符"
    _ok(f"已验证 ID 不被误判: {list(verified.keys())}")

    # 占位符应该被识别
    placeholder = "f3b4f130"  # Netherlands 占位符
    assert FBrefSpider._is_placeholder_id(placeholder)
    _ok(f"占位符正确识别: {placeholder}")

    # 统计当前已验证 vs 待确认
    verified_teams   = [k for k, (sid, _) in FBREF_NATIONAL_TEAMS.items()
                        if not FBrefSpider._is_placeholder_id(sid)]
    placeholder_teams = [k for k, (sid, _) in FBREF_NATIONAL_TEAMS.items()
                         if FBrefSpider._is_placeholder_id(sid)]
    print(f"\n  已验证 ID ({len(verified_teams)}): {verified_teams}")
    print(f"  待确认  ({len(placeholder_teams)}): {placeholder_teams[:5]} ...")
    return True


# ── 主入口 ───────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--target",
        choices=["nt", "league", "filter", "placeholder", "all"],
        default="all",
        help="all=全部测试 | nt=国家队页 | league=联赛页 | filter=离线过滤",
    )
    parser.add_argument(
        "--team",
        default="France",
        help="国家队测试目标（--target nt 时使用，默认 France）",
    )
    parser.add_argument(
        "--no-browser-cookies", action="store_true",
        help="不注入 Chrome Cookie（调试用）",
    )
    args = parser.parse_args()

    spider = FBrefSpider(use_browser_cookies=not args.no_browser_cookies)
    results = {}

    offline_only = args.target in ("filter", "placeholder")
    if not offline_only:
        print("=" * 60)
        print("FBref 网络测试前置要求：")
        print("  1. 在本机 Chrome 打开 https://fbref.com（使 cf_clearance 生效）")
        print("  2. 必须在本机 Terminal 运行，不能通过远程/沙箱环境")
        print("  3. 每次请求间隔 4s（FBref 限速）")
        print("  如只做离线测试：python tests/test_fbref_spider.py --target filter")
        print("=" * 60 + "\n")

    if args.target in ("nt", "all"):
        results["national_team"] = test_national_team(spider, args.team)

    if args.target in ("league", "all"):
        results["league_standard"] = test_league_standard(spider)

    if args.target in ("filter", "all"):
        results["filter_offline"] = test_filter_offline(spider)

    if args.target in ("placeholder", "all"):
        results["placeholder"] = test_placeholder_detection()

    # 汇总
    print(f"\n{'═'*50}")
    passed = sum(v for v in results.values() if v)
    total  = len(results)
    print(f"测试结果: {passed}/{total} 通过")
    for name, ok in results.items():
        mark = "✅" if ok else "❌"
        print(f"  {mark} {name}")
    print(f"{'═'*50}")

    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
