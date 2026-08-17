# ⚡ `agy-token-report`

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![Release](https://img.shields.io/badge/release-v0.2.0-emerald.svg)](https://github.com/meomeo-dev/agy-token-report/releases)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0%20external-brightgreen.svg)]()

> 🚀 **High-performance Token usage, Quota limit monitoring, Cost audit, and Throughput telemetry dashboard for Google Antigravity CLI (`agy`).**
> 
> *专为 Google Antigravity CLI (`agy`) 打造的全息 Token 消耗、5小时与周配额监控、成本审计与并发速率分析大屏生成器。*

---

## 📸 Dashboard Preview / 大屏预览

<div align="center">
  <img src="docs/_assets/01_hero_dashboard.png" alt="Antigravity Token Report Hero Dashboard" width="100%" />
  <p><em>⚡ 全息实时驾驶舱：全局 KPI 指标条 · 4 大时段汇总卡片 · 实时多账号与工作区纯前端响应式联动切换</em></p>
</div>

<br>

<details>
<summary><b>🔍 点击展开查看各功能模块精细截图 (Module Details & Screenshots)</b></summary>

<br>

### ⏳ 1. Quota & Rate Limit Dashboard / 配额与限额监控专区
> 实时监控当前 5 小时滑动配额压力、历史最高 5 小时爆发峰值，以及 5 小时连续时序切片堆叠走势。

<div align="center">
  <img src="docs/_assets/02_quota_rate_limits.png" alt="Quota and Rate Limit Dashboard" width="100%" />
</div>

- **Active 5-Hour Rolling Window**: 实时计算 $[T_{now}-5\text{h}, T_{now}]$ 窗口内的 Token 消耗与花费，精准感知服务端限流风险。
- **Peak 5-Hour Record**: 双指针滑动窗口算法自动检测全量历史中最高的 5 小时连续爆发时段与消耗量。
- **5-Hour Cycle Chronological Stacked Trend**: 连续 5 小时时序切片柱状图，直观呈现 Prompt 缓存、未缓存、输出与花费演变。
- **Weekly Window**: 统计自然周（周一至周日）与滑动 7 天累计消耗，对比上周基准与日均消耗。

---

### ⚡ 2. Throughput & Concurrency / 吞吐速率与并发分析
> 毫秒级物理耗时验证，精准分析集群与单 Agent 推理速率，揭示 Gemini 3.7 Flash 在代码生成阶段达 600~840+ tok/s 的推测解码优势。

<div align="center">
  <img src="docs/_assets/03_throughput_concurrency.png" alt="Throughput and Concurrency Telemetry" width="100%" />
</div>

- **Avg & Peak Agent TPS**: 区分高密度思考与代码长文本生成速率，精准呈现单 Agent 物理生成速度。
- **Dual-Metric QPM & TPS Trends**: 双线走势图对比集群总吞吐 (Fleet Total) vs 单 Agent 平均生成速率 (Avg Agent TPS)。
- **Token Composition & Thinking Split**: 甜甜圈图拆分 Prompt 缓存率与输出中思维链 (Thinking) vs 最终回复 (Response) 的构成比例。

---

### 📊 3. Multi-Perspective Time Series / 多时间粒度消耗与成本趋势
> 本月按天、本周按天、今日按小时等多时间粒度柱状图，结合 Agent 角色分类与缓存效率双轴折线图。

<div align="center">
  <img src="docs/_assets/04_multiperspective_charts.png" alt="Multi-Perspective Charts" width="100%" />
</div>

- **6 Time-Granularity Charts**: 本月 Token/Cost、本周 Token/Cost、今日逐小时 Token/Cost 堆叠柱状图。
- **Agent Roles Breakdown**: 按 Orchestrator、Senior Dev、QA Gatekeeper、PM、Reviewer 横向堆叠统计。
- **Cache Hit % vs Tokens**: 双轴图表展示 Prompt Caching 命中率对总 Token 的节省效益走势。

---

### 🗓️ 4. 7-Day × 24-Hour Intensity Heatmap / 7×24小时方格热力图
> 168 个时段强度方格图，支持对数色彩映射与行列双向 Token & Cost 汇总。

<div align="center">
  <img src="docs/_assets/05_heatmap_7x24.png" alt="7-Day x 24-Hour Heatmap" width="100%" />
</div>

- **Logarithmic Heatmap Gradient**: 自动按时段负载计算对数热力色彩，深浅清晰。
- **Dual Aggregations**: 每一行计算日总 Tokens & 成本，每一列计算 7 天该时段的集中爆发强度。
- **Unit Toggle Support**: 热力图单元格数值完美支持 4 位紧凑单位与完整数字一键切换。

---

### 📑 5. Multi-Dimensional Pivot Tables / 多维透视表与排行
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

## 🌟 Key Features / 核心特性

- **⏳ Quota & Rate Limit Dashboard / 配额与限额监控**:
  - **Active 5-Hour Window (当前5小时滑动窗口)**: 实时计算 $[now - 5h, now]$ 的累计消耗，感知限流风险。
  - **Peak 5-Hour Detection (历史5小时峰值)**: 双指针算法自动检索全历史最高 5 小时连续爆发记录。
  - **Weekly Quota Metrics (周度限额)**: 自然周（周一至周日）、滑动 7 天（168h）及日均消耗分析。
  - **5-Hour Cycle Chronological Stacked Trend**: 连续 5 小时切片堆叠柱状图与花费折线。
- **🔣 4-Digit Compact Units & Instant Toggle / 4位单位与无缝切换**:
  - 自动将庞大 Token 格式化为标准 4 位数字单位（`1.234K`、`12.34M`、`123.4M`、`1.234B`、`1.234T`）。
  - 顶部一键切换 `🔣 4位紧凑单位` $\longleftrightarrow$ `🔢 完整数字 (12,345,678)`，支持 `localStorage` 本地持久化。
- **👤 Multi-Account & Workspace Reactive Filter / 多账号与工作区响应式联动**:
  - 自动挖掘 `~/.gemini/antigravity-cli/log/*.log` 中的 OAuth 登录时序流与工作区路径。
  - 纯前端响应式引擎：切换下拉框时，整页 5 大 KPI、4 张卡片、8 张图表、热力图与 5 张表格在 **50ms 内瞬间重算重绘**。
- **⚡ Concurrency & Generation Speed / 吞吐速率分析**:
  - 毫秒级解析 Gemini 3.7 Flash 在长代码流式阶段达 600~840+ tok/s 的推测解码（Speculative Decoding）机制。
  - **Fleet Total TPS**（集群全局吞吐）vs **Avg Agent TPS**（单 Agent 生成速率）双指标对比。
- **🔍 Direct Protobuf Telemetry Parsing / 原生遥测解析**: 直接解析 `~/.gemini/antigravity-cli/conversations/*.db` SQLite 数据库中的 Protobuf 二进制流，**零外部 Python 依赖**。
- **💰 Smart Cost & Caching Analytics / 成本与缓存审计**: 依据 Gemini 3.7 Flash 官方费率（$0.075 / $0.01875 / $0.30 每 100 万 Tokens），精确计算原价、折扣价与实际节省金额。
- **🗓️ 7-Day × 24-Hour Heatmap / 时段方格热力图**: 168 个时段强度对数热力图，行列双向汇总 Tokens 与 Cost。
- **🌐 Seamless Multilingual i18n / 多语言中英一键切换**: 支持中文与英文界面无缝动态切换。
- **👥 Multi-Agent Role Matrix / 多代理角色透视**: 自动分类 Orchestrator、Senior Dev、QA Gatekeeper、PM、Reviewer 并统计平均每轮单价。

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

安装完成后，在终端任意路径执行 `agy-token-report`（或快捷别名 `agy-tokens`）：

```bash
# 1. 默认执行：解析全量数据，导出至 ~/Downloads/agy_token_report.html 并自动在浏览器中打开
agy-token-report

# 2. 指定自定义导出路径
agy-token-report -o /path/to/custom_report.html

# 3. 静默生成报告（不自动唤起浏览器）
agy-token-report --no-open

# 4. 查看版本号与帮助信息
agy-token-report --version
agy-token-report --help
```

---

## 🏛️ Information Architecture / 报告结构设计

```
┌────────────────────────────────────────────────────────────────────────────────────────────────┐
│ ⚡ Antigravity CLI — Token 消耗与成本审计驾驶舱  [ 👤 账号筛选 ▼ ] [ 🔣 4位单位/完整 ] [ 中/EN ] 🟢LIVE│
│ 生成时间: 2026-08-16 · 53 个会话 · 4,000+ 轮调用 · 全量 4.8 亿 Tokens                             │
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
# Run unit test suite
python3 -m unittest discover -s tests
```

---

## 📄 License

MIT License © 2026 Antigravity Open Source Community
