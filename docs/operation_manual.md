# 操作手册 — 数据采集

> 项目：2026 FIFA World Cup 预测系统  
> 更新：2026-05-28

---

## 一、前置条件

1. **Python 环境**：已安装 `requirements.txt` 中所有依赖（`pip install -r requirements.txt`）
2. **本机 Chrome**：DrissionPage 通过 CDP 直驱本地 Chrome 绕过 Cloudflare，**必须在本机终端运行**，不能在云服务器/沙箱中执行
3. **访问过 FBref**：爬取前用 Chrome 正常访问一次 `https://fbref.com`，确保有有效的 `cf_clearance` cookie
4. **工作目录**：所有命令均在项目根目录执行

```bash
cd /Users/ljianlin01/Documents/2026FIFA_WorldCup
```

---

## 二、入口脚本说明

| 脚本 | 用途 |
|---|---|
| `tests/test_fbref_spider.py` | 单项验证 / 指定国家队爬取 |
| `src/data_crawler/schedulers/crawl_scheduler.py` | 正式采集（全量 / 增量 / 赛后同步） |

---

## 三、爬取命令

### 3.1 测试脚本（test_fbref_spider.py）

#### 离线测试（不发网络请求）

```bash
# 验证国籍过滤逻辑
python tests/test_fbref_spider.py --target filter

# 验证 FBref squad_id 占位符检测
python tests/test_fbref_spider.py --target placeholder
```

#### 网络爬取（需要 Chrome）

```bash
# 指定国家队阵容（目前有验证 ID 的 8 支球队）
python tests/test_fbref_spider.py --target nt --team France
python tests/test_fbref_spider.py --target nt --team Germany
python tests/test_fbref_spider.py --target nt --team Spain
python tests/test_fbref_spider.py --target nt --team England
python tests/test_fbref_spider.py --target nt --team Portugal
python tests/test_fbref_spider.py --target nt --team Italy
python tests/test_fbref_spider.py --target nt --team Argentina
python tests/test_fbref_spider.py --target nt --team Brazil

# 联赛标准统计（英超，验证字段用）
python tests/test_fbref_spider.py --target league

# 全部测试（国家队 + 联赛 + 离线，依次执行）
python tests/test_fbref_spider.py --target all
```

**输出文件：**

| 命令 | 输出路径 |
|---|---|
| `--target nt --team France` | `data/test_nt_france.json` |
| `--target nt --team Germany` | `data/test_nt_germany.json` |
| `--target nt --team {X}` | `data/test_nt_{x小写}.json` |
| `--target league` | `data/test_league_premier.json` |

---

### 3.2 调度器（crawl_scheduler.py）

```bash
# 全量采集：FBref 全联赛 + TM 48 队伤停（耗时约 1-2 小时）
python -m src.data_crawler.schedulers.crawl_scheduler --mode full

# 赛前增量：只刷新指定两队伤停状态（约 5 分钟）
python -m src.data_crawler.schedulers.crawl_scheduler --mode pre_match --teams France Germany

# 赛后同步：更新参赛球员 form 数据（需要 API-Football Key）
python -m src.data_crawler.schedulers.crawl_scheduler --mode post_match --fixture-id 12345

# 冒烟测试：只抓英超标准统计（约 30 秒，用于验证环境）
python -m src.data_crawler.schedulers.crawl_scheduler --mode test
```

**传入 API Key（可选）：**

```bash
# 方式1：环境变量（推荐）
export API_FOOTBALL_KEY=your_key_here
python -m src.data_crawler.schedulers.crawl_scheduler --mode full

# 方式2：命令行参数
python -m src.data_crawler.schedulers.crawl_scheduler --mode full --api-key your_key_here
```

**输出文件：**

| 命令 | 输出路径（示例） |
|---|---|
| `--mode full` | `data/players_20260528_1430.json` |
| `--mode pre_match --teams A B` | `data/pre_match_A_vs_B_20260528_1430.json` |
| `--mode post_match --fixture-id N` | `data/post_match_N_20260528_1430.json` |
| `--mode test` | 仅打印到终端，不写文件 |

---

## 四、数据存储结构

```
data/
├── .gitkeep                              # 空目录占位（git 追踪）
├── wc_squads_template.json               # FIFA 官方 26 人名单模板（git 追踪）
│
├── test_nt_france.json                   # 测试输出：法国国家队
├── test_nt_germany.json                  # 测试输出：德国国家队
├── test_league_premier.json              # 测试输出：英超联赛
│
└── players_YYYYMMDD_HHMM.json           # 正式全量采集结果
    pre_match_X_vs_Y_YYYYMMDD_HHMM.json  # 赛前增量结果
    post_match_N_YYYYMMDD_HHMM.json      # 赛后同步结果
```

> **注意**：`data/*.json` 已在 `.gitignore` 中排除（数据文件不进 git），只有 `wc_squads_template.json` 例外。

---

## 五、国家队 Squad ID 状态

`fetch_national_team_squad` 使用 FBref 国家队专属页面（`/en/squads/{id}/`），需要每支球队的 8 位 ID。

**已验证（可直接爬取）：**

| 国家 | Squad ID | FBref 页面 |
|---|---|---|
| France | `b1b36dcd` | `/en/squads/b1b36dcd/France-Men-Stats` |
| Germany | `c1e40422` | `/en/squads/c1e40422/Germany-Men-Stats` |
| Spain | `b561dd30` | `/en/squads/b561dd30/Spain-Men-Stats` |
| England | `1862c019` | `/en/squads/1862c019/England-Men-Stats` |
| Portugal | `4a1b4ea8` | `/en/squads/4a1b4ea8/Portugal-Men-Stats` |
| Italy | `998c5958` | `/en/squads/998c5958/Italy-Men-Stats` |
| Argentina | `f9fddd6e` | `/en/squads/f9fddd6e/Argentina-Men-Stats` |
| Brazil | `304635c3` | `/en/squads/304635c3/Brazil-Men-Stats` |

**未验证（共 28 支）：** 运行时自动跳过，日志提示 `squad_id 尚未验证`。  
验证方法：访问 `https://fbref.com/en/country/{CODE}/{Name}-Football`，在页面中找 history 链接，提取 8 位 ID，更新 `fbref_spider.py` 的 `FBREF_NATIONAL_TEAMS` 字典。

---

## 六、推荐上手顺序

```
Step 1  离线验证代码逻辑（秒级，无需网络）
        python tests/test_fbref_spider.py --target filter

Step 2  单队网络爬取验证（约 30s，需要 Chrome）
        python tests/test_fbref_spider.py --target nt --team France
        → 查看 data/test_nt_france.json

Step 3  联赛数据爬取验证（约 30s，需要 Chrome）
        python tests/test_fbref_spider.py --target league
        → 查看 data/test_league_premier.json

Step 4  正式全量采集（需要 Chrome，约 1-2 小时）
        python -m src.data_crawler.schedulers.crawl_scheduler --mode full
        → 查看 data/players_YYYYMMDD_HHMM.json
```
