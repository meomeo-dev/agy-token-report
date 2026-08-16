#!/usr/bin/env python3
"""
agy_token_report.py — Antigravity CLI Token & Cost Audit Report Generator

Features:
  - Multilingual i18n support (Instant Chinese / English toggle in UI).
  - Fleet & Per-Agent TPS (Tokens per Second) & QPM (Queries per Minute) concurrency metrics.
  - Multi-Agent concurrent fleet tracking (identifies simultaneous subagents vs single agents).
  - 7-Day x 24-Hour Grid Heatmap with dual Token & Cost row/column totals.
  - 6 Stacked Bar Charts (Month, Week, Today by day/hour).
  - Discounted pricing vs Original pricing comparisons.
  - CLI executable: defaults export to ~/Downloads/agy_token_report.html.

Usage:
    agy-token-report
    agy-token-report -o ~/custom_report.html --open
    python3 scripts/agy_token_report.py
"""

import sqlite3
import glob
import os
import sys
import json
import math
import argparse
import subprocess
from datetime import datetime, timedelta
from collections import defaultdict

# ─────────────────────────── Configuration & Pricing ───────────────────────────

DB_PATTERN = os.path.expanduser("~/.gemini/antigravity-cli/conversations/*.db")
DEFAULT_OUTPUT_PATH = os.path.expanduser("~/Downloads/agy_token_report.html")

# Official Gemini 3.7 Flash API Rates ($ per 1 Token)
PRICE_UNCACHED_PER_M = 0.075   # $0.075 / 1M uncached prompt
PRICE_CACHED_PER_M   = 0.01875 # $0.01875 / 1M cached prompt (75% off)
PRICE_OUTPUT_PER_M   = 0.30    # $0.30 / 1M output (thinking + response)

PRICE_UNCACHED = PRICE_UNCACHED_PER_M / 1_000_000
PRICE_CACHED   = PRICE_CACHED_PER_M   / 1_000_000
PRICE_OUTPUT   = PRICE_OUTPUT_PER_M   / 1_000_000

MODEL_NAMES = {
    1298: "Gemini 3.7 Flash (High)",
    1050: "Flash-Lite (Title/Summary)",
    1299: "Gemini 3.7 Pro / Special",
}

# ─────────────────────────── Protobuf Decoding Helpers ───────────────────────────

def _read_varint(buf, pos):
    res = shift = 0
    while pos < len(buf):
        b = buf[pos]; pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7
    return res, pos

def _parse_fields(buf):
    pos = 0; fields = []
    try:
        while pos < len(buf):
            key, pos = _read_varint(buf, pos)
            fn = key >> 3; wt = key & 7
            if wt == 0:
                val, pos = _read_varint(buf, pos); fields.append((fn, wt, val))
            elif wt == 1:
                fields.append((fn, wt, buf[pos:pos+8])); pos += 8
            elif wt == 2:
                length, pos = _read_varint(buf, pos)
                if pos + length > len(buf): break
                fields.append((fn, wt, buf[pos:pos+length])); pos += length
            elif wt == 5:
                fields.append((fn, wt, buf[pos:pos+4])); pos += 4
            else:
                break
    except Exception:
        pass
    return fields

def _parse_msg(buf):
    d = {}
    for fn, wt, val in _parse_fields(buf):
        d.setdefault(fn, []).append((wt, val))
    return d

# ─────────────────────────── Formatting Helpers ───────────────────────────

def format_num(n):
    if n is None or n == 0:
        return "0"
    return f"{n:,}"

def format_num_abbr(num):
    if num is None or num == 0:
        return "—"
    if num >= 1_000_000:
        return f"{num/1_000_000:.1f}M"
    if num >= 1_000:
        return f"{num/1_000:.0f}K"
    return str(num)

def calc_cost(uncached, cached, output):
    actual = uncached * PRICE_UNCACHED + cached * PRICE_CACHED + output * PRICE_OUTPUT
    original = (uncached + cached) * PRICE_UNCACHED + output * PRICE_OUTPUT
    savings = original - actual
    return actual, original, savings

def format_cost_html(actual, original, cached, compact=False):
    if cached > 0 and (original - actual) > 0.0001:
        savings = original - actual
        sav_pct = (savings / original * 100) if original > 0 else 0
        if compact:
            return f"<span class='cost-orig'>${original:.4f}</span> <strong class='cost-actual'>${actual:.4f}</strong> <span class='cost-save'>(-{sav_pct:.0f}%)</span>"
        return f"<span class='cost-orig'>${original:.4f}</span> <strong class='cost-actual'>${actual:.4f}</strong> <span class='cost-save' data-i18n-save>▼ -${savings:.4f} ({sav_pct:.0f}%)</span>"
    return f"<strong class='cost-actual'>${actual:.4f}</strong>"

def get_role_category(role_name):
    r = (role_name or "").lower()
    if "main root" in r or "orchestrator" in r or r == "main" or r == "main root session":
        return "Main Orchestrator"
    if "qa" in r or "gatekeeper" in r or "tester" in r:
        return "QA Gatekeeper"
    if "reviewer" in r or "auditor" in r or "coverage" in r or "cross-reviewer" in r:
        return "Reviewer / Auditor"
    if "pm" in r or "aesthetic" in r or "product" in r or "ux" in r:
        return "Product Manager"
    if "sprint author" in r or "author" in r:
        return "Sprint Author"
    if "dev" in r or "engineer" in r or "systems lead" in r or "architecture" in r:
        return "Senior Dev"
    return "Other Agents"

# ─────────────────────────── Data Extraction & Parsing ───────────────────────────

def extract_all_data(db_pattern=None):
    pattern = db_pattern or DB_PATTERN
    db_paths = glob.glob(pattern)
    steps = []
    conversations = {}

    for db_path in db_paths:
        cid = os.path.basename(db_path).replace(".db", "")
        try:
            conn = sqlite3.connect(db_path)
            cur = conn.cursor()

            # 1. Extract Role Name from trajectory_metadata_blob table (id='main')
            role_name = "Main Root Session"
            try:
                cur.execute('SELECT data FROM trajectory_metadata_blob WHERE id="main";')
                rows = cur.fetchall()
                if rows and rows[0][0]:
                    msg = _parse_msg(rows[0][0])
                    if 8 in msg:
                        for wt, raw in msg[8]:
                            if wt == 2:
                                f8 = _parse_msg(raw)
                                if 2 in f8:
                                    role_name = f8[2][0][1].decode("utf-8", errors="ignore")
            except Exception:
                pass

            # 2. Extract Steps & Timing & Usage Metadata
            cur.execute("SELECT idx, step_type, metadata FROM steps WHERE metadata IS NOT NULL ORDER BY idx;")
            c_turns = c_uncached = c_cached = c_output = c_thinking = c_response = 0

            for _idx, _stype, mdata in cur.fetchall():
                top = _parse_msg(mdata)
                if 9 not in top:
                    continue

                # Timestamps: t_start (field 1) and t_end (field 8)
                t_start = 0.0
                t_end = 0.0
                if 1 in top and top[1][0][0] == 2:
                    s1 = _parse_msg(top[1][0][1])
                    if 1 in s1:
                        t_start = s1[1][0][1] + (s1.get(2, [(0,0)])[0][1] / 1e9)
                if 8 in top and top[8][0][0] == 2:
                    s8 = _parse_msg(top[8][0][1])
                    if 1 in s8:
                        t_end = s8[1][0][1] + (s8.get(2, [(0,0)])[0][1] / 1e9)

                duration = (t_end - t_start) if (t_end > t_start > 0) else 0.0

                for wt, raw9 in top[9]:
                    if wt != 2:
                        continue
                    f9 = _parse_msg(raw9)
                    mid      = f9.get(1,  [(0, 0)])[0][1]
                    uncached = f9.get(2,  [(0, 0)])[0][1]
                    out      = f9.get(3,  [(0, 0)])[0][1]
                    cached   = f9.get(5,  [(0, 0)])[0][1]
                    think    = f9.get(9,  [(0, 0)])[0][1]
                    resp     = f9.get(10, [(0, 0)])[0][1]

                    if uncached == 0 and cached == 0 and out == 0:
                        continue

                    c_turns += 1
                    c_uncached += uncached
                    c_cached += cached
                    c_output += out
                    c_thinking += think
                    c_response += resp

                    steps.append({
                        "conv_id": cid,
                        "role": role_name,
                        "cat": get_role_category(role_name),
                        "model_id": mid,
                        "ts": t_start if t_start > 0 else 0,
                        "duration": duration,
                        "uncached": uncached,
                        "cached": cached,
                        "output": out,
                        "thinking": think,
                        "response": resp,
                    })

            if c_turns > 0:
                conversations[cid] = {
                    "id": cid,
                    "role": role_name,
                    "cat": get_role_category(role_name),
                    "turns": c_turns,
                    "uncached": c_uncached,
                    "cached": c_cached,
                    "output": c_output,
                    "thinking": c_thinking,
                    "response": c_response,
                    "total": c_uncached + c_cached + c_output,
                }

            conn.close()
        except Exception as e:
            print(f"Warning parsing {db_path}: {e}")

    return steps, conversations

def generate_html_report(db_pattern=None, output_path=DEFAULT_OUTPUT_PATH, open_browser=False):
    steps, conversations = extract_all_data(db_pattern=db_pattern)

    now = datetime.now()
    today_date = now.date()
    today_start = datetime(now.year, now.month, now.day)
    yesterday_start = today_start - timedelta(days=1)
    
    # Week start (Monday)
    week_start = today_start - timedelta(days=today_start.weekday())
    last_week_start = week_start - timedelta(days=7)
    last_week_end = week_start
    
    # Month start
    month_start = today_start.replace(day=1)
    last_month_end = month_start
    if month_start.month == 1:
        last_month_start = month_start.replace(year=month_start.year - 1, month=12, day=1)
    else:
        last_month_start = month_start.replace(month=month_start.month - 1, day=1)

    # 7 Days start (today - 6 days)
    seven_days_ago_date = today_date - timedelta(days=6)
    seven_days_ago_start = datetime(seven_days_ago_date.year, seven_days_ago_date.month, seven_days_ago_date.day)

    # ── Time period aggregations ──
    periods = {
        "all":        defaultdict(int),
        "today":      defaultdict(int),
        "yesterday":  defaultdict(int),
        "week":       defaultdict(int),
        "last_week":  defaultdict(int),
        "month":      defaultdict(int),
        "last_month": defaultdict(int),
    }

    models = defaultdict(lambda: defaultdict(int))
    hourly_buckets = {}  # "YYYY-MM-DD HH" -> dict

    # Hourly buckets for Today chart (24 hours)
    chart_today_hours = {h: {"u": 0, "c": 0, "o": 0, "cst": 0.0} for h in range(24)}

    # Daily buckets for This Week (7 days: Mon..Sun)
    chart_week_days = {d: {"u": 0, "c": 0, "o": 0, "cst": 0.0} for d in range(7)}

    # Daily buckets for This Month (days 1..days in month)
    days_in_current_month = (month_start.replace(month=month_start.month % 12 + 1, day=1) - timedelta(days=1)).day if month_start.month < 12 else 31
    chart_month_days = {d: {"u": 0, "c": 0, "o": 0, "cst": 0.0} for d in range(1, days_in_current_month + 1)}

    # Heatmap 7x24 grid: 7 rows (days 0..6) x 24 cols (hours 0..23)
    heatmap_grid = [[{"total": 0, "cost": 0.0, "turns": 0, "uncached": 0, "cached": 0, "output": 0} for _ in range(24)] for _ in range(7)]

    # Cache efficiency trend (by active hour in last 7 days)
    cache_trend_data = {}

    # ── Fleet & Multi-Agent Throughput Analytics (TPS & QPM) ──
    minute_buckets = defaultdict(lambda: {
        "queries": 0,
        "total_tokens": 0,
        "output_tokens": 0,
        "gen_dur": 0.0,
        "active_convs": set(),
        "step_tps_list": []
    })

    for s in steps:
        dt = datetime.fromtimestamp(s["ts"]) if s["ts"] > 0 else now
        u, c, o, thk, rsp = s["uncached"], s["cached"], s["output"], s["thinking"], s["response"]
        dur = s["duration"]
        act_c, orig_c, sav_c = calc_cost(u, c, o)

        def add_p(p_key):
            p = periods[p_key]
            p["turns"] += 1
            p["uncached"] += u
            p["cached"] += c
            p["output"] += o
            p["thinking"] += thk
            p["response"] += rsp
            p["actual_cost"] += act_c
            p["orig_cost"] += orig_c
            p["savings"] += sav_c

        add_p("all")

        # Today vs Yesterday
        if dt >= today_start:
            add_p("today")
            chart_today_hours[dt.hour]["u"] += u
            chart_today_hours[dt.hour]["c"] += c
            chart_today_hours[dt.hour]["o"] += o
            chart_today_hours[dt.hour]["cst"] += act_c
        elif yesterday_start <= dt < today_start:
            add_p("yesterday")

        # This Week vs Last Week
        if dt >= week_start:
            add_p("week")
            wd = dt.weekday() # 0 = Mon, 6 = Sun
            chart_week_days[wd]["u"] += u
            chart_week_days[wd]["c"] += c
            chart_week_days[wd]["o"] += o
            chart_week_days[wd]["cst"] += act_c
        elif last_week_start <= dt < last_week_end:
            add_p("last_week")

        # This Month vs Last Month
        if dt >= month_start:
            add_p("month")
            if dt.day in chart_month_days:
                chart_month_days[dt.day]["u"] += u
                chart_month_days[dt.day]["c"] += c
                chart_month_days[dt.day]["o"] += o
                chart_month_days[dt.day]["cst"] += act_c
        elif last_month_start <= dt < last_month_end:
            add_p("last_month")

        # Heatmap & Hourly aggregation (last 7 days)
        if dt >= seven_days_ago_start:
            day_idx = (dt.date() - seven_days_ago_date).days
            if 0 <= day_idx < 7 and 0 <= dt.hour < 24:
                cell = heatmap_grid[day_idx][dt.hour]
                cell["total"] += (u + c + o)
                cell["cost"] += act_c
                cell["turns"] += 1
                cell["uncached"] += u
                cell["cached"] += c
                cell["output"] += o

            hk = dt.strftime("%Y-%m-%d %H:00")
            if hk not in cache_trend_data:
                cache_trend_data[hk] = {"u": 0, "c": 0, "o": 0, "tot": 0}
            cache_trend_data[hk]["u"] += u
            cache_trend_data[hk]["c"] += c
            cache_trend_data[hk]["o"] += o
            cache_trend_data[hk]["tot"] += (u + c + o)

            if hk not in hourly_buckets:
                hourly_buckets[hk] = {"turns": 0, "uncached": 0, "cached": 0, "output": 0, "thinking": 0, "response": 0}
            hb = hourly_buckets[hk]
            hb["turns"] += 1
            hb["uncached"] += u
            hb["cached"] += c
            hb["output"] += o
            hb["thinking"] += thk
            hb["response"] += rsp

        # Models
        mname = MODEL_NAMES.get(s["model_id"], f"Model_{s['model_id']}")
        m = models[mname]
        m["turns"] += 1
        m["uncached"] += u
        m["cached"] += c
        m["output"] += o
        m["thinking"] += thk
        m["response"] += rsp
        m["actual_cost"] += act_c
        m["orig_cost"] += orig_c
        m["savings"] += sav_c

        # Throughput buckets (TPS & QPM with multi-agent concurrency)
        if s["ts"] > 0:
            min_key = dt.strftime("%Y-%m-%d %H:%M")
            mb = minute_buckets[min_key]
            mb["queries"] += 1
            mb["total_tokens"] += (u + c + o)
            mb["output_tokens"] += o
            mb["gen_dur"] += dur
            mb["active_convs"].add(s["conv_id"])
            if dur > 0.08 and o > 5:
                step_tps = o / dur
                mb["step_tps_list"].append(step_tps)

    for p in periods.values():
        p["total"] = p["uncached"] + p["cached"] + p["output"]

    # ── Compute Fleet & Per-Agent Throughput Metrics ──
    fleet_qpm_vals = [v["queries"] for v in minute_buckets.values()] if minute_buckets else [0]
    agent_qpm_vals = [
        round(v["queries"] / len(v["active_convs"]), 1) if v["active_convs"] else 0
        for v in minute_buckets.values()
    ]
    concurrent_agent_counts = [len(v["active_convs"]) for v in minute_buckets.values()] if minute_buckets else [1]
    
    all_step_tps = [t for v in minute_buckets.values() for t in v["step_tps_list"]]

    peak_fleet_qpm = max(fleet_qpm_vals) if fleet_qpm_vals else 0
    avg_fleet_qpm = (sum(fleet_qpm_vals) / len(fleet_qpm_vals)) if fleet_qpm_vals else 0.0
    
    peak_agent_qpm = max(agent_qpm_vals) if agent_qpm_vals else 0.0
    avg_agent_qpm = (sum(agent_qpm_vals) / len(agent_qpm_vals)) if agent_qpm_vals else 0.0

    peak_concurrent_agents = max(concurrent_agent_counts) if concurrent_agent_counts else 1

    peak_agent_tps = max(all_step_tps) if all_step_tps else 0.0
    avg_agent_tps = (sum(all_step_tps) / len(all_step_tps)) if all_step_tps else 0.0

    # 60 most recent active minutes timeline
    sorted_min_keys = sorted(minute_buckets.keys())[-60:]
    chart_qpm_labels = [k.split()[1] for k in sorted_min_keys]
    chart_fleet_qpm = [minute_buckets[k]["queries"] for k in sorted_min_keys]
    chart_agent_qpm = [
        round(minute_buckets[k]["queries"] / len(minute_buckets[k]["active_convs"]), 1)
        if minute_buckets[k]["active_convs"] else 0
        for k in sorted_min_keys
    ]
    chart_concurrent_agents = [len(minute_buckets[k]["active_convs"]) for k in sorted_min_keys]

    chart_fleet_tps = [
        round((minute_buckets[k]["output_tokens"] / minute_buckets[k]["gen_dur"]), 1)
        if minute_buckets[k]["gen_dur"] > 0 else 0
        for k in sorted_min_keys
    ]
    chart_agent_tps = [
        round((minute_buckets[k]["output_tokens"] / minute_buckets[k]["gen_dur"] / len(minute_buckets[k]["active_convs"])), 1)
        if minute_buckets[k]["gen_dur"] > 0 and minute_buckets[k]["active_convs"] else 0
        for k in sorted_min_keys
    ]

    # ── Role Pivot Data ──
    role_pivot = defaultdict(lambda: defaultdict(int))
    for cv in conversations.values():
        cat = cv["cat"]
        rp = role_pivot[cat]
        rp["convs"] += 1
        rp["turns"] += cv["turns"]
        rp["uncached"] += cv["uncached"]
        rp["cached"] += cv["cached"]
        rp["output"] += cv["output"]
        rp["thinking"] += cv["thinking"]
        rp["response"] += cv["response"]
        rp["total"] += cv["total"]
        act_c, orig_c, sav_c = calc_cost(cv["uncached"], cv["cached"], cv["output"])
        rp["actual_cost"] += act_c
        rp["orig_cost"] += orig_c
        rp["savings"] += sav_c

    # ── Prepare Chart.js Payloads ──
    chart_payload = {
        "donut_all": [periods["all"]["uncached"], periods["all"]["cached"], periods["all"]["output"]],
        "donut_out": [periods["all"]["thinking"], periods["all"]["response"]],
        "month": {
            "labels": [f"{d}日" for d in range(1, days_in_current_month + 1)],
            "labels_en": [f"Day {d}" for d in range(1, days_in_current_month + 1)],
            "u": [chart_month_days[d]["u"] for d in range(1, days_in_current_month + 1)],
            "c": [chart_month_days[d]["c"] for d in range(1, days_in_current_month + 1)],
            "o": [chart_month_days[d]["o"] for d in range(1, days_in_current_month + 1)],
            "cst_u": [round((chart_month_days[d]["u"] * PRICE_UNCACHED), 6) for d in range(1, days_in_current_month + 1)],
            "cst_c": [round((chart_month_days[d]["c"] * PRICE_CACHED), 6) for d in range(1, days_in_current_month + 1)],
            "cst_o": [round((chart_month_days[d]["o"] * PRICE_OUTPUT), 6) for d in range(1, days_in_current_month + 1)],
        },
        "week": {
            "labels": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
            "labels_en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
            "u": [chart_week_days[d]["u"] for d in range(7)],
            "c": [chart_week_days[d]["c"] for d in range(7)],
            "o": [chart_week_days[d]["o"] for d in range(7)],
            "cst_u": [round((chart_week_days[d]["u"] * PRICE_UNCACHED), 6) for d in range(7)],
            "cst_c": [round((chart_week_days[d]["c"] * PRICE_CACHED), 6) for d in range(7)],
            "cst_o": [round((chart_week_days[d]["o"] * PRICE_OUTPUT), 6) for d in range(7)],
        },
        "today": {
            "labels": [f"{h:02d}:00" for h in range(24)],
            "labels_en": [f"{h:02d}:00" for h in range(24)],
            "u": [chart_today_hours[h]["u"] for h in range(24)],
            "c": [chart_today_hours[h]["c"] for h in range(24)],
            "o": [chart_today_hours[h]["o"] for h in range(24)],
            "cst_u": [round((chart_today_hours[h]["u"] * PRICE_UNCACHED), 6) for h in range(24)],
            "cst_c": [round((chart_today_hours[h]["c"] * PRICE_CACHED), 6) for h in range(24)],
            "cst_o": [round((chart_today_hours[h]["o"] * PRICE_OUTPUT), 6) for h in range(24)],
        },
        "roles": {
            "labels": list(role_pivot.keys()),
            "u": [v["uncached"] for v in role_pivot.values()],
            "c": [v["cached"] for v in role_pivot.values()],
            "o": [v["output"] for v in role_pivot.values()],
        },
        "trend": {
            "labels": sorted(cache_trend_data.keys()),
            "hit_rate": [
                round((cache_trend_data[k]["c"] / (cache_trend_data[k]["c"] + cache_trend_data[k]["u"]) * 100), 1)
                if (cache_trend_data[k]["c"] + cache_trend_data[k]["u"]) > 0 else 0
                for k in sorted(cache_trend_data.keys())
            ],
            "total_tokens": [cache_trend_data[k]["tot"] for k in sorted(cache_trend_data.keys())],
        },
        "throughput": {
            "labels": chart_qpm_labels,
            "fleet_qpm": chart_fleet_qpm,
            "agent_qpm": chart_agent_qpm,
            "concurrent_agents": chart_concurrent_agents,
            "fleet_tps": chart_fleet_tps,
            "agent_tps": chart_agent_tps,
        }
    }

    # ── Render HTML Components ──
    grand_all = periods["all"]
    grand_today = periods["today"]
    grand_prompt = grand_all["uncached"] + grand_all["cached"]
    grand_cache_rate = (grand_all["cached"] / grand_prompt * 100) if grand_prompt > 0 else 0

    kpi_strip_html = f"""
    <div class="kpi-strip">
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_tot_tok">全局总消耗</div>
            <div class="kpi-value text-accent">{format_num(grand_all['total'])}</div>
            <div class="kpi-sub"><span data-i18n="conv_count_lbl">共</span> {len(conversations)} <span data-i18n="conv_unit">个会话</span> / {grand_all['turns']:,} <span data-i18n="turn_unit">轮调用</span></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_tot_cst">等效商业成本</div>
            <div class="kpi-value text-accent">${grand_all['actual_cost']:.4f}</div>
            <div class="kpi-sub"><span data-i18n="orig_price_lbl">原价</span> ${grand_all['orig_cost']:.2f} · <span class="text-green">▼<span data-i18n="save_lbl">省</span> ${grand_all['savings']:.2f} (75% Off)</span></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_today_tok">今日消耗</div>
            <div class="kpi-value">{format_num(grand_today['total'])}</div>
            <div class="kpi-sub">{grand_today['turns']:,} <span data-i18n="turn_unit">轮调用</span> ({format_num(grand_today['output'])} <span data-i18n="out_lbl">输出</span>)</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_today_cst">今日成本</div>
            <div class="kpi-value">${grand_today['actual_cost']:.4f}</div>
            <div class="kpi-sub"><span data-i18n="orig_price_lbl">原价</span> ${grand_today['orig_cost']:.2f} · <span class="text-green">▼<span data-i18n="save_lbl">省</span> ${grand_today['savings']:.2f}</span></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_cache_hit">上下文缓存命中率</div>
            <div class="kpi-value text-teal">{grand_cache_rate:.1f}%</div>
            <div class="kpi-sub">{format_num(grand_all['cached'])} / {format_num(grand_prompt)} Prompt</div>
        </div>
    </div>
    """

    # A2: 4 Summary Cards
    def make_summary_card(title_key, default_title, p_key):
        p = periods[p_key]
        p_prompt = p["uncached"] + p["cached"]
        hit_pct = (p["cached"] / p_prompt * 100) if p_prompt > 0 else 0
        cost_html = format_cost_html(p["actual_cost"], p["orig_cost"], p["cached"])
        return f"""
        <div class="summary-card">
            <div class="card-header">
                <span class="card-title" data-i18n="{title_key}">{default_title}</span>
                <span class="card-tag">{p['turns']:,} Turns</span>
            </div>
            <div class="card-main-metric">{format_num(p['total'])} <span class="unit">Tokens</span></div>
            <div class="card-cost-line"><span data-i18n="est_cost_lbl">估算成本</span>: {cost_html}</div>
            <div class="card-meta-grid">
                <div class="meta-item"><span class="lbl" data-i18n="uncached_in">未缓存输入</span><span class="val val-blue">{format_num(p['uncached'])}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="cached_in">命中缓存输入</span><span class="val val-teal">{format_num(p['cached'])}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="cache_hit_rate">缓存命中率</span><span class="val val-teal">{hit_pct:.1f}%</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="tot_output">总输出 Tokens</span><span class="val val-orange">{format_num(p['output'])}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="thinking_cot">思维链思考</span><span class="val">{format_num(p['thinking'])}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="resp_content">实际回复内容</span><span class="val">{format_num(p['response'])}</span></div>
            </div>
        </div>
        """

    summary_cards_html = f"""
    <div class="summary-grid">
        {make_summary_card("card_all_title", "全部历史", "all")}
        {make_summary_card("card_month_title", "本月消耗", "month")}
        {make_summary_card("card_week_title", "本周消耗", "week")}
        {make_summary_card("card_today_title", "今日消耗", "today")}
    </div>
    """

    # B2: Heatmap Table
    def get_heat_style(val, max_v):
        if val == 0:
            return "background:hsl(220,15%,12%);color:hsl(220,10%,35%);"
        ratio = math.log1p(val) / math.log1p(max_v) if max_v > 0 else 0
        if ratio < 0.2:
            h, s, l = 210, 60, int(20 + ratio * 80)
        elif ratio < 0.4:
            r2 = (ratio - 0.2) / 0.2
            h, s, l = int(210 - r2 * 60), 65, int(36 + r2 * 10)
        elif ratio < 0.6:
            r2 = (ratio - 0.4) / 0.2
            h, s, l = int(150 - r2 * 90), 70, int(40 + r2 * 8)
        elif ratio < 0.8:
            r2 = (ratio - 0.6) / 0.2
            h, s, l = int(60 - r2 * 30), 80, int(45 + r2 * 5)
        else:
            r2 = (ratio - 0.8) / 0.2
            h, s, l = int(30 - r2 * 30), int(85 + r2 * 10), int(45 - r2 * 10)
        text_color = "hsl(0,0%,95%)" if l < 42 else "hsl(0,0%,10%)"
        return f"background:hsl({h},{s}%,{l}%);color:{text_color};"

    max_heat_val = max(max(c["total"] for c in row) for row in heatmap_grid)
    if max_heat_val == 0:
        max_heat_val = 1

    hm_header_html = "<tr><th class='hm-sticky-left' data-i18n='hm_date_hr'>日期 \\ 小时</th>" + "".join([f"<th class='hm-col-hdr'>{h:02d}</th>" for h in range(24)]) + "<th class='hm-total-hdr' data-i18n='hm_day_tok'>日总 Token</th><th class='hm-total-hdr' data-i18n='hm_day_cst'>日总成本</th></tr>"

    hm_body_html = ""
    col_tokens = [0] * 24
    col_costs = [0.0] * 24

    for i in range(7):
        row_date = seven_days_ago_date + timedelta(days=i)
        is_today = (row_date == today_date)
        date_lbl = f"{row_date.strftime('%m/%d')} {row_date.strftime('%a')}"
        if is_today:
            date_lbl += " (Today)"

        row_tot_tok = sum(heatmap_grid[i][h]["total"] for h in range(24))
        row_tot_cst = sum(heatmap_grid[i][h]["cost"] for h in range(24))

        hm_body_html += f"<tr><td class='hm-sticky-left {'hm-today' if is_today else ''}'>{date_lbl}</td>"
        for h in range(24):
            c_data = heatmap_grid[i][h]
            tok = c_data["total"]
            cst = c_data["cost"]
            col_tokens[h] += tok
            col_costs[h] += cst

            style = get_heat_style(tok, max_heat_val)
            tip = f"{date_lbl} {h:02d}:00\nTokens: {tok:,}\nCost: ${cst:.4f}\nTurns: {c_data['turns']}"
            hm_body_html += f"<td class='hm-cell' style='{style}' title='{tip}'>{format_num_abbr(tok)}</td>"

        hm_body_html += f"<td class='hm-row-tot'>{format_num(row_tot_tok)}</td><td class='hm-row-cst'>${row_tot_cst:.4f}</td></tr>"

    # Bottom Column Totals Row (Showing both Tokens and Cost)
    hm_body_html += "<tr class='hm-col-tot-row'><td class='hm-sticky-left' style='font-weight:700;' data-i18n='hm_col_summary_lbl'>7日时段汇总</td>"
    for h in range(24):
        cst_col_str = f"${col_costs[h]:.2f}" if col_costs[h] > 0 else "—"
        tok_col_str = format_num_abbr(col_tokens[h])
        hm_body_html += f"""
        <td class='hm-cell-tot' title='7-Day {h:02d}:00: {col_tokens[h]:,} Tokens (${col_costs[h]:.4f})'>
            <div class='col-tot-tok'>{tok_col_str}</div>
            <div class='col-tot-cst'>{cst_col_str}</div>
        </td>
        """
    hm_body_html += f"<td class='hm-grand-tot'>{format_num(sum(col_tokens))}</td><td class='hm-grand-cst'>${sum(col_costs):.4f}</td></tr>"

    # C1: Period Comparison Table Rows
    def render_period_row(label_key, default_lbl, curr_key, prev_key):
        curr = periods[curr_key]
        prev = periods[prev_key] if prev_key else None

        change_html = "—"
        if prev and prev["total"] > 0:
            diff = curr["total"] - prev["total"]
            pct = (diff / prev["total"]) * 100
            if pct > 0:
                change_html = f"<span class='text-orange'>▲ +{pct:.1f}%</span>"
            elif pct < 0:
                change_html = f"<span class='text-teal'>▼ {pct:.1f}%</span>"
            else:
                change_html = "0.0%"
        elif prev and prev["total"] == 0 and curr["total"] > 0:
            change_html = f"<span class='text-orange' data-i18n='new_badge'>▲ 新增</span>"

        cost_cell = format_cost_html(curr["actual_cost"], curr["orig_cost"], curr["cached"])
        return f"""
        <tr>
            <td style="font-weight:600;" data-i18n="{label_key}">{default_lbl}</td>
            <td>{curr['turns']:,}</td>
            <td class="text-blue">{format_num(curr['uncached'])}</td>
            <td class="text-teal">{format_num(curr['cached'])}</td>
            <td class="text-orange">{format_num(curr['output'])}</td>
            <td><strong>{format_num(curr['total'])}</strong></td>
            <td>{cost_cell}</td>
            <td>{change_html}</td>
        </tr>
        """

    period_rows_html = (
        render_period_row("p_today", "今日", "today", "yesterday") +
        render_period_row("p_yesterday", "昨日", "yesterday", None) +
        render_period_row("p_week", "本周", "week", "last_week") +
        render_period_row("p_last_week", "上周", "last_week", None) +
        render_period_row("p_month", "本月", "month", "last_month") +
        render_period_row("p_last_month", "上月", "last_month", None)
    )

    # C2: Model Breakdown Rows
    model_rows_html = ""
    for mname, ms in sorted(models.items(), key=lambda x: (x[1]["uncached"] + x[1]["cached"] + x[1]["output"]), reverse=True):
        mtot = ms["uncached"] + ms["cached"] + ms["output"]
        cost_cell = format_cost_html(ms["actual_cost"], ms["orig_cost"], ms["cached"])
        model_rows_html += f"""
        <tr>
            <td style="font-weight:600;">{mname}</td>
            <td>{ms['turns']:,}</td>
            <td class="text-blue">{format_num(ms['uncached'])}</td>
            <td class="text-teal">{format_num(ms['cached'])}</td>
            <td class="text-orange">{format_num(ms['output'])}</td>
            <td>{format_num(ms['thinking'])}</td>
            <td>{format_num(ms['response'])}</td>
            <td><strong>{format_num(mtot)}</strong></td>
            <td>{cost_cell}</td>
        </tr>
        """

    # C3: Agent Role Pivot Rows
    role_rows_html = ""
    for cat, rp in sorted(role_pivot.items(), key=lambda x: x[1]["total"], reverse=True):
        cost_cell = format_cost_html(rp["actual_cost"], rp["orig_cost"], rp["cached"])
        avg_cost_per_turn = (rp["actual_cost"] / rp["turns"]) if rp["turns"] > 0 else 0
        role_rows_html += f"""
        <tr>
            <td style="font-weight:600;">{cat}</td>
            <td>{rp['convs']}</td>
            <td>{rp['turns']:,}</td>
            <td class="text-blue">{format_num(rp['uncached'])}</td>
            <td class="text-teal">{format_num(rp['cached'])}</td>
            <td class="text-orange">{format_num(rp['output'])}</td>
            <td><strong>{format_num(rp['total'])}</strong></td>
            <td>{cost_cell}</td>
            <td style="font-variant-numeric:tabular-nums;color:var(--text-1);">${avg_cost_per_turn:.4f}</td>
        </tr>
        """

    # C4: Top 20 Conversations Rows
    conv_rows_html = ""
    sorted_convs = sorted(conversations.values(), key=lambda x: x["total"], reverse=True)
    for i, cr in enumerate(sorted_convs[:20], 1):
        act_c, orig_c, _ = calc_cost(cr["uncached"], cr["cached"], cr["output"])
        cost_cell = format_cost_html(act_c, orig_c, cr["cached"], compact=True)
        conv_rows_html += f"""
        <tr>
            <td>{i}</td>
            <td><code title="{cr['id']}">{cr['id'][:8]}</code></td>
            <td style="font-weight:500;">{cr['role']}</td>
            <td><span class="role-badge">{cr['cat']}</span></td>
            <td>{cr['turns']:,}</td>
            <td class="text-blue">{format_num(cr['uncached'])}</td>
            <td class="text-teal">{format_num(cr['cached'])}</td>
            <td class="text-orange">{format_num(cr['output'])}</td>
            <td><strong>{format_num(cr['total'])}</strong></td>
            <td>{cost_cell}</td>
        </tr>
        """

    # C5: Last 7 Days Hourly Detail Rows
    hourly_detail_html = ""
    for hk in sorted(hourly_buckets.keys(), reverse=True):
        hb = hourly_buckets[hk]
        h_tot = hb["uncached"] + hb["cached"] + hb["output"]
        act_c, orig_c, _ = calc_cost(hb["uncached"], hb["cached"], hb["output"])
        cost_cell = format_cost_html(act_c, orig_c, hb["cached"], compact=True)
        hourly_detail_html += f"""
        <tr>
            <td style="font-weight:600;font-variant-numeric:tabular-nums;">{hk}</td>
            <td>{hb['turns']:,}</td>
            <td class="text-blue">{format_num(hb['uncached'])}</td>
            <td class="text-teal">{format_num(hb['cached'])}</td>
            <td class="text-orange">{format_num(hb['output'])}</td>
            <td>{format_num(hb['thinking'])}</td>
            <td>{format_num(hb['response'])}</td>
            <td><strong>{format_num(h_tot)}</strong></td>
            <td>{cost_cell}</td>
        </tr>
        """

    # ── Assemble Master HTML ──
    generated_at_str = now.strftime("%Y-%m-%d %H:%M:%S")

    html_template = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Antigravity CLI — Token &amp; Cost Audit Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"></script>
<style>
:root {{
    --bg-0: hsl(220,18%,8%);
    --bg-1: hsl(220,16%,11%);
    --bg-2: hsl(220,14%,15%);
    --bg-3: hsl(220,12%,20%);
    --bg-card: hsl(220,15%,12%);
    --text-0: hsl(220,10%,95%);
    --text-1: hsl(220,8%,75%);
    --text-2: hsl(220,6%,50%);
    --accent: hsl(160,70%,50%);
    --accent-glow: hsla(160,70%,50%,0.15);
    --blue: hsl(210,85%,62%);
    --teal: hsl(160,70%,50%);
    --orange: hsl(32,95%,60%);
    --purple: hsl(270,75%,68%);
    --pink: hsl(330,80%,65%);
    --red: hsl(0,75%,62%);
    --radius-lg: 12px;
    --radius-md: 8px;
}}
*, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
    background: var(--bg-0);
    color: var(--text-0);
    line-height: 1.5;
    padding: 24px;
    max-width: 1520px;
    margin: 0 auto;
}}
a {{ color: var(--accent); text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
code {{ font-family: 'JetBrains Mono', SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 0.88em; background: var(--bg-2); padding: 2px 5px; border-radius: 4px; color: var(--blue); }}

.header-bar {{
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 24px; border-bottom: 1px solid var(--bg-3); padding-bottom: 16px;
}}
.title-group h1 {{
    font-size: 1.65rem; font-weight: 700; letter-spacing: -0.02em;
    display: flex; align-items: center; gap: 10px;
}}
.title-group .subtitle {{ color: var(--text-2); font-size: 0.85rem; margin-top: 4px; }}
.header-controls {{ display: flex; align-items: center; gap: 12px; }}
.lang-switcher {{
    display: inline-flex; background: var(--bg-2); border: 1px solid var(--bg-3);
    border-radius: 999px; padding: 2px;
}}
.lang-btn {{
    background: transparent; border: none; color: var(--text-2); font-size: 0.78rem;
    font-weight: 600; padding: 4px 12px; border-radius: 999px; cursor: pointer; transition: all 0.2s ease;
}}
.lang-btn.active {{ background: var(--accent); color: hsl(220,18%,8%); }}
.badge-live {{
    display: inline-flex; align-items: center; gap: 6px; font-size: 0.75rem; font-weight: 600;
    color: var(--accent); background: var(--accent-glow); padding: 4px 10px; border-radius: 999px;
}}
.badge-live::before {{
    content: ''; width: 6px; height: 6px; border-radius: 50%; background: var(--accent);
    box-shadow: 0 0 8px var(--accent);
}}

.section-title {{
    font-size: 1.15rem; font-weight: 600; margin: 36px 0 16px 0;
    display: flex; align-items: center; gap: 8px; color: var(--text-0);
}}
.section-title .sec-tag {{
    font-size: 0.7rem; font-weight: 600; padding: 2px 8px; border-radius: 4px;
    background: var(--bg-3); color: var(--text-2); text-transform: uppercase;
}}

.text-accent {{ color: var(--accent) !important; }}
.text-blue {{ color: var(--blue) !important; }}
.text-teal {{ color: var(--teal) !important; }}
.text-orange {{ color: var(--orange) !important; }}
.text-purple {{ color: var(--purple) !important; }}
.text-pink {{ color: var(--pink) !important; }}
.text-green {{ color: hsl(160,70%,50%) !important; }}

.cost-orig {{ text-decoration: line-through; color: var(--text-2); font-size: 0.85em; margin-right: 4px; }}
.cost-actual {{ color: var(--accent); font-weight: 600; }}
.cost-save {{ color: hsl(160,70%,50%); font-size: 0.78em; margin-left: 4px; }}

.kpi-strip {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 14px;
    margin-bottom: 20px;
}}
.kpi-card {{
    background: var(--bg-card); border: 1px solid var(--bg-3); border-radius: var(--radius-md);
    padding: 16px 18px; display: flex; flex-direction: column;
}}
.kpi-label {{ font-size: 0.74rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-2); }}
.kpi-value {{ font-size: 1.65rem; font-weight: 700; letter-spacing: -0.03em; margin: 4px 0; font-variant-numeric: tabular-nums; }}
.kpi-sub {{ font-size: 0.75rem; color: var(--text-1); font-variant-numeric: tabular-nums; }}

.summary-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(310px, 1fr)); gap: 16px;
    margin-bottom: 20px;
}}
.summary-card {{
    background: var(--bg-card); border: 1px solid var(--bg-3); border-radius: var(--radius-lg);
    padding: 20px; display: flex; flex-direction: column;
}}
.card-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }}
.card-title {{ font-size: 0.85rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; color: var(--text-1); }}
.card-tag {{ font-size: 0.72rem; padding: 2px 8px; border-radius: 4px; background: var(--bg-2); color: var(--text-2); font-weight: 600; }}
.card-main-metric {{ font-size: 1.8rem; font-weight: 800; letter-spacing: -0.03em; font-variant-numeric: tabular-nums; }}
.card-main-metric .unit {{ font-size: 0.9rem; font-weight: 500; color: var(--text-2); }}
.card-cost-line {{ font-size: 0.85rem; color: var(--text-1); margin: 6px 0 14px 0; font-variant-numeric: tabular-nums; }}
.card-meta-grid {{
    display: grid; grid-template-columns: 1fr 1fr; gap: 8px 16px;
    border-top: 1px solid var(--bg-3); padding-top: 12px; margin-top: auto;
}}
.meta-item {{ display: flex; flex-direction: column; }}
.meta-item .lbl {{ font-size: 0.7rem; color: var(--text-2); }}
.meta-item .val {{ font-size: 0.92rem; font-weight: 600; font-variant-numeric: tabular-nums; }}

.donut-grid {{
    display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 24px;
}}
@media (max-width: 800px) {{ .donut-grid {{ grid-template-columns: 1fr; }} }}
.chart-box {{
    background: var(--bg-card); border: 1px solid var(--bg-3); border-radius: var(--radius-lg);
    padding: 18px 20px;
}}
.chart-box-hdr {{
    display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px;
}}
.chart-box-title {{ font-size: 0.85rem; font-weight: 600; color: var(--text-1); }}
.chart-container-donut {{ height: 210px; position: relative; }}
.chart-container-bar {{ height: 260px; position: relative; }}
.chart-container-line {{ height: 280px; position: relative; }}

.barchart-grid {{
    display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 24px;
}}
@media (max-width: 900px) {{ .barchart-grid {{ grid-template-columns: 1fr; }} }}

.heatmap-container {{
    background: var(--bg-card); border: 1px solid var(--bg-3); border-radius: var(--radius-lg);
    padding: 18px 20px; margin-bottom: 24px; overflow-x: auto;
}}
.heatmap-table {{
    border-collapse: collapse; width: 100%; font-size: 0.72rem; font-variant-numeric: tabular-nums;
}}
.heatmap-table th, .heatmap-table td {{
    padding: 6px 3px; text-align: center; border: 1px solid hsl(220,15%,10%);
}}
.hm-sticky-left {{
    text-align: left !important; padding: 6px 12px !important; font-weight: 600;
    background: var(--bg-2); color: var(--text-1); white-space: nowrap; min-width: 110px;
}}
.hm-today {{ color: var(--accent) !important; border-left: 3px solid var(--accent); }}
.hm-col-hdr {{ background: var(--bg-2); color: var(--text-2); min-width: 38px; font-weight: 600; }}
.hm-total-hdr {{ background: var(--bg-2); color: var(--text-1); min-width: 85px; font-weight: 700; text-align: right !important; padding-right: 8px !important; }}
.hm-cell {{ cursor: default; transition: transform 0.12s ease; font-weight: 500; min-width: 38px; }}
.hm-cell:hover {{ transform: scale(1.22); z-index: 10; position: relative; box-shadow: 0 0 8px rgba(0,0,0,0.6); }}
.hm-row-tot {{ text-align: right !important; padding-right: 8px !important; font-weight: 700; color: var(--text-0); background: var(--bg-1); }}
.hm-row-cst {{ text-align: right !important; padding-right: 8px !important; font-weight: 600; color: var(--accent); background: var(--bg-1); }}
.hm-col-tot-row td {{ background: var(--bg-2); border-top: 2px solid var(--bg-3); }}
.hm-cell-tot {{ padding: 4px 2px !important; }}
.col-tot-tok {{ font-weight: 700; color: var(--text-1); font-size: 0.72rem; }}
.col-tot-cst {{ font-size: 0.65rem; color: var(--accent); font-weight: 600; }}
.hm-grand-tot {{ text-align: right !important; padding-right: 8px !important; font-weight: 800; color: var(--text-0); font-size: 0.8rem; }}
.hm-grand-cst {{ text-align: right !important; padding-right: 8px !important; font-weight: 800; color: var(--accent); font-size: 0.8rem; }}

.table-container {{
    background: var(--bg-card); border: 1px solid var(--bg-3); border-radius: var(--radius-lg);
    padding: 16px 20px; margin-bottom: 24px; overflow-x: auto;
}}
.data-table {{
    width: 100%; border-collapse: collapse; font-size: 0.82rem; font-variant-numeric: tabular-nums;
}}
.data-table th {{
    text-align: left; padding: 9px 12px; background: var(--bg-2); color: var(--text-2);
    font-weight: 600; text-transform: uppercase; font-size: 0.7rem; letter-spacing: 0.05em;
    border-bottom: 1px solid var(--bg-3); position: sticky; top: 0;
}}
.data-table td {{
    padding: 8px 12px; border-bottom: 1px solid hsl(220,12%,14%); color: var(--text-1);
}}
.data-table tr:hover td {{ background: hsl(220,14%,14%); }}
.data-table th:last-child, .data-table td:last-child {{ text-align: right; }}

.role-badge {{
    display: inline-block; padding: 2px 7px; border-radius: 4px; font-size: 0.72rem;
    font-weight: 600; background: var(--bg-3); color: var(--text-1);
}}

.methodology-box {{
    background: var(--bg-card); border: 1px solid var(--bg-3); border-radius: var(--radius-lg);
    padding: 24px; margin-top: 36px;
}}
.methodology-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 20px; margin-top: 16px;
}}
.method-card {{
    background: var(--bg-1); border: 1px solid var(--bg-3); border-radius: var(--radius-md);
    padding: 16px; font-size: 0.82rem;
}}
.method-card h4 {{ font-size: 0.88rem; font-weight: 600; margin-bottom: 8px; color: var(--text-0); }}
.method-card ul {{ padding-left: 18px; color: var(--text-1); }}
.method-card li {{ margin-bottom: 6px; }}

details > summary {{
    cursor: pointer; font-size: 0.85rem; font-weight: 600; color: var(--text-2);
    padding: 8px 0; user-select: none;
}}
details > summary:hover {{ color: var(--accent); }}

.footer {{
    margin-top: 40px; padding-top: 16px; border-top: 1px solid var(--bg-3);
    font-size: 0.75rem; color: var(--text-2); text-align: center;
}}
</style>
</head>
<body>

<div class="header-bar">
    <div class="title-group">
        <h1 data-i18n="app_title">⚡ Antigravity CLI — Token 消耗与成本审计驾驶舱</h1>
        <div class="subtitle" id="top_subtitle">生成时间: {generated_at_str} &nbsp;·&nbsp; 覆盖 {len(conversations)} 个多代理会话 &nbsp;·&nbsp; {grand_all['turns']:,} 轮 LLM 调用 &nbsp;·&nbsp; 官方 Gemini 3.7 Flash 费率审计</div>
    </div>
    <div class="header-controls">
        <div class="lang-switcher">
            <button class="lang-btn active" id="btn_zh" onclick="setLang('zh')">中文</button>
            <button class="lang-btn" id="btn_en" onclick="setLang('en')">EN</button>
        </div>
        <div class="badge-live">LIVE AUDIT</div>
    </div>
</div>

<!-- ════════════════════════ ZONE A · 顶部驾驶舱 ════════════════════════ -->
<div class="section-title"><span class="sec-tag">ZONE A</span> <span data-i18n="zone_a_title">🚀 核心驾驶舱 Executive Cockpit</span></div>

{kpi_strip_html}
{summary_cards_html}

<div class="donut-grid">
    <div class="chart-box">
        <div class="chart-box-hdr">
            <span class="chart-box-title" data-i18n="donut_all_title">🍩 全量 Token 构成分布 (Prompt vs Output)</span>
            <span class="card-tag"><span data-i18n="cache_hit_rate">缓存命中率</span> {grand_cache_rate:.1f}%</span>
        </div>
        <div class="chart-container-donut"><canvas id="donut_all"></canvas></div>
    </div>
    <div class="chart-box">
        <div class="chart-box-hdr">
            <span class="chart-box-title" data-i18n="donut_out_title">🧠 模型输出构成拆分 (Thinking vs Response)</span>
            <span class="card-tag"><span data-i18n="thinking_cot">思维链占比</span> {((grand_all['thinking']/grand_all['output'])*100) if grand_all['output'] > 0 else 0:.1f}%</span>
        </div>
        <div class="chart-container-donut"><canvas id="donut_out"></canvas></div>
    </div>
</div>

<!-- ════════════════════════ ZONE B · 多视角分析 ════════════════════════ -->
<div class="section-title"><span class="sec-tag">ZONE B</span> <span data-i18n="zone_b_title">📊 多视角趋势与分布分析 Multi-Perspective Analytics</span></div>

<div class="barchart-grid">
    <div class="chart-box">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="chart_month_tok">📅 本月 Token 消耗趋势</span><span class="card-tag">Token Usage</span></div>
        <div class="chart-container-bar"><canvas id="bar_month_tok"></canvas></div>
    </div>
    <div class="chart-box">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="chart_month_cst">📅 本月 成本支出趋势</span><span class="card-tag">Cost (USD)</span></div>
        <div class="chart-container-bar"><canvas id="bar_month_cst"></canvas></div>
    </div>
    <div class="chart-box">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="chart_week_tok">📆 本周 Token 消耗趋势</span><span class="card-tag">Token Usage</span></div>
        <div class="chart-container-bar"><canvas id="bar_week_tok"></canvas></div>
    </div>
    <div class="chart-box">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="chart_week_cst">📆 本周 成本支出趋势</span><span class="card-tag">Cost (USD)</span></div>
        <div class="chart-container-bar"><canvas id="bar_week_cst"></canvas></div>
    </div>
    <div class="chart-box">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="chart_today_tok">🕐 今日 每小时 Token 消耗</span><span class="card-tag">Token Usage</span></div>
        <div class="chart-container-bar"><canvas id="bar_today_tok"></canvas></div>
    </div>
    <div class="chart-box">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="chart_today_cst">🕐 今日 每小时 成本支出</span><span class="card-tag">Cost (USD)</span></div>
        <div class="chart-container-bar"><canvas id="bar_today_cst"></canvas></div>
    </div>
</div>

<div class="heatmap-container">
    <div class="chart-box-hdr" style="margin-bottom:12px;">
        <span class="chart-box-title" data-i18n="heatmap_title">🗓️ 7天 × 24小时 方格热力图</span>
        <span style="font-size:0.75rem;color:var(--text-2);" data-i18n="heatmap_desc">单元格按总 Token 强度对数着色 · 行列双向汇总 Tokens &amp; Cost</span>
    </div>
    <table class="heatmap-table">
        <thead>{hm_header_html}</thead>
        <tbody>{hm_body_html}</tbody>
    </table>
</div>

<!-- ── TPS & QPM Throughput Analytics Section (Fleet vs Agent) ── -->
<div class="section-title"><span class="sec-tag">THROUGHPUT</span> <span data-i18n="tps_qpm_title">⚡ 速率与并发吞吐分析 (集群全量 vs 单Agent平均) Throughput &amp; Concurrency</span></div>

<div class="kpi-strip" style="margin-bottom:20px;">
    <div class="kpi-card">
        <div class="kpi-label" data-i18n="tps_avg_lbl">单Agent平均生成速度 (Avg Agent TPS)</div>
        <div class="kpi-value text-accent">{avg_agent_tps:.1f} <span style="font-size:0.55em;font-weight:400;color:var(--text-2);">tok/s</span></div>
        <div class="kpi-sub" data-i18n="tps_avg_sub">活跃生成期间单Agent平均推理速度</div>
    </div>
    <div class="kpi-card">
        <div class="kpi-label" data-i18n="tps_peak_lbl">单Agent峰值爆发速率 (Peak Agent TPS)</div>
        <div class="kpi-value text-orange">{peak_agent_tps:.1f} <span style="font-size:0.55em;font-weight:400;color:var(--text-2);">tok/s</span></div>
        <div class="kpi-sub" data-i18n="tps_peak_sub">单次调用最快 Token 爆发速率</div>
    </div>
    <div class="kpi-card">
        <div class="kpi-label" data-i18n="qpm_fleet_peak_lbl">集群最高并发请求 (Peak Fleet QPM)</div>
        <div class="kpi-value text-purple">{peak_fleet_qpm} <span style="font-size:0.55em;font-weight:400;color:var(--text-2);">req/min</span></div>
        <div class="kpi-sub"><span data-i18n="qpm_agent_peak_lbl">单Agent最高</span> {peak_agent_qpm:.0f} req/m · <span data-i18n="qpm_fleet_avg_lbl">均值</span> {avg_fleet_qpm:.1f} req/m</div>
    </div>
    <div class="kpi-card">
        <div class="kpi-label" data-i18n="concurrent_agents_lbl">最高并发子代理数 (Peak Concurrent Agents)</div>
        <div class="kpi-value text-teal">{peak_concurrent_agents} <span style="font-size:0.55em;font-weight:400;color:var(--text-2);">Agents</span></div>
        <div class="kpi-sub" data-i18n="concurrent_agents_sub">多代理小队 (Dev/QA/PM) 同步并发执行峰值</div>
    </div>
</div>

<div class="barchart-grid">
    <div class="chart-box">
        <div class="chart-box-hdr">
            <span class="chart-box-title" data-i18n="chart_qpm_title">⏱️ 请求频次并发走势 (集群总 QPM vs 单Agent平均)</span>
            <span class="card-tag">Dual-Line QPM</span>
        </div>
        <div class="chart-container-bar"><canvas id="chart_qpm"></canvas></div>
    </div>
    <div class="chart-box">
        <div class="chart-box-hdr">
            <span class="chart-box-title" data-i18n="chart_tps_title">⚡ Token 生成吞吐速率 (集群总吞吐 vs 单Agent平均)</span>
            <span class="card-tag">Dual-Line TPS</span>
        </div>
        <div class="chart-container-bar"><canvas id="chart_tps"></canvas></div>
    </div>
</div>

<div class="donut-grid">
    <div class="chart-box">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="chart_roles_title">👥 Agent 角色分类消耗对比 (Agent Roles)</span><span class="card-tag">Roles Breakdown</span></div>
        <div class="chart-container-bar"><canvas id="bar_roles"></canvas></div>
    </div>
    <div class="chart-box">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="chart_trend_title">📈 缓存效率与时段吞吐走势 (Cache Hit % vs Tokens)</span><span class="card-tag">Dual-Axis Trend</span></div>
        <div class="chart-container-line"><canvas id="line_trend"></canvas></div>
    </div>
</div>

<!-- ════════════════════════ ZONE C · 透视与对比 ════════════════════════ -->
<div class="section-title"><span class="sec-tag">ZONE C</span> <span data-i18n="zone_c_title">📋 多维透视、对比与明细 Pivot Tables &amp; Comparisons</span></div>

<div class="table-container">
    <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="tbl_period_title">🔄 时段环比对比表 (Period Comparison)</span><span class="card-tag">Growth Matrix</span></div>
    <table class="data-table">
        <thead>
            <tr>
                <th data-i18n="th_period">统计时段</th>
                <th data-i18n="th_turns">交互轮次</th>
                <th data-i18n="th_uncached">未缓存输入</th>
                <th data-i18n="th_cached">缓存输入</th>
                <th data-i18n="th_output">输出 Tokens</th>
                <th data-i18n="th_total">总 Token 消耗</th>
                <th data-i18n="th_cost">估算成本</th>
                <th data-i18n="th_change">环比变化</th>
            </tr>
        </thead>
        <tbody>{period_rows_html}</tbody>
    </table>
</div>

<div class="table-container">
    <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="tbl_model_title">🤖 按模型细分统计 (Model Breakdown)</span><span class="card-tag">LLM Models</span></div>
    <table class="data-table">
        <thead>
            <tr>
                <th data-i18n="th_model">模型名称</th>
                <th data-i18n="th_turns">调用轮次</th>
                <th data-i18n="th_uncached">未缓存输入</th>
                <th data-i18n="th_cached">缓存输入</th>
                <th data-i18n="th_output">总输出</th>
                <th data-i18n="th_thinking">思维链 CoT</th>
                <th data-i18n="th_response">回复输出</th>
                <th data-i18n="th_total">总 Tokens</th>
                <th data-i18n="th_cost">估算成本</th>
            </tr>
        </thead>
        <tbody>{model_rows_html}</tbody>
    </table>
</div>

<div class="table-container">
    <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="tbl_roles_title">🎭 Agent 角色透视表 (Agent Role Pivot)</span><span class="card-tag">Multi-Agent Cost Matrix</span></div>
    <table class="data-table">
        <thead>
            <tr>
                <th data-i18n="th_role_cat">角色分类</th>
                <th data-i18n="th_conv_count">会话数</th>
                <th data-i18n="th_turns">交互轮次</th>
                <th data-i18n="th_uncached">未缓存输入</th>
                <th data-i18n="th_cached">缓存输入</th>
                <th data-i18n="th_output">总输出</th>
                <th data-i18n="th_total">总 Tokens</th>
                <th data-i18n="th_cost">估算成本</th>
                <th data-i18n="th_avg_cost">平均单轮成本</th>
            </tr>
        </thead>
        <tbody>{role_rows_html}</tbody>
    </table>
</div>

<div class="table-container">
    <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="tbl_top_convs_title">🏆 Top 20 会话消耗排行 (Top 20 Conversations)</span><span class="card-tag">Ranked by Tokens</span></div>
    <table class="data-table">
        <thead>
            <tr>
                <th>#</th>
                <th data-i18n="th_conv_id">会话 ID</th>
                <th data-i18n="th_role_name">Agent 角色全称</th>
                <th data-i18n="th_role_cat">角色分类</th>
                <th data-i18n="th_turns">轮次</th>
                <th data-i18n="th_uncached">未缓存输入</th>
                <th data-i18n="th_cached">缓存输入</th>
                <th data-i18n="th_output">输出</th>
                <th data-i18n="th_total">总 Tokens</th>
                <th data-i18n="th_cost">估算成本</th>
            </tr>
        </thead>
        <tbody>{conv_rows_html}</tbody>
    </table>
</div>

<div class="table-container">
    <details>
        <summary data-i18n="details_hourly_summary">⏱️ 点击展开最近 7 天逐小时完整明细表 ({len(hourly_buckets)} 个活跃时段)</summary>
        <div style="margin-top:12px;">
            <table class="data-table">
                <thead>
                    <tr>
                        <th data-i18n="th_hour">时段</th>
                        <th data-i18n="th_turns">轮次</th>
                        <th data-i18n="th_uncached">未缓存输入</th>
                        <th data-i18n="th_cached">缓存输入</th>
                        <th data-i18n="th_output">总输出</th>
                        <th data-i18n="th_thinking">思维链 CoT</th>
                        <th data-i18n="th_response">回复输出</th>
                        <th data-i18n="th_total">总 Tokens</th>
                        <th data-i18n="th_cost">估算成本</th>
                    </tr>
                </thead>
                <tbody>{hourly_detail_html}</tbody>
            </table>
        </div>
    </details>
</div>

<!-- ════════════════════════ ZONE C6 · 统计方法与存储说明 ════════════════════════ -->
<div class="methodology-box">
    <div class="chart-box-hdr">
        <span class="chart-box-title" data-i18n="method_title">📖 数据存储位置与统计方法 (Data Storage &amp; Methodology)</span>
        <span class="card-tag">System Governance</span>
    </div>
    <div class="methodology-grid">
        <div class="method-card">
            <h4 data-i18n="m_sec1_title">1. 数据源物理存储位置</h4>
            <ul>
                <li><strong data-i18n="m_sec1_t1">会话与 Token 遥测</strong>: <code>~/.gemini/antigravity-cli/conversations/&lt;id&gt;.db</code> (SQLite 3)。</li>
                <li><strong data-i18n="m_sec1_t2">Token 核心表</strong>: <code>steps</code> 表中的 <code>metadata</code> 二进制列（Protobuf 编码）。</li>
                <li><strong data-i18n="m_sec1_t3">Agent 身份元数据</strong>: <code>trajectory_metadata_blob</code> 表中的 <code>data</code> 列（Protobuf 编码）。</li>
                <li><strong data-i18n="m_sec1_t4">文本轨迹日志</strong>: <code>~/.gemini/antigravity-cli/brain/&lt;id&gt;/.system_generated/logs/transcript.jsonl</code>。</li>
            </ul>
        </div>
        <div class="method-card">
            <h4 data-i18n="m_sec2_title">2. Protobuf 字段解析规则</h4>
            <ul>
                <li><code>metadata.Field 1.1 / 8.1</code>: Unix Epoch 时间戳（秒 + 纳秒，用于计算耗时与 TPS/QPM）。</li>
                <li><code>metadata.Field 9 (UsageMetadata)</code>:
                    <ul>
                        <li><code>Field 1</code>: Model ID (<code>1298</code> = Flash High, <code>1050</code> = Summary, <code>1299</code> = Pro)</li>
                        <li><code>Field 2</code>: <strong>Uncached Prompt Tokens</strong> (未缓存输入)</li>
                        <li><code>Field 5</code>: <strong>Cached Prompt Tokens</strong> (命中缓存输入)</li>
                        <li><code>Field 3</code>: <strong>Total Output Tokens</strong> (总输出)</li>
                        <li><code>Field 9</code>: <strong>Thinking Tokens</strong> (思维链消耗)</li>
                        <li><code>Field 10</code>: <strong>Response Tokens</strong> (回复输出)</li>
                    </ul>
                </li>
            </ul>
        </div>
        <div class="method-card">
            <h4 data-i18n="m_sec3_title">3. 计费模型与速率指标定义</h4>
            <ul>
                <li><strong>Gemini 3.7 Flash 定价</strong>: Uncached <code>$0.075/1M</code>, Cached <code>$0.01875/1M</code> (75% Off), Output <code>$0.30/1M</code>。</li>
                <li><strong>TPS (Tokens/Sec)</strong>: 单轮调用输出 Token / 真实耗时 <code>OutputTokens / Duration</code>。</li>
                <li><strong>QPM (Queries/Min)</strong>: 每分钟内并发发起的 LLM 交互请求总数（支持集群总计与单 Agent 平均）。</li>
                <li><strong>当前认证模式</strong>: <code>~/.gemini/settings.json</code> 为 <code>oauth-personal</code>，运行在个人 Google 账户配额下。</li>
            </ul>
        </div>
    </div>
</div>

<div class="footer">
    Antigravity CLI Batch Runner Telemetry &nbsp;·&nbsp; Data Source: <code>~/.gemini/antigravity-cli/conversations/*.db</code> &nbsp;·&nbsp; Exported to <code id="footer_export_path">{output_path}</code>
</div>

<!-- ════════════════════════ Chart.js & i18n Logic ════════════════════════ -->
<script>
const DATA = {json.dumps(chart_payload)};

const I18N_DICT = {{
    zh: {{
        app_title: "⚡ Antigravity CLI — Token 消耗与成本审计驾驶舱",
        top_subtitle: "生成时间: {generated_at_str} · 覆盖 {len(conversations)} 个多代理会话 · {grand_all['turns']:,} 轮 LLM 调用 · 官方 Gemini 3.7 Flash 费率审计",
        zone_a_title: "🚀 核心驾驶舱 Executive Cockpit",
        zone_b_title: "📊 多视角趋势与分布分析 Multi-Perspective Analytics",
        zone_c_title: "📋 多维透视、对比与明细 Pivot Tables & Comparisons",
        tps_qpm_title: "⚡ 速率与并发吞吐分析 (集群全量 vs 单Agent平均) Throughput & Concurrency",
        kpi_tot_tok: "全局总消耗",
        kpi_tot_cst: "等效商业成本",
        kpi_today_tok: "今日消耗",
        kpi_today_cst: "今日成本",
        kpi_cache_hit: "上下文缓存命中率",
        conv_count_lbl: "共",
        conv_unit: "个会话",
        turn_unit: "轮调用",
        orig_price_lbl: "原价",
        save_lbl: "省",
        out_lbl: "输出",
        card_all_title: "全部历史",
        card_month_title: "本月消耗",
        card_week_title: "本周消耗",
        card_today_title: "今日消耗",
        est_cost_lbl: "估算成本",
        uncached_in: "未缓存输入",
        cached_in: "命中缓存输入",
        cache_hit_rate: "缓存命中率",
        tot_output: "总输出 Tokens",
        thinking_cot: "思维链思考",
        resp_content: "实际回复内容",
        donut_all_title: "🍩 全量 Token 构成分布 (Prompt vs Output)",
        donut_out_title: "🧠 模型输出构成拆分 (Thinking vs Response)",
        chart_month_tok: "📅 本月 Token 消耗趋势",
        chart_month_cst: "📅 本月 成本支出趋势",
        chart_week_tok: "📆 本周 Token 消耗趋势",
        chart_week_cst: "📆 本周 成本支出趋势",
        chart_today_tok: "🕐 今日 每小时 Token 消耗",
        chart_today_cst: "🕐 今日 每小时 成本支出",
        chart_qpm_title: "⏱️ 请求频次并发走势 (集群总 QPM vs 单Agent平均)",
        chart_tps_title: "⚡ Token 生成吞吐速率 (集群总吞吐 vs 单Agent平均)",
        chart_roles_title: "👥 Agent 角色分类消耗对比",
        chart_trend_title: "📈 缓存效率与时段吞吐走势",
        heatmap_title: "🗓️ 7天 × 24小时 方格热力图",
        heatmap_desc: "单元格按总 Token 强度对数着色 · 行列双向汇总 Tokens & Cost",
        hm_date_hr: "日期 \\ 小时",
        hm_day_tok: "日总 Token",
        hm_day_cst: "日总成本",
        hm_col_summary_lbl: "7日时段汇总",
        tps_avg_lbl: "单Agent平均生成速度 (Avg Agent TPS)",
        tps_avg_sub: "活跃生成期间单Agent平均推理速度",
        tps_peak_lbl: "单Agent峰值爆发速率 (Peak Agent TPS)",
        tps_peak_sub: "单次调用最快 Token 爆发速率",
        qpm_fleet_peak_lbl: "集群最高并发请求 (Peak Fleet QPM)",
        qpm_agent_peak_lbl: "单Agent最高",
        qpm_fleet_avg_lbl: "均值",
        concurrent_agents_lbl: "最高并发子代理数 (Peak Concurrent Agents)",
        concurrent_agents_sub: "多代理小队 (Dev/QA/PM) 同步并发执行峰值",
        tbl_period_title: "🔄 时段环比对比表 (Period Comparison)",
        tbl_model_title: "🤖 按模型细分统计 (Model Breakdown)",
        tbl_roles_title: "🎭 Agent 角色透视表 (Agent Role Pivot)",
        tbl_top_convs_title: "🏆 Top 20 会话消耗排行 (Top 20 Conversations)",
        details_hourly_summary: "⏱️ 点击展开最近 7 天逐小时完整明细表 ({len(hourly_buckets)} 个活跃时段)",
        th_period: "统计时段",
        th_turns: "交互轮次",
        th_uncached: "未缓存输入",
        th_cached: "缓存输入",
        th_output: "输出 Tokens",
        th_total: "总 Token 消耗",
        th_cost: "估算成本",
        th_change: "环比变化",
        th_model: "模型名称",
        th_thinking: "思维链 CoT",
        th_response: "回复输出",
        th_role_cat: "角色分类",
        th_conv_count: "会话数",
        th_avg_cost: "平均单轮成本",
        th_conv_id: "会话 ID",
        th_role_name: "Agent 角色全称",
        th_hour: "时段",
        new_badge: "▲ 新增",
        p_today: "今日 Today",
        p_yesterday: "昨日 Yesterday",
        p_week: "本周 This Week",
        p_last_week: "上周 Last Week",
        p_month: "本月 This Month",
        p_last_month: "上月 Last Month",
        method_title: "📖 数据存储位置与统计方法 (Data Storage & Methodology)",
        m_sec1_title: "1. 数据源物理存储位置",
        m_sec1_t1: "会话与 Token 遥测",
        m_sec1_t2: "Token 核心表",
        m_sec1_t3: "Agent 身份元数据",
        m_sec1_t4: "文本轨迹日志",
        m_sec2_title: "2. Protobuf 字段解析规则",
        m_sec3_title: "3. 计费模型与速率指标定义"
    }},
    en: {{
        app_title: "⚡ Antigravity CLI — Token & Cost Audit Dashboard",
        top_subtitle: "Generated: {generated_at_str} · Covering {len(conversations)} Multi-Agent Sessions · {grand_all['turns']:,} LLM Turns · Official Gemini 3.7 Flash API Audit",
        zone_a_title: "🚀 Executive Cockpit",
        zone_b_title: "📊 Multi-Perspective Analytics",
        zone_c_title: "📋 Pivot Tables & Comparisons",
        tps_qpm_title: "⚡ Throughput & Concurrency (Fleet Total vs Per-Agent Avg)",
        kpi_tot_tok: "Total Tokens",
        kpi_tot_cst: "Total Estimated Cost",
        kpi_today_tok: "Today Tokens",
        kpi_today_cst: "Today Cost",
        kpi_cache_hit: "Context Cache Hit Rate",
        conv_count_lbl: "Total",
        conv_unit: "Sessions",
        turn_unit: "Turns",
        orig_price_lbl: "Original",
        save_lbl: "Saved",
        out_lbl: "Output",
        card_all_title: "All Time",
        card_month_title: "This Month",
        card_week_title: "This Week",
        card_today_title: "Today",
        est_cost_lbl: "Estimated Cost",
        uncached_in: "Uncached Input",
        cached_in: "Cached Input",
        cache_hit_rate: "Cache Hit Rate",
        tot_output: "Total Output Tokens",
        thinking_cot: "Thinking (CoT)",
        resp_content: "Response Content",
        donut_all_title: "🍩 Total Token Breakdown (Prompt vs Output)",
        donut_out_title: "🧠 Model Output Breakdown (Thinking vs Response)",
        chart_month_tok: "📅 This Month Token Trend",
        chart_month_cst: "📅 This Month Cost Trend",
        chart_week_tok: "📆 This Week Token Trend",
        chart_week_cst: "📆 This Week Cost Trend",
        chart_today_tok: "🕐 Today Hourly Token Usage",
        chart_today_cst: "🕐 Today Hourly Cost Trend",
        chart_qpm_title: "⏱️ Request Concurrency (Fleet Total vs Per-Agent Avg)",
        chart_tps_title: "⚡ Token Generation Speed (Fleet Total vs Per-Agent Avg)",
        chart_roles_title: "👥 Agent Role Breakdown",
        chart_trend_title: "📈 Cache Efficiency & Throughput Trend",
        heatmap_title: "🗓️ 7-Day × 24-Hour Grid Heatmap",
        heatmap_desc: "Logarithmic intensity cell coloring · Dual row/column Tokens & Cost totals",
        hm_date_hr: "Date \\ Hour",
        hm_day_tok: "Daily Tokens",
        hm_day_cst: "Daily Cost",
        hm_col_summary_lbl: "7-Day Column Totals",
        tps_avg_lbl: "Avg Agent Speed (Avg Agent TPS)",
        tps_avg_sub: "Mean generation rate per active agent during inference",
        tps_peak_lbl: "Peak Agent Speed (Peak Agent TPS)",
        tps_peak_sub: "Maximum burst generation speed observed per agent",
        qpm_fleet_peak_lbl: "Peak Fleet Requests (Peak Fleet QPM)",
        qpm_agent_peak_lbl: "Peak Agent",
        qpm_fleet_avg_lbl: "Mean",
        concurrent_agents_lbl: "Peak Concurrent Subagents",
        concurrent_agents_sub: "Maximum simultaneous agent squad members running",
        tbl_period_title: "🔄 Period Comparison Matrix",
        tbl_model_title: "🤖 Model Breakdown Matrix",
        tbl_roles_title: "🎭 Agent Role Pivot Matrix",
        tbl_top_convs_title: "🏆 Top 20 Conversations",
        details_hourly_summary: "⏱️ Click to expand last 7 days hourly details ({len(hourly_buckets)} active hours)",
        th_period: "Period",
        th_turns: "Turns",
        th_uncached: "Uncached Input",
        th_cached: "Cached Input",
        th_output: "Output Tokens",
        th_total: "Total Tokens",
        th_cost: "Estimated Cost",
        th_change: "Change",
        th_model: "Model Name",
        th_thinking: "Thinking CoT",
        th_response: "Response",
        th_role_cat: "Role Category",
        th_conv_count: "Sessions",
        th_avg_cost: "Avg Cost / Turn",
        th_conv_id: "Session ID",
        th_role_name: "Agent Full Role",
        th_hour: "Hour Slot",
        new_badge: "▲ New",
        p_today: "Today",
        p_yesterday: "Yesterday",
        p_week: "This Week",
        p_last_week: "Last Week",
        p_month: "This Month",
        p_last_month: "Last Month",
        method_title: "📖 Data Storage & Methodology",
        m_sec1_title: "1. Physical Storage Locations",
        m_sec1_t1: "Session & Token Telemetry",
        m_sec1_t2: "Token Core Table",
        m_sec1_t3: "Agent Identity Metadata",
        m_sec1_t4: "Transcript Logs",
        m_sec2_title: "2. Protobuf Field Parsing Rules",
        m_sec3_title: "3. Pricing Model & Rate Metrics"
    }}
}};

let currentLang = 'zh';

function setLang(lang) {{
    currentLang = lang;
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
    document.getElementById('btn_zh').classList.toggle('active', lang === 'zh');
    document.getElementById('btn_en').classList.toggle('active', lang === 'en');
    
    document.querySelectorAll('[data-i18n]').forEach(el => {{
        const key = el.getAttribute('data-i18n');
        if (I18N_DICT[lang] && I18N_DICT[lang][key]) {{
            el.innerText = I18N_DICT[lang][key];
        }}
    }});
    
    const sub = document.getElementById('top_subtitle');
    if (sub && I18N_DICT[lang].top_subtitle) {{
        sub.innerText = I18N_DICT[lang].top_subtitle;
    }}
    
    try {{ localStorage.setItem('agy_report_lang', lang); }} catch(e) {{}}
}}

try {{
    const saved = localStorage.getItem('agy_report_lang');
    if (saved && (saved === 'zh' || saved === 'en')) {{
        setLang(saved);
    }}
}} catch(e) {{}}

Chart.defaults.color = 'hsl(220,8%,60%)';
Chart.defaults.borderColor = 'hsl(220,12%,18%)';
Chart.defaults.font.family = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif";
Chart.defaults.font.size = 11;

// Donut 1: All Tokens
new Chart(document.getElementById('donut_all'), {{
    type: 'doughnut',
    data: {{
        labels: ['Uncached Input', 'Cached Input', 'Output'],
        datasets: [{{
            data: DATA.donut_all,
            backgroundColor: ['hsl(210,85%,62%)', 'hsl(160,70%,50%)', 'hsl(32,95%,60%)'],
            borderWidth: 0,
            hoverOffset: 4
        }}]
    }},
    options: {{
        responsive: true,
        maintainAspectRatio: false,
        cutout: '68%',
        plugins: {{
            legend: {{ position: 'bottom', labels: {{ boxWidth: 10, padding: 10, font: {{ size: 10 }} }} }},
            tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.label}}: ${{ctx.raw.toLocaleString()}} Tokens` }} }}
        }}
    }}
}});

// Donut 2: Output Breakdown
new Chart(document.getElementById('donut_out'), {{
    type: 'doughnut',
    data: {{
        labels: ['Thinking (CoT)', 'Response Content'],
        datasets: [{{
            data: DATA.donut_out,
            backgroundColor: ['hsl(270,75%,68%)', 'hsl(32,95%,60%)'],
            borderWidth: 0,
            hoverOffset: 4
        }}]
    }},
    options: {{
        responsive: true,
        maintainAspectRatio: false,
        cutout: '68%',
        plugins: {{
            legend: {{ position: 'bottom', labels: {{ boxWidth: 10, padding: 10, font: {{ size: 10 }} }} }},
            tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.label}}: ${{ctx.raw.toLocaleString()}} Tokens` }} }}
        }}
    }}
}});

// Stacked Bar Helper
const makeBarOpts = (isUsd) => ({{
    responsive: true,
    maintainAspectRatio: false,
    plugins: {{
        legend: {{ position: 'top', labels: {{ boxWidth: 10, padding: 8, font: {{ size: 10 }} }} }},
        tooltip: {{
            callbacks: {{
                label: ctx => isUsd ? ` ${{ctx.dataset.label}}: $${{ctx.parsed.y.toFixed(4)}}` : ` ${{ctx.dataset.label}}: ${{ctx.parsed.y.toLocaleString()}}`
            }}
        }}
    }},
    scales: {{
        x: {{ stacked: true, grid: {{ display: false }}, ticks: {{ font: {{ size: 9 }} }} }},
        y: {{
            stacked: true,
            grid: {{ color: 'hsl(220,12%,16%)' }},
            ticks: {{
                callback: v => isUsd ? '$' + v.toFixed(3) : (v >= 1e6 ? (v/1e6).toFixed(1)+'M' : (v >= 1e3 ? (v/1e3).toFixed(0)+'K' : v))
            }}
        }}
    }}
}});

function createStackedBar(canvasId, labels, uData, cData, oData, isUsd) {{
    const ctx = document.getElementById(canvasId);
    if (!ctx) return;
    new Chart(ctx, {{
        type: 'bar',
        data: {{
            labels: labels,
            datasets: [
                {{ label: 'Uncached Input', data: uData, backgroundColor: 'hsl(210,85%,62%)', borderRadius: 2 }},
                {{ label: 'Cached Input', data: cData, backgroundColor: 'hsl(160,70%,50%)', borderRadius: 2 }},
                {{ label: 'Output', data: oData, backgroundColor: 'hsl(32,95%,60%)', borderRadius: 2 }}
            ]
        }},
        options: makeBarOpts(isUsd)
    }});
}}

// Month Charts
createStackedBar('bar_month_tok', DATA.month.labels, DATA.month.u, DATA.month.c, DATA.month.o, false);
createStackedBar('bar_month_cst', DATA.month.labels, DATA.month.cst_u, DATA.month.cst_c, DATA.month.cst_o, true);

// Week Charts
createStackedBar('bar_week_tok', DATA.week.labels, DATA.week.u, DATA.week.c, DATA.week.o, false);
createStackedBar('bar_week_cst', DATA.week.labels, DATA.week.cst_u, DATA.week.cst_c, DATA.week.cst_o, true);

// Today Charts
createStackedBar('bar_today_tok', DATA.today.labels, DATA.today.u, DATA.today.c, DATA.today.o, false);
createStackedBar('bar_today_cst', DATA.today.labels, DATA.today.cst_u, DATA.today.cst_c, DATA.today.cst_o, true);

// QPM Concurrency Chart (Dual-Series: Fleet Total vs Avg Per Agent + Agent count)
new Chart(document.getElementById('chart_qpm'), {{
    type: 'bar',
    data: {{
        labels: DATA.throughput.labels,
        datasets: [
            {{
                type: 'bar',
                label: '集群总请求 (Fleet Total QPM)',
                data: DATA.throughput.fleet_qpm,
                backgroundColor: 'hsla(270,75%,68%,0.75)',
                borderRadius: 3,
                yAxisID: 'y_qpm',
                order: 2
            }},
            {{
                type: 'line',
                label: '单Agent平均 (Avg QPM/Agent)',
                data: DATA.throughput.agent_qpm,
                borderColor: 'hsl(330,80%,65%)',
                backgroundColor: 'transparent',
                borderWidth: 2,
                pointRadius: 2,
                yAxisID: 'y_qpm',
                order: 1
            }},
            {{
                type: 'line',
                label: '并发 Agent 数 (Active Agents)',
                data: DATA.throughput.concurrent_agents,
                borderColor: 'hsl(160,70%,50%)',
                borderDash: [3, 3],
                backgroundColor: 'transparent',
                borderWidth: 1.5,
                pointRadius: 0,
                yAxisID: 'y_agents',
                order: 0
            }}
        ]
    }},
    options: {{
        responsive: true,
        maintainAspectRatio: false,
        plugins: {{
            legend: {{ position: 'top', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }},
            tooltip: {{
                callbacks: {{
                    label: ctx => ` ${{ctx.dataset.label}}: ${{ctx.parsed.y}}`
                }}
            }}
        }},
        scales: {{
            x: {{ grid: {{ display: false }}, ticks: {{ font: {{ size: 8 }}, maxRotation: 45 }} }},
            y_qpm: {{
                type: 'linear', position: 'left',
                grid: {{ color: 'hsl(220,12%,16%)' }},
                ticks: {{ precision: 0 }}
            }},
            y_agents: {{
                type: 'linear', position: 'right', min: 0, max: 6,
                grid: {{ display: false }},
                ticks: {{ stepSize: 1, callback: v => v + ' 🤖' }}
            }}
        }}
    }}
}});

// TPS Speed Chart (Dual-Axis: Fleet Total Output TPS vs Avg Per Agent TPS)
new Chart(document.getElementById('chart_tps'), {{
    type: 'line',
    data: {{
        labels: DATA.throughput.labels,
        datasets: [
            {{
                label: '集群总生成吞吐 (Fleet Total TPS)',
                data: DATA.throughput.fleet_tps,
                borderColor: 'hsl(32,95%,60%)',
                backgroundColor: 'hsla(32,95%,60%,0.15)',
                borderWidth: 2,
                pointRadius: 2,
                tension: 0.2,
                fill: true,
                yAxisID: 'y_fleet'
            }},
            {{
                label: '单Agent平均速度 (Avg Agent TPS)',
                data: DATA.throughput.agent_tps,
                borderColor: 'hsl(160,70%,50%)',
                backgroundColor: 'transparent',
                borderWidth: 2,
                pointRadius: 2,
                tension: 0.2,
                yAxisID: 'y_agent'
            }}
        ]
    }},
    options: {{
        responsive: true,
        maintainAspectRatio: false,
        plugins: {{
            legend: {{ position: 'top', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }},
            tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.dataset.label}}: ${{ctx.parsed.y}} tok/s` }} }}
        }},
        scales: {{
            x: {{ grid: {{ display: false }}, ticks: {{ font: {{ size: 8 }}, maxRotation: 45 }} }},
            y_fleet: {{
                type: 'linear', position: 'left',
                grid: {{ color: 'hsl(220,12%,16%)' }},
                ticks: {{ callback: v => v + ' t/s (Fleet)' }}
            }},
            y_agent: {{
                type: 'linear', position: 'right',
                grid: {{ display: false }},
                ticks: {{ callback: v => v + ' t/s (Agent)' }}
            }}
        }}
    }}
}});

// Roles Horizontal Stacked Bar
new Chart(document.getElementById('bar_roles'), {{
    type: 'bar',
    data: {{
        labels: DATA.roles.labels,
        datasets: [
            {{ label: 'Uncached Input', data: DATA.roles.u, backgroundColor: 'hsl(210,85%,62%)', borderRadius: 2 }},
            {{ label: 'Cached Input', data: DATA.roles.c, backgroundColor: 'hsl(160,70%,50%)', borderRadius: 2 }},
            {{ label: 'Output', data: DATA.roles.o, backgroundColor: 'hsl(32,95%,60%)', borderRadius: 2 }}
        ]
    }},
    options: {{
        indexAxis: 'y',
        responsive: true,
        maintainAspectRatio: false,
        plugins: {{
            legend: {{ position: 'top', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }},
            tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.dataset.label}}: ${{ctx.parsed.x.toLocaleString()}} Tokens` }} }}
        }},
        scales: {{
            x: {{ stacked: true, grid: {{ color: 'hsl(220,12%,16%)' }}, ticks: {{ callback: v => (v>=1e6 ? (v/1e6).toFixed(1)+'M' : (v>=1e3 ? (v/1e3).toFixed(0)+'K' : v)) }} }},
            y: {{ stacked: true, grid: {{ display: false }} }}
        }}
    }}
}});

// Dual-Axis Cache Trend
new Chart(document.getElementById('line_trend'), {{
    type: 'line',
    data: {{
        labels: DATA.trend.labels,
        datasets: [
            {{
                label: 'Cache Hit %',
                data: DATA.trend.hit_rate,
                borderColor: 'hsl(160,70%,50%)',
                backgroundColor: 'transparent',
                borderWidth: 2.5,
                pointRadius: 3,
                yAxisID: 'y_pct',
                tension: 0.2
            }},
            {{
                label: 'Total Tokens',
                data: DATA.trend.total_tokens,
                borderColor: 'hsl(210,85%,62%)',
                backgroundColor: 'hsla(210,85%,62%,0.15)',
                borderWidth: 1.5,
                fill: true,
                pointRadius: 0,
                yAxisID: 'y_tok',
                tension: 0.2
            }}
        ]
    }},
    options: {{
        responsive: true,
        maintainAspectRatio: false,
        plugins: {{
            legend: {{ position: 'top', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }},
            tooltip: {{
                callbacks: {{
                    label: ctx => ctx.dataset.yAxisID === 'y_pct' ? ` 缓存命中率: ${{ctx.parsed.y.toFixed(1)}}%` : ` 吞吐量: ${{ctx.parsed.y.toLocaleString()}} Tokens`
                }}
            }}
        }},
        scales: {{
            x: {{ grid: {{ display: false }}, ticks: {{ font: {{ size: 9 }}, maxRotation: 45 }} }},
            y_pct: {{
                type: 'linear', position: 'left', min: 0, max: 100,
                grid: {{ color: 'hsl(220,12%,16%)' }},
                ticks: {{ callback: v => v + '%' }}
            }},
            y_tok: {{
                type: 'linear', position: 'right', min: 0,
                grid: {{ display: false }},
                ticks: {{ callback: v => (v>=1e6 ? (v/1e6).toFixed(1)+'M' : (v>=1e3 ? (v/1e3).toFixed(0)+'K' : v)) }}
            }}
        }}
    }}
}});
</script>

</body>
</html>
"""

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_template)

    print("=================================================================")
    print(f"✅ HTML Report successfully generated at: {output_path}")
    print(f"   Total Conversations: {len(conversations)}")
    print(f"   Total LLM Turns:     {grand_all['turns']:,}")
    print(f"   Total Tokens:        {grand_all['total']:,}")
    print(f"   Actual Cost (Flash): ${grand_all['actual_cost']:.4f} USD")
    print(f"   Saved via Caching:   ${grand_all['savings']:.4f} USD (Original: ${grand_all['orig_cost']:.4f})")
    print(f"   Throughput (Fleet):  Peak QPM={peak_fleet_qpm} req/m, Avg QPM={avg_fleet_qpm:.1f} req/m, Peak Concurrent Agents={peak_concurrent_agents}")
    print(f"   Throughput (Agent):  Avg TPS={avg_agent_tps:.1f} tok/s (Peak={peak_agent_tps:.1f}), Peak Agent QPM={peak_agent_qpm:.1f} req/m")
    print("=================================================================")
    print(f"👉 To view the report, run: open {output_path}")

    if open_browser:
        try:
            subprocess.run(["open", output_path], check=False)
        except Exception:
            pass

    return {
        "output_path": output_path,
        "conversations": len(conversations),
        "turns": grand_all["turns"],
        "total_tokens": grand_all["total"],
        "actual_cost": grand_all["actual_cost"],
        "orig_cost": grand_all["orig_cost"],
        "savings": grand_all["savings"],
        "avg_tps": avg_agent_tps,
        "peak_tps": peak_agent_tps,
        "avg_qpm": avg_fleet_qpm,
        "peak_qpm": peak_fleet_qpm,
        "peak_concurrent_agents": peak_concurrent_agents,
    }

# Alias for backwards compatibility
build_full_report = generate_html_report

# ─────────────────────────── CLI Entrypoint ───────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Antigravity CLI Token & Cost Audit Report Generator")
    parser.add_argument("-o", "--output", default=DEFAULT_OUTPUT_PATH, help=f"Output HTML report path (default: {DEFAULT_OUTPUT_PATH})")
    parser.add_argument("--open", action="store_true", default=True, help="Automatically open generated HTML report in browser (default: True)")
    parser.add_argument("--no-open", action="store_false", dest="open", help="Do not open browser automatically")
    args = parser.parse_args()

    generate_html_report(output_path=args.output, open_browser=args.open)

if __name__ == "__main__":
    main()
