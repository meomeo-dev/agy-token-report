# ⚡ `agy-token-report`

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![Release](https://img.shields.io/badge/release-v0.1.0-emerald.svg)](https://github.com/meomeo-dev/agy-token-report/releases)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0%20external-brightgreen.svg)]()

> 🚀 **High-performance Token usage, Cost audit, and Throughput telemetry dashboard for Google Antigravity CLI (`agy`).**
> 
> *专为 Google Antigravity CLI (`agy`) 打造的全息 Token 消耗、成本审计与并发速率分析大屏生成器。*

---

## 🌟 Key Features / 核心特性

- **🔍 Direct Protobuf Telemetry Parsing / 原生遥测解析**: Decodes binary protobuf payloads directly from `~/.gemini/antigravity-cli/conversations/*.db` SQLite databases with zero external Python dependencies.
- **💰 Smart Cost & Caching Analytics / 成本与缓存审计**: Calculates exact commercial API equivalent cost based on Gemini 3.7 Flash rates ($0.075 / $0.01875 / $0.30 per 1M), showing both **Original vs Discounted prices and actual $ savings**.
- **⚡ TPS & QPM Throughput Metrics / 速率与并发分析**: Analyzes model generation speed (**Tokens per Second, TPS**) and multi-agent invocation concurrency (**Queries per Minute, QPM**).
- **🗓️ 7-Day × 24-Hour Heatmap / 时段方格热力图**: Visualizes hourly token intensity across 168 time slots with logarithmic coloring and dual row/column **Tokens & Cost** aggregations.
- **🌐 Seamless Multilingual i18n / 多语言中英一键切换**: Toggle between Chinese (中文) and English (EN) dynamically with persistent user preference.
- **📊 6 Time-Scale Analytics Charts / 6大维度趋势图表**:
  - **This Month**: Daily Token & Cost trend
  - **This Week**: Weekly Token & Cost trend
  - **Today**: Hourly Token & Cost trend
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

## 🏛️ Information Architecture / 报告三大区域设计

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│ ⚡ Antigravity CLI — Token 消耗与成本审计驾驶舱                [ 中文 / EN ] 🟢LIVE│
│ 生成时间: 2026-08-16 · 32 个会话 · 1,889 轮调用 · 全量 1.95 亿 Tokens            │
├─────────────────────────────────────────────────────────────────────────────────┤
│                                                                                 │
│  ZONE A · 核心驾驶舱 (Executive Cockpit)                                        │
│  ├─ A1: 实时 KPI 指示条 (总Token / 总Cost / 今日Token / 今日Cost / 缓存命中率)  │
│  ├─ A2: 4 张时段汇总卡片 (All Time / This Month / This Week / Today)            │
│  └─ A3: Token 构成与思考/回复输出占比双甜甜圈图                                 │
│                                                                                 │
├─────────────────────────────────────────────────────────────────────────────────┤
│                                                                                 │
│  ZONE B · 多视角分析与并发速率 (Multi-Perspective & Throughput)                 │
│  ├─ B1: 6 个时间粒度柱状图 (本月按天、本周按天、今日按小时，Token 与 Cost 各 3 图) │
│  ├─ B2: 7天 × 24小时方格热力图 (双向汇总: 每行日总 + 底部每列时段 Tokens & Cost)│
│  ├─ B3: ⚡ TPS 与 QPM 吞吐与并发分析卡片 (Avg/Peak TPS + Avg/Peak QPM)          │
│  ├─ B4: ⚡ QPM 并发走势图 (req/min) 与 TPS 生成速率走势图 (tok/s)               │
│  ├─ B5: Agent 角色分类消耗水平柱状图 (Orchestrator / Dev / QA / PM / Reviewer) │
│  └─ B6: 缓存效率与时段吞吐走势双轴图 (Cache Hit % vs Tokens)                    │
│                                                                                 │
├─────────────────────────────────────────────────────────────────────────────────┤
│                                                                                 │
│  ZONE C · 透视与对比 (Pivot Tables & Comparisons)                               │
│  ├─ C1: 时段环比对比表 (今日vs昨日、本周vs上周、本月vs上月，含 ▲▼ 波动率)       │
│  ├─ C2: 模型细分统计表 (Gemini 3.7 Flash High / Pro / Flash-Lite，含原价与折扣) │
│  ├─ C3: Agent 角色多维透视表 (各工种会话数 / 轮次 / 算力占比 / 平均每轮单价)     │
│  ├─ C4: Top 20 核心会话消耗排行表                                              │
│  ├─ C5: 最近 7 天逐小时明细表 (支持点击折叠/展开)                              │
│  └─ C6: 数据存储位置与统计方法系统说明 (底层文件 / Proto 映射 / 计费公式)        │
│                                                                                 │
└─────────────────────────────────────────────────────────────────────────────────┘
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
3. **Pricing Formulation**:
   - **Uncached Input**: `$0.075 / 1M tokens`
   - **Cached Input**: `$0.01875 / 1M tokens` (75% Prompt Caching discount)
   - **Output Tokens**: `$0.30 / 1M tokens`
   - `Actual Cost = Uncached * $0.075/1M + Cached * $0.01875/1M + Output * $0.30/1M`
   - `Original Cost = (Uncached + Cached) * $0.075/1M + Output * $0.30/1M`
   - `Savings = Original Cost - Actual Cost`

---

## 🧪 Development & Testing / 开发与测试

```bash
# Run unit tests
python -m unittest discover tests
```

---

## 📄 License

[MIT License](LICENSE) © 2026 Antigravity Open Source Community
