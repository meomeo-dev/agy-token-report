#!/usr/bin/env python3
"""
agy_token_report.py — Antigravity CLI Token & Cost Audit Report Generator

Features:
  - 4-Digit Unit Display (K/M/B/T) with instant toggle (Compact 4-Digit vs Full Numbers).
  - Quota Cycle & Rate Limit Dashboard (Active 5-Hour Rolling, Peak 5-Hour, Natural Week, Rolling 7-Day).
  - Multi-Account & Workspace Auto-Discovery with full reactive client-side dropdown filter.
  - Corrected Fleet & Per-Agent Throughput (TPS & QPM) concurrency analytics with TPU speculative decoding notes.
  - 5-Hour Cycle Chronological Stacked Bar Trend Chart.
  - Multilingual i18n support (Instant Chinese / English toggle in UI).
  - 7-Day x 24-Hour Grid Heatmap with dual Token & Cost row/column totals.
  - 6 Stacked Bar Charts (Month, Week, Today by day/hour).
  - Multi-agent role breakdown, model distribution, and Top 20 conversation telemetry.
"""

import sqlite3
import glob
import os
import sys
import json
import math
import argparse
import subprocess
import re
import base64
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

def format_4digit_compact(n):
    """
    Format a number with at most 4 digits plus unit (K, M, B, T).
    Examples:
      950        -> '950'
      1,234      -> '1.234K'
      12,340     -> '12.34K'
      123,400    -> '123.4K'
      1,234,567  -> '1.235M'
      12,340,000 -> '12.34M'
      123,456,789-> '123.5M'
      1,234,000,000 -> '1.234B'
    """
    if n is None or n == 0:
        return "0"
    abs_n = abs(n)
    sign = "-" if n < 0 else ""
    
    if abs_n < 1000:
        return f"{sign}{abs_n:,}"
    
    units = [("T", 1e12), ("B", 1e9), ("M", 1e6), ("K", 1e3)]
    for u_char, u_val in units:
        if abs_n >= u_val:
            val = abs_n / u_val
            if val >= 100:
                s = f"{val:.1f}"
            elif val >= 10:
                s = f"{val:.2f}"
            else:
                s = f"{val:.3f}"
            if "." in s:
                s = s.rstrip("0").rstrip(".")
            return f"{sign}{s}{u_char}"
    return f"{sign}{abs_n}"

def format_num_abbr(num):
    return format_4digit_compact(num)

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

# ─────────────────────────── Multi-Account & Workspace Auto-Discovery ───────────────────────────

def discover_accounts_and_timeline():
    """
    Discover Google accounts and construct the authentication timeline by inspecting:
    1. ~/.gemini/google_accounts.json
    2. ~/.gemini/oauth_creds.json
    3. ~/.gemini/antigravity-cli/log/*.log (CLI authentication event streams)
    """
    base_gemini = os.path.expanduser("~/.gemini")
    accounts_set = set()
    active_email = None
    old_emails = []

    # 1. google_accounts.json
    acc_json_path = os.path.join(base_gemini, "google_accounts.json")
    if os.path.exists(acc_json_path):
        try:
            with open(acc_json_path, "r", encoding="utf-8") as f:
                d = json.load(f)
                if d.get("active"):
                    accounts_set.add(d["active"])
                    active_email = d["active"]
                for oe in d.get("old", []):
                    if oe:
                        accounts_set.add(oe)
                        old_emails.append(oe)
        except Exception:
            pass

    # 2. oauth_creds.json
    oauth_path = os.path.join(base_gemini, "oauth_creds.json")
    if os.path.exists(oauth_path):
        try:
            with open(oauth_path, "r", encoding="utf-8") as f:
                d = json.load(f)
                id_tok = d.get("id_token", "")
                if id_tok and "." in id_tok:
                    payload = id_tok.split(".")[1]
                    padded = payload + "=" * (-len(payload) % 4)
                    tok_data = json.loads(base64.b64decode(padded).decode("utf-8"))
                    if tok_data.get("email"):
                        accounts_set.add(tok_data["email"])
                        if not active_email:
                            active_email = tok_data["email"]
        except Exception:
            pass

    # 3. Scan antigravity-cli/log/*.log for auth timeline
    logs = glob.glob(os.path.join(base_gemini, "antigravity-cli", "log", "*.log"))
    raw_events = []
    current_year = datetime.now().year

    for lf in sorted(logs):
        try:
            with open(lf, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    m_auth1 = re.search(r'authenticated successfully as\s+([\w\.-]+@[\w\.-]+\.\w+)', line)
                    m_auth2 = re.search(r'applyAuthResult:\s*email=([\w\.-]+@[\w\.-]+\.\w+)', line)
                    m_match = m_auth1 or m_auth2
                    if m_match:
                        email = m_match.group(1).strip()
                        if email.endswith(("example.com", "google.com")) or "default-user" in email:
                            continue
                        accounts_set.add(email)
                        m_ts = re.search(r'[IWEF](\d{4})\s+(\d{2}:\d{2}:\d{2}\.\d+)', line)
                        if m_ts:
                            date_str = m_ts.group(1)
                            time_str = m_ts.group(2)
                            dt_str = f"{current_year}-{date_str[:2]}-{date_str[2:]} {time_str}"
                            try:
                                dt = datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S.%f")
                                raw_events.append((dt.timestamp(), email))
                            except Exception:
                                pass
        except Exception:
            pass

    raw_events.sort(key=lambda x: x[0])
    timeline = []
    for ts, em in raw_events:
        if not timeline or timeline[-1][1] != em:
            timeline.append((ts, em))

    if timeline:
        active_email = timeline[-1][1]

    if not active_email and accounts_set:
        active_email = sorted(list(accounts_set))[0]
    elif not active_email:
        active_email = "Default Account"
        accounts_set.add(active_email)

    return {
        "active": active_email,
        "accounts": sorted(list(accounts_set)),
        "timeline": timeline
    }

def load_accounts_and_projects():
    """
    Discover Google accounts and workspace summaries.
    """
    accounts_info = discover_accounts_and_timeline()
    base_gemini = os.path.expanduser("~/.gemini")
    cs_db = os.path.join(base_gemini, "antigravity-cli", "conversation_summaries.db")
    conv_summaries = {}

    if os.path.exists(cs_db):
        try:
            conn = sqlite3.connect(cs_db)
            cur = conn.cursor()
            cur.execute("SELECT conversation_id, project_id, workspace_uris, title FROM conversation_summaries;")
            for cid, pid, ws, title in cur.fetchall():
                conv_summaries[cid] = {
                    "project_id": pid or "default-cli-project",
                    "workspace": ws or "",
                    "title": title or ""
                }
            conn.close()
        except Exception:
            pass

    return accounts_info, conv_summaries

def get_account_for_ts(ts, timeline, fallback):
    if not timeline or ts <= 0:
        return fallback
    curr = timeline[0][1]
    for auth_ts, email in timeline:
        if ts >= auth_ts:
            curr = email
        else:
            break
    return curr

# ─────────────────────────── Data Extraction & Parsing ───────────────────────────

def extract_all_data(db_pattern=None):
    pattern = db_pattern or DB_PATTERN
    db_paths = glob.glob(pattern)
    steps = []
    conversations = {}
    accounts_info, conv_summaries = load_accounts_and_projects()
    timeline = accounts_info.get("timeline", [])
    default_acc = accounts_info.get("active") or "Default Account"

    for db_path in db_paths:
        cid = os.path.basename(db_path).replace(".db", "")
        try:
            conn = sqlite3.connect(db_path)
            cur = conn.cursor()

            # 1. Extract Role Name and Workspace from trajectory_metadata_blob (id='main')
            role_name = "Main Root Session"
            workspace_uri = "Default Workspace"
            if cid in conv_summaries and conv_summaries[cid]["workspace"]:
                workspace_uri = conv_summaries[cid]["workspace"]

            try:
                cur.execute('SELECT data FROM trajectory_metadata_blob WHERE id="main";')
                rows = cur.fetchall()
                if rows and rows[0][0]:
                    msg = _parse_msg(rows[0][0])
                    if 1 in msg:
                        for wt, raw in msg[1]:
                            if wt == 2:
                                f1 = _parse_msg(raw)
                                if 1 in f1 and f1[1][0][0] == 2:
                                    ws_str = f1[1][0][1].decode("utf-8", errors="ignore")
                                    if ws_str:
                                        workspace_uri = ws_str
                    if 8 in msg:
                        for wt, raw in msg[8]:
                            if wt == 2:
                                f8 = _parse_msg(raw)
                                if 2 in f8:
                                    role_name = f8[2][0][1].decode("utf-8", errors="ignore")
            except Exception:
                pass

            # Simplify workspace display name
            ws_display = workspace_uri.replace("file://", "").replace('["file://', '').replace('"]', '')
            if ws_display.startswith("/Users/"):
                parts = ws_display.split("/")
                ws_display = "~/" + "/".join(parts[3:]) if len(parts) > 3 else ws_display

            # 2. Extract Steps & Timing & Usage Metadata
            cur.execute("SELECT idx, step_type, metadata FROM steps WHERE metadata IS NOT NULL ORDER BY idx;")
            c_turns = c_uncached = c_cached = c_output = c_thinking = c_response = 0
            conv_latest_ts = 0.0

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
                step_acc = get_account_for_ts(t_start, timeline, default_acc)

                if t_start > conv_latest_ts:
                    conv_latest_ts = t_start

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
                        "workspace": ws_display,
                        "account": step_acc,
                        "model_id": mid,
                        "ts": t_start if t_start > 0 else 0,
                        "duration": round(duration, 4),
                        "uncached": uncached,
                        "cached": cached,
                        "output": out,
                        "thinking": think,
                        "response": resp,
                    })

            if c_turns > 0:
                conv_acc = get_account_for_ts(conv_latest_ts, timeline, default_acc)
                conversations[cid] = {
                    "id": cid,
                    "role": role_name,
                    "cat": get_role_category(role_name),
                    "workspace": ws_display,
                    "account": conv_acc,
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

# ─────────────────────────── Core Data Aggregation Function ───────────────────────────

def aggregate_dashboard_data(steps, conversations):
    """
    Compute full statistical aggregations for a given subset of steps and conversations.
    """
    now = datetime.now()
    today_date = now.date()
    today_start = datetime(now.year, now.month, now.day)
    yesterday_start = today_start - timedelta(days=1)
    five_hours_ago = now - timedelta(hours=5)
    seven_days_ago_rolling = now - timedelta(days=7)

    week_start = today_start - timedelta(days=today_start.weekday())
    last_week_start = week_start - timedelta(days=7)
    last_week_end = week_start

    month_start = today_start.replace(day=1)
    last_month_end = month_start
    if month_start.month == 1:
        last_month_start = month_start.replace(year=month_start.year - 1, month=12, day=1)
    else:
        last_month_start = month_start.replace(month=month_start.month - 1, day=1)

    seven_days_ago_date = today_date - timedelta(days=6)
    seven_days_ago_start = datetime(seven_days_ago_date.year, seven_days_ago_date.month, seven_days_ago_date.day)

    periods = {
        "all":         defaultdict(int),
        "today":       defaultdict(int),
        "yesterday":   defaultdict(int),
        "rolling_5h":  defaultdict(int),
        "week":        defaultdict(int),
        "last_week":   defaultdict(int),
        "rolling_7d":  defaultdict(int),
        "month":       defaultdict(int),
        "last_month":  defaultdict(int),
    }

    models = defaultdict(lambda: defaultdict(int))
    hourly_buckets = {}
    chart_today_hours = {h: {"u": 0, "c": 0, "o": 0, "cst": 0.0} for h in range(24)}
    chart_week_days = {d: {"u": 0, "c": 0, "o": 0, "cst": 0.0} for d in range(7)}
    days_in_current_month = (month_start.replace(month=month_start.month % 12 + 1, day=1) - timedelta(days=1)).day if month_start.month < 12 else 31
    chart_month_days = {d: {"u": 0, "c": 0, "o": 0, "cst": 0.0} for d in range(1, days_in_current_month + 1)}

    heatmap_grid = [[{"total": 0, "cost": 0.0, "turns": 0, "uncached": 0, "cached": 0, "output": 0} for _ in range(24)] for _ in range(7)]
    cache_trend_data = {}
    quota_5h_buckets = defaultdict(lambda: {"u": 0, "c": 0, "o": 0, "cost": 0.0, "turns": 0})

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

        if dt >= five_hours_ago:
            add_p("rolling_5h")
        if dt >= seven_days_ago_rolling:
            add_p("rolling_7d")

        if dt >= today_start:
            add_p("today")
            chart_today_hours[dt.hour]["u"] += u
            chart_today_hours[dt.hour]["c"] += c
            chart_today_hours[dt.hour]["o"] += o
            chart_today_hours[dt.hour]["cst"] += act_c
        elif yesterday_start <= dt < today_start:
            add_p("yesterday")

        if dt >= week_start:
            add_p("week")
            wd = dt.weekday()
            chart_week_days[wd]["u"] += u
            chart_week_days[wd]["c"] += c
            chart_week_days[wd]["o"] += o
            chart_week_days[wd]["cst"] += act_c
        elif last_week_start <= dt < last_week_end:
            add_p("last_week")

        if dt >= month_start:
            add_p("month")
            if dt.day in chart_month_days:
                chart_month_days[dt.day]["u"] += u
                chart_month_days[dt.day]["c"] += c
                chart_month_days[dt.day]["o"] += o
                chart_month_days[dt.day]["cst"] += act_c
        elif last_month_start <= dt < last_month_end:
            add_p("last_month")

        if s["ts"] > 0:
            block_idx = int(s["ts"] // 18000)
            block_start_dt = datetime.fromtimestamp(block_idx * 18000)
            b_label = block_start_dt.strftime("%m/%d %H:%M")
            qb = quota_5h_buckets[b_label]
            qb["u"] += u
            qb["c"] += c
            qb["o"] += o
            qb["cost"] += act_c
            qb["turns"] += 1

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

    # ── Sliding 5-Hour Peak Quota Detection ──
    sorted_steps = sorted([s for s in steps if s["ts"] > 0], key=lambda x: x["ts"])
    peak_5h = {"tokens": 0, "cost": 0.0, "turns": 0, "start_ts": 0, "end_ts": 0}
    win_queue = []
    win_tok = 0
    win_cost = 0.0

    for s in sorted_steps:
        t = s["ts"]
        tot = s["uncached"] + s["cached"] + s["output"]
        act_c, _, _ = calc_cost(s["uncached"], s["cached"], s["output"])
        win_queue.append(s)
        win_tok += tot
        win_cost += act_c

        while win_queue and (t - win_queue[0]["ts"]) > 18000:
            old = win_queue.pop(0)
            old_tot = old["uncached"] + old["cached"] + old["output"]
            old_c, _, _ = calc_cost(old["uncached"], old["cached"], old["output"])
            win_tok -= old_tot
            win_cost -= old_c

        if win_tok > peak_5h["tokens"]:
            peak_5h["tokens"] = win_tok
            peak_5h["cost"] = win_cost
            peak_5h["turns"] = len(win_queue)
            peak_5h["start_ts"] = win_queue[0]["ts"]
            peak_5h["end_ts"] = t

    # ── Fleet & Per-Agent Throughput Metrics ──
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

    return {
        "periods": periods,
        "models": models,
        "roles": role_pivot,
        "peak_5h": peak_5h,
        "quota_5h_buckets": quota_5h_buckets,
        "minute_buckets": minute_buckets,
        "hourly_buckets": hourly_buckets,
        "chart_today_hours": chart_today_hours,
        "chart_week_days": chart_week_days,
        "chart_month_days": chart_month_days,
        "heatmap_grid": heatmap_grid,
        "cache_trend_data": cache_trend_data,
        "throughput": {
            "peak_fleet_qpm": peak_fleet_qpm,
            "avg_fleet_qpm": avg_fleet_qpm,
            "peak_agent_qpm": peak_agent_qpm,
            "avg_agent_qpm": avg_agent_qpm,
            "peak_concurrent_agents": peak_concurrent_agents,
            "peak_agent_tps": peak_agent_tps,
            "avg_agent_tps": avg_agent_tps,
        }
    }

# ─────────────────────────── HTML Report Generation ───────────────────────────

def normalize_timezone(tz: str) -> str:
    if not tz or tz.lower() == "auto":
        return "auto"
    t = tz.strip()
    tz_map = {
        "+8": "Asia/Shanghai",
        "+08:00": "Asia/Shanghai",
        "cst": "Asia/Shanghai",
        "shanghai": "Asia/Shanghai",
        "beijing": "Asia/Shanghai",
        "utc": "UTC",
        "gmt": "UTC",
        "jst": "Asia/Tokyo",
        "tokyo": "Asia/Tokyo",
        "est": "America/New_York",
        "edt": "America/New_York",
        "pst": "America/Los_Angeles",
        "pdt": "America/Los_Angeles",
        "sgt": "Asia/Singapore",
        "singapore": "Asia/Singapore",
        "london": "Europe/London",
    }
    return tz_map.get(t.lower(), t)

def generate_html_report(db_pattern=None, output_path=DEFAULT_OUTPUT_PATH, open_browser=False, timezone="auto"):
    steps, conversations = extract_all_data(db_pattern=db_pattern)
    accounts_info, conv_summaries = load_accounts_and_projects()

    normalized_tz = normalize_timezone(timezone)

    active_email = accounts_info.get("active") or "Default Account"
    all_accounts = accounts_info.get("accounts") or [active_email]

    # Calculate account-level statistics
    account_stats = {}
    for acc in all_accounts:
        acc_steps = [s for s in steps if s.get("account") == acc]
        acc_convs = {k: v for k, v in conversations.items() if v.get("account") == acc}
        tot_tok = sum(s["uncached"] + s["cached"] + s["output"] for s in acc_steps)
        account_stats[acc] = {
            "turns": len(acc_steps),
            "convs": len(acc_convs),
            "tokens": tot_tok,
            "is_active": (acc == active_email)
        }

    distinct_workspaces = sorted(list(set(c["workspace"] for c in conversations.values() if c.get("workspace"))))

    # Options for Dropdown Filter
    account_options_html = '<option value="all">🌐 全部账号 / 全局汇总 (All Accounts)</option>'
    account_options_html += '<optgroup label="👤 账号维度 (Google Accounts)">'
    for acc in all_accounts:
        st = account_stats.get(acc, {"turns": 0, "tokens": 0})
        active_tag = " [当前活跃]" if acc == active_email else " [历史账号]"
        account_options_html += f'<option value="acc:{acc}">👤 {acc}{active_tag} ({st["turns"]:,} 轮 · {format_4digit_compact(st["tokens"])} Tokens)</option>'
    account_options_html += '</optgroup>'

    if distinct_workspaces:
        account_options_html += '<optgroup label="📁 工作区维度 (Workspaces)">'
        for ws in distinct_workspaces:
            ws_conv_count = sum(1 for c in conversations.values() if c.get("workspace") == ws)
            account_options_html += f'<option value="ws:{ws}">📁 {ws} ({ws_conv_count} 会话)</option>'
        account_options_html += '</optgroup>'

    # Embed Dataset into HTML for 100% reactive client-side dynamic filtering
    client_dataset = {
        "active_account": active_email,
        "accounts": all_accounts,
        "workspaces": distinct_workspaces,
        "default_timezone": normalized_tz,
        "prices": {
            "uncached": PRICE_UNCACHED,
            "cached": PRICE_CACHED,
            "output": PRICE_OUTPUT
        },
        "steps": steps,
        "conversations": conversations
    }

    now = datetime.now()
    generated_at_str = now.strftime("%Y-%m-%d %H:%M:%S")

    # Initial server-side summary calculation for initial HTML shell
    initial_agg = aggregate_dashboard_data(steps, conversations)
    grand_all = initial_agg["periods"]["all"]
    grand_5h = initial_agg["periods"]["rolling_5h"]
    grand_week = initial_agg["periods"]["week"]
    grand_7d = initial_agg["periods"]["rolling_7d"]
    peak_5h = initial_agg["peak_5h"]
    tp = initial_agg["throughput"]

    # ── Assemble Master HTML ──
    html_template = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Antigravity CLI — Token &amp; Cost Audit Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/html2canvas@1.4.1/dist/html2canvas.min.js"></script>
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
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 16px;
    margin-bottom: 24px; border-bottom: 1px solid var(--bg-3); padding-bottom: 16px;
}}
.title-group h1 {{
    font-size: 1.65rem; font-weight: 700; letter-spacing: -0.02em;
    display: flex; align-items: center; gap: 10px;
}}
.title-group .subtitle {{ color: var(--text-2); font-size: 0.85rem; margin-top: 4px; }}
.header-controls {{ display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }}

.select-account {{
    background: var(--bg-2); color: var(--text-0); border: 1px solid var(--bg-3);
    border-radius: var(--radius-md); padding: 6px 12px; font-size: 0.82rem; font-weight: 600;
    cursor: pointer; outline: none; transition: border-color 0.2s ease;
}}
.select-account:hover, .select-account:focus {{ border-color: var(--accent); }}

.btn-toggle {{
    display: inline-flex; align-items: center; gap: 6px; background: var(--bg-2);
    border: 1px solid var(--bg-3); border-radius: var(--radius-md); padding: 6px 12px;
    color: var(--text-1); font-size: 0.78rem; font-weight: 600; cursor: pointer; transition: all 0.2s ease;
}}
.btn-toggle:hover {{ background: var(--bg-3); color: var(--text-0); }}
.btn-toggle.active {{ background: var(--accent-glow); border-color: var(--accent); color: var(--accent); }}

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
    display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px;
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

.info-banner {{
    background: hsla(210,85%,62%,0.1); border-left: 3px solid var(--blue); border-radius: var(--radius-md);
    padding: 12px 16px; font-size: 0.8rem; color: var(--text-1); margin-bottom: 20px; display: flex; align-items: center; gap: 10px;
}}
.info-banner strong {{ color: var(--blue); }}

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

/* ── PC / Mobile View Switcher ── */
.view-mode-switcher {{
    display: inline-flex; background: var(--bg-2); border: 1px solid var(--bg-3);
    border-radius: var(--radius-md); padding: 2px;
}}
.view-mode-btn {{
    background: transparent; border: none; color: var(--text-2); font-size: 0.78rem;
    font-weight: 600; padding: 5px 11px; border-radius: 6px; cursor: pointer; transition: all 0.2s ease;
    display: inline-flex; align-items: center; gap: 5px;
}}
.view-mode-btn:hover {{ color: var(--text-0); }}
.view-mode-btn.active {{
    background: var(--accent-glow); color: var(--accent); border: 1px solid var(--accent);
}}

/* ── Mobile iPhone Simulator Frame ── */
.mobile-simulator-wrapper {{
    display: flex; flex-direction: column; align-items: center; justify-content: flex-start;
    padding: 10px 0 60px 0; min-height: 860px; margin: 0 auto; width: 100%;
}}
.mob-top-toolbar {{
    display: flex; align-items: center; justify-content: space-between;
    width: 393px; max-width: 100%; margin-bottom: 12px;
    background: var(--bg-card); border: 1px solid var(--bg-3);
    border-radius: var(--radius-md); padding: 8px 12px; gap: 8px; box-sizing: border-box;
}}
.mob-toolbar-group {{
    display: flex; align-items: center; gap: 6px;
}}
.mob-toolbar-label {{
    font-size: 0.75rem; color: var(--text-2); font-weight: 600; white-space: nowrap;
}}
.mob-ext-today-btn {{
    background: var(--accent); color: hsl(220,18%,10%); border: none;
    font-size: 0.72rem; font-weight: 700; padding: 4px 10px; border-radius: 6px;
    cursor: pointer; white-space: nowrap; transition: all 0.15s ease;
    display: inline-flex; align-items: center; gap: 4px; box-shadow: 0 0 10px var(--accent-glow);
}}
.mob-ext-today-btn:hover {{
    transform: translateY(-1px); box-shadow: 0 0 14px var(--accent);
}}
.export-btn-group {{
    display: inline-flex; background: var(--bg-2); border: 1px solid var(--bg-3);
    border-radius: 6px; padding: 2px; gap: 2px;
}}
.btn-export {{
    background: transparent; border: none; color: var(--text-1);
    font-size: 0.72rem; font-weight: 700; padding: 3px 8px; border-radius: 4px;
    cursor: pointer; transition: all 0.15s ease;
}}
.btn-export:hover {{ background: var(--bg-3); color: var(--accent); }}
.btn-export.active {{ background: var(--accent); color: hsl(220,18%,10%); }}

.iphone-frame {{
    width: 393px; height: 852px; max-width: 100%;
    background: var(--bg-0); border-radius: 48px;
    border: 8px solid hsl(220,12%,18%);
    box-shadow: 0 25px 60px -15px rgba(0,0,0,0.8), 0 0 0 1px hsla(220,10%,30%,0.4);
    overflow: hidden; display: flex; flex-direction: column; position: relative;
}}
@media (max-width: 520px) {{
    .mobile-simulator-wrapper {{ padding: 0; min-height: 100vh; }}
    .mob-top-toolbar {{ width: 100%; border-radius: 0; border-left: none; border-right: none; }}
    .iphone-frame {{ width: 100%; border: none; border-radius: 0; height: 100vh; box-shadow: none; }}
}}

.iphone-status-bar {{
    height: 48px; display: flex; align-items: center; justify-content: space-between;
    padding: 0 22px; font-size: 0.78rem; font-weight: 600; color: var(--text-0);
    flex-shrink: 0; position: relative; z-index: 10; background: var(--bg-0);
}}
.dynamic-island {{
    position: absolute; top: 10px; left: 50%; transform: translateX(-50%);
    width: 110px; height: 28px; background: #000; border-radius: 20px; z-index: 20;
}}

.mobile-screen-scroll {{
    flex: 1; overflow-y: auto; padding: 10px 16px 84px 16px; scrollbar-width: none;
}}
.mobile-screen-scroll::-webkit-scrollbar {{ display: none; }}

.mob-header {{
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 12px; padding-bottom: 10px; border-bottom: 1px solid var(--bg-3);
    gap: 6px; min-height: 34px;
}}
.mob-brand {{
    font-size: 0.85rem; font-weight: 800; color: var(--text-0);
    display: flex; align-items: center; gap: 4px; white-space: nowrap; flex-shrink: 0;
}}
.mob-date-picker-wrap {{
    display: inline-flex; align-items: center; background: var(--bg-2);
    border: 1px solid var(--bg-3); border-radius: 999px; padding: 2px 6px;
    gap: 2px; position: relative; white-space: nowrap; flex-shrink: 0;
}}
.mob-date-nav-btn {{
    background: transparent; border: none; color: var(--text-2); font-size: 0.65rem;
    cursor: pointer; padding: 2px 3px; border-radius: 4px; transition: color 0.15s ease;
    line-height: 1;
}}
.mob-date-nav-btn:hover {{ color: var(--accent); }}
.mob-date-display {{
    display: inline-flex; align-items: center; gap: 3px; font-size: 0.72rem;
    font-weight: 700; color: var(--text-0); cursor: pointer; position: relative;
    user-select: none; white-space: nowrap;
}}
.mob-date-hidden-input {{
    position: absolute; top: 0; left: 0; width: 100%; height: 100%;
    opacity: 0; cursor: pointer; pointer-events: auto;
}}
.mob-date-today-btn {{
    background: var(--accent); color: hsl(220,18%,10%); border: none;
    font-size: 0.6rem; font-weight: 800; padding: 1px 4px; border-radius: 4px;
    cursor: pointer; white-space: nowrap; line-height: 1.2; margin-left: 2px;
}}
.mob-header-right {{
    display: flex; align-items: center; gap: 4px; flex-shrink: 0;
}}

.mob-hero-card {{
    background: var(--bg-card); border: 1px solid var(--bg-3); border-radius: var(--radius-lg);
    padding: 16px; margin-bottom: 12px;
}}
.mob-card-label {{
    font-size: 0.72rem; color: var(--text-2); text-transform: uppercase; letter-spacing: 0.05em;
    margin-bottom: 4px; display: flex; justify-content: space-between; align-items: center;
}}
.mob-hero-num {{
    font-size: 2.1rem; font-weight: 800; letter-spacing: -0.03em; color: var(--accent);
    line-height: 1.1; font-variant-numeric: tabular-nums;
}}
.mob-hero-sub {{ font-size: 0.75rem; color: var(--text-2); margin-top: 4px; }}

.mob-savings-box {{
    background: hsla(160,70%,50%,0.08); border: 1px solid hsla(160,70%,50%,0.25);
    border-radius: var(--radius-md); padding: 12px; margin-top: 12px;
}}
.mob-savings-top {{
    display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 6px;
}}
.mob-cost-actual {{ font-size: 1.1rem; font-weight: 700; color: var(--accent); }}
.mob-cost-orig {{ font-size: 0.85rem; color: var(--text-2); text-decoration: line-through; }}
.mob-save-pill {{
    font-size: 0.82rem; font-weight: 700; color: var(--accent); display: flex; align-items: center; gap: 4px;
}}

.mob-2col-grid {{
    display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 12px;
}}
.mob-sub-card {{
    background: var(--bg-card); border: 1px solid var(--bg-3); border-radius: var(--radius-lg); padding: 12px 14px;
}}
.mob-sub-num {{
    font-size: 1.35rem; font-weight: 800; color: var(--text-0); letter-spacing: -0.02em;
    font-variant-numeric: tabular-nums; margin: 4px 0 2px 0;
}}
.mob-sub-footnote {{ font-size: 0.72rem; color: var(--text-2); }}

.mob-ratio-bar {{
    height: 8px; border-radius: 4px; background: var(--bg-3); display: flex; overflow: hidden; margin: 8px 0;
}}
.mob-bar-cached {{ background: var(--teal); }}
.mob-bar-uncached {{ background: var(--blue); }}
.mob-bar-output {{ background: var(--orange); }}
.mob-bar-thinking {{ background: var(--purple); }}

.mob-bottom-nav {{
    position: absolute; bottom: 0; left: 0; right: 0; height: 62px;
    background: hsla(220,18%,10%,0.92); backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
    border-top: 1px solid var(--bg-3); display: flex; justify-content: space-around; align-items: center;
    padding-bottom: 10px; z-index: 50;
}}
.mob-nav-item {{
    background: transparent; border: none; display: flex; flex-direction: column; align-items: center;
    gap: 3px; color: var(--text-2); font-size: 0.68rem; font-weight: 600; cursor: pointer;
    padding: 6px 16px; border-radius: 12px; transition: all 0.2s ease;
}}
.iphone-home-indicator {{
    position: absolute; bottom: 6px; left: 50%; transform: translateX(-50%);
    width: 134px; height: 4px; background: hsla(220,10%,70%,0.4); border-radius: 2px;
    z-index: 60; pointer-events: none;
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
        <div class="view-mode-switcher">
            <button class="view-mode-btn active" id="btn_view_pc" onclick="setViewMode('pc')" title="切换到桌面全屏视图">🖥️ <span data-i18n="btn_view_pc">桌面端</span></button>
            <button class="view-mode-btn" id="btn_view_mobile" onclick="setViewMode('mobile')" title="切换到手机端视图">📱 <span data-i18n="btn_view_mobile">手机端</span></button>
        </div>
        <select class="select-account" id="account_filter" onchange="applyFilter(this.value)" title="选择账号或工作区">
            {account_options_html}
        </select>
        <select class="select-account" id="tz_select_global" onchange="setTimezone(this.value)" title="选择报告统计时区 (Timezone)">
            <option value="auto">🌐 系统时区 (Local Auto)</option>
            <option value="Asia/Shanghai">🇨🇳 北京时间 (CST UTC+8)</option>
            <option value="UTC">🌐 国际标准时 (UTC+0)</option>
            <option value="America/New_York">🇺🇸 美东时间 (EDT UTC-4)</option>
            <option value="America/Los_Angeles">🇺🇸 美西时间 (PDT UTC-7)</option>
            <option value="Asia/Tokyo">🇯🇵 东京时间 (JST UTC+9)</option>
            <option value="Europe/London">🇬🇧 伦敦时间 (GMT/BST)</option>
            <option value="Asia/Singapore">🇸🇬 新加坡时间 (SGT UTC+8)</option>
        </select>
        <button class="btn-toggle" id="btn_num_format" onclick="toggleNumFormat()">
            <span id="num_format_icon">🔣</span>
            <span id="num_format_text" data-i18n="btn_compact_mode">4位紧凑单位 (12.34M)</span>
        </button>
        <div class="lang-switcher">
            <button class="lang-btn active" id="btn_zh" onclick="setLang('zh')">中文</button>
            <button class="lang-btn" id="btn_en" onclick="setLang('en')">EN</button>
        </div>
        <div class="badge-live">LIVE AUDIT</div>
    </div>
</div>

<!-- ════════════════════════ VIEW 1: DESKTOP CONTAINER ════════════════════════ -->
<div id="view_desktop_container" class="view-container">
    <div class="info-banner">
        <span>💡</span>
        <span data-i18n="banner_tps_notice"><strong>速率说明</strong>: Gemini 3.7 Flash 在 Google TPU v5e/v5p 集群上运行，长代码生成阶段通过<strong>推测解码 (Speculative Decoding / Medusa Draft)</strong> 单 Agent 瞬时物理吞吐可达 600~840+ tok/s，并非统计错误。</span>
    </div>

    <!-- ZONE A · 顶部核心驾驶舱 -->
    <div class="section-title"><span class="sec-tag">ZONE A</span> <span data-i18n="zone_a_title">🚀 核心驾驶舱 Executive Cockpit</span></div>
    <div id="container_kpi_strip"></div>
    <div id="container_summary_cards"></div>

    <!-- ZONE QUOTA · 配额周期与限额监控专区 -->
    <div class="section-title"><span class="sec-tag">QUOTA &amp; RATE LIMIT</span> <span data-i18n="zone_quota_title">⏳ 配额周期与速率限制监控 (5小时滑动配额 vs 周度限额)</span></div>
    <div id="container_quota_cards"></div>

    <div class="chart-box" style="margin-bottom:24px;">
        <div class="chart-box-hdr">
            <span class="chart-box-title" data-i18n="chart_5h_trend_title">📊 5小时时序切片周期消耗走势 (5-Hour Cycle Chronological Stacked Trend)</span>
            <span class="card-tag">5-Hour Buckets</span>
        </div>
        <div class="chart-container-bar"><canvas id="bar_quota_5h_trend"></canvas></div>
    </div>

    <!-- ZONE B · 吞吐速率与多视角分析 -->
    <div class="section-title"><span class="sec-tag">THROUGHPUT</span> <span data-i18n="tps_qpm_title">⚡ 速率与并发吞吐分析 (集群全量 vs 单Agent平均) Throughput &amp; Concurrency</span></div>
    <div id="container_throughput_strip"></div>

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
            <div class="chart-box-hdr">
                <span class="chart-box-title" data-i18n="donut_all_title">🍩 全量 Token 构成分布 (Prompt vs Output)</span>
                <span class="card-tag" id="tag_cache_rate">Cache Hit Rate</span>
            </div>
            <div class="chart-container-donut"><canvas id="donut_all"></canvas></div>
        </div>
        <div class="chart-box">
            <div class="chart-box-hdr">
                <span class="chart-box-title" data-i18n="donut_out_title">🧠 模型输出构成拆分 (Thinking vs Response)</span>
                <span class="card-tag" id="tag_thinking_ratio">Thinking Ratio</span>
            </div>
            <div class="chart-container-donut"><canvas id="donut_out"></canvas></div>
        </div>
    </div>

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
        <div id="container_heatmap"></div>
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

    <!-- ZONE C · 多维透视与明细表格 -->
    <div class="section-title"><span class="sec-tag">ZONE C</span> <span data-i18n="zone_c_title">📋 多维透视、对比与明细 Pivot Tables &amp; Comparisons</span></div>

    <div class="table-container">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="tbl_period_title">🔄 时段环比对比表 (Period Comparison)</span><span class="card-tag">Growth Matrix</span></div>
        <div id="container_tbl_period"></div>
    </div>

    <div class="table-container">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="tbl_model_title">🤖 按模型细分统计 (Model Breakdown)</span><span class="card-tag">LLM Models</span></div>
        <div id="container_tbl_model"></div>
    </div>

    <div class="table-container">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="tbl_roles_title">🎭 Agent 角色透视表 (Agent Role Pivot)</span><span class="card-tag">Multi-Agent Cost Matrix</span></div>
        <div id="container_tbl_roles"></div>
    </div>

    <div class="table-container">
        <div class="chart-box-hdr"><span class="chart-box-title" data-i18n="tbl_top_convs_title">🏆 Top 20 会话消耗排行 (Top 20 Conversations)</span><span class="card-tag">Ranked by Tokens</span></div>
        <div id="container_tbl_top_convs"></div>
    </div>

    <div class="table-container">
        <details>
            <summary id="summary_hourly_title" data-i18n="details_hourly_summary">⏱️ 点击展开最近 7 天逐小时完整明细表</summary>
            <div style="margin-top:12px;" id="container_tbl_hourly"></div>
        </details>
    </div>

    <!-- ZONE C6 · 统计方法与存储说明 -->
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
                    <li><strong data-i18n="m_sec1_t3">Agent 身份与工作区</strong>: <code>trajectory_metadata_blob</code> 表中的 <code>data</code> 列（Protobuf 编码）。</li>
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
                <h4 data-i18n="m_sec3_title">3. 计费模型、配额周期与速率定义</h4>
                <ul>
                    <li><strong>Gemini 3.7 Flash 定价</strong>: Uncached <code>$0.075/1M</code>, Cached <code>$0.01875/1M</code> (75% Off), Output <code>$0.30/1M</code>。</li>
                    <li><strong>5小时配额周期</strong>: 采用滑动 5 小时窗口 $[T_{{now}}-5h, T_{{now}}]$ 实时统计，并自动检索历史最高 5 小时峰值。</li>
                    <li><strong>周限额周期</strong>: 分别统计本自然周（周一 00:00 至今）与过去 168 小时滑动 7 天周期。</li>
                    <li><strong>TPS (Tokens/Sec)</strong>: 单轮调用输出 Token / 真实耗时 <code>OutputTokens / Duration</code>（Gemini 3.7 Flash 投机采样极限速率可达 600~840+ tok/s）。</li>
                    <li><strong>QPM (Queries/Min)</strong>: 每分钟内并发发起的 LLM 交互请求总数（支持集群总计与单 Agent 平均）。</li>
                </ul>
            </div>
        </div>
    </div>
</div>

<!-- ════════════════════════ VIEW 2: MOBILE IPHONE SIMULATOR CONTAINER ════════════════════════ -->
<div id="view_mobile_container" class="view-container" style="display:none;">
    <div class="mobile-simulator-wrapper">
        <!-- 位于 iPhone 顶部的外置工具栏 (返回今日 + 1x/2x/3x PNG 长图导出) -->
        <div class="mob-top-toolbar">
            <div class="mob-toolbar-group">
                <span class="mob-toolbar-label">📸 导出长图:</span>
                <div class="export-btn-group">
                    <button class="btn-export" onclick="exportMobilePng(1)" title="导出 1x 标清长图">1x</button>
                    <button class="btn-export active" onclick="exportMobilePng(2)" title="导出 2x 高清长图">2x</button>
                    <button class="btn-export" onclick="exportMobilePng(3)" title="导出 3x 超清长图">3x</button>
                </div>
            </div>
            <button class="mob-ext-today-btn" id="mob_ext_today_btn" onclick="resetReportDateToToday()" title="回到今天" style="display:none;">
                ↺ 返回今日
            </button>
        </div>

        <div class="iphone-frame">
            <div class="dynamic-island"></div>
            <div class="iphone-status-bar">
                <span id="mob_clock">9:41</span>
                <span style="display:flex;align-items:center;gap:6px;">
                    <span style="font-size:0.7rem;">5G</span>
                    <span>🔋 100%</span>
                </span>
            </div>

            <div class="mobile-screen-scroll" id="mob_scroll_area">
                <!-- Mobile Top Header (Fixed Compact Layout) -->
                <div class="mob-header">
                    <div class="mob-brand">
                        <span>⚡</span> <span>AGY</span>
                    </div>

                    <!-- 日期选择与切换组件 (纯净单行，无误导今日按钮) -->
                    <div class="mob-date-picker-wrap">
                        <button class="mob-date-nav-btn" id="mob_date_prev_btn" onclick="changeReportDate(-1)" title="前一天">◀</button>
                        <div class="mob-date-display">
                            <span>📅</span>
                            <span id="mob_date_display_text">2026-08-17</span>
                            <input type="date" id="mob_date_input" class="mob-date-hidden-input" onchange="onDateSelected(this.value)">
                        </div>
                        <button class="mob-date-nav-btn" id="mob_date_next_btn" onclick="changeReportDate(1)" title="后一天">▶</button>
                    </div>

                    <div class="mob-header-right">
                        <div class="badge-live" id="mob_live_badge" style="padding:2px 6px;font-size:0.62rem;">LIVE</div>
                    </div>
                </div>

                <!-- ── TAB 1: TODAY'S PULSE (Daily Report) ── -->
                <div id="mob_tab_today" class="mob-tab-content">
                    <!-- Hero Card: Volume (日期动态消耗总量) -->
                    <div class="mob-hero-card">
                        <div class="mob-card-label">
                            <span id="mob_today_card_title" style="font-weight:700;">今日消耗总量</span>
                            <span style="font-size:0.68rem;color:var(--accent);">Gemini 3.7 Flash</span>
                        </div>
                        
                        <!-- 大字与环比昨日红涨绿跌 -->
                        <div style="display:flex;align-items:baseline;justify-content:space-between;margin:2px 0 6px 0;">
                            <div class="mob-hero-num" id="mob_today_total" data-raw-tok="0">0</div>
                            <div id="mob_today_dod_pill" style="font-size:0.75rem;font-weight:700;padding:2px 8px;border-radius:10px;background:var(--bg-1);border:1px solid var(--bg-3);">--</div>
                        </div>

                        <!-- 下标展示 Cost -->
                        <div style="display:flex;align-items:center;justify-content:space-between;margin-top:4px;padding-top:6px;border-top:1px dashed var(--bg-3);font-size:0.8rem;">
                            <span style="color:var(--text-2);"><span id="mob_today_cost_lbl">今日实际成本</span>: <strong id="mob_today_cost" style="color:var(--accent);font-weight:700;">$0.0000</strong></span>
                            <span id="mob_today_savings_pill" class="mob-save-pill" style="font-size:0.75rem;">▼ -$0.0000 (0%)</span>
                        </div>

                        <!-- 两排统计指标 -->
                        <div style="background:var(--bg-1);border:1px solid var(--bg-3);border-radius:var(--radius-md);padding:8px 10px;margin-top:10px;">
                            <!-- 第一排：N请求 / 输入 / 输出 -->
                            <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.78rem;padding-bottom:6px;border-bottom:1px dashed var(--bg-3);">
                                <div>
                                    <strong id="mob_today_reqs" style="color:var(--text-0);font-size:0.9rem;">0</strong> <span style="color:var(--text-2);" data-i18n="mob_turns_req_lbl">请求</span>
                                </div>
                                <div style="color:var(--text-2);opacity:0.3;">|</div>
                                <div>
                                    <span style="color:var(--blue);font-weight:600;"><span data-i18n="mob_prompt_lbl">输入</span> <strong id="mob_today_in_tok">0</strong></span>
                                </div>
                                <div style="color:var(--text-2);opacity:0.3;">|</div>
                                <div>
                                    <span style="color:var(--orange);font-weight:600;"><span data-i18n="mob_output_lbl">输出</span> <strong id="mob_today_out_tok">0</strong></span>
                                </div>
                            </div>
                            <!-- 第二排：N个AGENTS / M TPM avg. / H QPM avg. (字体微缩 -2px) -->
                            <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.64rem;padding-top:5px;color:var(--text-2);font-variant-numeric:tabular-nums;">
                                <div>
                                    <strong id="mob_today_agents_count" style="color:var(--purple);font-size:0.72rem;">0</strong> <span style="font-size:0.62rem;opacity:0.85;">AGENTS</span>
                                </div>
                                <div style="color:var(--text-2);opacity:0.25;">|</div>
                                <div>
                                    <strong id="mob_today_tpm_avg" style="color:var(--teal);font-size:0.72rem;">0</strong> <span style="font-size:0.62rem;opacity:0.85;">TPM avg.</span>
                                </div>
                                <div style="color:var(--text-2);opacity:0.25;">|</div>
                                <div>
                                    <strong id="mob_today_qpm_avg" style="color:var(--accent);font-size:0.72rem;">0</strong> <span style="font-size:0.62rem;opacity:0.85;">QPM avg.</span>
                                </div>
                            </div>
                        </div>
                    </div>

                    <!-- Cache Hit Rate Card (缓存命中率) -->
                    <div class="mob-hero-card">
                        <div class="mob-card-label">
                            <span data-i18n="mob_cache_hit_title">缓存命中率</span>
                            <span style="font-size:0.68rem;color:var(--teal);">Context Caching</span>
                        </div>
                        <div style="display:flex;align-items:baseline;justify-content:space-between;margin:4px 0 10px 0;">
                            <div class="mob-hero-num text-teal" id="mob_today_cache_rate">0.0%</div>
                            <div style="font-size:0.75rem;color:var(--text-2);"><span data-i18n="mob_cache_save_desc">上下文缓存节省 75%</span></div>
                        </div>

                        <!-- 下方显示 缓存读取、缓存创建(如果有)、未命中 -->
                        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:6px;background:var(--bg-1);border:1px solid var(--bg-3);border-radius:var(--radius-md);padding:8px 10px;text-align:center;">
                            <div>
                                <div style="font-size:0.68rem;color:var(--teal);margin-bottom:2px;" data-i18n="mob_cache_read_lbl">缓存读取</div>
                                <div style="font-size:0.85rem;font-weight:700;color:var(--text-0);" id="mob_cache_read">0</div>
                            </div>
                            <div style="border-left:1px solid var(--bg-3);border-right:1px solid var(--bg-3);">
                                <div style="font-size:0.68rem;color:var(--purple);margin-bottom:2px;" data-i18n="mob_cache_create_lbl">缓存创建</div>
                                <div style="font-size:0.85rem;font-weight:700;color:var(--text-2);" id="mob_cache_create">0</div>
                            </div>
                            <div>
                                <div style="font-size:0.68rem;color:var(--blue);margin-bottom:2px;" data-i18n="mob_cache_miss_lbl">未命中</div>
                                <div style="font-size:0.85rem;font-weight:700;color:var(--text-0);" id="mob_cache_miss">0</div>
                            </div>
                        </div>
                    </div>

                    <!-- 3. Top 3 Workspaces Card (今日活跃工作目录 Top 3) -->
                    <div class="mob-hero-card">
                        <div class="mob-card-label">
                            <span data-i18n="mob_top_workspaces_title">今日活跃工作目录 Top 3</span>
                            <span class="card-tag" style="background:hsla(210,85%,62%,0.2);color:var(--blue);">Workspaces</span>
                        </div>
                        <div id="mob_top_workspaces_container" style="margin-top:8px;"></div>
                    </div>

                    <!-- 4. Today's 24h Rhythm Single-Row Heatmap (今日 24小时活跃时钟 - 网格单行热力图 table) -->
                    <div class="mob-hero-card">
                        <div class="mob-card-label">
                            <span data-i18n="mob_24h_rhythm_title">今日 24小时活跃时钟</span>
                            <span id="mob_24h_peak_badge" style="font-size:0.68rem;color:var(--accent);font-weight:600;">峰值 --:00</span>
                        </div>
                        <div id="mob_today_heatmap_container" style="margin-top:10px;"></div>
                        <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.68rem;color:var(--text-2);margin-top:6px;padding:0 2px;">
                            <span>00:00</span>
                            <span>06:00</span>
                            <span>12:00</span>
                            <span>18:00</span>
                            <span>23:00</span>
                        </div>
                    </div>

                    <!-- 5. Today's Model Treemap (今日模型分布 Treemap) -->
                    <div class="mob-hero-card" style="margin-bottom:0;">
                        <div class="mob-card-label">
                            <span data-i18n="mob_model_treemap_title">今日模型分布占比 (Treemap)</span>
                            <span class="card-tag" style="background:hsla(270,75%,68%,0.2);color:var(--purple);">Models</span>
                        </div>
                        <!-- Treemap 容器 (无模型文字，仅纯粹色块或极简百分比) -->
                        <div id="mob_model_treemap_container" style="height:80px;width:100%;margin-top:10px;display:flex;gap:4px;border-radius:var(--radius-md);overflow:hidden;background:var(--bg-1);padding:4px;border:1px solid var(--bg-3);"></div>
                        <!-- 独立的图例说明 -->
                        <div id="mob_model_treemap_legend" style="margin-top:10px;display:flex;flex-direction:column;gap:6px;"></div>
                    </div>
                </div>

                <!-- ── TAB 2: LOAD PULSE & CONCURRENCY ── -->
                <div id="mob_tab_load" class="mob-tab-content" style="display:none;">
                    <!-- Active 5h Load Card -->
                    <div class="mob-hero-card">
                        <div class="mob-card-label">
                            <span data-i18n="mob_5h_load_title">当前 5小时滑动负载</span>
                            <span class="card-tag" style="background:hsla(32,95%,60%,0.2);color:var(--orange);">Active 5-Hour</span>
                        </div>
                        <div class="mob-hero-num text-orange" id="mob_5h_tok">0</div>
                        <div class="mob-hero-sub"><span data-i18n="est_cost_lbl">估算成本</span> <strong id="mob_5h_cost" style="color:var(--text-0);">$0.0000</strong> · <span id="mob_5h_turns">0</span> <span data-i18n="turn_unit">轮</span></div>

                        <div style="background:var(--bg-1);border:1px solid var(--bg-3);border-radius:var(--radius-md);padding:10px;margin-top:10px;">
                            <div style="display:flex;justify-content:space-between;font-size:0.72rem;margin-bottom:4px;">
                                <span style="color:var(--text-2);" data-i18n="mob_hist_peak_bench">历史单次 5h 峰值参考</span>
                                <strong id="mob_5h_peak_val" style="color:var(--text-1);">0 Tokens</strong>
                            </div>
                            <div style="font-size:0.72rem;color:var(--text-2);display:flex;justify-content:space-between;">
                                <span><span data-i18n="mob_load_intensity">当前负载强度</span>: <strong id="mob_5h_peak_pct" style="color:var(--accent);">0%</strong></span>
                                <span id="mob_5h_peak_time" style="color:var(--text-2);font-size:0.68rem;">08/14 14:00~19:00</span>
                            </div>
                        </div>
                    </div>

                    <!-- Concurrency & Speed -->
                    <div class="mob-2col-grid">
                        <div class="mob-sub-card">
                            <div class="mob-card-label" data-i18n="concurrent_agents_lbl">最高并发 Agent</div>
                            <div class="mob-sub-num text-teal" id="mob_peak_agents">1 🤖</div>
                            <div class="mob-sub-footnote" data-i18n="concurrent_agents_sub">多代理并行协同</div>
                        </div>
                        <div class="mob-sub-card">
                            <div class="mob-card-label" data-i18n="tps_peak_lbl">峰值爆发生成速度</div>
                            <div class="mob-sub-num text-orange" id="mob_peak_tps">0 <span style="font-size:0.5em;font-weight:400;">tok/s</span></div>
                            <div class="mob-sub-footnote">TPU Speculative Decoding</div>
                        </div>
                    </div>

                    <!-- Roles Share -->
                    <div class="mob-hero-card" style="margin-bottom:0;">
                        <div class="mob-card-label" data-i18n="mob_role_share_title">今日代理角色协作占比</div>
                        <div id="mob_role_share_container" style="margin-top:6px;"></div>
                    </div>
                </div>

                <!-- ── TAB 3: TRENDS & REASONING STRUCTURE ── -->
                <div id="mob_tab_trend" class="mob-tab-content" style="display:none;">
                    <!-- Weekly Velocity -->
                    <div class="mob-hero-card">
                        <div class="mob-card-label">
                            <span data-i18n="mob_week_velocity_title">本自然周宏观推进</span>
                            <span class="card-tag" style="background:hsla(270,75%,68%,0.2);color:var(--purple);">This Week</span>
                        </div>
                        <div class="mob-hero-num text-purple" id="mob_week_total">0</div>
                        <div class="mob-hero-sub"><span data-i18n="est_cost_lbl">估算成本</span> <strong id="mob_week_cost" style="color:var(--accent);">$0.0000</strong> · 7d: <span id="mob_7d_total">0</span></div>

                        <div style="display:flex;justify-content:space-between;font-size:0.75rem;margin-top:10px;padding-top:8px;border-top:1px solid var(--bg-3);">
                            <span style="color:var(--text-2);" data-i18n="mob_wow_growth">周环比增长 (vs 上周)</span>
                            <strong id="mob_wow_val" style="color:var(--accent);">+0.0%</strong>
                        </div>
                    </div>

                    <!-- 7-Day Bar Chart -->
                    <div class="mob-hero-card">
                        <div class="mob-card-label" data-i18n="mob_7d_trend_title">7天每日推进流 (Daily Trend)</div>
                        <div style="height:130px;position:relative;margin-top:8px;">
                            <canvas id="mob_chart_week_days"></canvas>
                        </div>
                    </div>

                    <!-- Thinking vs Response Breakdown -->
                    <div class="mob-hero-card">
                        <div class="mob-card-label">
                            <span data-i18n="mob_thinking_ratio_title">输出构成: 思维链 vs 响应代码</span>
                            <span id="mob_think_multiplier" style="font-weight:700;color:var(--purple);">0.0x 思考深度</span>
                        </div>
                        <div class="mob-ratio-bar" style="height:10px;">
                            <div id="mob_bar_think" class="mob-bar-thinking" style="width:65%;"></div>
                            <div id="mob_bar_resp" class="mob-bar-output" style="width:35%;"></div>
                        </div>
                        <div style="display:flex;justify-content:space-between;font-size:0.75rem;">
                            <span style="color:var(--purple);"><strong id="mob_think_tot">0</strong> <span data-i18n="thinking_cot">思维链思考</span> (<span id="mob_think_pct">0%</span>)</span>
                            <span style="color:var(--orange);"><strong id="mob_resp_tot">0</strong> <span data-i18n="resp_content">响应代码</span></span>
                        </div>
                    </div>

                    <!-- Model Fleet Allocation -->
                    <div class="mob-hero-card" style="margin-bottom:0;">
                        <div class="mob-card-label" data-i18n="mob_models_title">模型舰队分配 (Model Allocation)</div>
                        <div id="mob_models_container" style="margin-top:6px;"></div>
                    </div>
                </div>
            </div>

            <!-- Mobile Bottom Nav -->
            <div class="mob-bottom-nav">
                <button class="mob-nav-item active" id="mob_nav_today" onclick="setMobileTab('today')">
                    <span class="mob-nav-icon">⚡</span>
                    <span data-i18n="mob_nav_today_lbl">今日脉搏</span>
                </button>
                <button class="mob-nav-item" id="mob_nav_load" onclick="setMobileTab('load')">
                    <span class="mob-nav-icon">⏱️</span>
                    <span data-i18n="mob_nav_load_lbl">负载时律</span>
                </button>
                <button class="mob-nav-item" id="mob_nav_trend" onclick="setMobileTab('trend')">
                    <span class="mob-nav-icon">📈</span>
                    <span data-i18n="mob_nav_trend_lbl">趋势结构</span>
                </button>
            </div>
            <div class="iphone-home-indicator"></div>
        </div>
    </div>
</div>

<div class="footer">
    Antigravity CLI Token &amp; Cost Audit Telemetry &nbsp;·&nbsp; Data Source: <code>~/.gemini/antigravity-cli/conversations/*.db</code> &nbsp;·&nbsp; Exported to <code id="footer_export_path">{output_path}</code>
</div>

<!-- ════════════════════════ Chart.js & Frontend Reactive Engine ════════════════════════ -->
<script>
const RAW_DATA = {json.dumps(client_dataset)};

const I18N_DICT = {{
    zh: {{
        app_title: "⚡ Antigravity CLI — Token 消耗与成本审计驾驶舱",
        top_subtitle_prefix: "生成时间: {generated_at_str} · 覆盖 ",
        top_subtitle_mid: " 个多代理会话 · ",
        top_subtitle_suffix: " 轮 LLM 调用 · 官方 Gemini 3.7 Flash 费率审计",
        zone_a_title: "🚀 核心驾驶舱 Executive Cockpit",
        zone_quota_title: "⏳ 配额周期与速率限制监控 (5小时滑动配额 vs 周度限额)",
        zone_b_title: "📊 多视角趋势与分布分析 Multi-Perspective Analytics",
        zone_c_title: "📋 多维透视、对比与明细 Pivot Tables & Comparisons",
        tps_qpm_title: "⚡ 速率与并发吞吐分析 (集群全量 vs 单Agent平均) Throughput & Concurrency",
        btn_compact_mode: "4位紧凑单位 (12.34M)",
        btn_full_mode: "完整数字模式 (12,345,678)",
        banner_tps_notice: "<strong>速率说明</strong>: Gemini 3.7 Flash 在 Google TPU v5e/v5p 集群上运行，长代码生成阶段通过<strong>推测解码 (Speculative Decoding / Medusa Draft)</strong> 单 Agent 瞬时物理吞吐可达 600~840+ tok/s，并非统计错误。",
        kpi_tot_tok: "全局总消耗",
        kpi_tot_cst: "等效商业成本",
        kpi_5h_tok: "当前 5小时配额消耗",
        kpi_week_tok: "本周消耗 (自然周)",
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
        card_5h_quota_title: "⚡ 当前 5小时滑动配额窗口 (Active 5-Hour)",
        card_week_quota_title: "📅 周度限额监控 (Weekly Window)",
        est_cost_lbl: "估算成本",
        uncached_in: "未缓存输入",
        cached_in: "命中缓存输入",
        cache_hit_rate: "缓存命中率",
        tot_output: "总输出 Tokens",
        thinking_cot: "思维链思考",
        resp_content: "实际回复内容",
        peak_5h_lbl: "历史 5h 峰值记录",
        peak_5h_time_lbl: "峰值发生时段",
        rolling_7d_lbl: "滑动 7 天消耗",
        last_week_lbl: "上自然周消耗",
        daily_avg_week: "本周日均消耗",
        weekly_cost_7d: "滑动 7 天成本",
        chart_5h_trend_title: "📊 5小时时序切片周期消耗走势 (5-Hour Cycle Chronological Stacked Trend)",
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
        tps_peak_sub: "单次调用最快 Token 爆发速率 (Gemini 3.7 Flash)",
        qpm_fleet_peak_lbl: "集群最高并发请求 (Peak Fleet QPM)",
        qpm_agent_peak_lbl: "单Agent最高",
        qpm_fleet_avg_lbl: "均值",
        concurrent_agents_lbl: "最高并发子代理数 (Peak Concurrent Agents)",
        concurrent_agents_sub: "多代理小队 (Dev/QA/PM) 同步并发执行峰值",
        tbl_period_title: "🔄 时段环比对比表 (Period Comparison)",
        tbl_model_title: "🤖 按模型细分统计 (Model Breakdown)",
        tbl_roles_title: "🎭 Agent 角色透视表 (Agent Role Pivot)",
        tbl_top_convs_title: "🏆 Top 20 会话消耗排行 (Top 20 Conversations)",
        details_hourly_summary: "⏱️ 点击展开最近 7 天逐小时完整明细表",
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
        th_workspace: "工作区",
        th_conv_count: "会话数",
        th_avg_cost: "平均单轮成本",
        th_conv_id: "会话 ID",
        th_role_name: "Agent 角色全称",
        th_hour: "时段",
        new_badge: "▲ 新增",
        p_5h_rolling: "当前 5小时滑动窗口 (Rolling 5h)",
        p_today: "今日 Today",
        p_yesterday: "昨日 Yesterday",
        p_week: "本周 (自然周) This Week",
        p_last_week: "上周 Last Week",
        p_7d_rolling: "过去 7天滑动窗口 (Rolling 7d)",
        p_month: "本月 This Month",
        p_last_month: "上月 Last Month",
        method_title: "📖 数据存储位置与统计方法 (Data Storage & Methodology)",
        m_sec1_title: "1. 数据源物理存储位置",
        m_sec1_t1: "会话与 Token 遥测",
        m_sec1_t2: "Token 核心表",
        m_sec1_t3: "Agent 身份与工作区",
        m_sec1_t4: "文本轨迹日志",
        m_sec2_title: "2. Protobuf 字段解析规则",
        m_sec3_title: "3. 计费模型、配额周期与速率定义",
        btn_view_pc: "桌面端",
        btn_view_mobile: "手机端",
        mob_today_vol_lbl: "今日消耗总量",
        mob_today_cost_lbl: "今日实际成本",
        mob_cache_save_desc: "上下文缓存节省 75%",
        mob_cache_hit_title: "缓存命中率",
        mob_cache_read_lbl: "缓存读取",
        mob_cache_create_lbl: "缓存创建",
        mob_cache_miss_lbl: "未命中",
        mob_turns_req_lbl: "请求",
        mob_prompt_lbl: "输入",
        mob_output_lbl: "输出",
        mob_top_workspaces_title: "今日活跃工作目录 Top 3",
        mob_24h_rhythm_title: "今日 24小时活跃时钟",
        mob_model_treemap_title: "今日模型分布占比 (Treemap)",
        mob_role_share_title: "今日代理角色协作占比",
        mob_5h_load_title: "当前 5小时滑动负载",
        mob_hist_peak_bench: "历史单次 5h 峰值参考",
        mob_load_intensity: "当前负载强度",
        mob_week_velocity_title: "本自然周宏观推进",
        mob_wow_growth: "周环比增长 (vs 上周)",
        mob_7d_trend_title: "7天每日推进流 (Daily Trend)",
        mob_thinking_ratio_title: "输出构成: 思维链 vs 响应代码",
        mob_models_title: "模型舰队分配 (Model Allocation)",
        mob_nav_today_lbl: "今日日报",
        mob_nav_load_lbl: "负载时律",
        mob_nav_trend_lbl: "趋势结构"
    }},
    en: {{
        app_title: "⚡ Antigravity CLI — Token & Cost Audit Dashboard",
        top_subtitle_prefix: "Generated: {generated_at_str} · Covering ",
        top_subtitle_mid: " Multi-Agent Sessions · ",
        top_subtitle_suffix: " LLM Turns · Official Gemini 3.7 Flash API Audit",
        zone_a_title: "🚀 Executive Cockpit",
        zone_quota_title: "⏳ Quota Cycle & Rate Limit Monitor (5-Hour Rolling vs Weekly Limits)",
        zone_b_title: "📊 Multi-Perspective Analytics",
        zone_c_title: "📋 Pivot Tables & Comparisons",
        tps_qpm_title: "⚡ Throughput & Concurrency (Fleet Total vs Per-Agent Avg)",
        btn_compact_mode: "4-Digit Compact (12.34M)",
        btn_full_mode: "Full Numbers (12,345,678)",
        banner_tps_notice: "<strong>Throughput Note</strong>: Gemini 3.7 Flash runs on Google TPU v5e/v5p clusters. When streaming large code outputs, <strong>Speculative Decoding (Medusa Draft)</strong> achieves 600~840+ tok/s physical throughput per agent.",
        kpi_tot_tok: "Total Tokens",
        kpi_tot_cst: "Total Estimated Cost",
        kpi_5h_tok: "Active 5-Hour Quota",
        kpi_week_tok: "This Week (Calendar)",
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
        card_5h_quota_title: "⚡ Active 5-Hour Quota Window",
        card_week_quota_title: "📅 Weekly Quota Monitor",
        est_cost_lbl: "Estimated Cost",
        uncached_in: "Uncached Input",
        cached_in: "Cached Input",
        cache_hit_rate: "Cache Hit Rate",
        tot_output: "Total Output Tokens",
        thinking_cot: "Thinking (CoT)",
        resp_content: "Response Content",
        peak_5h_lbl: "Historical 5h Peak",
        peak_5h_time_lbl: "Peak Time Range",
        rolling_7d_lbl: "Rolling 7-Day Window",
        last_week_lbl: "Previous Week",
        daily_avg_week: "Weekly Daily Avg",
        weekly_cost_7d: "Rolling 7-Day Cost",
        chart_5h_trend_title: "📊 5-Hour Cycle Chronological Stacked Trend",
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
        tps_peak_sub: "Maximum burst generation speed (Gemini 3.7 Flash)",
        qpm_fleet_peak_lbl: "Peak Fleet Requests (Peak Fleet QPM)",
        qpm_agent_peak_lbl: "Peak Agent",
        qpm_fleet_avg_lbl: "Mean",
        concurrent_agents_lbl: "Peak Concurrent Subagents",
        concurrent_agents_sub: "Maximum simultaneous agent squad members running",
        tbl_period_title: "🔄 Period Comparison Matrix",
        tbl_model_title: "🤖 Model Breakdown Matrix",
        tbl_roles_title: "🎭 Agent Role Pivot Matrix",
        tbl_top_convs_title: "🏆 Top 20 Conversations",
        details_hourly_summary: "⏱️ Click to expand last 7 days hourly details",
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
        th_workspace: "Workspace",
        th_conv_count: "Sessions",
        th_avg_cost: "Avg Cost / Turn",
        th_conv_id: "Session ID",
        th_role_name: "Agent Full Role",
        th_hour: "Hour Slot",
        new_badge: "▲ New",
        p_5h_rolling: "Active 5-Hour Window (Rolling 5h)",
        p_today: "Today",
        p_yesterday: "Yesterday",
        p_week: "This Week (Calendar)",
        p_last_week: "Last Week",
        p_7d_rolling: "Rolling 7-Day Window",
        p_month: "This Month",
        p_last_month: "Last Month",
        method_title: "📖 Data Storage & Methodology",
        m_sec1_title: "1. Physical Storage Locations",
        m_sec1_t1: "Session & Token Telemetry",
        m_sec1_t2: "Token Core Table",
        m_sec1_t3: "Agent Identity & Workspace",
        m_sec1_t4: "Transcript Logs",
        m_sec2_title: "2. Protobuf Field Parsing Rules",
        m_sec3_title: "3. Pricing Model, Quota Cycles & Rate Metrics",
        btn_view_pc: "Desktop",
        btn_view_mobile: "Mobile",
        mob_today_vol_lbl: "Today's Volume",
        mob_today_cost_lbl: "Today's Cost",
        mob_cache_save_desc: "Context caching 75% savings",
        mob_cache_hit_title: "Cache Hit Rate",
        mob_cache_read_lbl: "Cache Read",
        mob_cache_create_lbl: "Cache Create",
        mob_cache_miss_lbl: "Miss",
        mob_turns_req_lbl: "Reqs",
        mob_prompt_lbl: "Prompt",
        mob_output_lbl: "Output",
        mob_top_workspaces_title: "Today's Top 3 Workspaces",
        mob_24h_rhythm_title: "Today's 24-Hour Activity Rhythm",
        mob_model_treemap_title: "Today's Model Allocation (Treemap)",
        mob_role_share_title: "Today's Agent Role Share",
        mob_5h_load_title: "Active 5-Hour Load",
        mob_hist_peak_bench: "Historical 5h Peak Benchmark",
        mob_load_intensity: "Current Load Intensity",
        mob_week_velocity_title: "This Week Macro Velocity",
        mob_wow_growth: "Week-over-Week Growth",
        mob_7d_trend_title: "7-Day Daily Trend",
        mob_thinking_ratio_title: "Output Split: Thinking vs Response",
        mob_models_title: "Model Fleet Allocation",
        mob_nav_today_lbl: "Daily Report",
        mob_nav_load_lbl: "Load",
        mob_nav_trend_lbl: "Trend"
    }}
}};

let currentLang = 'zh';
let isCompactNum = true;
let currentFilter = 'all';
let currentViewMode = 'pc';
let currentMobileTab = 'today';
let chartInstances = {{}};

let currentTz = (RAW_DATA && RAW_DATA.default_timezone) || 'auto';
try {{
    const savedTz = localStorage.getItem('agy_timezone');
    if (savedTz) currentTz = savedTz;
}} catch(e) {{}}

let selectedDateStr = null;

function setTimezone(tz) {{
    currentTz = tz;
    try {{ localStorage.setItem('agy_timezone', tz); }} catch(e) {{}}
    const selGlobal = document.getElementById('tz_select_global');
    if (selGlobal) selGlobal.value = tz;
    
    selectedDateStr = null;
    renderDashboard();
}}

function getTzDateParts(epochSec, tz) {{
    const date = new Date(epochSec * 1000);
    if (!tz || tz === 'auto') {{
        const y = date.getFullYear();
        const m = date.getMonth();
        const d = date.getDate();
        const hr = date.getHours();
        const min = date.getMinutes();
        const sec = date.getSeconds();
        const dow = (date.getDay() + 6) % 7;
        const dateStr = `${{y}}-${{String(m + 1).padStart(2, '0')}}-${{String(d).padStart(2, '0')}}`;
        return {{ year: y, month: m, day: d, hours: hr, minutes: min, seconds: sec, dayOfWeek: dow, dateStr }};
    }}
    try {{
        const formatter = new Intl.DateTimeFormat('en-US', {{
            timeZone: tz,
            year: 'numeric', month: 'numeric', day: 'numeric',
            hour: 'numeric', minute: 'numeric', second: 'numeric',
            hour12: false
        }});
        const parts = formatter.formatToParts(date);
        const map = {{}};
        for (const p of parts) map[p.type] = p.value;
        const y = parseInt(map.year, 10);
        const m = parseInt(map.month, 10) - 1;
        const d = parseInt(map.day, 10);
        const hr = parseInt(map.hour, 10) % 24;
        const min = parseInt(map.minute, 10);
        const sec = parseInt(map.second, 10);
        const tzDate = new Date(Date.UTC(y, m, d));
        const dow = (tzDate.getUTCDay() + 6) % 7;
        const dateStr = `${{y}}-${{String(m + 1).padStart(2, '0')}}-${{String(d).padStart(2, '0')}}`;
        return {{ year: y, month: m, day: d, hours: hr, minutes: min, seconds: sec, dayOfWeek: dow, dateStr }};
    }} catch(e) {{
        const y = date.getFullYear();
        const m = date.getMonth();
        const d = date.getDate();
        const hr = date.getHours();
        const min = date.getMinutes();
        const sec = date.getSeconds();
        const dow = (date.getDay() + 6) % 7;
        const dateStr = `${{y}}-${{String(m + 1).padStart(2, '0')}}-${{String(d).padStart(2, '0')}}`;
        return {{ year: y, month: m, day: d, hours: hr, minutes: min, seconds: sec, dayOfWeek: dow, dateStr }};
    }}
}}

function onDateSelected(dateVal) {{
    if (!dateVal) return;
    const nowSec = Date.now() / 1000;
    const todayParts = getTzDateParts(nowSec, currentTz);
    if (dateVal > todayParts.dateStr) {{
        dateVal = todayParts.dateStr;
    }}
    selectedDateStr = dateVal;
    renderDashboard();
}}

function changeReportDate(deltaDays) {{
    const nowSec = Date.now() / 1000;
    const todayParts = getTzDateParts(nowSec, currentTz);
    const curDateStr = selectedDateStr || todayParts.dateStr;
    if (deltaDays > 0 && curDateStr >= todayParts.dateStr) {{
        return; // 已经是今天，不允许往后翻
    }}
    const [y, m, d] = curDateStr.split('-').map(Number);
    const targetDate = new Date(Date.UTC(y, m - 1, d + deltaDays));
    let targetDateStr = `${{targetDate.getUTCFullYear()}}-${{String(targetDate.getUTCMonth() + 1).padStart(2, '0')}}-${{String(targetDate.getUTCDate()).padStart(2, '0')}}`;
    if (targetDateStr > todayParts.dateStr) {{
        targetDateStr = todayParts.dateStr;
    }}
    selectedDateStr = targetDateStr;
    renderDashboard();
}}

function resetReportDateToToday() {{
    selectedDateStr = null;
    renderDashboard();
}}

async function exportMobilePng(scale = 2) {{
    if (typeof html2canvas === 'undefined') {{
        alert(currentLang === 'zh' ? '截图组件加载中，请稍后再试...' : 'Screenshot engine loading, please try again...');
        return;
    }}
    const frame = document.querySelector('.iphone-frame');
    const scrollArea = document.getElementById('mob_scroll_area');
    if (!scrollArea || !frame) return;

    const btns = document.querySelectorAll('.btn-export');
    btns.forEach(b => {{
        if (b.innerText.trim() === `${{scale}}x`) b.classList.add('active');
        else b.classList.remove('active');
    }});

    const activeBtn = Array.from(btns).find(b => b.innerText.trim() === `${{scale}}x`);
    const origText = activeBtn ? activeBtn.innerText : '';
    if (activeBtn) activeBtn.innerText = '⏳';

    // 暂存原始样式
    const origFrameHeight = frame.style.height;
    const origFrameOverflow = frame.style.overflow;
    const origScrollHeight = scrollArea.style.height;
    const origScrollOverflow = scrollArea.style.overflow;
    const origScrollPadding = scrollArea.style.paddingBottom;

    try {{
        // 1. 临时原地展开为全高度长图容器（保留所有图表Canvas与原生样式）
        frame.style.height = 'auto';
        frame.style.overflow = 'visible';
        scrollArea.style.height = 'auto';
        scrollArea.style.overflow = 'visible';
        scrollArea.style.paddingBottom = '32px';

        const canvas = await html2canvas(scrollArea, {{
            scale: scale,
            useCORS: true,
            allowTaint: true,
            backgroundColor: '#0c1017',
            logging: false,
            windowWidth: 393
        }});

        const imgData = canvas.toDataURL('image/png');
        const link = document.createElement('a');
        const nowSec = Date.now() / 1000;
        const dStr = selectedDateStr || (getTzDateParts(nowSec, currentTz).dateStr);
        link.download = `agy-daily-report-${{dStr}}-@${{scale}}x.png`;
        link.href = imgData;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
    }} catch (err) {{
        console.error('Export PNG failed:', err);
        alert((currentLang === 'zh' ? '导出长图失败: ' : 'Export failed: ') + (err && err.message ? err.message : ''));
    }} finally {{
        // 2. 无论成功与否，立即恢复原有 iPhone 模拟器视口高度
        frame.style.height = origFrameHeight;
        frame.style.overflow = origFrameOverflow;
        scrollArea.style.height = origScrollHeight;
        scrollArea.style.overflow = origScrollOverflow;
        scrollArea.style.paddingBottom = origScrollPadding;
        if (activeBtn) activeBtn.innerText = origText;
    }}
}}

function setViewMode(mode) {{
    currentViewMode = mode;
    const btnPc = document.getElementById('btn_view_pc');
    const btnMob = document.getElementById('btn_view_mobile');
    if (btnPc) btnPc.classList.toggle('active', mode === 'pc');
    if (btnMob) btnMob.classList.toggle('active', mode === 'mobile');
    
    const vPc = document.getElementById('view_desktop_container');
    const vMob = document.getElementById('view_mobile_container');
    if (vPc) vPc.style.display = mode === 'pc' ? 'block' : 'none';
    if (vMob) vMob.style.display = mode === 'mobile' ? 'block' : 'none';

    if (mode === 'mobile') {{
        setTimeout(() => {{
            if (chartInstances['mob_chart_today_hours']) chartInstances['mob_chart_today_hours'].resize();
            if (chartInstances['mob_chart_week_days']) chartInstances['mob_chart_week_days'].resize();
        }}, 60);
    }}
    try {{ localStorage.setItem('agy_view_mode', mode); }} catch(e) {{}}
}}

function setMobileTab(tab) {{
    currentMobileTab = tab;
    ['today', 'load', 'trend'].forEach(t => {{
        const contentEl = document.getElementById(`mob_tab_${{t}}`);
        const navEl = document.getElementById(`mob_nav_${{t}}`);
        if (contentEl) contentEl.style.display = (t === tab) ? 'block' : 'none';
        if (navEl) navEl.classList.toggle('active', t === tab);
    }});
    setTimeout(() => {{
        if (tab === 'load' && chartInstances['mob_chart_today_hours']) chartInstances['mob_chart_today_hours'].resize();
        if (tab === 'trend' && chartInstances['mob_chart_week_days']) chartInstances['mob_chart_week_days'].resize();
    }}, 60);
}}

// ── 4-Digit Compact Formatting Algorithm ──
function format4DigitCompact(n) {{
    if (n === null || n === undefined || isNaN(n) || n === 0) return "0";
    const absN = Math.abs(n);
    const sign = n < 0 ? "-" : "";
    if (absN < 1000) return `${{sign}}${{absN.toLocaleString()}}`;
    const units = [
        {{ u: "T", v: 1e12 }},
        {{ u: "B", v: 1e9 }},
        {{ u: "M", v: 1e6 }},
        {{ u: "K", v: 1e3 }}
    ];
    for (const {{ u, v }} of units) {{
        if (absN >= v) {{
            const val = absN / v;
            let s;
            if (val >= 100) {{
                s = val.toFixed(1);
            }} else if (val >= 10) {{
                s = val.toFixed(2);
            }} else {{
                s = val.toFixed(3);
            }}
            if (s.includes(".")) {{
                s = s.replace(/\\.?0+$/, "");
            }}
            return `${{sign}}${{s}}${{u}}`;
        }}
    }}
    return `${{sign}}${{absN}}`;
}}

function formatCostHtml(actual, original, cached, compact=false) {{
    if (cached > 0 && (original - actual) > 0.0001) {{
        const savings = original - actual;
        const sav_pct = original > 0 ? (savings / original * 100) : 0;
        if (compact) {{
            return `<span class='cost-orig'>$${{original.toFixed(4)}}</span> <strong class='cost-actual'>$${{actual.toFixed(4)}}</strong> <span class='cost-save'>(-${{sav_pct.toFixed(0)}}%)</span>`;
        }}
        const saveLbl = I18N_DICT[currentLang].save_lbl || "省";
        return `<span class='cost-orig'>$${{original.toFixed(4)}}</span> <strong class='cost-actual'>$${{actual.toFixed(4)}}</strong> <span class='cost-save'>▼ -$${{savings.toFixed(4)}} (${{sav_pct.toFixed(0)}}%)</span>`;
    }}
    return `<strong class='cost-actual'>$${{actual.toFixed(4)}}</strong>`;
}}

function getHeatStyle(val, max_v) {{
    if (val === 0) return "background:hsl(220,15%,12%);color:hsl(220,10%,35%);";
    const ratio = max_v > 0 ? (Math.log1p(val) / Math.log1p(max_v)) : 0;
    let h, s, l;
    if (ratio < 0.2) {{
        h = 210; s = 60; l = Math.round(20 + ratio * 80);
    }} else if (ratio < 0.4) {{
        const r2 = (ratio - 0.2) / 0.2;
        h = Math.round(210 - r2 * 60); s = 65; l = Math.round(36 + r2 * 10);
    }} else if (ratio < 0.6) {{
        const r2 = (ratio - 0.4) / 0.2;
        h = Math.round(150 - r2 * 90); s = 70; l = Math.round(40 + r2 * 8);
    }} else if (ratio < 0.8) {{
        const r2 = (ratio - 0.6) / 0.2;
        h = Math.round(60 - r2 * 30); s = 80; l = Math.round(45 + r2 * 5);
    }} else {{
        const r2 = (ratio - 0.8) / 0.2;
        h = Math.round(30 - r2 * 30); s = Math.round(85 + r2 * 10); l = Math.round(45 - r2 * 10);
    }}
    const text_color = l < 42 ? "hsl(0,0%,95%)" : "hsl(0,0%,10%)";
    return `background:hsl(${{h}},${{s}}%,${{l}}%);color:${{text_color}};`;
}}

// ── Chart.js Global Setup ──
Chart.defaults.color = 'hsl(220,8%,60%)';
Chart.defaults.borderColor = 'hsl(220,12%,18%)';
Chart.defaults.font.family = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif";
Chart.defaults.font.size = 11;

function destroyChart(id) {{
    if (chartInstances[id]) {{
        chartInstances[id].destroy();
        delete chartInstances[id];
    }}
}}

// ── Core Reactive Engine: Recomputes and Re-renders the Entire Dashboard ──
function renderDashboard() {{
    const t = I18N_DICT[currentLang];
    
    // 1. Filter raw steps and conversations based on currentFilter
    let filteredSteps = RAW_DATA.steps;
    let filteredConvs = Object.values(RAW_DATA.conversations);

    if (currentFilter.startsWith("acc:")) {{
        const targetAcc = currentFilter.replace("acc:", "");
        filteredSteps = filteredSteps.filter(s => s.account === targetAcc);
        filteredConvs = filteredConvs.filter(c => c.account === targetAcc);
    }} else if (currentFilter.startsWith("ws:")) {{
        const targetWs = currentFilter.replace("ws:", "");
        filteredSteps = filteredSteps.filter(s => s.workspace === targetWs);
        filteredConvs = filteredConvs.filter(c => c.workspace === targetWs);
    }}

    // 2. Perform Client-Side Aggregations with Timezone & Date Selection
    const nowSec = Date.now() / 1000;
    const nowTz = getTzDateParts(nowSec, currentTz);
    const todayTzStr = nowTz.dateStr;
    const activeDateStr = selectedDateStr || todayTzStr;
    const isViewingToday = (activeDateStr === todayTzStr);

    const [ay, am, ad] = activeDateStr.split('-').map(Number);
    const prevDateObj = new Date(Date.UTC(ay, am - 1, ad - 1));
    const prevDateStr = `${{prevDateObj.getUTCFullYear()}}-${{String(prevDateObj.getUTCMonth() + 1).padStart(2, '0')}}-${{String(prevDateObj.getUTCDate()).padStart(2, '0')}}`;

    const elDateText = document.getElementById('mob_date_display_text');
    const elDateInput = document.getElementById('mob_date_input');
    const elBtnPrev = document.getElementById('mob_date_prev_btn');
    const elBtnNext = document.getElementById('mob_date_next_btn');
    const elExtTodayBtn = document.getElementById('mob_ext_today_btn');
    const elLiveBadge = document.getElementById('mob_live_badge');

    if (elDateText) elDateText.innerText = activeDateStr;
    if (elDateInput) {{
        elDateInput.value = activeDateStr;
        elDateInput.max = todayTzStr;
    }}
    
    // 如果已经达到或超过今天，禁用后一天 ▶ 按钮
    if (elBtnNext) {{
        const isAtOrAfterToday = (activeDateStr >= todayTzStr);
        elBtnNext.disabled = isAtOrAfterToday;
        elBtnNext.style.opacity = isAtOrAfterToday ? '0.25' : '1';
        elBtnNext.style.cursor = isAtOrAfterToday ? 'not-allowed' : 'pointer';
    }}

    // 外置「返回今日」快捷按钮
    if (elExtTodayBtn) {{
        elExtTodayBtn.style.display = isViewingToday ? 'none' : 'inline-flex';
    }}

    // 状态徽章三态精准判断 (LIVE / HISTORY / 未来)
    if (elLiveBadge) {{
        if (activeDateStr === todayTzStr) {{
            elLiveBadge.innerText = 'LIVE';
            elLiveBadge.style.background = 'var(--accent)';
            elLiveBadge.style.color = 'hsl(220,18%,10%)';
            elLiveBadge.style.border = 'none';
        }} else if (activeDateStr < todayTzStr) {{
            elLiveBadge.innerText = 'HISTORY';
            elLiveBadge.style.background = 'hsla(270,75%,68%,0.15)';
            elLiveBadge.style.color = 'var(--purple)';
            elLiveBadge.style.border = '1px solid var(--purple)';
        }} else {{
            elLiveBadge.innerText = currentLang === 'zh' ? '未来' : 'FUTURE';
            elLiveBadge.style.background = 'hsla(220,12%,25%,0.5)';
            elLiveBadge.style.color = 'var(--text-2)';
            elLiveBadge.style.border = '1px solid var(--bg-3)';
        }}
    }}

    const selGlobal = document.getElementById('tz_select_global');
    const selMob = document.getElementById('mob_tz_select');
    if (selGlobal && selGlobal.value !== currentTz) selGlobal.value = currentTz;
    if (selMob && selMob.value !== currentTz) selMob.value = currentTz;

    const fiveHoursAgoSec = nowSec - 5 * 3600;
    const sevenDaysAgoSec = nowSec - 7 * 86400;

    const activeDateUtc = new Date(Date.UTC(ay, am - 1, ad));
    const activeDow = (activeDateUtc.getUTCDay() + 6) % 7; // 0=Mon..6=Sun
    const weekStartUtc = new Date(Date.UTC(ay, am - 1, ad - activeDow));
    const weekStartStr = `${{weekStartUtc.getUTCFullYear()}}-${{String(weekStartUtc.getUTCMonth() + 1).padStart(2, '0')}}-${{String(weekStartUtc.getUTCDate()).padStart(2, '0')}}`;
    const lastWeekStartUtc = new Date(Date.UTC(ay, am - 1, ad - activeDow - 7));
    const lastWeekStartStr = `${{lastWeekStartUtc.getUTCFullYear()}}-${{String(lastWeekStartUtc.getUTCMonth() + 1).padStart(2, '0')}}-${{String(lastWeekStartUtc.getUTCDate()).padStart(2, '0')}}`;
    const monthPrefix = `${{ay}}-${{String(am).padStart(2, '0')}}`;
    const lastMonthPrefix = am === 1 ? `${{ay - 1}}-12` : `${{ay}}-${{String(am - 1).padStart(2, '0')}}`;
    const daysInMonth = new Date(ay, am, 0).getDate();

    const heatmapDateStrs = [];
    for (let i = 6; i >= 0; i--) {{
        const dObj = new Date(Date.UTC(ay, am - 1, ad - i));
        heatmapDateStrs.push(`${{dObj.getUTCFullYear()}}-${{String(dObj.getUTCMonth() + 1).padStart(2, '0')}}-${{String(dObj.getUTCDate()).padStart(2, '0')}}`);
    }}

    const periods = {{
        all: {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0, total: 0 }},
        today: {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0, total: 0 }},
        yesterday: {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0, total: 0 }},
        rolling_5h: {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0, total: 0 }},
        week: {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0, total: 0 }},
        last_week: {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0, total: 0 }},
        rolling_7d: {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0, total: 0 }},
        month: {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0, total: 0 }},
        last_month: {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0, total: 0 }},
    }};

    const models = {{}};
    const rolePivot = {{}};
    const hourlyBuckets = {{}};
    const chartTodayHours = Array.from({{ length: 24 }}, () => ({{ u: 0, c: 0, o: 0, cst: 0 }}));
    const chartWeekDays = Array.from({{ length: 7 }}, () => ({{ u: 0, c: 0, o: 0, cst: 0 }}));
    const chartMonthDays = Array.from({{ length: daysInMonth + 1 }}, () => ({{ u: 0, c: 0, o: 0, cst: 0 }}));
    const heatmapGrid = Array.from({{ length: 7 }}, () => Array.from({{ length: 24 }}, () => ({{ total: 0, cost: 0, turns: 0, uncached: 0, cached: 0, output: 0 }})));
    const cacheTrendData = {{}};
    const quota5hBuckets = {{}};
    const minuteBuckets = {{}};
    const todayWorkspaces = {{}};
    const todayAgents = new Set();
    const todayModels = {{}};
    const todayMinutes = new Set();

    const MODEL_MAP = {{ 1298: "Gemini 3.7 Flash (High)", 1050: "Flash-Lite (Title/Summary)", 1299: "Gemini 3.7 Pro / Special" }};

    function addPeriod(pKey, u, c, o, thk, rsp, act_c, orig_c, sav_c) {{
        const p = periods[pKey];
        p.turns++;
        p.uncached += u;
        p.cached += c;
        p.output += o;
        p.thinking += thk;
        p.response += rsp;
        p.actual_cost += act_c;
        p.orig_cost += orig_c;
        p.savings += sav_c;
        p.total += (u + c + o);
    }}

    for (const s of filteredSteps) {{
        const u = s.uncached, c = s.cached, o = s.output, thk = s.thinking, rsp = s.response;
        const dur = s.duration;
        const act_c = u * RAW_DATA.prices.uncached + c * RAW_DATA.prices.cached + o * RAW_DATA.prices.output;
        const orig_c = (u + c) * RAW_DATA.prices.uncached + o * RAW_DATA.prices.output;
        const sav_c = orig_c - act_c;

        addPeriod("all", u, c, o, thk, rsp, act_c, orig_c, sav_c);

        if (s.ts >= fiveHoursAgoSec) addPeriod("rolling_5h", u, c, o, thk, rsp, act_c, orig_c, sav_c);
        if (s.ts >= sevenDaysAgoSec) addPeriod("rolling_7d", u, c, o, thk, rsp, act_c, orig_c, sav_c);

        const p = getTzDateParts(s.ts, currentTz);

        if (p.dateStr === activeDateStr) {{
            addPeriod("today", u, c, o, thk, rsp, act_c, orig_c, sav_c);
            chartTodayHours[p.hours].u += u;
            chartTodayHours[p.hours].c += c;
            chartTodayHours[p.hours].o += o;
            chartTodayHours[p.hours].cst += act_c;

            const ws = s.workspace || (s.conv_id && RAW_DATA.conversations[s.conv_id] && RAW_DATA.conversations[s.conv_id].workspace) || "Default Workspace";
            if (!todayWorkspaces[ws]) todayWorkspaces[ws] = {{ turns: 0, uncached: 0, cached: 0, output: 0, total: 0, actual_cost: 0 }};
            todayWorkspaces[ws].turns++;
            todayWorkspaces[ws].uncached += u;
            todayWorkspaces[ws].cached += c;
            todayWorkspaces[ws].output += o;
            todayWorkspaces[ws].total += (u + c + o);
            todayWorkspaces[ws].actual_cost += act_c;

            if (s.agent_id) todayAgents.add(s.agent_id);
            else if (s.role_name) todayAgents.add(s.role_name);
            else if (s.conv_id) todayAgents.add(s.conv_id);

            const mname = MODEL_MAP[s.model_id] || `Model_${{s.model_id}}`;
            if (!todayModels[mname]) todayModels[mname] = {{ turns: 0, uncached: 0, cached: 0, output: 0, total: 0, actual_cost: 0 }};
            todayModels[mname].turns++;
            todayModels[mname].uncached += u;
            todayModels[mname].cached += c;
            todayModels[mname].output += o;
            todayModels[mname].total += (u + c + o);
            todayModels[mname].actual_cost += act_c;

            if (s.ts > 0) todayMinutes.add(Math.floor(s.ts / 60));
        }} else if (p.dateStr === prevDateStr) {{
            addPeriod("yesterday", u, c, o, thk, rsp, act_c, orig_c, sav_c);
        }}

        if (p.dateStr >= weekStartStr && p.dateStr <= activeDateStr) {{
            addPeriod("week", u, c, o, thk, rsp, act_c, orig_c, sav_c);
            chartWeekDays[p.dayOfWeek].u += u;
            chartWeekDays[p.dayOfWeek].c += c;
            chartWeekDays[p.dayOfWeek].o += o;
            chartWeekDays[p.dayOfWeek].cst += act_c;
        }} else if (p.dateStr >= lastWeekStartStr && p.dateStr < weekStartStr) {{
            addPeriod("last_week", u, c, o, thk, rsp, act_c, orig_c, sav_c);
        }}

        if (p.dateStr.startsWith(monthPrefix)) {{
            addPeriod("month", u, c, o, thk, rsp, act_c, orig_c, sav_c);
            if (p.day <= daysInMonth) {{
                chartMonthDays[p.day].u += u;
                chartMonthDays[p.day].c += c;
                chartMonthDays[p.day].o += o;
                chartMonthDays[p.day].cst += act_c;
            }}
        }} else if (p.dateStr.startsWith(lastMonthPrefix)) {{
            addPeriod("last_month", u, c, o, thk, rsp, act_c, orig_c, sav_c);
        }}

        // 5-Hour Cycle Chronological Block
        if (s.ts > 0) {{
            const blockIdx = Math.floor(s.ts / 18000);
            const bParts = getTzDateParts(blockIdx * 18000, currentTz);
            const bLabel = `${{String(bParts.month+1).padStart(2,'0')}}/${{String(bParts.day).padStart(2,'0')}} ${{String(bParts.hours).padStart(2,'0')}}:${{String(bParts.minutes).padStart(2,'0')}}`;
            if (!quota5hBuckets[bLabel]) quota5hBuckets[bLabel] = {{ u: 0, c: 0, o: 0, cost: 0, turns: 0 }};
            quota5hBuckets[bLabel].u += u;
            quota5hBuckets[bLabel].c += c;
            quota5hBuckets[bLabel].o += o;
            quota5hBuckets[bLabel].cost += act_c;
            quota5hBuckets[bLabel].turns++;
        }}

        // Heatmap & Hourly
        const hmIdx = heatmapDateStrs.indexOf(p.dateStr);
        if (hmIdx >= 0) {{
            const cell = heatmapGrid[hmIdx][p.hours];
            cell.total += (u + c + o);
            cell.cost += act_c;
            cell.turns++;
            cell.uncached += u;
            cell.cached += c;
            cell.output += o;

            const hk = `${{p.dateStr}} ${{String(p.hours).padStart(2,'0')}}:00`;
            if (!cacheTrendData[hk]) cacheTrendData[hk] = {{ u: 0, c: 0, o: 0, tot: 0 }};
            cacheTrendData[hk].u += u;
            cacheTrendData[hk].c += c;
            cacheTrendData[hk].o += o;
            cacheTrendData[hk].tot += (u + c + o);

            if (!hourlyBuckets[hk]) hourlyBuckets[hk] = {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0 }};
            hourlyBuckets[hk].turns++;
            hourlyBuckets[hk].uncached += u;
            hourlyBuckets[hk].cached += c;
            hourlyBuckets[hk].output += o;
            hourlyBuckets[hk].thinking += thk;
            hourlyBuckets[hk].response += rsp;
        }}

        // Model breakdown
        const mname = MODEL_MAP[s.model_id] || `Model_${{s.model_id}}`;
        if (!models[mname]) models[mname] = {{ turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, actual_cost: 0, orig_cost: 0, savings: 0 }};
        const m = models[mname];
        m.turns++;
        m.uncached += u;
        m.cached += c;
        m.output += o;
        m.thinking += thk;
        m.response += rsp;
        m.actual_cost += act_c;
        m.orig_cost += orig_c;
        m.savings += sav_c;

        // Throughput & Concurrency
        if (s.ts > 0) {{
            const minKey = `${{p.dateStr}} ${{String(p.hours).padStart(2,'0')}}:${{String(p.minutes).padStart(2,'0')}}`;
            if (!minuteBuckets[minKey]) minuteBuckets[minKey] = {{ queries: 0, total_tokens: 0, output_tokens: 0, gen_dur: 0, active_convs: new Set(), step_tps_list: [] }};
            const mb = minuteBuckets[minKey];
            mb.queries++;
            mb.total_tokens += (u + c + o);
            mb.output_tokens += o;
            mb.gen_dur += dur;
            mb.active_convs.add(s.conv_id);
            if (dur > 0.08 && o > 5) {{
                mb.step_tps_list.push(o / dur);
            }}
        }}
    }}

    // Role Pivot
    for (const cv of filteredConvs) {{
        const cat = cv.cat || "Other Agents";
        if (!rolePivot[cat]) rolePivot[cat] = {{ convs: 0, turns: 0, uncached: 0, cached: 0, output: 0, thinking: 0, response: 0, total: 0, actual_cost: 0, orig_cost: 0, savings: 0 }};
        const rp = rolePivot[cat];
        rp.convs++;
        rp.turns += cv.turns;
        rp.uncached += cv.uncached;
        rp.cached += cv.cached;
        rp.output += cv.output;
        rp.thinking += cv.thinking;
        rp.response += cv.response;
        rp.total += cv.total;
        const act_c = cv.uncached * RAW_DATA.prices.uncached + cv.cached * RAW_DATA.prices.cached + cv.output * RAW_DATA.prices.output;
        const orig_c = (cv.uncached + cv.cached) * RAW_DATA.prices.uncached + cv.output * RAW_DATA.prices.output;
        rp.actual_cost += act_c;
        rp.orig_cost += orig_c;
        rp.savings += (orig_c - act_c);
    }}

    // Sliding 5-Hour Peak Quota Detection
    const sortedSteps = [...filteredSteps].filter(s => s.ts > 0).sort((a, b) => a.ts - b.ts);
    const peak5h = {{ tokens: 0, cost: 0, turns: 0, start_ts: 0, end_ts: 0 }};
    const winQueue = [];
    let winTok = 0, winCost = 0;

    for (const s of sortedSteps) {{
        const t_s = s.ts;
        const tot = s.uncached + s.cached + s.output;
        const act_c = s.uncached * RAW_DATA.prices.uncached + s.cached * RAW_DATA.prices.cached + s.output * RAW_DATA.prices.output;
        winQueue.push(s);
        winTok += tot;
        winCost += act_c;

        while (winQueue.length > 0 && (t_s - winQueue[0].ts) > 18000) {{
            const old = winQueue.shift();
            const oldTot = old.uncached + old.cached + old.output;
            const oldC = old.uncached * RAW_DATA.prices.uncached + old.cached * RAW_DATA.prices.cached + old.output * RAW_DATA.prices.output;
            winTok -= oldTot;
            winCost -= oldC;
        }}

        if (winTok > peak5h.tokens) {{
            peak5h.tokens = winTok;
            peak5h.cost = winCost;
            peak5h.turns = winQueue.length;
            peak5h.start_ts = winQueue[0].ts;
            peak5h.end_ts = t_s;
        }}
    }}

    const peak5hStartStr = peak5h.start_ts ? `${{String(new Date(peak5h.start_ts*1000).getMonth()+1).padStart(2,'0')}}/${{String(new Date(peak5h.start_ts*1000).getDate()).padStart(2,'0')}} ${{String(new Date(peak5h.start_ts*1000).getHours()).padStart(2,'0')}}:${{String(new Date(peak5h.start_ts*1000).getMinutes()).padStart(2,'0')}}` : "N/A";
    const peak5hEndStr = peak5h.end_ts ? `${{String(new Date(peak5h.end_ts*1000).getHours()).padStart(2,'0')}}:${{String(new Date(peak5h.end_ts*1000).getMinutes()).padStart(2,'0')}}` : "N/A";

    // Fleet & Agent Throughput Rates
    const minKeys = Object.keys(minuteBuckets);
    const fleetQpmVals = minKeys.map(k => minuteBuckets[k].queries);
    const agentQpmVals = minKeys.map(k => minuteBuckets[k].active_convs.size > 0 ? (minuteBuckets[k].queries / minuteBuckets[k].active_convs.size) : 0);
    const concurrentAgentCounts = minKeys.map(k => minuteBuckets[k].active_convs.size);
    const allStepTps = minKeys.flatMap(k => minuteBuckets[k].step_tps_list);

    const peakFleetQpm = fleetQpmVals.length ? Math.max(...fleetQpmVals) : 0;
    const avgFleetQpm = fleetQpmVals.length ? (fleetQpmVals.reduce((a,b)=>a+b,0) / fleetQpmVals.length) : 0;
    const peakAgentQpm = agentQpmVals.length ? Math.max(...agentQpmVals) : 0;
    const peakConcurrentAgents = concurrentAgentCounts.length ? Math.max(...concurrentAgentCounts) : 1;
    const peakAgentTps = allStepTps.length ? Math.max(...allStepTps) : 0;
    const avgAgentTps = allStepTps.length ? (allStepTps.reduce((a,b)=>a+b,0) / allStepTps.length) : 0;

    // Timeline for charts (last 60 active minutes)
    const sortedMinKeys = minKeys.sort().slice(-60);
    const chartQpmLabels = sortedMinKeys.map(k => k.split(" ")[1]);
    const chartFleetQpm = sortedMinKeys.map(k => minuteBuckets[k].queries);
    const chartAgentQpm = sortedMinKeys.map(k => minuteBuckets[k].active_convs.size > 0 ? +(minuteBuckets[k].queries / minuteBuckets[k].active_convs.size).toFixed(1) : 0);
    const chartConcurrentAgents = sortedMinKeys.map(k => minuteBuckets[k].active_convs.size);

    const chartFleetTps = sortedMinKeys.map(k => minuteBuckets[k].output_tokens > 0 ? +(minuteBuckets[k].output_tokens / Math.min(Math.max(minuteBuckets[k].gen_dur, 1.0), 60.0)).toFixed(1) : 0);
    const chartAgentTps = sortedMinKeys.map(k => minuteBuckets[k].step_tps_list.length > 0 ? +(minuteBuckets[k].step_tps_list.reduce((a,b)=>a+b,0)/minuteBuckets[k].step_tps_list.length).toFixed(1) : 0);

    // 5-Hour Trend Slices
    const sorted5hKeys = Object.keys(quota5hBuckets).sort().slice(-16);

    // ── Update Top Subtitle ──
    const topSub = document.getElementById('top_subtitle');
    if (topSub) {{
        topSub.innerText = `${{t.top_subtitle_prefix}}${{filteredConvs.length}}${{t.top_subtitle_mid}}${{periods.all.turns.toLocaleString()}}${{t.top_subtitle_suffix}}`;
    }}

    // ── 3. Render Zone A1: KPI Strip ──
    const grandPrompt = periods.all.uncached + periods.all.cached;
    const grandCacheRate = grandPrompt > 0 ? (periods.all.cached / grandPrompt * 100) : 0;
    document.getElementById('container_kpi_strip').innerHTML = `
    <div class="kpi-strip">
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_tot_tok">${{t.kpi_tot_tok}}</div>
            <div class="kpi-value text-accent" data-raw-tok="${{periods.all.total}}">${{format4DigitCompact(periods.all.total)}}</div>
            <div class="kpi-sub"><span>${{t.conv_count_lbl}}</span> ${{filteredConvs.length}} <span>${{t.conv_unit}}</span> / ${{periods.all.turns.toLocaleString()}} <span>${{t.turn_unit}}</span></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_tot_cst">${{t.kpi_tot_cst}}</div>
            <div class="kpi-value text-accent">$${{periods.all.actual_cost.toFixed(4)}}</div>
            <div class="kpi-sub"><span>${{t.orig_price_lbl}}</span> $${{periods.all.orig_cost.toFixed(2)}} · <span class="text-green">▼<span>${{t.save_lbl}}</span> $${{periods.all.savings.toFixed(2)}} (75% Off)</span></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_5h_tok">${{t.kpi_5h_tok}}</div>
            <div class="kpi-value text-orange" data-raw-tok="${{periods.rolling_5h.total}}">${{format4DigitCompact(periods.rolling_5h.total)}}</div>
            <div class="kpi-sub">$${{periods.rolling_5h.actual_cost.toFixed(4)}} · ${{periods.rolling_5h.turns.toLocaleString()}} <span>${{t.turn_unit}}</span></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_week_tok">${{t.kpi_week_tok}}</div>
            <div class="kpi-value text-purple" data-raw-tok="${{periods.week.total}}">${{format4DigitCompact(periods.week.total)}}</div>
            <div class="kpi-sub">$${{periods.week.actual_cost.toFixed(4)}} · 7d: <span data-raw-tok="${{periods.rolling_7d.total}}">${{format4DigitCompact(periods.rolling_7d.total)}}</span></div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="kpi_cache_hit">${{t.kpi_cache_hit}}</div>
            <div class="kpi-value text-teal">${{grandCacheRate.toFixed(1)}}%</div>
            <div class="kpi-sub"><span data-raw-tok="${{periods.all.cached}}">${{format4DigitCompact(periods.all.cached)}}</span> / <span data-raw-tok="${{grandPrompt}}">${{format4DigitCompact(grandPrompt)}}</span> Prompt</div>
        </div>
    </div>
    `;

    // ── 4. Render Zone A2: Summary Cards ──
    function makeSummaryCard(titleKey, pKey) {{
        const p = periods[pKey];
        const pPrompt = p.uncached + p.cached;
        const hitPct = pPrompt > 0 ? (p.cached / pPrompt * 100) : 0;
        const costHtml = formatCostHtml(p.actual_cost, p.orig_cost, p.cached);
        return `
        <div class="summary-card">
            <div class="card-header">
                <span class="card-title" data-i18n="${{titleKey}}">${{t[titleKey]}}</span>
                <span class="card-tag">${{p.turns.toLocaleString()}} Turns</span>
            </div>
            <div class="card-main-metric"><span data-raw-tok="${{p.total}}">${{format4DigitCompact(p.total)}}</span> <span class="unit">Tokens</span></div>
            <div class="card-cost-line"><span data-i18n="est_cost_lbl">${{t.est_cost_lbl}}</span>: ${{costHtml}}</div>
            <div class="card-meta-grid">
                <div class="meta-item"><span class="lbl" data-i18n="uncached_in">${{t.uncached_in}}</span><span class="val val-blue" data-raw-tok="${{p.uncached}}">${{format4DigitCompact(p.uncached)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="cached_in">${{t.cached_in}}</span><span class="val val-teal" data-raw-tok="${{p.cached}}">${{format4DigitCompact(p.cached)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="cache_hit_rate">${{t.cache_hit_rate}}</span><span class="val val-teal">${{hitPct.toFixed(1)}}%</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="tot_output">${{t.tot_output}}</span><span class="val val-orange" data-raw-tok="${{p.output}}">${{format4DigitCompact(p.output)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="thinking_cot">${{t.thinking_cot}}</span><span class="val" data-raw-tok="${{p.thinking}}">${{format4DigitCompact(p.thinking)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="resp_content">${{t.resp_content}}</span><span class="val" data-raw-tok="${{p.response}}">${{format4DigitCompact(p.response)}}</span></div>
            </div>
        </div>
        `;
    }}

    document.getElementById('container_summary_cards').innerHTML = `
    <div class="summary-grid">
        ${{makeSummaryCard("card_all_title", "all")}}
        ${{makeSummaryCard("card_month_title", "month")}}
        ${{makeSummaryCard("card_week_title", "week")}}
        ${{makeSummaryCard("card_today_title", "today")}}
    </div>
    `;

    // ── 5. Render Zone Quota Cards ──
    const p5hPrompt = periods.rolling_5h.uncached + periods.rolling_5h.cached;
    const p5hCacheRate = p5hPrompt > 0 ? (periods.rolling_5h.cached / p5hPrompt * 100) : 0;
    const pWkPrompt = periods.week.uncached + periods.week.cached;
    const pWkCacheRate = pWkPrompt > 0 ? (periods.week.cached / pWkPrompt * 100) : 0;
    const dailyAvgWk = Math.floor(periods.week.total / (activeDow + 1));

    document.getElementById('container_quota_cards').innerHTML = `
    <div class="summary-grid" style="margin-bottom:20px;">
        <div class="summary-card" style="border-left: 3px solid var(--orange);">
            <div class="card-header">
                <span class="card-title" data-i18n="card_5h_quota_title">${{t.card_5h_quota_title}}</span>
                <span class="card-tag" style="background:hsla(32,95%,60%,0.2);color:var(--orange);">${{periods.rolling_5h.turns.toLocaleString()}} Turns</span>
            </div>
            <div class="card-main-metric"><span class="text-orange" data-raw-tok="${{periods.rolling_5h.total}}">${{format4DigitCompact(periods.rolling_5h.total)}}</span> <span class="unit">Tokens</span></div>
            <div class="card-cost-line"><span data-i18n="est_cost_lbl">${{t.est_cost_lbl}}</span>: ${{formatCostHtml(periods.rolling_5h.actual_cost, periods.rolling_5h.orig_cost, periods.rolling_5h.cached)}}</div>
            <div class="card-meta-grid">
                <div class="meta-item"><span class="lbl" data-i18n="uncached_in">${{t.uncached_in}}</span><span class="val val-blue" data-raw-tok="${{periods.rolling_5h.uncached}}">${{format4DigitCompact(periods.rolling_5h.uncached)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="cached_in">${{t.cached_in}}</span><span class="val val-teal" data-raw-tok="${{periods.rolling_5h.cached}}">${{format4DigitCompact(periods.rolling_5h.cached)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="cache_hit_rate">${{t.cache_hit_rate}}</span><span class="val val-teal">${{p5hCacheRate.toFixed(1)}}%</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="tot_output">${{t.tot_output}}</span><span class="val val-orange" data-raw-tok="${{periods.rolling_5h.output}}">${{format4DigitCompact(periods.rolling_5h.output)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="peak_5h_lbl">${{t.peak_5h_lbl}}</span><span class="val" data-raw-tok="${{peak5h.tokens}}">${{format4DigitCompact(peak5h.tokens)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="peak_5h_time_lbl">${{t.peak_5h_time_lbl}}</span><span class="val" style="font-size:0.78rem;color:var(--text-1);">${{peak5hStartStr}} ~ ${{peak5hEndStr}}</span></div>
            </div>
        </div>
        <div class="summary-card" style="border-left: 3px solid var(--purple);">
            <div class="card-header">
                <span class="card-title" data-i18n="card_week_quota_title">${{t.card_week_quota_title}}</span>
                <span class="card-tag" style="background:hsla(270,75%,68%,0.2);color:var(--purple);">${{periods.week.turns.toLocaleString()}} Turns</span>
            </div>
            <div class="card-main-metric"><span class="text-purple" data-raw-tok="${{periods.week.total}}">${{format4DigitCompact(periods.week.total)}}</span> <span class="unit">Tokens (${{t.card_week_title}})</span></div>
            <div class="card-cost-line"><span data-i18n="est_cost_lbl">${{t.est_cost_lbl}}</span>: ${{formatCostHtml(periods.week.actual_cost, periods.week.orig_cost, periods.week.cached)}}</div>
            <div class="card-meta-grid">
                <div class="meta-item"><span class="lbl" data-i18n="rolling_7d_lbl">${{t.rolling_7d_lbl}}</span><span class="val val-purple" data-raw-tok="${{periods.rolling_7d.total}}">${{format4DigitCompact(periods.rolling_7d.total)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="last_week_lbl">${{t.last_week_lbl}}</span><span class="val" data-raw-tok="${{periods.last_week.total}}">${{format4DigitCompact(periods.last_week.total)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="cache_hit_rate">${{t.cache_hit_rate}}</span><span class="val val-teal">${{pWkCacheRate.toFixed(1)}}%</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="tot_output">${{t.tot_output}}</span><span class="val val-orange" data-raw-tok="${{periods.week.output}}">${{format4DigitCompact(periods.week.output)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="daily_avg_week">${{t.daily_avg_week}}</span><span class="val" data-raw-tok="${{dailyAvgWk}}">${{format4DigitCompact(dailyAvgWk)}}</span></div>
                <div class="meta-item"><span class="lbl" data-i18n="weekly_cost_7d">${{t.weekly_cost_7d}}</span><span class="val text-accent">$${{periods.rolling_7d.actual_cost.toFixed(4)}}</span></div>
            </div>
        </div>
    </div>
    `;

    // ── 6. Render Throughput Strip ──
    document.getElementById('container_throughput_strip').innerHTML = `
    <div class="kpi-strip" style="margin-bottom:20px;">
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="tps_avg_lbl">${{t.tps_avg_lbl}}</div>
            <div class="kpi-value text-accent">${{avgAgentTps.toFixed(1)}} <span style="font-size:0.55em;font-weight:400;color:var(--text-2);">tok/s</span></div>
            <div class="kpi-sub" data-i18n="tps_avg_sub">${{t.tps_avg_sub}}</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="tps_peak_lbl">${{t.tps_peak_lbl}}</div>
            <div class="kpi-value text-orange">${{peakAgentTps.toFixed(1)}} <span style="font-size:0.55em;font-weight:400;color:var(--text-2);">tok/s</span></div>
            <div class="kpi-sub" data-i18n="tps_peak_sub">${{t.tps_peak_sub}}</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="qpm_fleet_peak_lbl">${{t.qpm_fleet_peak_lbl}}</div>
            <div class="kpi-value text-purple">${{peakFleetQpm}} <span style="font-size:0.55em;font-weight:400;color:var(--text-2);">req/min</span></div>
            <div class="kpi-sub"><span>${{t.qpm_agent_peak_lbl}}</span> ${{peakAgentQpm.toFixed(0)}} req/m · <span>${{t.qpm_fleet_avg_lbl}}</span> ${{avgFleetQpm.toFixed(1)}} req/m</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label" data-i18n="concurrent_agents_lbl">${{t.concurrent_agents_lbl}}</div>
            <div class="kpi-value text-teal">${{peakConcurrentAgents}} <span style="font-size:0.55em;font-weight:400;color:var(--text-2);">Agents</span></div>
            <div class="kpi-sub" data-i18n="concurrent_agents_sub">${{t.concurrent_agents_sub}}</div>
        </div>
    </div>
    `;

    // ── 7. Render Heatmap Table ──
    const maxHeatVal = Math.max(1, ...heatmapGrid.flatMap(row => row.map(c => c.total)));
    let hmHead = `<tr><th class='hm-sticky-left' data-i18n='hm_date_hr'>${{t.hm_date_hr}}</th>` + Array.from({{ length: 24 }}, (_, h) => `<th class='hm-col-hdr'>${{String(h).padStart(2,'0')}}</th>`).join('') + `<th class='hm-total-hdr' data-i18n='hm_day_tok'>${{t.hm_day_tok}}</th><th class='hm-total-hdr' data-i18n='hm_day_cst'>${{t.hm_day_cst}}</th></tr>`;
    let hmBody = "";
    const colTokens = Array(24).fill(0);
    const colCosts = Array(24).fill(0);

    for (let i = 0; i < 7; i++) {{
        const dStr = heatmapDateStrs[i];
        const [y, m, d] = dStr.split('-').map(Number);
        const rDate = new Date(Date.UTC(y, m - 1, d));
        const isToday = (dStr === todayTzStr);
        const daysShort = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
        let dateLbl = `${{String(m).padStart(2,'0')}}/${{String(d).padStart(2,'0')}} ${{daysShort[rDate.getUTCDay()]}}`;
        if (isToday) dateLbl += " (Today)";

        let rowTotTok = 0, rowTotCst = 0;
        let rowCells = "";

        for (let h = 0; h < 24; h++) {{
            const cData = heatmapGrid[i][h];
            const tok = cData.total, cst = cData.cost;
            rowTotTok += tok; rowTotCst += cst;
            colTokens[h] += tok; colCosts[h] += cst;
            const style = getHeatStyle(tok, maxHeatVal);
            const tip = `${{dateLbl}} ${{String(h).padStart(2,'0')}}:00\\nTokens: ${{tok.toLocaleString()}}\\nCost: $${{cst.toFixed(4)}}\\nTurns: ${{cData.turns}}`;
            rowCells += `<td class='hm-cell' style='${{style}}' title='${{tip}}' data-raw-tok='${{tok}}'>${{format4DigitCompact(tok)}}</td>`;
        }}
        hmBody += `<tr><td class='hm-sticky-left ${{isToday ? "hm-today" : ""}}'>${{dateLbl}}</td>${{rowCells}}<td class='hm-row-tok' data-raw-tok='${{rowTotTok}}'>${{format4DigitCompact(rowTotTok)}}</td><td class='hm-row-cst'>$${{rowTotCst.toFixed(4)}}</td></tr>`;
    }}

    let colTotCells = "";
    for (let h = 0; h < 24; h++) {{
        const cstStr = colCosts[h] > 0 ? `$${{colCosts[h].toFixed(2)}}` : "—";
        colTotCells += `<td class='hm-cell-tot' title='7-Day ${{String(h).padStart(2,'0')}}:00: ${{colTokens[h].toLocaleString()}} Tokens ($${{colCosts[h].toFixed(4)}})'><div class='col-tot-tok' data-raw-tok='${{colTokens[h]}}'>${{format4DigitCompact(colTokens[h])}}</div><div class='col-tot-cst'>${{cstStr}}</div></td>`;
    }}
    const grandColTok = colTokens.reduce((a,b)=>a+b,0);
    const grandColCst = colCosts.reduce((a,b)=>a+b,0);
    hmBody += `<tr class='hm-col-tot-row'><td class='hm-sticky-left' style='font-weight:700;' data-i18n='hm_col_summary_lbl'>${{t.hm_col_summary_lbl}}</td>${{colTotCells}}<td class='hm-grand-tot' data-raw-tok='${{grandColTok}}'>${{format4DigitCompact(grandColTok)}}</td><td class='hm-grand-cst'>$${{grandColCst.toFixed(4)}}</td></tr>`;

    document.getElementById('container_heatmap').innerHTML = `<table class="heatmap-table"><thead>${{hmHead}}</thead><tbody>${{hmBody}}</tbody></table>`;

    // ── 8. Render Zone C Tables ──
    function renderPeriodRow(lblKey, currKey, prevKey) {{
        const curr = periods[currKey];
        const prev = prevKey ? periods[prevKey] : null;
        let changeHtml = "—";
        if (prev && prev.total > 0) {{
            const diff = curr.total - prev.total;
            const pct = (diff / prev.total) * 100;
            changeHtml = pct > 0 ? `<span class='text-orange'>▲ +${{pct.toFixed(1)}}%</span>` : pct < 0 ? `<span class='text-teal'>▼ ${{pct.toFixed(1)}}%</span>` : "0.0%";
        }} else if (prev && prev.total === 0 && curr.total > 0) {{
            changeHtml = `<span class='text-orange'>${{t.new_badge}}</span>`;
        }}
        const costCell = formatCostHtml(curr.actual_cost, curr.orig_cost, curr.cached);
        return `<tr><td style="font-weight:600;" data-i18n="${{lblKey}}">${{t[lblKey]}}</td><td>${{curr.turns.toLocaleString()}}</td><td class="text-blue" data-raw-tok="${{curr.uncached}}">${{format4DigitCompact(curr.uncached)}}</td><td class="text-teal" data-raw-tok="${{curr.cached}}">${{format4DigitCompact(curr.cached)}}</td><td class="text-orange" data-raw-tok="${{curr.output}}">${{format4DigitCompact(curr.output)}}</td><td><strong data-raw-tok="${{curr.total}}">${{format4DigitCompact(curr.total)}}</strong></td><td>${{costCell}}</td><td>${{changeHtml}}</td></tr>`;
    }}

    document.getElementById('container_tbl_period').innerHTML = `
    <table class="data-table">
        <thead><tr><th data-i18n="th_period">${{t.th_period}}</th><th data-i18n="th_turns">${{t.th_turns}}</th><th data-i18n="th_uncached">${{t.th_uncached}}</th><th data-i18n="th_cached">${{t.th_cached}}</th><th data-i18n="th_output">${{t.th_output}}</th><th data-i18n="th_total">${{t.th_total}}</th><th data-i18n="th_cost">${{t.th_cost}}</th><th data-i18n="th_change">${{t.th_change}}</th></tr></thead>
        <tbody>
            ${{renderPeriodRow("p_5h_rolling", "rolling_5h", null)}}
            ${{renderPeriodRow("p_today", "today", "yesterday")}}
            ${{renderPeriodRow("p_yesterday", "yesterday", null)}}
            ${{renderPeriodRow("p_week", "week", "last_week")}}
            ${{renderPeriodRow("p_last_week", "last_week", null)}}
            ${{renderPeriodRow("p_7d_rolling", "rolling_7d", null)}}
            ${{renderPeriodRow("p_month", "month", "last_month")}}
            ${{renderPeriodRow("p_last_month", "last_month", null)}}
        </tbody>
    </table>
    `;

    // Model Table
    let modelRowsHtml = "";
    for (const [mname, ms] of Object.entries(models).sort((a,b) => (b[1].uncached+b[1].cached+b[1].output) - (a[1].uncached+a[1].cached+a[1].output))) {{
        const mtot = ms.uncached + ms.cached + ms.output;
        const costCell = formatCostHtml(ms.actual_cost, ms.orig_cost, ms.cached);
        modelRowsHtml += `<tr><td style="font-weight:600;">${{mname}}</td><td>${{ms.turns.toLocaleString()}}</td><td class="text-blue" data-raw-tok="${{ms.uncached}}">${{format4DigitCompact(ms.uncached)}}</td><td class="text-teal" data-raw-tok="${{ms.cached}}">${{format4DigitCompact(ms.cached)}}</td><td class="text-orange" data-raw-tok="${{ms.output}}">${{format4DigitCompact(ms.output)}}</td><td data-raw-tok="${{ms.thinking}}">${{format4DigitCompact(ms.thinking)}}</td><td data-raw-tok="${{ms.response}}">${{format4DigitCompact(ms.response)}}</td><td><strong data-raw-tok="${{mtot}}">${{format4DigitCompact(mtot)}}</strong></td><td>${{costCell}}</td></tr>`;
    }}
    document.getElementById('container_tbl_model').innerHTML = `
    <table class="data-table">
        <thead><tr><th data-i18n="th_model">${{t.th_model}}</th><th data-i18n="th_turns">${{t.th_turns}}</th><th data-i18n="th_uncached">${{t.th_uncached}}</th><th data-i18n="th_cached">${{t.th_cached}}</th><th data-i18n="th_output">${{t.th_output}}</th><th data-i18n="th_thinking">${{t.th_thinking}}</th><th data-i18n="th_response">${{t.th_response}}</th><th data-i18n="th_total">${{t.th_total}}</th><th data-i18n="th_cost">${{t.th_cost}}</th></tr></thead>
        <tbody>${{modelRowsHtml || "<tr><td colspan='9' style='text-align:center;'>No Data</td></tr>"}}</tbody>
    </table>
    `;

    // Role Pivot Table
    let roleRowsHtml = "";
    for (const [cat, rp] of Object.entries(rolePivot).sort((a,b) => b[1].total - a[1].total)) {{
        const costCell = formatCostHtml(rp.actual_cost, rp.orig_cost, rp.cached);
        const avgTurnCost = rp.turns > 0 ? (rp.actual_cost / rp.turns) : 0;
        roleRowsHtml += `<tr><td style="font-weight:600;">${{cat}}</td><td>${{rp.convs}}</td><td>${{rp.turns.toLocaleString()}}</td><td class="text-blue" data-raw-tok="${{rp.uncached}}">${{format4DigitCompact(rp.uncached)}}</td><td class="text-teal" data-raw-tok="${{rp.cached}}">${{format4DigitCompact(rp.cached)}}</td><td class="text-orange" data-raw-tok="${{rp.output}}">${{format4DigitCompact(rp.output)}}</td><td><strong data-raw-tok="${{rp.total}}">${{format4DigitCompact(rp.total)}}</strong></td><td>${{costCell}}</td><td style="font-variant-numeric:tabular-nums;color:var(--text-1);">$${{avgTurnCost.toFixed(4)}}</td></tr>`;
    }}
    document.getElementById('container_tbl_roles').innerHTML = `
    <table class="data-table">
        <thead><tr><th data-i18n="th_role_cat">${{t.th_role_cat}}</th><th data-i18n="th_conv_count">${{t.th_conv_count}}</th><th data-i18n="th_turns">${{t.th_turns}}</th><th data-i18n="th_uncached">${{t.th_uncached}}</th><th data-i18n="th_cached">${{t.th_cached}}</th><th data-i18n="th_output">${{t.th_output}}</th><th data-i18n="th_total">${{t.th_total}}</th><th data-i18n="th_cost">${{t.th_cost}}</th><th data-i18n="th_avg_cost">${{t.th_avg_cost}}</th></tr></thead>
        <tbody>${{roleRowsHtml || "<tr><td colspan='9' style='text-align:center;'>No Data</td></tr>"}}</tbody>
    </table>
    `;

    // Top 20 Conversations Table
    let convRowsHtml = "";
    const sortedConvs = [...filteredConvs].sort((a,b) => b.total - a.total).slice(0, 20);
    sortedConvs.forEach((cr, i) => {{
        const act_c = cr.uncached * RAW_DATA.prices.uncached + cr.cached * RAW_DATA.prices.cached + cr.output * RAW_DATA.prices.output;
        const orig_c = (cr.uncached + cr.cached) * RAW_DATA.prices.uncached + cr.output * RAW_DATA.prices.output;
        const costCell = formatCostHtml(act_c, orig_c, cr.cached, true);
        convRowsHtml += `<tr><td>${{i+1}}</td><td><code title="${{cr.id}}">${{cr.id.slice(0,8)}}</code></td><td style="font-weight:500;">${{cr.role}}</td><td><span class="role-badge">${{cr.cat}}</span></td><td><span style="font-size:0.75rem;color:var(--text-2);">${{cr.workspace}}</span></td><td>${{cr.turns.toLocaleString()}}</td><td class="text-blue" data-raw-tok="${{cr.uncached}}">${{format4DigitCompact(cr.uncached)}}</td><td class="text-teal" data-raw-tok="${{cr.cached}}">${{format4DigitCompact(cr.cached)}}</td><td class="text-orange" data-raw-tok="${{cr.output}}">${{format4DigitCompact(cr.output)}}</td><td><strong data-raw-tok="${{cr.total}}">${{format4DigitCompact(cr.total)}}</strong></td><td>${{costCell}}</td></tr>`;
    }});
    document.getElementById('container_tbl_top_convs').innerHTML = `
    <table class="data-table">
        <thead><tr><th>#</th><th data-i18n="th_conv_id">${{t.th_conv_id}}</th><th data-i18n="th_role_name">${{t.th_role_name}}</th><th data-i18n="th_role_cat">${{t.th_role_cat}}</th><th data-i18n="th_workspace">${{t.th_workspace}}</th><th data-i18n="th_turns">${{t.th_turns}}</th><th data-i18n="th_uncached">${{t.th_uncached}}</th><th data-i18n="th_cached">${{t.th_cached}}</th><th data-i18n="th_output">${{t.th_output}}</th><th data-i18n="th_total">${{t.th_total}}</th><th data-i18n="th_cost">${{t.th_cost}}</th></tr></thead>
        <tbody>${{convRowsHtml || "<tr><td colspan='11' style='text-align:center;'>No Data</td></tr>"}}</tbody>
    </table>
    `;

    // Hourly Details Table
    const hourlyKeys = Object.keys(hourlyBuckets).sort().reverse();
    let hourlyRowsHtml = "";
    for (const hk of hourlyKeys) {{
        const hb = hourlyBuckets[hk];
        const hTot = hb.uncached + hb.cached + hb.output;
        const act_c = hb.uncached * RAW_DATA.prices.uncached + hb.cached * RAW_DATA.prices.cached + hb.output * RAW_DATA.prices.output;
        const orig_c = (hb.uncached + hb.cached) * RAW_DATA.prices.uncached + hb.output * RAW_DATA.prices.output;
        const costCell = formatCostHtml(act_c, orig_c, hb.cached, true);
        hourlyRowsHtml += `<tr><td style="font-weight:600;font-variant-numeric:tabular-nums;">${{hk}}</td><td>${{hb.turns.toLocaleString()}}</td><td class="text-blue" data-raw-tok="${{hb.uncached}}">${{format4DigitCompact(hb.uncached)}}</td><td class="text-teal" data-raw-tok="${{hb.cached}}">${{format4DigitCompact(hb.cached)}}</td><td class="text-orange" data-raw-tok="${{hb.output}}">${{format4DigitCompact(hb.output)}}</td><td data-raw-tok="${{hb.thinking}}">${{format4DigitCompact(hb.thinking)}}</td><td data-raw-tok="${{hb.response}}">${{format4DigitCompact(hb.response)}}</td><td><strong data-raw-tok="${{hTot}}">${{format4DigitCompact(hTot)}}</strong></td><td>${{costCell}}</td></tr>`;
    }}
    document.getElementById('summary_hourly_title').innerText = `${{t.details_hourly_summary}} (${{hourlyKeys.length}} active slots)`;
    document.getElementById('container_tbl_hourly').innerHTML = `
    <table class="data-table">
        <thead><tr><th data-i18n="th_hour">${{t.th_hour}}</th><th data-i18n="th_turns">${{t.th_turns}}</th><th data-i18n="th_uncached">${{t.th_uncached}}</th><th data-i18n="th_cached">${{t.th_cached}}</th><th data-i18n="th_output">${{t.th_output}}</th><th data-i18n="th_thinking">${{t.th_thinking}}</th><th data-i18n="th_response">${{t.th_response}}</th><th data-i18n="th_total">${{t.th_total}}</th><th data-i18n="th_cost">${{t.th_cost}}</th></tr></thead>
        <tbody>${{hourlyRowsHtml || "<tr><td colspan='9' style='text-align:center;'>No Data</td></tr>"}}</tbody>
    </table>
    `;

    // ── 9. Render & Update All Chart.js Visualizations ──
    const makeBarOpts = (isUsd) => ({{
        responsive: true,
        maintainAspectRatio: false,
        plugins: {{
            legend: {{ position: 'top', labels: {{ boxWidth: 10, padding: 8, font: {{ size: 10 }} }} }},
            tooltip: {{
                callbacks: {{
                    label: ctx => isUsd ? ` ${{ctx.dataset.label}}: $${{ctx.parsed.y.toFixed(4)}}` : ` ${{ctx.dataset.label}}: ${{isCompactNum ? format4DigitCompact(ctx.parsed.y) : ctx.parsed.y.toLocaleString()}}`
                }}
            }}
        }},
        scales: {{
            x: {{ stacked: true, grid: {{ display: false }}, ticks: {{ font: {{ size: 9 }} }} }},
            y: {{
                stacked: true,
                grid: {{ color: 'hsl(220,12%,16%)' }},
                ticks: {{
                    callback: v => isUsd ? '$' + v.toFixed(3) : format4DigitCompact(v)
                }}
            }}
        }}
    }});

    function createOrUpdateBar(id, labels, uData, cData, oData, isUsd) {{
        destroyChart(id);
        const ctx = document.getElementById(id);
        if (!ctx) return;
        chartInstances[id] = new Chart(ctx, {{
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

    // Donut 1: Total Tokens Breakdown
    destroyChart('donut_all');
    chartInstances['donut_all'] = new Chart(document.getElementById('donut_all'), {{
        type: 'doughnut',
        data: {{
            labels: ['Uncached Input', 'Cached Input', 'Output'],
            datasets: [{{
                data: [periods.all.uncached, periods.all.cached, periods.all.output],
                backgroundColor: ['hsl(210,85%,62%)', 'hsl(160,70%,50%)', 'hsl(32,95%,60%)'],
                borderWidth: 0,
                hoverOffset: 4
            }}]
        }},
        options: {{
            responsive: true, maintainAspectRatio: false, cutout: '68%',
            plugins: {{
                legend: {{ position: 'bottom', labels: {{ boxWidth: 10, padding: 10, font: {{ size: 10 }} }} }},
                tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.label}}: ${{isCompactNum ? format4DigitCompact(ctx.raw) : ctx.raw.toLocaleString()}} Tokens` }} }}
            }}
        }}
    }});
    const tagCache = document.getElementById('tag_cache_rate');
    if (tagCache) tagCache.innerText = `${{t.cache_hit_rate}} ${{grandCacheRate.toFixed(1)}}%`;

    // Donut 2: Output Breakdown
    const thinkingRatio = periods.all.output > 0 ? (periods.all.thinking / periods.all.output * 100) : 0;
    destroyChart('donut_out');
    chartInstances['donut_out'] = new Chart(document.getElementById('donut_out'), {{
        type: 'doughnut',
        data: {{
            labels: ['Thinking (CoT)', 'Response Content'],
            datasets: [{{
                data: [periods.all.thinking, periods.all.response],
                backgroundColor: ['hsl(270,75%,68%)', 'hsl(32,95%,60%)'],
                borderWidth: 0,
                hoverOffset: 4
            }}]
        }},
        options: {{
            responsive: true, maintainAspectRatio: false, cutout: '68%',
            plugins: {{
                legend: {{ position: 'bottom', labels: {{ boxWidth: 10, padding: 10, font: {{ size: 10 }} }} }},
                tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.label}}: ${{isCompactNum ? format4DigitCompact(ctx.raw) : ctx.raw.toLocaleString()}} Tokens` }} }}
            }}
        }}
    }});
    const tagThinking = document.getElementById('tag_thinking_ratio');
    if (tagThinking) tagThinking.innerText = `${{t.thinking_cot}} ${{thinkingRatio.toFixed(1)}}%`;

    // 5-Hour Cycle Chronological Stacked Trend
    destroyChart('bar_quota_5h_trend');
    chartInstances['bar_quota_5h_trend'] = new Chart(document.getElementById('bar_quota_5h_trend'), {{
        type: 'bar',
        data: {{
            labels: sorted5hKeys,
            datasets: [
                {{ type: 'bar', label: 'Uncached Input', data: sorted5hKeys.map(k => quota5hBuckets[k].u), backgroundColor: 'hsl(210,85%,62%)', borderRadius: 2, yAxisID: 'y_tok', order: 2 }},
                {{ type: 'bar', label: 'Cached Input', data: sorted5hKeys.map(k => quota5hBuckets[k].c), backgroundColor: 'hsl(160,70%,50%)', borderRadius: 2, yAxisID: 'y_tok', order: 2 }},
                {{ type: 'bar', label: 'Output', data: sorted5hKeys.map(k => quota5hBuckets[k].o), backgroundColor: 'hsl(32,95%,60%)', borderRadius: 2, yAxisID: 'y_tok', order: 2 }},
                {{ type: 'line', label: 'Cycle Cost (USD)', data: sorted5hKeys.map(k => +quota5hBuckets[k].cost.toFixed(4)), borderColor: 'hsl(330,80%,65%)', backgroundColor: 'transparent', borderWidth: 2, pointRadius: 3, yAxisID: 'y_cst', order: 1 }}
            ]
        }},
        options: {{
            responsive: true, maintainAspectRatio: false,
            plugins: {{
                legend: {{ position: 'top', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }},
                tooltip: {{ callbacks: {{ label: ctx => ctx.dataset.type === 'line' ? ` Cost: $${{ctx.parsed.y.toFixed(4)}}` : ` ${{ctx.dataset.label}}: ${{isCompactNum ? format4DigitCompact(ctx.parsed.y) : ctx.parsed.y.toLocaleString()}} Tokens` }} }}
            }},
            scales: {{
                x: {{ stacked: true, grid: {{ display: false }}, ticks: {{ font: {{ size: 8 }}, maxRotation: 45 }} }},
                y_tok: {{ type: 'linear', position: 'left', stacked: true, grid: {{ color: 'hsl(220,12%,16%)' }}, ticks: {{ callback: v => format4DigitCompact(v) }} }},
                y_cst: {{ type: 'linear', position: 'right', grid: {{ display: false }}, ticks: {{ callback: v => '$' + v.toFixed(2) }} }}
            }}
        }}
    }});

    // Month / Week / Today Charts
    const monthLabels = Array.from({{ length: daysInMonth }}, (_, i) => currentLang === 'zh' ? `${{i+1}}日` : `Day ${{i+1}}`);
    const monthU = Array.from({{ length: daysInMonth }}, (_, i) => chartMonthDays[i+1].u);
    const monthC = Array.from({{ length: daysInMonth }}, (_, i) => chartMonthDays[i+1].c);
    const monthO = Array.from({{ length: daysInMonth }}, (_, i) => chartMonthDays[i+1].o);
    const monthCstU = Array.from({{ length: daysInMonth }}, (_, i) => +(chartMonthDays[i+1].u * RAW_DATA.prices.uncached).toFixed(6));
    const monthCstC = Array.from({{ length: daysInMonth }}, (_, i) => +(chartMonthDays[i+1].c * RAW_DATA.prices.cached).toFixed(6));
    const monthCstO = Array.from({{ length: daysInMonth }}, (_, i) => +(chartMonthDays[i+1].o * RAW_DATA.prices.output).toFixed(6));

    createOrUpdateBar('bar_month_tok', monthLabels, monthU, monthC, monthO, false);
    createOrUpdateBar('bar_month_cst', monthLabels, monthCstU, monthCstC, monthCstO, true);

    const weekLabels = currentLang === 'zh' ? ["周一", "周二", "周三", "周四", "周五", "周六", "周日"] : ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    const weekU = chartWeekDays.map(d => d.u);
    const weekC = chartWeekDays.map(d => d.c);
    const weekO = chartWeekDays.map(d => d.o);
    const weekCstU = chartWeekDays.map(d => +(d.u * RAW_DATA.prices.uncached).toFixed(6));
    const weekCstC = chartWeekDays.map(d => +(d.c * RAW_DATA.prices.cached).toFixed(6));
    const weekCstO = chartWeekDays.map(d => +(d.o * RAW_DATA.prices.output).toFixed(6));

    createOrUpdateBar('bar_week_tok', weekLabels, weekU, weekC, weekO, false);
    createOrUpdateBar('bar_week_cst', weekLabels, weekCstU, weekCstC, weekCstO, true);

    const todayLabels = Array.from({{ length: 24 }}, (_, h) => `${{String(h).padStart(2,'0')}}:00`);
    const todayU = chartTodayHours.map(d => d.u);
    const todayC = chartTodayHours.map(d => d.c);
    const todayO = chartTodayHours.map(d => d.o);
    const todayCstU = chartTodayHours.map(d => +(d.u * RAW_DATA.prices.uncached).toFixed(6));
    const todayCstC = chartTodayHours.map(d => +(d.c * RAW_DATA.prices.cached).toFixed(6));
    const todayCstO = chartTodayHours.map(d => +(d.o * RAW_DATA.prices.output).toFixed(6));

    createOrUpdateBar('bar_today_tok', todayLabels, todayU, todayC, todayO, false);
    createOrUpdateBar('bar_today_cst', todayLabels, todayCstU, todayCstC, todayCstO, true);

    // QPM Chart
    destroyChart('chart_qpm');
    chartInstances['chart_qpm'] = new Chart(document.getElementById('chart_qpm'), {{
        type: 'bar',
        data: {{
            labels: chartQpmLabels,
            datasets: [
                {{ type: 'bar', label: currentLang === 'zh' ? '集群总请求 (Fleet Total QPM)' : 'Fleet Total QPM', data: chartFleetQpm, backgroundColor: 'hsla(270,75%,68%,0.75)', borderRadius: 3, yAxisID: 'y_qpm', order: 2 }},
                {{ type: 'line', label: currentLang === 'zh' ? '单Agent平均 (Avg QPM/Agent)' : 'Avg Agent QPM', data: chartAgentQpm, borderColor: 'hsl(330,80%,65%)', backgroundColor: 'transparent', borderWidth: 2, pointRadius: 2, yAxisID: 'y_qpm', order: 1 }},
                {{ type: 'line', label: currentLang === 'zh' ? '并发 Agent 数 (Active Agents)' : 'Active Concurrent Agents', data: chartConcurrentAgents, borderColor: 'hsl(160,70%,50%)', borderDash: [3, 3], backgroundColor: 'transparent', borderWidth: 1.5, pointRadius: 0, yAxisID: 'y_agents', order: 0 }}
            ]
        }},
        options: {{
            responsive: true, maintainAspectRatio: false,
            plugins: {{ legend: {{ position: 'top', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }}, tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.dataset.label}}: ${{ctx.parsed.y}}` }} }} }},
            scales: {{
                x: {{ grid: {{ display: false }}, ticks: {{ font: {{ size: 8 }}, maxRotation: 45 }} }},
                y_qpm: {{ type: 'linear', position: 'left', grid: {{ color: 'hsl(220,12%,16%)' }}, ticks: {{ precision: 0 }} }},
                y_agents: {{ type: 'linear', position: 'right', min: 0, max: Math.max(6, peakConcurrentAgents + 1), grid: {{ display: false }}, ticks: {{ stepSize: 1, callback: v => v + ' 🤖' }} }}
            }}
        }}
    }});

    // TPS Chart
    destroyChart('chart_tps');
    chartInstances['chart_tps'] = new Chart(document.getElementById('chart_tps'), {{
        type: 'line',
        data: {{
            labels: chartQpmLabels,
            datasets: [
                {{ label: currentLang === 'zh' ? '集群总生成吞吐 (Fleet Total TPS)' : 'Fleet Total Output TPS', data: chartFleetTps, borderColor: 'hsl(32,95%,60%)', backgroundColor: 'hsla(32,95%,60%,0.15)', borderWidth: 2, pointRadius: 2, tension: 0.2, fill: true, yAxisID: 'y_fleet' }},
                {{ label: currentLang === 'zh' ? '单Agent平均速度 (Avg Agent TPS)' : 'Avg Agent Speed TPS', data: chartAgentTps, borderColor: 'hsl(160,70%,50%)', backgroundColor: 'transparent', borderWidth: 2, pointRadius: 2, tension: 0.2, yAxisID: 'y_agent' }}
            ]
        }},
        options: {{
            responsive: true, maintainAspectRatio: false,
            plugins: {{ legend: {{ position: 'top', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }}, tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.dataset.label}}: ${{ctx.parsed.y}} tok/s` }} }} }},
            scales: {{
                x: {{ grid: {{ display: false }}, ticks: {{ font: {{ size: 8 }}, maxRotation: 45 }} }},
                y_fleet: {{ type: 'linear', position: 'left', grid: {{ color: 'hsl(220,12%,16%)' }}, ticks: {{ callback: v => v + ' t/s (Fleet)' }} }},
                y_agent: {{ type: 'linear', position: 'right', grid: {{ display: false }}, ticks: {{ callback: v => v + ' t/s (Agent)' }} }}
            }}
        }}
    }});

    // Roles Chart
    const roleLabels = Object.keys(rolePivot);
    destroyChart('bar_roles');
    chartInstances['bar_roles'] = new Chart(document.getElementById('bar_roles'), {{
        type: 'bar',
        data: {{
            labels: roleLabels,
            datasets: [
                {{ label: 'Uncached Input', data: roleLabels.map(k => rolePivot[k].uncached), backgroundColor: 'hsl(210,85%,62%)', borderRadius: 2 }},
                {{ label: 'Cached Input', data: roleLabels.map(k => rolePivot[k].cached), backgroundColor: 'hsl(160,70%,50%)', borderRadius: 2 }},
                {{ label: 'Output', data: roleLabels.map(k => rolePivot[k].output), backgroundColor: 'hsl(32,95%,60%)', borderRadius: 2 }}
            ]
        }},
        options: {{
            indexAxis: 'y', responsive: true, maintainAspectRatio: false,
            plugins: {{ legend: {{ position: 'top', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }}, tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.dataset.label}}: ${{isCompactNum ? format4DigitCompact(ctx.parsed.x) : ctx.parsed.x.toLocaleString()}} Tokens` }} }} }},
            scales: {{
                x: {{ stacked: true, grid: {{ color: 'hsl(220,12%,16%)' }}, ticks: {{ callback: v => format4DigitCompact(v) }} }},
                y: {{ stacked: true, grid: {{ display: false }} }}
            }}
        }}
    }});

    // Cache Trend Chart
    const trendKeys = Object.keys(cacheTrendData).sort();
    destroyChart('line_trend');
    chartInstances['line_trend'] = new Chart(document.getElementById('line_trend'), {{
        type: 'line',
        data: {{
            labels: trendKeys,
            datasets: [
                {{ label: 'Cache Hit %', data: trendKeys.map(k => (cacheTrendData[k].c + cacheTrendData[k].u) > 0 ? +((cacheTrendData[k].c / (cacheTrendData[k].c + cacheTrendData[k].u)) * 100).toFixed(1) : 0), borderColor: 'hsl(160,70%,50%)', backgroundColor: 'transparent', borderWidth: 2.5, pointRadius: 3, yAxisID: 'y_pct', tension: 0.2 }},
                {{ label: 'Total Tokens', data: trendKeys.map(k => cacheTrendData[k].tot), borderColor: 'hsl(210,85%,62%)', backgroundColor: 'hsla(210,85%,62%,0.15)', borderWidth: 1.5, fill: true, pointRadius: 0, yAxisID: 'y_tok', tension: 0.2 }}
            ]
        }},
        options: {{
            responsive: true, maintainAspectRatio: false,
            plugins: {{ legend: {{ position: 'top', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }}, tooltip: {{ callbacks: {{ label: ctx => ctx.dataset.yAxisID === 'y_pct' ? ` 缓存命中率: ${{ctx.parsed.y.toFixed(1)}}%` : ` 吞吐量: ${{isCompactNum ? format4DigitCompact(ctx.parsed.y) : ctx.parsed.y.toLocaleString()}} Tokens` }} }} }},
            scales: {{
                x: {{ grid: {{ display: false }}, ticks: {{ font: {{ size: 9 }}, maxRotation: 45 }} }},
                y_pct: {{ type: 'linear', position: 'left', min: 0, max: 100, grid: {{ color: 'hsl(220,12%,16%)' }}, ticks: {{ callback: v => v + '%' }} }},
                y_tok: {{ type: 'linear', position: 'right', min: 0, grid: {{ display: false }}, ticks: {{ callback: v => format4DigitCompact(v) }} }}
            }}
        }}
    }});

    // ── Render Mobile View Content ──
    renderMobileView(periods, peak5h, {{ peak_concurrent_agents: peakConcurrentAgents, peak_agent_tps: peakAgentTps }}, chartTodayHours, chartWeekDays, models, rolePivot, peak5hStartStr, peak5hEndStr, todayWorkspaces, todayAgents, todayModels, todayMinutes, activeDateStr);

    updateDomNumbers();
}}

function renderMobileView(periods, peak5h, tp, chartTodayHours, chartWeekDays, models, rolePivot, peak5hStartStr, peak5hEndStr, todayWorkspaces, todayAgents, todayModels, todayMinutes, activeDateStr) {{
    const t = I18N_DICT[currentLang];
    
    // ── Tab 1: Today Pulse ──
    const pTod = periods.today;
    const pYest = periods.yesterday;
    const todPrompt = pTod.uncached + pTod.cached;
    const todCacheRate = todPrompt > 0 ? (pTod.cached / todPrompt * 100) : 0;
    const todSavings = pTod.orig_cost - pTod.actual_cost;
    const todSavPct = pTod.orig_cost > 0 ? (todSavings / pTod.orig_cost * 100) : 0;

    // 动态更新卡片标题：[日期] 消耗总量 / [日期] 实际成本
    const elCardTitle = document.getElementById('mob_today_card_title');
    if (elCardTitle) {{
        elCardTitle.innerText = `${{activeDateStr}} ${{currentLang === 'zh' ? '消耗总量' : 'Usage Volume'}}`;
    }}
    const elCardCostLbl = document.getElementById('mob_today_cost_lbl');
    if (elCardCostLbl) {{
        elCardCostLbl.innerText = `${{activeDateStr}} ${{currentLang === 'zh' ? '实际成本' : 'Actual Cost'}}`;
    }}

    // 1. 今日消耗总量与成本下标
    const elTotal = document.getElementById('mob_today_total');
    if (elTotal) {{
        elTotal.setAttribute('data-raw-tok', pTod.total);
        elTotal.innerText = isCompactNum ? format4DigitCompact(pTod.total) : pTod.total.toLocaleString();
    }}

    // 环比昨日 (红涨绿跌)
    const elDodPill = document.getElementById('mob_today_dod_pill');
    if (elDodPill) {{
        const delta = pTod.total - pYest.total;
        let dodPct = 0;
        if (pYest.total > 0) {{
            dodPct = (delta / pYest.total * 100);
        }} else if (pTod.total > 0) {{
            dodPct = 100.0;
        }}
        if (delta >= 0) {{
            elDodPill.style.color = '#f87171'; // 红涨
            elDodPill.style.borderColor = 'hsla(0, 85%, 65%, 0.3)';
            elDodPill.innerText = `▲ +${{format4DigitCompact(delta)}} (+${{dodPct.toFixed(1)}}%)`;
        }} else {{
            elDodPill.style.color = '#4ade80'; // 绿跌
            elDodPill.style.borderColor = 'hsla(142, 70%, 50%, 0.3)';
            elDodPill.innerText = `▼ -${{format4DigitCompact(Math.abs(delta))}} (${{dodPct.toFixed(1)}}%)`;
        }}
    }}

    const elCost = document.getElementById('mob_today_cost');
    if (elCost) elCost.innerText = `$${{pTod.actual_cost.toFixed(4)}}`;
    const elSavePill = document.getElementById('mob_today_savings_pill');
    if (elSavePill) {{
        if (todSavings > 0.0001) {{
            elSavePill.style.display = 'inline-flex';
            elSavePill.innerText = `▼ -$${{todSavings.toFixed(4)}} (${{todSavPct.toFixed(0)}}% off)`;
        }} else {{
            elSavePill.style.display = 'none';
        }}
    }}

    // 排1：N请求 / 输入 / 输出
    const elReqs = document.getElementById('mob_today_reqs');
    if (elReqs) elReqs.innerText = pTod.turns.toLocaleString();
    const elInTok = document.getElementById('mob_today_in_tok');
    if (elInTok) elInTok.innerText = format4DigitCompact(todPrompt);
    const elOutTok = document.getElementById('mob_today_out_tok');
    if (elOutTok) elOutTok.innerText = format4DigitCompact(pTod.output);

    // 排2：N个AGENTS / M TPM avg. / H QPM avg.
    const agentCount = todayAgents ? Math.max(todayAgents.size, tp.peak_concurrent_agents || 1) : (tp.peak_concurrent_agents || 1);
    const activeMins = todayMinutes ? Math.max(1, todayMinutes.size) : 1;
    const avgTpm = pTod.total / activeMins;
    const avgQpm = (pTod.turns / activeMins).toFixed(1);

    const elAgents = document.getElementById('mob_today_agents_count');
    if (elAgents) elAgents.innerText = `${{agentCount}}`;
    const elTpm = document.getElementById('mob_today_tpm_avg');
    if (elTpm) elTpm.innerText = `${{format4DigitCompact(avgTpm)}}`;
    const elQpm = document.getElementById('mob_today_qpm_avg');
    if (elQpm) elQpm.innerText = `${{avgQpm}}`;

    // 2. 缓存命中率及 读取 / 创建 / 未命中
    const elCacheRate = document.getElementById('mob_today_cache_rate');
    if (elCacheRate) elCacheRate.innerText = `${{todCacheRate.toFixed(1)}}%`;
    const elCacheRead = document.getElementById('mob_cache_read');
    if (elCacheRead) elCacheRead.innerText = format4DigitCompact(pTod.cached);
    const elCacheCreate = document.getElementById('mob_cache_create');
    if (elCacheCreate) elCacheCreate.innerText = "0";
    const elCacheMiss = document.getElementById('mob_cache_miss');
    if (elCacheMiss) elCacheMiss.innerText = format4DigitCompact(pTod.uncached);

    // 3. Top 3 Workspaces (包含缓存命中率)
    const elWsCont = document.getElementById('mob_top_workspaces_container');
    if (elWsCont) {{
        const sortedWs = Object.entries(todayWorkspaces || {{}}).sort((a, b) => b[1].total - a[1].total).slice(0, 3);
        const totalTodayTok = pTod.total || 1;
        let wsHtml = "";
        if (sortedWs.length === 0) {{
            wsHtml = `<div style="font-size:0.75rem;color:var(--text-2);text-align:center;padding:12px 0;">${{currentLang === 'zh' ? '今日暂无工作区活动' : 'No workspace activity today'}}</div>`;
        }} else {{
            sortedWs.forEach(([wsPath, wsData], idx) => {{
                const parts = wsPath.split('/').filter(Boolean);
                const shortName = parts.length > 0 ? parts[parts.length - 1] : wsPath;
                const pct = (wsData.total / totalTodayTok * 100).toFixed(1);
                const wsPrompt = wsData.cached + wsData.uncached;
                const wsCacheRate = wsPrompt > 0 ? (wsData.cached / wsPrompt * 100).toFixed(1) : "0.0";
                const badgeColors = ['var(--accent)', 'var(--blue)', 'var(--purple)'];
                const color = badgeColors[idx] || 'var(--blue)';
                wsHtml += `
                <div style="margin-bottom:${{idx === sortedWs.length - 1 ? '0' : '8px'}};background:var(--bg-1);border:1px solid var(--bg-3);border-radius:var(--radius-md);padding:8px 10px;">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
                        <div style="display:flex;align-items:center;gap:6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:68%;">
                            <span style="font-size:0.68rem;font-weight:700;background:var(--bg-3);color:${{color}};width:16px;height:16px;display:inline-flex;align-items:center;justify-content:center;border-radius:4px;">${{idx+1}}</span>
                            <strong style="font-size:0.8rem;color:var(--text-0);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${{wsPath}}">${{shortName}}</strong>
                        </div>
                        <div style="font-size:0.75rem;font-weight:700;color:var(--accent);text-align:right;">
                            $${{wsData.actual_cost.toFixed(4)}} <span style="font-size:0.68rem;color:var(--text-2);font-weight:400;">(${{pct}}%)</span>
                        </div>
                    </div>
                    <div style="display:flex;justify-content:space-between;font-size:0.7rem;color:var(--text-2);margin-bottom:4px;">
                        <span>${{wsData.turns}} ${{currentLang === 'zh' ? '请求' : 'reqs'}} · ${{format4DigitCompact(wsData.total)}} tok</span>
                        <span style="color:var(--teal);font-weight:600;">${{currentLang === 'zh' ? '缓存命中' : 'Cache'}} ${{wsCacheRate}}%</span>
                    </div>
                    <div style="height:4px;background:var(--bg-2);border-radius:2px;overflow:hidden;">
                        <div style="width:${{pct}}%;height:100%;background:${{color}};border-radius:2px;"></div>
                    </div>
                </div>
                `;
            }});
        }}
        elWsCont.innerHTML = wsHtml;
    }}

    // 4. Today's 24h Rhythm Single-Row Heatmap (Table)
    const hoursTokens = chartTodayHours.map(h => h.u + h.c + h.o);
    const maxHourTok = Math.max(0, ...hoursTokens);
    const peakHourIdx = hoursTokens.indexOf(maxHourTok);
    const elPeakBadge = document.getElementById('mob_24h_peak_badge');
    if (elPeakBadge) {{
        if (maxHourTok > 0) {{
            elPeakBadge.innerText = currentLang === 'zh' ? `峰值 ${{String(peakHourIdx).padStart(2,'0')}}:00 (${{format4DigitCompact(maxHourTok)}})` : `Peak ${{String(peakHourIdx).padStart(2,'0')}}:00 (${{format4DigitCompact(maxHourTok)}})`;
        }} else {{
            elPeakBadge.innerText = currentLang === 'zh' ? '暂无消耗' : 'No activity';
        }}
    }}

    const elHeatmapCont = document.getElementById('mob_today_heatmap_container');
    if (elHeatmapCont) {{
        let cellsHtml = "";
        for (let h = 0; h < 24; h++) {{
            const tok = hoursTokens[h];
            const isPeak = (h === peakHourIdx && maxHourTok > 0);
            let bg = "var(--bg-2)";
            let borderStyle = "1px solid var(--bg-3)";
            if (tok > 0 && maxHourTok > 0) {{
                const ratio = Math.min(1, Math.max(0.18, tok / maxHourTok));
                bg = `hsla(160, 70%, 50%, ${{ratio.toFixed(2)}})`;
                if (isPeak) {{
                    borderStyle = "1px solid var(--orange)";
                }}
            }}
            const hrStr = String(h).padStart(2, '0');
            cellsHtml += `<td style="background:${{bg}};border:${{borderStyle}};height:24px;border-radius:3px;cursor:pointer;padding:0;" title="${{hrStr}}:00 · ${{format4DigitCompact(tok)}} Tokens"></td>`;
        }}
        elHeatmapCont.innerHTML = `
        <table style="width:100%;border-collapse:separate;border-spacing:2px;table-layout:fixed;">
            <tr>${{cellsHtml}}</tr>
        </table>
        `;
    }}

    // 5. Today's Model Treemap (模型名在图例中，不在图中展示)
    const elTreemapCont = document.getElementById('mob_model_treemap_container');
    const elTreemapLegend = document.getElementById('mob_model_treemap_legend');
    if (elTreemapCont && elTreemapLegend) {{
        const sortedModels = Object.entries(todayModels || {{}}).sort((a, b) => b[1].total - a[1].total);
        const totalModTok = sortedModels.reduce((acc, m) => acc + m[1].total, 0) || 1;
        const modelColors = [
            'hsl(160, 70%, 45%)',
            'hsl(270, 75%, 65%)',
            'hsl(210, 85%, 60%)',
            'hsl(32, 95%, 55%)'
        ];

        let treemapHtml = "";
        let legendHtml = "";

        if (sortedModels.length === 0) {{
            treemapHtml = `<div style="width:100%;height:100%;display:flex;align-items:center;justify-content:center;font-size:0.75rem;color:var(--text-2);">${{currentLang === 'zh' ? '今日暂无模型消耗' : 'No model activity today'}}</div>`;
        }} else {{
            sortedModels.forEach(([mName, mData], idx) => {{
                const pct = (mData.total / totalModTok * 100);
                const color = modelColors[idx % modelColors.length];
                const pctStr = `${{pct.toFixed(1)}}%`;
                
                treemapHtml += `
                <div style="flex:${{pct.toFixed(2)}};background:${{color}};border-radius:4px;display:flex;align-items:center;justify-content:center;transition:all 0.2s ease;min-width:${{pct > 6 ? '36px' : '10px'}};position:relative;overflow:hidden;" title="${{mName}}: ${{format4DigitCompact(mData.total)}} Tokens (${{pctStr}})">
                    ${{pct >= 14 ? `<span style="font-size:0.72rem;font-weight:800;color:hsl(220,18%,10%);letter-spacing:-0.02em;">${{pctStr}}</span>` : ''}}
                </div>
                `;

                legendHtml += `
                <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.75rem;">
                    <div style="display:flex;align-items:center;gap:6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:65%;">
                        <span style="width:8px;height:8px;border-radius:50%;background:${{color}};display:inline-block;flex-shrink:0;"></span>
                        <span style="color:var(--text-1);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${{mName}}</span>
                    </div>
                    <div style="font-weight:700;color:var(--text-0);">
                        ${{format4DigitCompact(mData.total)}} <span style="font-size:0.7rem;color:var(--text-2);font-weight:400;">(${{pctStr}})</span>
                    </div>
                </div>
                `;
            }});
        }}
        elTreemapCont.innerHTML = treemapHtml;
        elTreemapLegend.innerHTML = legendHtml;
    }}

    // ── Tab 2: Load Pulse ──
    const p5h = periods.rolling_5h;
    const el5hTok = document.getElementById('mob_5h_tok');
    if (el5hTok) {{
        el5hTok.setAttribute('data-raw-tok', p5h.total);
        el5hTok.innerText = isCompactNum ? format4DigitCompact(p5h.total) : p5h.total.toLocaleString();
    }}
    const el5hCost = document.getElementById('mob_5h_cost');
    if (el5hCost) el5hCost.innerText = `$${{p5h.actual_cost.toFixed(4)}}`;
    const el5hTurns = document.getElementById('mob_5h_turns');
    if (el5hTurns) el5hTurns.innerText = p5h.turns.toLocaleString();

    const el5hPeakVal = document.getElementById('mob_5h_peak_val');
    if (el5hPeakVal) el5hPeakVal.innerText = `${{format4DigitCompact(peak5h.tokens)}} Tokens`;
    const loadPct = peak5h.tokens > 0 ? (p5h.total / peak5h.tokens * 100) : 0;
    const el5hPeakPct = document.getElementById('mob_5h_peak_pct');
    if (el5hPeakPct) el5hPeakPct.innerText = `${{loadPct.toFixed(0)}}%`;
    const el5hPeakTime = document.getElementById('mob_5h_peak_time');
    if (el5hPeakTime) el5hPeakTime.innerText = `${{peak5hStartStr}} ~ ${{peak5hEndStr}}`;

    const elPeakAgents = document.getElementById('mob_peak_agents');
    if (elPeakAgents) elPeakAgents.innerText = `${{tp.peak_concurrent_agents || 1}} 🤖`;
    const elPeakTps = document.getElementById('mob_peak_tps');
    if (elPeakTps) elPeakTps.innerHTML = `${{(tp.peak_agent_tps || 0).toFixed(0)}} <span style="font-size:0.5em;font-weight:400;">tok/s</span>`;

    // Role Share List (in Tab 2)
    const elRoleCont = document.getElementById('mob_role_share_container');
    if (elRoleCont) {{
        const totalRoleTok = Object.values(rolePivot).reduce((acc, r) => acc + r.total, 0);
        const sortedRoles = Object.entries(rolePivot).sort((a, b) => b[1].total - a[1].total);
        let roleHtml = "";
        for (const [rName, rData] of sortedRoles) {{
            const pct = totalRoleTok > 0 ? (rData.total / totalRoleTok * 100).toFixed(1) : 0;
            roleHtml += `
            <div style="margin-bottom:8px;">
                <div style="display:flex;justify-content:space-between;font-size:0.75rem;margin-bottom:3px;">
                    <span style="color:var(--text-1);font-weight:600;">${{rName}}</span>
                    <span style="color:var(--accent);font-weight:700;">${{pct}}% <span style="font-size:0.7rem;color:var(--text-2);font-weight:400;">(${{format4DigitCompact(rData.total)}})</span></span>
                </div>
                <div style="height:5px;background:var(--bg-2);border-radius:3px;overflow:hidden;">
                    <div style="width:${{pct}}%;height:100%;background:var(--teal);border-radius:3px;"></div>
                </div>
            </div>
            `;
        }}
        elRoleCont.innerHTML = roleHtml || `<div style="font-size:0.75rem;color:var(--text-2);">暂无数据</div>`;
    }}

    // ── Tab 3: Trends & Structure ──
    const pWk = periods.week;
    const p7d = periods.rolling_7d;
    const pLastWk = periods.last_week;

    const elWkTotal = document.getElementById('mob_week_total');
    if (elWkTotal) {{
        elWkTotal.setAttribute('data-raw-tok', pWk.total);
        elWkTotal.innerText = isCompactNum ? format4DigitCompact(pWk.total) : pWk.total.toLocaleString();
    }}
    const elWkCost = document.getElementById('mob_week_cost');
    if (elWkCost) elWkCost.innerText = `$${{pWk.actual_cost.toFixed(4)}}`;
    const el7dTotal = document.getElementById('mob_7d_total');
    if (el7dTotal) el7dTotal.innerText = format4DigitCompact(p7d.total);

    let wowPct = 0;
    if (pLastWk.total > 0) {{
        wowPct = ((pWk.total - pLastWk.total) / pLastWk.total * 100);
    }} else if (pWk.total > 0) {{
        wowPct = 100.0;
    }}
    const elWowVal = document.getElementById('mob_wow_val');
    if (elWowVal) {{
        const sign = wowPct >= 0 ? "+" : "";
        elWowVal.innerText = `${{sign}}${{wowPct.toFixed(1)}}%`;
        elWowVal.style.color = wowPct >= 0 ? "var(--purple)" : "var(--text-1)";
    }}

    // 7-Day Chart
    destroyChart('mob_chart_week_days');
    const ctxWeek = document.getElementById('mob_chart_week_days');
    if (ctxWeek) {{
        const weekLabelsShort = currentLang === 'zh' ? ["一", "二", "三", "四", "五", "六", "日"] : ["M", "T", "W", "T", "F", "S", "S"];
        chartInstances['mob_chart_week_days'] = new Chart(ctxWeek, {{
            type: 'bar',
            data: {{
                labels: weekLabelsShort,
                datasets: [
                    {{ label: 'Uncached', data: chartWeekDays.map(d => d.u), backgroundColor: 'hsl(210,85%,62%)', borderRadius: 3, stack: '1' }},
                    {{ label: 'Cached', data: chartWeekDays.map(d => d.c), backgroundColor: 'hsl(160,70%,50%)', borderRadius: 3, stack: '1' }},
                    {{ label: 'Output', data: chartWeekDays.map(d => d.o), backgroundColor: 'hsl(32,95%,60%)', borderRadius: 3, stack: '1' }}
                ]
            }},
            options: {{
                responsive: true, maintainAspectRatio: false,
                plugins: {{ legend: {{ display: false }}, tooltip: {{ callbacks: {{ label: ctx => ` ${{ctx.dataset.label}}: ${{format4DigitCompact(ctx.parsed.y)}}` }} }} }},
                scales: {{
                    x: {{ stacked: true, grid: {{ display: false }}, ticks: {{ font: {{ size: 9 }} }} }},
                    y: {{ stacked: true, grid: {{ color: 'hsl(220,12%,16%)' }}, ticks: {{ font: {{ size: 8 }}, callback: v => format4DigitCompact(v) }} }}
                }}
            }}
        }});
    }}

    // Thinking vs Response
    const totOut = periods.all.output;
    const totThink = periods.all.thinking;
    const totResp = periods.all.response;
    const thinkPct = totOut > 0 ? (totThink / totOut * 100) : 0;
    const respPct = totOut > 0 ? (totResp / totOut * 100) : 0;
    const thinkMultiplier = totResp > 0 ? (totThink / totResp).toFixed(2) : "0.00";

    const elThinkMultiplier = document.getElementById('mob_think_multiplier');
    if (elThinkMultiplier) elThinkMultiplier.innerText = `${{thinkMultiplier}}x ${{currentLang === 'zh' ? '思考深度' : 'multiplier'}}`;
    const barThink = document.getElementById('mob_bar_think');
    const barResp = document.getElementById('mob_bar_resp');
    if (barThink) barThink.style.width = `${{thinkPct}}%`;
    if (barResp) barResp.style.width = `${{respPct}}%`;
    const elThinkTot = document.getElementById('mob_think_tot');
    if (elThinkTot) elThinkTot.innerText = format4DigitCompact(totThink);
    const elThinkPct = document.getElementById('mob_think_pct');
    if (elThinkPct) elThinkPct.innerText = `${{thinkPct.toFixed(1)}}%`;
    const elRespTot = document.getElementById('mob_resp_tot');
    if (elRespTot) elRespTot.innerText = format4DigitCompact(totResp);

    // Models Container
    const elModelsCont = document.getElementById('mob_models_container');
    if (elModelsCont) {{
        const totalModTok = Object.values(models).reduce((acc, m) => acc + m.uncached + m.cached + m.output, 0);
        const sortedMods = Object.entries(models).sort((a, b) => (b[1].uncached+b[1].cached+b[1].output) - (a[1].uncached+a[1].cached+a[1].output));
        let modHtml = "";
        for (const [mName, mData] of sortedMods) {{
            const mTok = mData.uncached + mData.cached + mData.output;
            const pct = totalModTok > 0 ? (mTok / totalModTok * 100).toFixed(1) : 0;
            modHtml += `
            <div style="margin-bottom:8px;">
                <div style="display:flex;justify-content:space-between;font-size:0.75rem;margin-bottom:3px;">
                    <span style="color:var(--text-1);font-weight:600;">${{mName}}</span>
                    <span style="color:var(--purple);font-weight:700;">${{pct}}% <span style="font-size:0.7rem;color:var(--text-2);font-weight:400;">(${{format4DigitCompact(mTok)}})</span></span>
                </div>
                <div style="height:5px;background:var(--bg-2);border-radius:3px;overflow:hidden;">
                    <div style="width:${{pct}}%;height:100%;background:var(--purple);border-radius:3px;"></div>
                </div>
            </div>
            `;
        }}
        elModelsCont.innerHTML = modHtml || `<div style="font-size:0.75rem;color:var(--text-2);">暂无数据</div>`;
    }}
}}

function updateDomNumbers() {{
    document.querySelectorAll('[data-raw-tok]').forEach(el => {{
        const raw = parseFloat(el.getAttribute('data-raw-tok'));
        if (!isNaN(raw)) {{
            el.innerText = isCompactNum ? format4DigitCompact(raw) : raw.toLocaleString();
        }}
    }});
    const btnText = document.getElementById('num_format_text');
    const btnIcon = document.getElementById('num_format_icon');
    if (btnText && btnIcon) {{
        btnIcon.innerText = isCompactNum ? "🔣" : "🔢";
        btnText.setAttribute('data-i18n', isCompactNum ? 'btn_compact_mode' : 'btn_full_mode');
        btnText.innerText = I18N_DICT[currentLang][isCompactNum ? 'btn_compact_mode' : 'btn_full_mode'];
    }}
}}

function toggleNumFormat() {{
    isCompactNum = !isCompactNum;
    updateDomNumbers();
    try {{ localStorage.setItem('agy_num_format', isCompactNum ? 'compact' : 'full'); }} catch(e) {{}}
}}

function applyFilter(val) {{
    currentFilter = val;
    renderDashboard();
}}

function setLang(lang) {{
    currentLang = lang;
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
    document.getElementById('btn_zh').classList.toggle('active', lang === 'zh');
    document.getElementById('btn_en').classList.toggle('active', lang === 'en');
    
    document.querySelectorAll('[data-i18n]').forEach(el => {{
        const key = el.getAttribute('data-i18n');
        if (I18N_DICT[lang] && I18N_DICT[lang][key]) {{
            el.innerHTML = I18N_DICT[lang][key];
        }}
    }});
    
    renderDashboard();
    try {{ localStorage.setItem('agy_report_lang', lang); }} catch(e) {{}}
}}

// Update Mobile Clock to real local time
function updateMobClock() {{
    const now = new Date();
    const clockEl = document.getElementById('mob_clock');
    if (clockEl) {{
        clockEl.innerText = `${{now.getHours()}}:${{String(now.getMinutes()).padStart(2, '0')}}`;
    }}
}}
setInterval(updateMobClock, 30000);
updateMobClock();

// Initialize preferences from localStorage
try {{
    const savedLang = localStorage.getItem('agy_report_lang');
    if (savedLang && (savedLang === 'zh' || savedLang === 'en')) {{
        currentLang = savedLang;
    }}
    const savedFmt = localStorage.getItem('agy_num_format');
    if (savedFmt) {{
        isCompactNum = (savedFmt === 'compact');
    }}
    const savedView = localStorage.getItem('agy_view_mode');
    if (savedView && (savedView === 'pc' || savedView === 'mobile')) {{
        currentViewMode = savedView;
    }} else if (window.innerWidth <= 600) {{
        currentViewMode = 'mobile';
    }}
}} catch(e) {{}}

// Trigger initial render & view mode setup
setViewMode(currentViewMode);
setLang(currentLang);
</script>

</body>
</html>
"""

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_template)

    print("=================================================================")
    print(f"✅ HTML Report successfully generated at: {output_path}")
    print(f"   Total Accounts:      {len(all_accounts)} (Active: {active_email})")
    print(f"   Total Conversations: {len(conversations)}")
    print(f"   Total LLM Turns:     {grand_all['turns']:,}")
    print(f"   Total Tokens:        {grand_all['total']:,}")
    print(f"   Actual Cost (Flash): ${grand_all['actual_cost']:.4f} USD")
    print(f"   Saved via Caching:   ${grand_all['savings']:.4f} USD (Original: ${grand_all['orig_cost']:.4f})")
    print(f"   Active 5-Hour Quota: {grand_5h['total']:,} Tokens (${grand_5h['actual_cost']:.4f})")
    print(f"   Peak 5-Hour Record:  {peak_5h['tokens']:,} Tokens (${peak_5h['cost']:.4f})")
    print(f"   This Week (Calendar):{grand_week['total']:,} Tokens (${grand_week['actual_cost']:.4f})")
    print(f"   Throughput (Fleet):  Peak QPM={tp['peak_fleet_qpm']} req/m, Avg QPM={tp['avg_fleet_qpm']:.1f} req/m, Peak Concurrent Agents={tp['peak_concurrent_agents']}")
    print(f"   Throughput (Agent):  Avg TPS={tp['avg_agent_tps']:.1f} tok/s (Peak={tp['peak_agent_tps']:.1f}), Peak Agent QPM={tp['peak_agent_qpm']:.1f} req/m")
    print("=================================================================")
    print(f"👉 To view the report, run: open {output_path}")

    if open_browser:
        try:
            subprocess.run(["open", output_path], check=False)
        except Exception:
            pass

    return {
        "output_path": output_path,
        "accounts": len(all_accounts),
        "conversations": len(conversations),
        "turns": grand_all["turns"],
        "total_tokens": grand_all["total"],
        "actual_cost": grand_all["actual_cost"],
        "orig_cost": grand_all["orig_cost"],
        "savings": grand_all["savings"],
        "avg_tps": tp["avg_agent_tps"],
        "peak_tps": tp["peak_agent_tps"],
        "avg_qpm": tp["avg_fleet_qpm"],
        "peak_qpm": tp["peak_fleet_qpm"],
        "peak_concurrent_agents": tp["peak_concurrent_agents"],
        "active_5h_tokens": grand_5h["total"],
        "peak_5h_tokens": peak_5h["tokens"],
        "week_tokens": grand_week["total"],
        "rolling_7d_tokens": grand_7d["total"],
    }

# Alias for backwards compatibility
build_full_report = generate_html_report

# ─────────────────────────── CLI Entrypoint ───────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Antigravity CLI Token & Cost Audit Report Generator")
    parser.add_argument("-o", "--output", default=DEFAULT_OUTPUT_PATH, help=f"Output HTML report path (default: {DEFAULT_OUTPUT_PATH})")
    parser.add_argument("--open", action="store_true", default=True, help="Automatically open generated HTML report in browser (default: True)")
    parser.add_argument("--no-open", action="store_false", dest="open", help="Do not open browser automatically")
    parser.add_argument("--tz", "--timezone", default="auto", dest="timezone", help="Specify report timezone (e.g. 'auto', 'UTC', 'Asia/Shanghai', '+8', default: 'auto')")
    args = parser.parse_args()

    generate_html_report(output_path=args.output, open_browser=args.open, timezone=args.timezone)

if __name__ == "__main__":
    main()
