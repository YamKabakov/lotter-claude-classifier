"""
Build a run's combined results workbook.

    build_workbook(run_dir, ["K043341", "P940029"], ["claude-opus-5-5", "claude-haiku-5-5"])

Reads <run_dir>/results_<model>.jsonl for each model and writes <run_dir>/results.xlsx
with one sheet: the original Lotter labels on the left, then one colored block per
model. A model label that partly matches the original (some items in common, too
many or too few listed) is highlighted yellow; one with nothing in common is bold
red. Submissions with no result for any of the models are left out.
"""

import json

from datetime import datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from schema import Device

HERE = Path(__file__).parent
XLSX = HERE.parent / "data" / "41746_2025_1800_MOESM2_ESM.xlsx"

# (column in the Lotter workbook, attribute on Device)
FIELDS = [
    ("data_type", "data_type"),
    ("clinical_function", "clinical_function"),
    ("AI_function", "ai_function"),
    ("AI_function_subclass", "ai_subclass"),
]

ORIGINAL_COLOR = "EDEDED"
# Light background per model, in the order the models are given.
MODEL_COLORS = ["DDEBF7", "FCE4D6", "E2EFDA", "D9F2F0", "E4DFEC", "DEEAF6", "FDE9D9"]
PARTIAL_COLOR = "FFFF66"  # yellow, kept out of MODEL_COLORS so it always means "partial"
RED_BOLD = Font(bold=True, color="C00000")


def _show(value):
    """A label as text; lists (ai_function, ai_subclass) are joined with '|'."""
    if value is None:
        return ""
    if isinstance(value, list):
        return "|".join(sorted(value))
    return str(value)


def _relation(model_label, original_label):
    """How a model's label compares with the original, as '|'-separated item sets.

    'same'    - identical items (ignoring case and order)
    'partial' - some items in common but not all (too many or too few listed)
    'differ'  - nothing in common
    """
    norm = lambda s: {x.strip().lower() for x in s.split("|") if x.strip()}
    a, b = norm(model_label), norm(original_label)
    if a == b:
        return "same"
    return "partial" if a & b else "differ"


def _fill(color):
    return PatternFill("solid", start_color=color, end_color=color)


def _mark(cell, relation):
    """Partial match: yellow background. No overlap: bold red text. Same: unchanged."""
    if relation == "partial":
        cell.fill = _fill(PARTIAL_COLOR)
    elif relation == "differ":
        cell.font = RED_BOLD


def read_lotter(path=XLSX, sheet="database"):
    """The Lotter sheet as {SUBMISSION_NUMBER: row dict}. Uses openpyxl only (no pandas)."""
    wb = load_workbook(path, read_only=True, data_only=True)
    it = wb[sheet].iter_rows(values_only=True)
    columns = list(next(it))
    by_sub = {}
    for values in it:
        rec = dict(zip(columns, values))
        by_sub[str(rec["submission_number"]).strip().upper()] = rec
    wb.close()
    return by_sub


def _write_comparison(ws, rows, models, results):
    """Original labels, then one block of columns per model (colored by model)."""
    model_cols = [attr for _, attr in FIELDS] + ["confidence", "notes"]
    blocks = [("Original (Lotter)", ORIGINAL_COLOR, [c for c, _ in FIELDS])]
    blocks += [
        (m, MODEL_COLORS[i % len(MODEL_COLORS)], model_cols)
        for i, m in enumerate(models)
    ]

    # Row 1: group titles (merged over each block); row 2: column names.
    ws.cell(1, 1, "submission_number")
    ws.cell(1, 2, "device")
    ws.merge_cells(start_row=1, start_column=1, end_row=2, end_column=1)
    ws.merge_cells(start_row=1, start_column=2, end_row=2, end_column=2)
    col = 3
    block_start = {}
    for title, color, names in blocks:
        block_start[title] = col
        ws.cell(1, col, title)
        ws.merge_cells(
            start_row=1, start_column=col, end_row=1, end_column=col + len(names) - 1
        )
        for k, name in enumerate(names):
            ws.cell(2, col + k, name)
            for r in (1, 2):
                ws.cell(r, col + k).fill = _fill(color)
        col += len(names)
    for c in range(1, col):
        for r in (1, 2):
            ws.cell(r, c).font = Font(bold=True)
            ws.cell(r, c).alignment = Alignment(horizontal="center", vertical="center")

    # Data rows
    for i, rec in enumerate(rows):
        r = 3 + i
        sub = str(rec["submission_number"]).strip().upper()
        ws.cell(r, 1, sub)
        ws.cell(r, 2, rec["device"])
        originals = [_show(rec[c]) for c, _ in FIELDS]
        start = block_start["Original (Lotter)"]
        for k, v in enumerate(originals):
            ws.cell(r, start + k, v).fill = _fill(ORIGINAL_COLOR)
        for m_idx, m in enumerate(models):
            color = MODEL_COLORS[m_idx % len(MODEL_COLORS)]
            start = block_start[m]
            device = results.get((m, sub))
            if device is None:
                values = [""] * len(model_cols)
            else:
                values = [_show(getattr(device, a)) for _, a in FIELDS]
                values += [device.confidence, device.notes]
            for k, v in enumerate(values):
                cell = ws.cell(r, start + k, v)
                cell.fill = _fill(color)
                if device is not None and k < len(FIELDS) and originals[k]:
                    _mark(cell, _relation(v, originals[k]))

    for c in range(1, col):
        ws.column_dimensions[get_column_letter(c)].width = 60 if ws.cell(2, c).value == "notes" else 24
    ws.column_dimensions["B"].width = 34
    ws.freeze_panes = "C3"


def read_results(run_dir, models) -> dict:
    """{(model, submission): Device} from the run's results_<model>.jsonl files."""
    results = {}
    for m in models:
        path = Path(run_dir) / f"results_{m}.jsonl"
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line) if line.strip() else {}
            if "device" in row:
                results[(m, row["submission_number"])] = Device.model_validate(row["device"])
    return results


def build_workbook(run_dir, batch: list[str], models: list[str]) -> Path:
    """Write <run_dir>/results.xlsx for the submissions in `batch` and return its path."""
    subs = [str(s).strip().upper() for s in batch]
    by_sub = read_lotter()
    # Devices from the current FDA list that Lotter lacks: no reference labels (blank columns).
    from new_devices import new_device_rows

    for s, rec in new_device_rows().items():
        by_sub.setdefault(s, {**rec, **{c: None for c, _ in FIELDS}})
    results = read_results(run_dir, models)
    models = [m for m in models if any(k[0] == m for k in results)]
    done = [s for s in subs if s in by_sub and any((m, s) in results for m in models)]
    wb = Workbook()
    ws = wb.active
    ws.title = "Comparison"
    _write_comparison(ws, [by_sub[s] for s in done], models, results)
    path = Path(run_dir) / "results.xlsx"
    try:
        wb.save(path)
    except PermissionError:
        print(f"  (couldn't save {path}; is it open in Excel? Close it and run again.)")
    return path
