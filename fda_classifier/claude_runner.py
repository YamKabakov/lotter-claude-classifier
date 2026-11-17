"""
Run Claude models over the Lotter devices with the Message Batches API (50% price).

Steps, in order (only steps 3-6 need an API key):

    python fda_classifier/claude_runner.py prepare             # 1. download + extract every summary (no key)
    python fda_classifier/claude_runner.py estimate            # 2. rough cost per model (no key)
    python fda_classifier/claude_runner.py smoke               # 3. 2 live calls per model: key, schema, real token use
    python fda_classifier/claude_runner.py submit              # 4. one batch per model, all devices
    python fda_classifier/claude_runner.py status              # 5. check progress (batches take up to 24 h)
    python fda_classifier/claude_runner.py collect             # 6. save results + comparison workbook

Options (any step):
    --models claude-opus-5-5 claude-haiku-5-5   default: MODELS below
    --set pilot|all                             29 pilot devices or all 1,016 Lotter devices (default all)
    --effort low|medium|high|xhigh|max          thinking effort, same for every model (default EFFORT)
    --prompt path/to/prompt.txt                 default prompt_updated.txt (the pilot's Prompt 2)
    --run <run_id>                              status/collect a specific run (default: the latest)

The key is read from ANTHROPIC_API_KEY, or from fda_classifier/.env (a line
ANTHROPIC_API_KEY=sk-ant-...), which git ignores.

Requests are identical to the pilot's: the prompt as the system prompt and
"DOCUMENT TEXT:\\n\\n<summary text>" as the user message, using the same text cache.
The answer is constrained to the Device schema with structured outputs.

Each run lives in outputs/claude_runs/<run_id>/ (settings, batch ids, raw results).
collect also writes outputs/json/<submission>_<model>.json and outputs/xlsx/comparison_<timestamp>.xlsx via build_workbook.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import get_args

from openpyxl import load_workbook

from schema import PDF_DIR, TXT_DIR, Device
from fetch_fda import pdf_to_txt
from json_handling import json_path, save_json

HERE = Path(__file__).parent
LOTTER_XLSX = HERE.parent / "data" / "41746_2025_1800_MOESM2_ESM.xlsx"
PROMPT_FILE = HERE / "prompt_updated.txt"
RUNS_DIR = HERE / "outputs" / "claude_runs"
JSON_DIR = HERE / "outputs" / "json"

MODELS = ["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
EFFORT = "medium"
MAX_TOKENS = 16000  # thinking counts toward this; the JSON answer itself is ~300 tokens

# Standard $ per 1M tokens (input, output). Batches cost half of this.
PRICES = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
BATCH_DISCOUNT = 0.5

# The 29 pilot devices: every data_type, clinical_function, ai_function and subclass
# (and each observed combination of them) at least twice in the Lotter workbook.
PILOT_SUBMISSIONS = [
    "K241582", "K233826", "K221203", "K212219", "K240465",
    "K212336", "K080896", "K043341", "DEN230036", "K181916",
    "K240993", "K033840", "K003301", "K240697", "K233984",
    "K241329", "K232035", "K241480", "K242292", "DEN160026",
    "K241380", "K241496", "K233662", "K233209", "K232491",
    "K233687", "K232799", "DEN210022", "K142918",
]


# ---------------------------------------------------------------- inputs


def lotter_submissions() -> list[str]:
    wb = load_workbook(LOTTER_XLSX, read_only=True, data_only=True)
    rows = wb["database"].iter_rows(values_only=True)
    col = next(rows).index("submission_number")
    subs = [str(r[col]).strip().upper() for r in rows if r[col]]
    wb.close()
    return subs


def submissions_for(which: str) -> list[str]:
    return PILOT_SUBMISSIONS if which == "pilot" else lotter_submissions()


def text_for(sub: str) -> str | None:
    p = TXT_DIR / f"{sub}.txt"
    return p.read_text(encoding="utf-8") if p.exists() else None


def output_schema() -> dict:
    """JSON schema for Device, in the form structured outputs accepts."""
    f = Device.model_fields

    def enum(name):
        return {"type": "string", "enum": list(get_args(f[name].annotation))}

    def enum_list(name):
        (item,) = get_args(f[name].annotation)
        return {"type": "array", "items": {"type": "string", "enum": list(get_args(item))}, "minItems": 1}

    props = {
        "ifu_quote": {"type": "string"},
        "data_type": enum("data_type"),
        "clinical_function": enum("clinical_function"),
        "ai_function": enum_list("ai_function"),
        "ai_subclass": enum_list("ai_subclass"),
        "confidence": enum("confidence"),
        "notes": {"type": "string"},
    }
    assert set(props) == set(f), "output_schema is out of sync with Device"
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def request_params(model: str, prompt: str, txt: str, effort: str) -> dict:
    # Thinking is left at each model's default (adaptive / always on); effort sets its depth.
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": [{"type": "text", "text": prompt, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": f"DOCUMENT TEXT:\n\n{txt}"}],
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": output_schema()}},
    }


def parse_message(msg) -> tuple[Device | None, str | None]:
    """(Device, None) on success, (None, reason) otherwise."""
    if msg.stop_reason == "refusal":
        cat = getattr(msg.stop_details, "category", None) if msg.stop_details else None
        return None, f"refusal ({cat})"
    if msg.stop_reason == "max_tokens":
        return None, "hit max_tokens"
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        return Device.model_validate_json(text), None
    except Exception as e:  # validation or JSON error
        return None, f"invalid output: {e}"


# ---------------------------------------------------------------- client


def client():
    import anthropic

    env = HERE / ".env"
    if not os.environ.get("ANTHROPIC_API_KEY") and env.exists():
        for line in env.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() == "ANTHROPIC_API_KEY" and v.strip():
                os.environ["ANTHROPIC_API_KEY"] = v.strip().strip("'\"")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("No API key: export ANTHROPIC_API_KEY=sk-ant-... or put it in fda_classifier/.env")
    return anthropic.Anthropic(max_retries=5)


# ---------------------------------------------------------------- steps


def cmd_prepare(a):
    subs = submissions_for(a.set)
    missing = []
    for i, sub in enumerate(subs, 1):
        if text_for(sub):
            continue
        print(f"[{i}/{len(subs)}] {sub}")
        try:
            pdf_to_txt(PDF_DIR / f"{sub}.pdf", TXT_DIR)
            time.sleep(0.5)  # be polite to accessdata.fda.gov
        except Exception as e:
            print(f"  failed: {e}")
        if not text_for(sub):
            missing.append(sub)
    have = len(subs) - len(missing)
    print(f"\nText ready for {have}/{len(subs)} submissions.")
    out = HERE / "outputs" / "missing_text.txt"
    out.unlink(missing_ok=True)
    if missing:
        out.parent.mkdir(exist_ok=True)
        out.write_text("\n".join(missing) + "\n")
        print(f"Missing ({len(missing)}) listed in {out.relative_to(HERE.parent)}; they are skipped on submit.")


def cmd_estimate(a):
    prompt = Path(a.prompt).read_text(encoding="utf-8")
    texts = [t for s in submissions_for(a.set) if (t := text_for(s))]
    # ~3.5 characters per token for this kind of English text; a rough figure.
    in_tok = sum(len(prompt) + len(t) for t in texts) / 3.5
    out_per = a.out_tokens
    print(f"{len(texts)} devices with text, ~{in_tok / 1e6:.1f}M input tokens per model")
    print(f"assuming ~{out_per} output tokens per device (thinking + JSON); `smoke` measures the real figure\n")
    total = 0
    for m in a.models:
        pin, pout = PRICES.get(m, (float("nan"),) * 2)
        cost = BATCH_DISCOUNT * (in_tok * pin + len(texts) * out_per * pout) / 1e6
        total += cost
        print(f"  {m:20s} ~${cost:7.2f}  (batch price)")
    print(f"  {'total':20s} ~${total:7.2f}")


def cmd_smoke(a):
    c = client()
    prompt = Path(a.prompt).read_text(encoding="utf-8")
    subs = [s for s in PILOT_SUBMISSIONS if text_for(s)][:2]
    for m in a.models:
        print(f"\n##### {m}")
        outs = []
        for sub in subs:
            msg = c.messages.create(**request_params(m, prompt, text_for(sub), a.effort))
            dev, err = parse_message(msg)
            u = msg.usage
            outs.append(u.output_tokens)
            label = err or f"{dev.data_type} / {dev.clinical_function} / {'|'.join(dev.ai_function)} / {'|'.join(dev.ai_subclass)}"
            print(f"  {sub}: {label}")
            print(f"    tokens in={u.input_tokens} cache_read={u.cache_read_input_tokens} out={u.output_tokens}  request_id={msg._request_id}")
        print(f"  avg output tokens: {sum(outs) / len(outs):.0f}  (pass --out-tokens to `estimate` for a better cost figure)")


def cmd_submit(a):
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    c = client()
    prompt = Path(a.prompt).read_text(encoding="utf-8")
    subs = [s for s in submissions_for(a.set) if text_for(s)]
    run_id = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True)
    manifest = {
        "run_id": run_id,
        "set": a.set,
        "effort": a.effort,
        "max_tokens": MAX_TOKENS,
        "prompt_file": str(Path(a.prompt).resolve().relative_to(HERE.parent)),
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "submissions": subs,
        "batches": {},
    }
    (run_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    for m in a.models:
        reqs = [
            Request(custom_id=s, params=MessageCreateParamsNonStreaming(**request_params(m, prompt, text_for(s), a.effort)))
            for s in subs
        ]
        b = c.messages.batches.create(requests=reqs)
        manifest["batches"][m] = b.id
        print(f"{m}: batch {b.id} ({len(reqs)} requests)")
        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))  # saved after each, in case one fails
    print(f"\nRun {run_id} submitted. Check with: python fda_classifier/claude_runner.py status")


def _run_dir(run):
    if run:
        return RUNS_DIR / run
    runs = sorted(p for p in RUNS_DIR.glob("*") if (p / "manifest.json").exists())
    if not runs:
        sys.exit("No runs yet; use `submit` first.")
    return runs[-1]


def cmd_status(a):
    c = client()
    rd = _run_dir(a.run)
    man = json.loads((rd / "manifest.json").read_text())
    print(f"Run {man['run_id']} ({len(man['submissions'])} devices, effort {man['effort']})")
    for m, bid in man["batches"].items():
        b = c.messages.batches.retrieve(bid)
        n = b.request_counts
        print(f"  {m:20s} {b.processing_status:12s} processing={n.processing} succeeded={n.succeeded} errored={n.errored} expired={n.expired}")


def cmd_collect(a):
    from build_workbook import build_workbook

    c = client()
    rd = _run_dir(a.run)
    man = json.loads((rd / "manifest.json").read_text())
    collected = []
    for m, bid in man["batches"].items():
        b = c.messages.batches.retrieve(bid)
        if b.processing_status != "ended":
            print(f"{m}: still {b.processing_status}, skipped (collect again later)")
            continue
        ok, failed, tin, tout = 0, [], 0, 0
        with open(rd / f"results_{m}.jsonl", "w", encoding="utf-8") as raw:
            for r in c.messages.batches.results(bid):
                row = {"submission_number": r.custom_id, "model": m, "result_type": r.result.type}
                if r.result.type == "succeeded":
                    msg = r.result.message
                    tin += msg.usage.input_tokens + (msg.usage.cache_read_input_tokens or 0) + (msg.usage.cache_creation_input_tokens or 0)
                    tout += msg.usage.output_tokens
                    row["stop_reason"] = msg.stop_reason
                    row["usage"] = msg.usage.to_dict()
                    dev, err = parse_message(msg)
                    if dev:
                        save_json(dev, json_path(JSON_DIR, r.custom_id, m))
                        row["device"] = dev.model_dump()
                        ok += 1
                    else:
                        row["error"] = err
                        failed.append(r.custom_id)
                else:
                    row["error"] = str(getattr(r.result, "error", r.result.type))
                    failed.append(r.custom_id)
                raw.write(json.dumps(row) + "\n")
        pin, pout = PRICES.get(m, (0, 0))
        cost = BATCH_DISCOUNT * (tin * pin + tout * pout) / 1e6
        print(f"{m}: {ok} classified, {len(failed)} failed, ~${cost:.2f} (in={tin:,} out={tout:,} tokens)")
        if failed:
            print(f"  failed: {' '.join(failed[:20])}{' ...' if len(failed) > 20 else ''}")
        collected.append(m)
    if collected:
        print(f"\nWorkbook: {build_workbook(man['submissions'], collected)}")
        print(f"Raw results: {rd.relative_to(HERE.parent)}/results_<model>.jsonl")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("step", choices=["prepare", "estimate", "smoke", "submit", "status", "collect"])
    p.add_argument("--models", nargs="+", default=MODELS)
    p.add_argument("--set", choices=["pilot", "all"], default="all")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], default=EFFORT)
    p.add_argument("--prompt", default=str(PROMPT_FILE))
    p.add_argument("--run")
    p.add_argument("--out-tokens", type=int, default=2000, help="estimate: assumed output tokens per device")
    a = p.parse_args()
    globals()[f"cmd_{a.step}"](a)


if __name__ == "__main__":
    main()
