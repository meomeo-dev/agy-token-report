# ⚡ `agy-token-report`

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![Release](https://img.shields.io/badge/release-v0.3.0-emerald.svg)](https://github.com/meomeo-dev/agy-token-report/releases)
[![Zero Backend](https://img.shields.io/badge/architecture-100%25%20reactive%20client-blueviolet.svg)]()
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0%20external%20python-brightgreen.svg)]()
[![Export Formats](https://img.shields.io/badge/export-HTML%20%7C%201x%2F2x%2F3x%20PNG-orange.svg)]()

> 🚀 **High-performance Token usage, Quota limit monitoring, Cost audit, Throughput telemetry, and Mobile Infographic Dashboard for Google Antigravity CLI (`agy`).**
> 
> *专为 Google Antigravity CLI (`agy`) 打造的全息 Token 消耗、5小时与周配额监控、成本审计、多代理并发速率分析与移动端长图看板生成器。*

---

## 📸 Dual-View Showcase / 双视图交互演示

`agy-token-report` 采用创新的**双视图架构（Dual-View Architecture）**：一键无缝切换高密度**桌面全屏驾驶舱（Desktop Cockpit）**与专为手机端交互打造的 **iPhone Pro 沉浸式模拟器（Mobile Simulator）**。

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                              DUAL-VIEW ARCHITECTURE                                    │
└────────────────────────────────────────────────────────────────────────────────────────┘
                    │                                             │
      ┌─────────────▼─────────────┐                 ┌─────────────▼─────────────┐
      │  🖥️ Desktop Cockpit View   │                 │ 📱 iPhone Pro Simulator   │
      │  - High-density telemetry │                 │  - 393 × 852 Viewport     │
      │  - 7x24 heatmap & pivot   │                 │  - Dynamic Island & 3-Tab │
      │  - 6 Bar & Donut charts   │                 │  - 1x/2x/3x Card Export   │
      └───────────────────────────┘                 └─────────────┬─────────────┘
                                                                  │
                     ┌────────────────────────────────────────────┴────────────────────────────────────────────┐
                     ▼                                                         ▼                               ▼
       ┌───────────────────────────┐                             ┌───────────────────────────┐   ┌───────────────────────────┐
       │ Screen 1: 今日脉搏 (Pulse) │                             │ Screen 2: 负载时律 (Load) │   │ Screen 3: 趋势结构(Trend) │
       ├───────────────────────────┤                             ├───────────────────────────┤   ├───────────────────────────┤
       │ • 动态日期消耗与红涨绿跌   │                             │ • 当前 5h 滑动配额消耗    │   │ • 本自然周宏观推进动能    │
       │ • 双排工程遥测指标条      │                             │ • 历史 5h 峰值标杆对照 %  │   │ • 7 天每日推进趋势柱状图  │
       │ • 3列上下文缓存细分统计   │                             │ • 峰值并发 Agent & TPS    │   │ • 思维链深度 Multiplier   │
       │ • Top 3 目录(含缓存率)    │                             │ • 多代理工种协同占比进度  │   │ • 模型舰队全历史分布      │
       │ • 24h 单行热力图 & 峰值   │                             └───────────────────────────┘   └───────────────────────────┘
       │ • 模型占比 Treemap 树状图 │
       └───────────────────────────┘
```

---

### 🖥️ Desktop Fullscreen Cockpit / 桌面全屏驾驶舱

<div align="center">
  <img src="docs/_assets/01_hero_dashboard.png" alt="Antigravity Token Report Hero Dashboard" width="100%" />
  <p><em>⚡ 全息实时驾驶舱：全局 KPI 指标条 · 4 大时段汇总卡片 · 全局时区切换 · 账号与工作区纯前端响应式联动</em></p>
</div>

<br>

<details>
<summary><b>🔍 点击展开查看桌面端各专区精细截图 (Desktop Module Details & Screenshots)</b></summary>

<br>

#### ⏳ 1. 配额与限额监控专区 (Quota & Rate Limit Dashboard)
> 实时监控当前 5 小时滑动配额压力、历史最高 5 小时爆发峰值，以及 5 小时连续时序切片堆叠走势。

<div align="center">
  <img src="docs/_assets/02_quota_rate_limits.png" alt="Quota and Rate Limit Dashboard" width="100%" />
</div>

- **Active 5-Hour Rolling Window**: 实时计算 $[T_{now}-5\text{h}, T_{now}]$ 窗口内的 Token 消耗与花费，精准感知服务端限流风险。
- **Peak 5-Hour Record**: 双指针滑动窗口算法自动检测全量历史中最高的 5 小时连续爆发时段与消耗量。
- **5-Hour Cycle Chronological Stacked Trend**: 连续 5 小时时序切片柱状图，直观呈现 Prompt 缓存、未缓存、输出与花费演变。
- **Weekly Window**: 统计自然周（周一至周日）与滑动 7 天累计消耗，对比上周基准与日均消耗。

---

#### ⚡ 2. 吞吐速率与并发分析 (Throughput & Concurrency)
> 毫秒级物理耗时验证，精准分析集群与单 Agent 推理速率，揭示 Gemini 3.7 Flash 在代码生成阶段达 600~840+ tok/s 的推测解码优势。

<div align="center">
  <img src="docs/_assets/03_throughput_concurrency.png" alt="Throughput and Concurrency Telemetry" width="100%" />
</div>

- **Avg & Peak Agent TPS**: 区分高密度思考与代码长文本生成速率，精准呈现单 Agent 物理生成速度。
- **Dual-Metric QPM & TPS Trends**: 双线走势图对比集群总吞吐 (Fleet Total) vs 单 Agent 平均生成速率 (Avg Agent TPS)。
- **Token Composition & Thinking Split**: 甜甜圈图拆分 Prompt 缓存率与输出中思维链 (Thinking) vs 最终回复 (Response) 的构成比例。

---

#### 📊 3. 多时间粒度消耗与成本趋势 (Multi-Perspective Time Series)
> 本月按天、本周按天、今日按小时等多时间粒度柱状图，结合 Agent 角色分类与缓存效率双轴折线图。

<div align="center">
  <img src="docs/_assets/04_multiperspective_charts.png" alt="Multi-Perspective Charts" width="100%" />
</div>

- **6 Time-Granularity Charts**: 本月 Token/Cost、本周 Token/Cost、今日逐小时 Token/Cost 堆叠柱状图。
- **Agent Roles Breakdown**: 按 Orchestrator、Senior Dev、QA Gatekeeper、PM、Reviewer 横向堆叠统计。
- **Cache Hit % vs Tokens**: 双轴图表展示 Prompt Caching 命中率对总 Token 的节省效益走势。

---

#### 🗓️ 4. 7天 × 24小时方格热力图 (7-Day × 24-Hour Intensity Heatmap)
> 168 个时段强度方格图，支持对数色彩映射与行列双向 Token & Cost 汇总。

<div align="center">
  <img src="docs/_assets/05_heatmap_7x24.png" alt="7-Day x 24-Hour Heatmap" width="100%" />
</div>

- **Logarithmic Heatmap Gradient**: 自动按时段负载计算对数热力色彩，深浅清晰。
- **Dual Aggregations**: 每一行计算日总 Tokens & 成本，每一列计算 7 天该时段的集中爆发强度。
- **Unit Toggle Support**: 热力图单元格数值完美支持 4 位紧凑单位与完整数字一键切换。

---

#### 📑 5. 多维透视表与排行 (Multi-Dimensional Pivot Tables)
> 包含时段环比表、Gemini 模型价格细分表、Agent 角色工种单价表、Top 20 会话排行表与逐小时明细表。

<div align="center">
  <img src="docs/_assets/06_pivot_tables.png" alt="Multi-Dimensional Pivot Tables" width="100%" />
</div>

- **Period Comparison Matrix**: 今日 vs 昨日、本周 vs 上周、当前 5 小时、滑动 7 天全维度环比增长率。
- **Model Breakdown**: Gemini 3.7 Flash High、Pro、Flash-Lite 原价、折扣价与实际节省金额对比。
- **Role Cost per Turn**: 各子代理角色平均每轮调用花费与算力消耗占比透视。
- **Top 20 Ranked Conversations**: 自动关联工作区路径、模型版本与总轮次排行。

</details>

---

### 📱 iPhone Pro Simulator & 3-Screen Mobile Experience / 手机端体验

```
┌────────────────────────────────────────────────────────┐
│ 📸 导出长图: [ 1x ] [ 2x (推荐) ] [ 3x ]    [ ↺ 返回今日 ] │ <-- 顶部外置工具栏
└────────────────────────────────────────────────────────┘
  ╭────────────────────────────────────────────────────╮
  │ ╭────────────────────────────────────────────────╮ │
  │ │               (  DYNAMIC ISLAND  )             │ │
  │ │ 09:41                             5G  🔋 100%  │ │ <-- 48px iOS 原生状态栏
  │ ├────────────────────────────────────────────────┤ │
  │ │ ⚡ AGY      ◀  📅 2026-08-17  ▶     [  LIVE  ]  │ │ <-- 日期穿梭与三态徽章
  │ ├────────────────────────────────────────────────┤ │
  │ │ ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓ │ │
  │ │ ┃ 2026-08-17 消耗总量        Gemini 3.7 Flash┃ │ │ <-- 日期动态标题与红涨绿跌
  │ │ ┃ 12.34M                   ▲ +1.42M (+13.0%) ┃ │ │
  │ │ ┃ ------------------------------------------ ┃ │ │
  │ │ ┃ 2026-08-17 实际成本: $0.8421  ▼ -$0.41 (33%)┃ │ │ <-- 成本与缓存节省额
  │ │ ┃ ┌────────────────────────────────────────┐ ┃ │ │
  │ │ ┃ │ 142 请求  |  输入 11.20M  |  输出 1.14M │ ┃ │ │ <-- 第一排：请求 / 输入 / 输出
  │ │ ┃ │ -------------------------------------- │ ┃ │ │
  │ │ ┃ │ 3 AGENTS  |  205.6K TPM   |  2.4 QPM   │ ┃ │ │ <-- 第二排：AGENTS / TPM / QPM
  │ │ ┃ └────────────────────────────────────────┘ ┃ │ │
  │ │ ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛ │ │
  │ │ ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓ │ │
  │ │ ┃ 缓存命中率              Context Caching    ┃ │ │ <-- 缓存命中率三列统计
  │ │ ┃ 78.4%                上下文缓存节省 75%      ┃ │ │
  │ │ ┃ ┌──────────────┬──────────────┬──────────┐ ┃ │ │
  │ │ ┃ │ 缓存读取      │ 缓存创建      │ 未命中    │ ┃ │ │
  │ │ ┃ │ 8.780M       │ 0            │ 2.420M   │ ┃ │ │
  │ │ ┃ └──────────────┴──────────────┴──────────┘ ┃ │ │
  │ │ ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛ │ │
  │ │ ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓ │ │
  │ │ ┃ 今日活跃工作目录 Top 3          Workspaces   ┃ │ │ <-- Top 3 目录 (带独立缓存命中率)
  │ │ ┃ 1 📂 agy-token-report  $0.6120 (72.7%)   ┃ │ │
  │ │ ┃   98 reqs · 8.97M tok  |  缓存命中: 82.1%  ┃ │ │
  │ │ ┃   [██████████████████████████░░░░░░░░░░░]  ┃ │ │
  │ │ ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛ │ │
  │ │ ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓ │ │
  │ │ ┃ 今日 24小时活跃时钟        峰值 15:00 (3.2M)  ┃ │ │ <-- 24小时单行热力图
  │ │ ┃ [░][░][░][░][░][▒][▓][█][█][▓][▒][░]...     ┃ │ │
  │ │ ┃ 00:00        06:00        12:00     23:00  ┃ │ │
  │ │ ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛ │ │
  │ │ ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓ │ │
  │ │ ┃ 今日模型分布占比 (Treemap)         Models    ┃ │ │ <-- 模型占比 Treemap 树状图
  │ │ ┃ [Flash 3.7 High: 88.5%] [Lite: 8.5%] [Pro]  ┃ │ │
  │ │ ┃ ● Gemini 3.7 Flash: 10.92M (88.5%)          ┃ │ │
  │ │ ┃ ● Flash-Lite: 1.05M (8.5%)                  ┃ │ │
  │ │ ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛ │ │
  │ ├────────────────────────────────────────────────┤ │
  │ │   [ ⚡ 今日脉搏 ]    [ ⏱️ 负载时律 ]    [ 📈 趋势结构 ]   │ │ <-- 移动端三屏底部导航
  │ │                        ════                    │ │
  │ ╰────────────────────────────────────────────────╯ │
  ╰────────────────────────────────────────────────────╯
```

---

## 🌟 Key Features / 核心特性

- **📱 Dual-View Architecture (桌面全屏驾驶舱 $\longleftrightarrow$ iPhone 移动端模拟器)**:
  - 顶部一键切换，移动端按 iPhone Pro 物理视口（`393×852px`）精密仿真，支持灵动岛、实时时钟、5G/电量状态栏。
  - 在手机浏览器打开时自动识别视口宽度（`<= 600px`），全屏自适应展现。
- **🌐 Zero-Backend Timezone Engine (全球时区响应式自适应重算)**:
  - **断网亦可秒级换算**：全量明细内嵌于单 HTML 中，切换时区时在浏览器本地内存重算今日、昨日、自然周与 7×24 热力图，**零后端依赖**。
  - **CLI 预设与快捷别名**：`--tz "+8"`、`--tz "Asia/Shanghai"`、`--tz "America/New_York"`、`--tz "UTC"` 等。
  - 支持 `Local Auto (系统)`、`北京 (UTC+8)`、`UTC+0`、`东京 (UTC+9)`、`美东 (EDT)`、`美西 (PDT)`、`伦敦 (GMT)`、`新加坡 (SGT)` 快速切换。
- **📅 Historical Date Navigation & Tri-State Badges (历史日报穿梭与三态徽章)**:
  - 支持前一天 `◀` / 后一天 `▶` 快捷微调与原生 `DatePicker` 跳转；
  - 处于今天时自动禁用 `▶`（防误选未来）；
  - **三态徽章**：等于今天显示 `● LIVE`（青绿）、小于今天显示 `HISTORY`（淡紫）、未来显示 `未来 / FUTURE`；
  - 浏览历史日期时外置工具栏显现 `↺ 返回今日`，一键归位。
- **📸 1x / 2x / 3x Long Infographic Card Export (超清信息流长图一键导出)**:
  - 原地无截断长图渲染机制，一键导出包含全部指标卡片、Top 3 目录、24h 热力图、模型 Treemap 的全量日报；
  - **1x**（标清极速分享）/ **2x**（Retina 高清长图，推荐）/ **3x**（iPhone Pro 印刷级超精细长图）；
  - 自动命名下载 `agy-daily-report-YYYY-MM-DD-@2x.png`。
- **⏳ Quota & Rate Limit Dashboard (5小时滑动配额与周限额实时监控)**:
  - **Active 5-Hour Window**: 实时计算 $[now - 5h, now]$ 的滑动消耗，直观感知服务端限流压力。
  - **Peak 5-Hour Detection**: 双指针滑动窗口算法秒级检索全历史最高 5 小时爆发峰值与负载强度百分比（`% of Peak`）。
  - **Weekly Window**: 本自然周（周一 00:00 至今）、过去 168 小时滑动 7 天及日均消耗分析。
- **🔣 4-Digit Compact Units & Instant Toggle (4位单位与完整数字切换)**:
  - 自动将海量 Token 格式化为国际标准 4 位有效数字（`1.234K`、`12.34M`、`123.4M`、`1.234B`、`1.234T`）。
  - 顶部一键切换 `🔣 4位紧凑单位` $\longleftrightarrow$ `🔢 完整数字`。
- **👤 Multi-Account & Workspace Reactive Filter (多账号与工作区纯前端联动)**:
  - 自动挖掘 OAuth 登录时序流与工作区路径。
  - 切换下拉框时，整页指标、卡片、图表与表格在 **50ms 内瞬间重算重绘**。
- **⚡ Concurrency & Generation Speed Telemetry (吞吐速率与并发分析)**:
  - 毫秒级揭示 Gemini 3.7 Flash 在长代码流式阶段达 600~840+ tok/s 的推测解码（Speculative Decoding）速率优势。
  - **Fleet Total TPS**（集群全局吞吐）vs **Avg Agent TPS**（单 Agent 生成速率）双线对比。
- **🔍 Zero External Python Dependencies (零外部 Python 依赖)**:
  - 直接以原生 Python 解析 `~/.gemini/antigravity-cli/conversations/*.db` SQLite 数据库中的 Protobuf 二进制流，不依赖任何第三方 Python 轮子。
- **💾 Full LocalStorage Persistence Matrix (4大本地配置持久化)**:
  - 自动持久化保存语言偏好（`agy_report_lang`）、数值单位（`agy_num_format`）、视图模式（`agy_view_mode`）与报告时区（`agy_timezone`）。

---

## 📦 Installation / 安装使用

### Method 1: Direct Install via GitHub / 直接通过 GitHub 仓库一键安装 (Recommended)

无需手动 clone 仓库，直接使用 `pip` 或 `pipx` 从 GitHub 仓库一键安装全局命令行工具：

```bash
# 使用 pip 一键安装
pip install git+https://github.com/meomeo-dev/agy-token-report.git

# 或者使用 pipx 在独立隔离环境中安装 (推荐，避免全局依赖冲突)
pipx install git+https://github.com/meomeo-dev/agy-token-report.git

# 如需升级至最新版本
pip install --upgrade git+https://github.com/meomeo-dev/agy-token-report.git
```

---

### Method 2: Local Clone & Editable Install / 源码克隆与本地开发安装

```bash
# 1. 克隆仓库源码
git clone https://github.com/meomeo-dev/agy-token-report.git
cd agy-token-report

# 2. 本地安装 (或以可编辑模式 -e 安装供二次开发)
pip install .
# pip install -e .
```

---

### Method 3: Direct Standalone Binary Link / 一键软链接

```bash
mkdir -p ~/.local/bin
cp agy_token_report/cli.py ~/.local/bin/agy-token-report
chmod +x ~/.local/bin/agy-token-report
```

---

## 🚀 Usage / 命令行与 API 使用

### 1. 命令行 CLI 用法

安装完成后，在终端任意路径执行 `agy-token-report`（或快捷别名 `agy-tokens`）：

```bash
# 1. 默认执行：全量解析，默认时区生成并自动在浏览器中打开 ~/Downloads/agy_token_report.html
agy-token-report

# 2. 指定报告时区 (支持 +8, Asia/Shanghai, UTC, America/New_York 等)
agy-token-report --tz +8
agy-token-report --tz "America/New_York"
agy-token-report --tz UTC

# 3. 指定自定义导出路径
agy-token-report -o /path/to/custom_report.html

# 4. 静默生成报告（不自动唤起浏览器）
agy-token-report --no-open

# 5. 指定自定义的 Antigravity SQLite 数据库匹配模式
agy-token-report --db-pattern "/custom/path/conversations/*.db"

# 6. 查看版本号与帮助信息
agy-token-report --version
agy-token-report --help
```

---

### 2. Python 程序化调用 API (Programmatic Integration)

您也可以在 Python 脚本或自动化 CI/CD 流程中直接导入调用：

```python
from agy_token_report import generate_html_report

# 生成 HTML 报告并获取结构化统计字典
report_stats = generate_html_report(
    output_path="~/Downloads/daily_audit.html",
    open_browser=False,
    timezone="Asia/Shanghai"
)

print(f"Total Tokens: {report_stats['total_tokens']:,}")
print(f"Actual Cost:   ${report_stats['actual_cost']:.4f} USD")
print(f"Saved via Caching: ${report_stats['savings']:.4f} USD")
print(f"Peak TPS:      {report_stats['peak_tps']:.1f} tok/s")
print(f"Active 5h:     {report_stats['active_5h_tokens']:,} tokens")
```

<details>
<summary><b>📋 点击查看 API 返回的 17 个结构化统计字段 (Return Schema)</b></summary>

| 字段名 | 类型 | 说明 |
| :--- | :--- | :--- |
| `output_path` | `str` | 生成的 HTML 文件的绝对路径 |
| `accounts` | `int` | 发现的 Google 账号总数 |
| `conversations`| `int` | 分析的多代理会话总数 |
| `turns` | `int` | LLM 交互总轮次 (Steps) |
| `total_tokens` | `int` | 全量累计消耗 Tokens 总数 |
| `actual_cost` | `float` | 实际等效商业成本 (USD) |
| `orig_cost` | `float` | 未使用 Prompt Caching 时的基准成本 (USD) |
| `savings` | `float` | 通过上下文缓存减免的金额 (USD) |
| `avg_tps` | `float` | 单 Agent 平均输出速率 (tok/s) |
| `peak_tps` | `float` | 单 Agent 瞬时爆发峰值速率 (tok/s) |
| `avg_qpm` | `float` | 集群每分钟平均发起的请求数 (req/min) |
| `peak_qpm` | `int` | 集群每分钟最高并发请求峰值 (req/min) |
| `peak_concurrent_agents` | `int` | 历史最高并发子代理实例数 |
| `active_5h_tokens` | `int` | 当前滑动 5 小时窗口累计 Tokens |
| `peak_5h_tokens` | `int` | 历史最高 5 小时连续爆发记录 Tokens |
| `week_tokens` | `int` | 本自然周累计消耗 Tokens |
| `rolling_7d_tokens` | `int` | 滑动 7 天 (168h) 累计消耗 Tokens |

</details>

---

## 🏛️ Architecture & Storage Methodology / 架构设计与存储原理

```
                                  【导出的单个静态 HTML 文件】
┌────────────────────────────────────────────────────────────────────────────────────────┐
│  📦 内嵌全量原始数据集 (RAW_DATA)                                                      │
│     ├── steps: [                                                                       │
│     │     { ts: 1786952400 (UTC秒), uncached: 12000, cached: 45000, out: 1200, ... },  │
│     │     { ts: 1786953600 (UTC秒), uncached: 8000,  cached: 62000, out: 950,  ... }   │
│     │   ]                                                                              │
│     └── conversations, workspaces, pricing_rules ...                                   │
├────────────────────────────────────────────────────────────────────────────────────────┤
│  ⚡ 浏览器内置响应式聚合引擎 (Client-Side Reactive Aggregation Engine)                │
│                                                                                        │
│     用户交互: [ 切换时区 / 日期穿梭 / 筛选账号 / 切换语言 / 4位单位 / 1x-3x 长图导出 ]   │
│                         │                                                              │
│                         ▼ (无需后台，毫秒级纯本地内存重算)                              │
│     ┌────────────────────────────────────────────────────────────────────────┐         │
│     │ 1. 基于目标时区的 00:00:00~23:59:59 动态重切「今日/昨日/自然周」时间窗口│         │
│     │ 2. 重算消耗总量、实际成本、缓存命中率、环比昨日红涨绿跌                 │         │
│     │ 3. 重算 24 小时活跃热力图矩阵 & Top 3 工作区 & 模型 Treemap           │         │
│     │ 4. 驱动 Chart.js 画布与 DOM 瞬时重绘                                   │         │
│     └────────────────────────────────────────────────────────────────────────┘         │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### 1. 数据物理存储位置
* **会话与 Token 遥测数据库**: `~/.gemini/antigravity-cli/conversations/<id>.db` (SQLite 3)。
* **Token 核心表**: `steps` 表中的 `metadata` 二进制列（Protobuf 编码）。
* **Agent 身份与工作区**: `trajectory_metadata_blob` 表中的 `data` 列（Protobuf 编码）。
* **OAuth 登录日志**: `~/.gemini/antigravity-cli/log/*.log`。

### 2. Protobuf 字段解析映射
* `metadata.Field 1.1 / 8.1`: Unix Epoch 耗时时间戳（秒 + 纳秒，用于精确计算 TPS / QPM）。
* `metadata.Field 9 (UsageMetadata)`:
  * `Field 1`: Model ID (`1298` = Gemini 3.7 Flash High, `1050` = Flash-Lite Summary, `1299` = Pro)。
  * `Field 2`: **Uncached Prompt Tokens** (未缓存输入)。
  * `Field 5`: **Cached Prompt Tokens** (命中上下文缓存输入)。
  * `Field 3`: **Total Output Tokens** (总输出)。
  * `Field 9`: **Thinking / CoT Tokens** (思维链推理消耗)。
  * `Field 10`: **Response Tokens** (模型回复内容)。

### 3. 计费与配额计算公式
* **Gemini 3.7 Flash 定价**:
  * Uncached Prompt: `$0.075 / 1M tokens`
  * Cached Prompt: `$0.01875 / 1M tokens` (75% Prompt Caching 折扣)
  * Output: `$0.30 / 1M tokens`
* **5小时滑动配额**: 计算 $[T_{now}-5\text{h}, T_{now}]$ 窗口内用量，并以双指针滑动窗口检索全历史最高 5 小时峰值。
* **周度限额**: 统计周一 00:00 至今与滑动 168 小时累计量。
* **Thinking Multiplier**: $\text{Thinking Tokens} / \text{Response Tokens}$，量化模型的思考深度。

---

## 🧪 Development & Testing / 开发与测试

项目配备完整的单元测试套件，覆盖费率公式、4位紧凑格式化边界、多代理角色自动分类、时区换算、OAuth 日志时序与端到端报告生成：

```bash
# 运行 pytest 测试套件
python3 -m pytest tests/
```

---

## 📄 License

MIT License © 2026 Antigravity Open Source Community
