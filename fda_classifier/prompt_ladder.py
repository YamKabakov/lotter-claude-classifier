"""
The prompt-quality experiment: one model, the same devices, a ladder of prompts
P0..P5 where each prompt is the one before it plus one addition. Any change in
accuracy between two steps is caused by that addition.

    P0 labels only        the field names and allowed labels, nothing else
    P1 + definitions      the paper's definition and an example for every label
    P2 + task framing     every device is AI; label the AI component, not the hardware;
                          find and quote the indications for use first   (the pilot's Prompt 1)
    P3 + rules & mixups   no repeated labels, be conservative, 8 "common mixups"
                                                                          (the pilot's Prompt 2; the default prompt)
    P4 + worked examples  16 real devices with the reference labels (dev set only)
    P5 + conventions      how the authors label edge cases, plus a decision order
                          (written from dev-set errors only)

Commands:
    python fda_classifier/prompt_ladder.py show                      # the ladder and which runs exist for it
    python fda_classifier/prompt_ladder.py smoke                     # 2 pilot devices per prompt (Haiku)
    python fda_classifier/prompt_ladder.py run                       # every prompt, all devices, Haiku (resumes)
    python fda_classifier/prompt_ladder.py run --backend ollama --models qwen3:4b-instruct
    python fda_classifier/prompt_ladder.py score                     # writes outputs/prompt_ladder/results.xlsx

`run` takes --steps P0 P1 ... to run only some prompts, and --workers N like
claude_code_runner.py. A prompt that was already run with the same model and
effort is resumed, not rerun: P3 is the default prompt, so the earlier full run
already counts for it.

results.xlsx has an Accuracy sheet and, per model, a comparison sheet laid out
like a run's results.xlsx: Lotter's labels, then one block per prompt.
Accuracy is on the 758 held-out test devices in split.json, because P4 and P5
were written by looking at the 258 dev devices. A field counts as correct when
the set of labels equals Lotter's exactly.
"""

import argparse
import hashlib
import json
import math
import random
from collections import defaultdict

from openpyxl import Workbook
from openpyxl.styles import Font

from build_workbook import FIELDS, _write_comparison, read_lotter
from claude_runner import EFFORT, HERE, PILOT_SUBMISSIONS, RUNS_DIR
from schema import Device

PROMPTS = HERE / "prompts"
OUT = HERE / "outputs" / "prompt_ladder"
SPLIT_FILE = HERE / "split.json"

LADDER = [
    ("P0", "P0_labels_only.txt", "Labels only"),
    ("P1", "P1_definitions.txt", "+ Definitions"),
    ("P2", "P2_task_framing.txt", "+ Task framing"),
    ("P3", "P3_rules_and_mixups.txt", "+ Rules & mixups"),
    ("P4", "P4_worked_examples.txt", "+ Worked examples"),
    ("P5", "P5_conventions.txt", "+ Conventions"),
]
DEFAULT_CLAUDE = ["claude-haiku-5-5"]
SCORE_FIELDS = ["data_type", "clinical_function", "ai_function", "ai_subclass", "all_four"]


def sha(path):
    return hashlib.sha256(path.read_text(encoding="utf-8").encode()).hexdigest()


def manifests():
    for p in sorted(RUNS_DIR.glob("*")):
        m = p / "manifest.json"
        if m.exists() and not p.name.startswith("smoke_"):
            man = json.loads(m.read_text())
            if man.get("set") != "new":  # FDA-list devices Lotter lacks: no labels, not part of the ladder
                yield p, man


def runs_for(prompt_sha):
    """{model: run_dir} for every run of this prompt (the latest run wins per model)."""
    found = {}
    for p, m in manifests():
        if m["prompt_sha256"] == prompt_sha and m.get("effort") in (EFFORT, "n/a"):
            for model in m["models"]:
                if (p / f"results_{model}.jsonl").exists():
                    found[model] = p
    return found


# ---------------------------------------------------------------- dev/test split


def cmd_split(a):
    """Write split.json once: 25% dev (always including the 29 pilot devices), 75% test,
    stratified by Lotter's AI_function_subclass, seeded. Never regenerate it once
    prompts have been written from dev."""
    if SPLIT_FILE.exists():
        raise SystemExit(f"{SPLIT_FILE.name} already exists.")
    by_label = defaultdict(list)
    for sub, rec in read_lotter().items():
        by_label[rec["AI_function_subclass"]].append(sub)
    rng = random.Random(4572)
    dev = []
    for label in sorted(by_label):
        subs = sorted(by_label[label])
        rng.shuffle(subs)
        want = round(len(subs) * 0.25)
        if len(subs) >= 2:
            want = min(max(want, 1), len(subs) - 1)  # at least one in each set
        fixed = [s for s in subs if s in PILOT_SUBMISSIONS]
        dev += fixed + [s for s in subs if s not in fixed][: max(0, want - len(fixed))]
    test = sorted(set(s for v in by_label.values() for s in v) - set(dev))
    SPLIT_FILE.write_text(json.dumps({"seed": 4572, "dev_fraction": 0.25, "stratified_by": "AI_function_subclass",
                                      "dev": sorted(dev), "test": test}, indent=1))
    print(f"dev {len(dev)}, test {len(test)} -> {SPLIT_FILE}")


# ---------------------------------------------------------------- running


def cmd_show(a):
    for step, fname, desc in LADDER:
        path = PROMPTS / fname
        runs = runs_for(sha(path))
        n = len(path.read_text(encoding="utf-8").split())
        have = ", ".join(f"{m} ({d.name})" for m, d in runs.items()) or "-"
        print(f"{step}  {desc:20s} {n:5d} words   runs: {have}")


def selected(a):
    return [s for s in LADDER if not a.steps or s[0] in a.steps]


def cmd_run(a):
    for step, fname, desc in selected(a):
        print(f"\n================ {step} {desc} ({fname})")
        path = PROMPTS / fname
        if a.backend == "ollama":
            import ollama_runner

            ollama_runner.cmd_run(argparse.Namespace(
                models=a.models, set="all", prompt=str(path), num_ctx=a.num_ctx,
                host=a.host, run=None, new=False))
            continue
        import claude_code_runner

        # Resume the run that already used this prompt (and effort), else start a new one.
        prev = None
        for p, m in manifests():
            if m.get("via") == "claude-code" and m["prompt_sha256"] == sha(path) and m["effort"] == EFFORT:
                prev = p
        claude_code_runner.cmd_run(argparse.Namespace(
            models=a.models, set="all", effort=EFFORT, prompt=str(path), workers=a.workers,
            run=prev.name if prev else None, new=prev is None))


def cmd_smoke(a):
    if a.backend == "ollama":
        import ollama_runner

        for step, fname, desc in selected(a):
            print(f"\n================ {step} {desc}")
            ollama_runner.cmd_smoke(argparse.Namespace(
                models=a.models, prompt=str(PROMPTS / fname), num_ctx=a.num_ctx, host=a.host))
        return
    import claude_code_runner

    for step, fname, desc in selected(a):
        print(f"\n================ {step} {desc}")
        claude_code_runner.cmd_smoke(argparse.Namespace(
            models=a.models, effort=EFFORT, prompt=str(PROMPTS / fname), workers=1))


# ---------------------------------------------------------------- scoring


def labels(value):
    if isinstance(value, list):
        return frozenset(v.strip().lower() for v in value)
    return frozenset(v.strip().lower() for v in str(value or "").split("|") if v.strip())


def read_devices(run_dir, model):
    out = {}
    for line in (run_dir / f"results_{model}.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line) if line.strip() else {}
        if "device" in r:
            out[r["submission_number"]] = Device.model_validate(r["device"])
    return out


def wilson(k, n, z=1.96):
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h


def mcnemar(b, c):
    """Exact two-sided McNemar p-value from the discordant counts b and c."""
    n = b + c
    if n == 0:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n)


def write_accuracy(ws, rows, n_dev):
    """The Accuracy sheet: one plain table, one row per model x prompt."""
    from openpyxl.styles import Alignment, Border, PatternFill, Side

    thin = Side(style="thin", color="BFBFBF")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    ws.title = "Accuracy"

    cols = ["Model", "Prompt", "Test devices", "data_type", "clinical_function", "ai_function",
            "ai_subclass", "All four"]
    for c, name in enumerate(cols, 1):
        cell = ws.cell(1, c, name)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", start_color="D9E1F2", end_color="D9E1F2")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = box
    ws.row_dimensions[1].height = 30

    for i, r in enumerate(rows, 2):
        values = [r["model"], r["prompt"], r["n"], *[v / 100 for v in r["pct"]]]
        for c, v in enumerate(values, 1):
            cell = ws.cell(i, c, v)
            cell.border = box
            cell.alignment = Alignment(horizontal="left" if c <= 2 else "center")
            if 4 <= c <= 8:
                cell.number_format = "0.0%"

    end = len(rows) + 3
    notes = [
        f"Accuracy = exact match with Lotter's labels on the held-out test devices "
        f"(the {n_dev} dev devices used to write P4 and P5 are not scored).",
    ]
    for k, text in enumerate(notes):
        ws.cell(end + k, 1, text).font = Font(italic=True, color="595959")

    for c, w in zip("ABCDEFGH", [20, 22, 9, 11, 11, 11, 11, 10]):
        ws.column_dimensions[c].width = w
    ws.freeze_panes = "A2"


def cmd_score(a):
    lotter = read_lotter()
    split = json.loads(SPLIT_FILE.read_text())
    where = {s: "dev" for s in split["dev"]} | {s: "test" for s in split["test"]}
    test = [s for s in split["test"] if s in lotter]

    devices = defaultdict(dict)  # model -> step -> {sub: Device}
    for step, fname, _ in LADDER:
        for model, rd in runs_for(sha(PROMPTS / fname)).items():
            devices[model][step] = {s: d for s, d in read_devices(rd, model).items() if s in lotter}
    if not devices:
        raise SystemExit("No runs found for any ladder prompt yet; use `run` first.")

    def ok(sub, dev):
        r = {attr: labels(getattr(dev, attr)) == labels(lotter[sub][col]) for col, attr in FIELDS}
        r["all_four"] = all(r.values())
        return r

    names = {s: f"{s} {d}" for s, _, d in LADDER}
    rows = []
    print(f"{'model':22s} {'prompt':22s} {'n':>4s} " + " ".join(f"{f[:10]:>10s}" for f in SCORE_FIELDS) + "   vs previous prompt")
    for model in sorted(devices):
        prev = None
        for step, _, _ in LADDER:
            got = devices[model].get(step)
            if got is None:
                continue
            res = {s: ok(s, d) for s, d in got.items() if s in test}
            n = len(res)
            pct = [100 * sum(r[f] for r in res.values()) / n for f in SCORE_FIELDS]
            lo, hi = wilson(sum(r["ai_subclass"] for r in res.values()), n)
            fixed = broken = p = None
            if prev:
                both = [s for s in res if s in prev]
                fixed = sum(res[s]["ai_subclass"] and not prev[s]["ai_subclass"] for s in both)
                broken = sum(prev[s]["ai_subclass"] and not res[s]["ai_subclass"] for s in both)
                p = mcnemar(broken, fixed)
            rows.append({"model": model, "prompt": names[step], "n": n, "pct": pct,
                         "ci": (100 * lo, 100 * hi), "fixed": fixed, "broken": broken, "p": p})
            print(f"{model:22s} {names[step]:22s} {n:4d} " + " ".join(f"{x:10.1f}" for x in pct)
                  + (f"   +{fixed} fixed / -{broken} broken, p={p:.3g}" if prev else ""))
            prev = res
    wb = Workbook()
    write_accuracy(wb.active, rows, len(split["dev"]))

    # One comparison sheet per model, like a run's results.xlsx, with a block per prompt.
    for model in sorted(devices):
        steps = [s for s, _, _ in LADDER if s in devices[model]]
        results = {(names[s], sub): d for s in steps for sub, d in devices[model][s].items()}
        subs = [s for s in lotter if any((names[st], s) in results for st in steps)]
        ws = wb.create_sheet(model[:31])
        _write_comparison(ws, [lotter[s] for s in subs], [names[s] for s in steps], results)
        col = ws.max_column + 1
        ws.cell(1, col, "split").font = Font(bold=True)
        for i, s in enumerate(subs):
            ws.cell(3 + i, col, where.get(s, ""))

    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "results.xlsx"
    wb.save(path)
    print(f"Results: {path.relative_to(HERE.parent)}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("step", choices=["show", "smoke", "run", "score", "split"])
    p.add_argument("--steps", nargs="+", choices=[s for s, _, _ in LADDER])
    p.add_argument("--backend", choices=["claude", "ollama"], default="claude")
    p.add_argument("--models", nargs="+")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--num-ctx", type=int, default=32768)
    p.add_argument("--host", default="http://localhost:11434")
    a = p.parse_args()
    if a.models is None:
        a.models = ["qwen3:4b-instruct"] if a.backend == "ollama" else DEFAULT_CLAUDE
    globals()[f"cmd_{a.step}"](a)


if __name__ == "__main__":
    main()
