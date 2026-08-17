# ⚡ `agy-token-report`

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![Release](https://img.shields.io/badge/release-v0.2.0-emerald.svg)](https://github.com/meomeo-dev/agy-token-report/releases)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0%20external-brightgreen.svg)]()

> 🚀 **High-performance Token usage, Quota limit monitoring, Cost audit, and Throughput telemetry dashboard for Google Antigravity CLI (`agy`).**
> 
> *专为 Google Antigravity CLI (`agy`) 打造的全息 Token 消耗、5小时与周配额监控、成本审计与并发速率分析大屏生成器。*

---

## 🌟 Key Features / 核心特性

- **⏳ Quota & Rate Limit Dashboard / 配额与限额监控**:
  - **Active 5-Hour Window (当前5小时滑动窗口)**: Real-time quota pressure monitoring ($now - 5h$ to $now$).
  - **Peak 5-Hour Detection (历史5小时峰值)**: Automated sliding detection of peak 5-hour usage bursts.
  - **Weekly Quota Metrics (周度限额)**: Current calendar week (Mon-Sun), rolling 7-day (168h), and weekly burn rate.
  - **5-Hour Cycle Chronological Stacked Trend**: Stacked bar time series tracking token usage per 5-hour block.
- **🔣 4-Digit Compact Units & Instant Toggle / 4位单位与无缝切换**:
  - Auto-formats large token metrics into clean 4-digit representations (`1.234K`, `12.34M`, `123.4M`, `1.234B`, `1.234T`).
  - Interactive top bar toggle: `🔣 4-Digit Compact` $\longleftrightarrow$ `🔢 Full Numbers (12,345,678)` with persistent local storage.
- **👤 Multi-Account & Workspace Discovery / 多账号与工作区探测**:
  - Reads `~/.gemini/google_accounts.json` (`active` and `old` accounts) and conversation workspace URIs.
  - Interactive dropdown selector to filter by All Accounts or Active Account scopes.
- **⚡ Concurrency & Generation Speed / 吞吐速率分析**:
  - Decodes real-time Gemini 3.7 Flash generation throughput (reaching 600~750+ tok/s on long code blocks via TPU speculative decoding).
  - Accurate dual-metric calculations: **Fleet Total TPS** (cluster wall-clock throughput) vs **Avg Agent TPS** (individual agent generation speed).
- **🔍 Direct Protobuf Telemetry Parsing / 原生遥测解析**: Decodes binary protobuf payloads directly from `~/.gemini/antigravity-cli/conversations/*.db` SQLite databases with zero external Python dependencies.
- **💰 Smart Cost & Caching Analytics / 成本与缓存审计**: Calculates exact commercial API equivalent cost based on Gemini 3.7 Flash rates ($0.075 / $0.01875 / $0.30 per 1M), showing both **Original vs Discounted prices and actual $ savings**.
- **🗓️ 7-Day × 24-Hour Heatmap / 时段方格热力图**: Visualizes hourly token intensity across 168 time slots with logarithmic coloring and dual row/column **Tokens & Cost** aggregations.
- **🌐 Seamless Multilingual i18n / 多语言中英一键切换**: Toggle between Chinese (中文) and English (EN) dynamically with persistent user preference.
- **👥 Multi-Agent Role Matrix / 多代理角色多维透视**: Automatic classification of agents (Orchestrators, Dev Leads, QA Gatekeepers, Product Managers, Auditors) with Average Cost per Turn metrics.

---

## 📦 Installation / 安装使用

### Method 1: Using `pip` / `pipx` (Recommended)

```bash
# Clone the repository
git clone https://github.com/meomeo-dev/agy-token-report.git
cd agy-token-report

# Install locally
pip install .

# Or install in isolated environment via pipx
pipx install .
```

### Method 2: Direct Binary Link / 一键软链接

```bash
mkdir -p ~/.local/bin
cp agy_token_report/cli.py ~/.local/bin/agy-token-report
chmod +x ~/.local/bin/agy-token-report
```

---

## 🚀 Usage / 命令行使用

Once installed, execute `agy-token-report` (or alias `agy-tokens`) from anywhere:

```bash
# 1. Default: Parse all data, export to ~/Downloads/agy_token_report.html, and open browser
agy-token-report

# 2. Export to a custom path
agy-token-report -o /path/to/custom_report.html

# 3. Generate report silently without popping up browser
agy-token-report --no-open

# 4. View version and help
agy-token-report --version
agy-token-report --help
```

---

## 🏛️ Information Architecture / 报告结构设计

```
┌────────────────────────────────────────────────────────────────────────────────────────────────┐
│ ⚡ Antigravity CLI — Token 消耗与成本审计驾驶舱  [ 👤 账号筛选 ▼ ] [ 🔣 4位单位/完整 ] [ 中/EN ] 🟢LIVE│
│ 生成时间: 2026-08-16 · 52 个会话 · 3,600+ 轮调用 · 全量 4.3 亿 Tokens                             │
├────────────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                                │
│  ZONE A · 核心驾驶舱 (Executive Cockpit)                                                        │
│  ├─ A1: 实时 KPI 指示条 (全局总额 / 等效成本 / 5小时当前配额 / 本周自然周 / 缓存命中率)               │
│  ├─ A2: 4 张时段汇总卡片 (All Time / This Month / This Week / Today)                             │
│  └─ A3: Token 构成与思考/回复输出占比双甜甜圈图                                                 │
│                                                                                                │
├────────────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                                │
│  ZONE QUOTA · 配额周期与限额监控专区 (Quota Cycle & Rate Limit Dashboard)                         │
│  ├─ Q1: ⚡ 当前 5小时滑动配额窗口卡片 (当前用量、成本、轮次、缓存率、历史 5h 峰值记录及发生时段)        │
│  ├─ Q2: 📅 周度限额监控卡片 (本自然周、滑动 7 天、上周基准对比、周日均均值、滑动 7 天成本)             │
│  └─ Q3: 📊 5小时时序切片周期消耗走势图 (连续 5 小时切片柱状图 + 成本折线)                       │
│                                                                                                │
├────────────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                                │
│  ZONE B · 吞吐速率与多视角分析 (Throughput & Multi-Perspective Analytics)                       │
│  ├─ B1: ⚡ 速率与并发分析 KPI (单 Agent 均速 / 单 Agent 峰值 700+ t/s / 集群最高 QPM / 并发 Agent)  │
│  ├─ B2: ⏱️ 请求频次并发走势图 (集群总 QPM vs 单Agent平均)                                      │
│  ├─ B3: ⚡ Token 生成吞吐速率图 (集群总 TPS vs 单Agent平均 TPS)                                 │
│  ├─ B4: 6 个时间粒度柱状图 (本月按天、本周按天、今日按小时，Token 与 Cost 各 3 图)               │
│  ├─ B5: 7天 × 24小时方格热力图 (支持 4 位单位 / 完整数字一键切换)                               │
│  ├─ B6: Agent 角色分类消耗水平柱状图 (Orchestrator / Dev / QA / PM / Reviewer)                  │
│  └─ B7: 缓存效率与时段吞吐走势双轴图 (Cache Hit % vs Tokens)                                    │
│                                                                                                │
├────────────────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                                │
│  ZONE C · 透视与对比 (Pivot Tables & Comparisons)                                               │
│  ├─ C1: 时段环比对比表 (新增「当前5小时滑动窗口」与「滑动7天」关键统计行)                        │
│  ├─ C2: 模型细分统计表 (Gemini 3.7 Flash High / Pro / Flash-Lite，含原价与折扣)                 │
│  ├─ C3: Agent 角色多维透视表 (各工种会话数 / 轮次 / 算力占比 / 平均每轮单价)                      │
│  ├─ C4: Top 20 核心会话消耗排行表 (含工作区路径标注)                                            │
│  ├─ C5: 最近 7 天逐小时明细表 (支持点击折叠/展开)                                              │
│  └─ C6: 数据存储位置与统计方法系统说明 (底层文件 / Proto 映射 / 计费与配额公式)                   │
│                                                                                                │
└────────────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 📖 Methodology / 数据存储与计费原理

1. **Storage Location**: `~/.gemini/antigravity-cli/conversations/<id>.db` (SQLite 3).
2. **Protobuf Mapping**:
   - `metadata.Field 1.1 / 8.1`: Unix epoch execution timestamps (sec + nanos).
   - `metadata.Field 9 (UsageMetadata)`:
     - `Field 1`: Model ID (`1298` = Flash High, `1050` = Flash Lite Summary, `1299` = Pro)
     - `Field 2`: **Uncached Prompt Tokens** (未缓存输入)
     - `Field 5`: **Cached Prompt Tokens** (命中上下文缓存输入)
     - `Field 3`: **Total Output Tokens** (总输出)
     - `Field 9`: **Thinking / CoT Tokens** (思维链推理消耗)
     - `Field 10`: **Response Tokens** (模型回复内容)
3. **Pricing & Quota Formulation**:
   - **Uncached Input**: `$0.075 / 1M tokens`
   - **Cached Input**: `$0.01875 / 1M tokens` (75% Prompt Caching discount)
   - **Output Tokens**: `$0.30 / 1M tokens`
   - **5-Hour Quota**: Sliding $[T_{\text{now}}-5\text{h}, T_{\text{now}}]$ active usage and historical max peak calculation.
   - **Weekly Limit**: Mon 00:00 to current timestamp & rolling 168-hour cumulative totals.

---

## 🧪 Development & Testing / 开发与测试

```bash
# Run unit tests
python3 -m unittest discover tests
```

---

## 📄 License

[MIT License](LICENSE) © 2026 Antigravity Open Source Community
