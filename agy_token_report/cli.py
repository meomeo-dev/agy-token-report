"""
Command-line interface entrypoint for agy-token-report.
"""

import os
import sys
import argparse
import subprocess
from .core import generate_html_report, DEFAULT_OUTPUT_PATH
from . import __version__

def main():
    parser = argparse.ArgumentParser(
        prog="agy-token-report",
        description="Antigravity CLI Token Usage & Cost Audit Telemetry Dashboard."
    )
    parser.add_argument(
        "-o", "--output",
        default=DEFAULT_OUTPUT_PATH,
        help=f"Output HTML report file path (default: {DEFAULT_OUTPUT_PATH})"
    )
    parser.add_argument(
        "--open",
        action="store_true",
        default=True,
        help="Automatically open generated report in the default browser (default: True)"
    )
    parser.add_argument(
        "--no-open",
        action="store_false",
        dest="open",
        help="Do not open browser automatically after generation"
    )
    parser.add_argument(
        "--db-pattern",
        default=None,
        help="Custom glob pattern for Antigravity SQLite conversation databases"
    )
    parser.add_argument(
        "--tz", "--timezone",
        default="auto",
        dest="timezone",
        help="Specify report timezone (e.g. 'auto', 'UTC', 'Asia/Shanghai', '+8', 'America/New_York', etc. default: 'auto')"
    )
    parser.add_argument(
        "-v", "--version",
        action="version",
        version=f"%(prog)s {__version__}"
    )

    args = parser.parse_args()

    print("⏳ Scanning Antigravity SQLite conversation databases...")
    res = generate_html_report(db_pattern=args.db_pattern, output_path=args.output, timezone=args.timezone)

    print("=================================================================")
    print(f"✅ HTML Report successfully generated at: {res['output_path']}")
    print(f"   Total Conversations: {res['conversations']}")
    print(f"   Total LLM Turns:     {res['turns']:,}")
    print(f"   Total Tokens:        {res['total_tokens']:,}")
    print(f"   Actual Cost (Flash): ${res['actual_cost']:.4f} USD")
    print(f"   Saved via Caching:   ${res['savings']:.4f} USD (Original: ${res['orig_cost']:.4f})")
    print(f"   Throughput Metrics:  Avg TPS={res['avg_tps']:.1f} tok/s (Peak={res['peak_tps']:.1f}), Avg QPM={res['avg_qpm']:.1f} req/m (Peak={res['peak_qpm']})")
    print("=================================================================")
    print(f"👉 To view the report, run: open {res['output_path']}")

    if args.open:
        try:
            subprocess.run(["open", res["output_path"]], check=False)
        except Exception:
            pass

if __name__ == "__main__":
    main()
