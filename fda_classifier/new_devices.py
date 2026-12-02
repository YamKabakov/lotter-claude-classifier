"""
The devices on the FDA's current AI-enabled device list that the Lotter database
doesn't have (most were authorized after Lotter's cutoff, 2024-09-27).

    python fda_classifier/new_devices.py        # download the FDA list, write data/fda_new_devices.csv

The runners use the CSV with `--set new`:

    python fda_classifier/claude_runner.py prepare --set new                 # download + extract summaries
    python fda_classifier/claude_code_runner.py run --set new --new \\
        --models claude-haiku-5-5 --prompt fda_classifier/prompts/P5_conventions.txt

PMA supplements (P140011/S008 etc.) are left out: the FDA publishes no summary
document for them, and Lotter has none either.
"""

import csv
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import requests
from openpyxl import load_workbook

HERE = Path(__file__).parent
FDA_LIST_URL = "https://www.fda.gov/media/178540/download?attachment"  # the Excel version of the list
LIST_PAGE = "https://www.fda.gov/medical-devices/artificial-intelligence-enabled-medical-devices/list-artificial-intelligence-enabled-medical-devices"
NEW_CSV = HERE.parent / "data" / "fda_new_devices.csv"
LOTTER_CUTOFF = datetime(2024, 9, 27)  # latest decision date in the Lotter database
COLUMNS = ["submission_number", "decision_date", "device", "company", "lead_panel",
           "primary_product_code", "after_lotter_cutoff"]


def new_submissions() -> list[str]:
    if not NEW_CSV.exists():
        sys.exit(f"{NEW_CSV.name} is missing; run `python fda_classifier/new_devices.py` first.")
    with open(NEW_CSV, newline="", encoding="utf-8") as f:
        return [r["submission_number"] for r in csv.DictReader(f)]


def new_device_rows() -> dict:
    """{SUBMISSION: row} from the CSV, with the column names build_workbook expects."""
    if not NEW_CSV.exists():
        return {}
    with open(NEW_CSV, newline="", encoding="utf-8") as f:
        return {r["submission_number"]: r for r in csv.DictReader(f)}


def fda_list() -> list[dict]:
    r = requests.get(FDA_LIST_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
    r.raise_for_status()
    with tempfile.NamedTemporaryFile(suffix=".xlsx") as tmp:
        tmp.write(r.content)
        tmp.flush()
        rows = list(load_workbook(tmp.name, read_only=True).active.iter_rows(values_only=True))
    out = []
    for date, sub, device, company, panel, code, *_ in rows[1:]:
        if not sub:
            continue
        m = re.search(r'"([^"]+)"\)\s*$', str(sub))  # =HYPERLINK("...", "K253628")
        out.append({
            "submission_number": (m.group(1) if m else str(sub)).strip().upper(),
            "decision_date": datetime.strptime(date, "%m/%d/%Y") if isinstance(date, str) else date,
            "device": device, "company": company, "lead_panel": panel, "primary_product_code": code,
        })
    return out


def main():
    from claude_runner import lotter_submissions

    fda = fda_list()
    lotter = set(lotter_submissions())
    new = [d for d in fda if d["submission_number"] not in lotter]
    supplements = [d for d in new if "/" in d["submission_number"]]
    new = sorted((d for d in new if "/" not in d["submission_number"]), key=lambda d: (d["decision_date"], d["submission_number"]))
    with open(NEW_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        for d in new:
            w.writerow({**d, "decision_date": d["decision_date"].date().isoformat(),
                        "after_lotter_cutoff": int(d["decision_date"] > LOTTER_CUTOFF)})
    after = sum(d["decision_date"] > LOTTER_CUTOFF for d in new)
    print(f"FDA list: {len(fda)} devices (latest decision {max(d['decision_date'] for d in fda):%Y-%m-%d})")
    print(f"Not in Lotter: {len(new) + len(supplements)}; {len(supplements)} PMA supplements left out (no summary)")
    print(f"Wrote {len(new)} to {NEW_CSV.relative_to(HERE.parent)}: {after} after Lotter's cutoff, {len(new) - after} before")
    gone = lotter - {d["submission_number"] for d in fda}
    if gone:
        print(f"In Lotter but no longer on the FDA list: {', '.join(sorted(gone))}")


if __name__ == "__main__":
    main()
