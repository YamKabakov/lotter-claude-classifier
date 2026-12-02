"""
Run a local model through Ollama over the Lotter devices, with the same prompt,
document text and output schema as the Claude runners.

    ollama serve                                   # in another terminal (the Ollama app does this too)
    ollama pull qwen3:4b-instruct
    python fda_classifier/ollama_runner.py run --models qwen3:4b-instruct --prompt fda_classifier/prompts/P0_labels_only.txt
    python fda_classifier/ollama_runner.py status

Each call is the prompt as the system message and "DOCUMENT TEXT:\\n\\n<summary>"
as the user message, with Ollama's structured output (`format` = the Device JSON
schema) and temperature 0. Runs resume like claude_code_runner.py: stop with Ctrl+C
and run again; finished devices are skipped and failed ones retried.

The context window is set with --num-ctx (default 32768 tokens, enough for about
90% of summaries). A longer document is cut by Ollama; those rows get
"truncated": true in the jsonl so they can be reported or left out.

Output goes to outputs/claude_runs/<run_id>_ollama/ in the same layout as the
Claude runs, so prompt_ladder.py and build_workbook.py read it the same way.
Model tags are written with ':' replaced by '-' (e.g. qwen3-4b-instruct) because
Windows doesn't allow ':' in file names.
"""

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from claude_runner import HERE, PROMPT_FILE, RUNS_DIR, output_schema, submissions_for, text_for
from claude_code_runner import done_subs, print_status
from schema import Device

MAX_ATTEMPTS = 3


def label(tag):
    return tag.replace(":", "-").replace("/", "-")


def post(host, path, body=None, timeout=1800):
    req = urllib.request.Request(
        host.rstrip("/") + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def classify(a, tag, prompt, sub):
    body = {
        "model": tag,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"DOCUMENT TEXT:\n\n{text_for(sub)}"},
        ],
        "format": output_schema(),
        "stream": False,
        "options": {"temperature": 0, "num_ctx": a.num_ctx, "seed": 4572},
    }
    err = None
    for attempt in range(MAX_ATTEMPTS):
        t0 = time.time()
        try:
            out = post(a.host, "/api/chat", body)
        except (urllib.error.URLError, TimeoutError) as e:
            err = f"ollama error: {e}"
            time.sleep(5 * (attempt + 1))
            continue
        row = {
            "submission_number": sub,
            "model": label(tag),
            "via": "ollama",
            "usage": {"input_tokens": out.get("prompt_eval_count"), "output_tokens": out.get("eval_count")},
            "truncated": (out.get("prompt_eval_count") or 0) >= a.num_ctx - 8,
            "duration_s": round(time.time() - t0, 1),
        }
        try:
            dev = Device.model_validate_json(out["message"]["content"])
        except Exception as e:
            err = f"invalid output: {e}"
            continue
        # Small models sometimes repeat a label; the schema can't forbid that, so drop repeats here.
        dev.ai_function = list(dict.fromkeys(dev.ai_function))
        dev.ai_subclass = list(dict.fromkeys(dev.ai_subclass))
        row["device"] = dev.model_dump()
        return row, dev
    return {"submission_number": sub, "model": label(tag), "via": "ollama", "error": err}, None


def find_run(prompt, tags, num_ctx):
    """The latest Ollama run with this prompt and context size, if any."""
    sha = hashlib.sha256(prompt.encode()).hexdigest()
    for p in sorted(RUNS_DIR.glob("*_ollama"), reverse=True):
        m = json.loads((p / "manifest.json").read_text())
        if m["prompt_sha256"] == sha and m.get("num_ctx") == num_ctx:
            return p
    return None


def cmd_run(a):
    from build_workbook import build_workbook

    try:
        version = post(a.host, "/api/version", timeout=10).get("version")
    except Exception as e:
        sys.exit(f"Can't reach Ollama at {a.host} ({e}). Start it with `ollama serve`.")
    prompt = Path(a.prompt).read_text(encoding="utf-8")
    rd = RUNS_DIR / a.run if a.run else (None if a.new else find_run(prompt, a.models, a.num_ctx))
    if rd is None:
        run_id = datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_ollama"
        rd = RUNS_DIR / run_id
        rd.mkdir(parents=True)
        man = {
            "run_id": run_id,
            "via": "ollama",
            "ollama_version": version,
            "set": a.set,
            "effort": "n/a",
            "num_ctx": a.num_ctx,
            "options": {"temperature": 0, "seed": 4572},
            "models": [label(t) for t in a.models],
            "ollama_tags": {label(t): t for t in a.models},
            "prompt_file": str(Path(a.prompt).resolve().relative_to(HERE.parent)),
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "submissions": [s for s in submissions_for(a.set) if text_for(s)],
        }
        (rd / "prompt.txt").write_text(prompt, encoding="utf-8")
        print(f"New run {run_id}")
    else:
        man = json.loads((rd / "manifest.json").read_text())
        man["models"] += [label(t) for t in a.models if label(t) not in man["models"]]
        man["ollama_tags"].update({label(t): t for t in a.models})
        print(f"Resuming run {man['run_id']}")
    (rd / "manifest.json").write_text(json.dumps(man, indent=2))
    subs = man["submissions"]
    try:
        for tag in a.models:
            out = rd / f"results_{label(tag)}.jsonl"
            todo = [s for s in subs if s not in done_subs(out)]
            print(f"\n##### {tag}: {len(subs) - len(todo)}/{len(subs)} already done, {len(todo)} to go", flush=True)
            t_start = time.time()
            for n, sub in enumerate(todo, 1):
                row, dev = classify(a, tag, prompt, sub)
                with open(out, "a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                lab = (f"{'|'.join(dev.ai_function)} / {'|'.join(dev.ai_subclass)}" + ("  [truncated]" if row["truncated"] else "")
                       if dev else f"FAILED: {row['error'][:150]}")
                eta = (time.time() - t_start) / n * (len(todo) - n) / 60
                print(f"  [{n}/{len(todo)}] {sub}: {lab}  (~{eta:.0f} min left)", flush=True)
    finally:
        print(f"\nResults: {build_workbook(rd, subs, man['models']).relative_to(HERE.parent)}")
    print_status(rd)


def cmd_smoke(a):
    """2 pilot devices per model into a smoke_ folder (never resumed or scored)."""
    from build_workbook import build_workbook
    from claude_runner import PILOT_SUBMISSIONS

    try:
        post(a.host, "/api/version", timeout=10)
    except Exception as e:
        sys.exit(f"Can't reach Ollama at {a.host} ({e}). Start it with `ollama serve`.")
    prompt = Path(a.prompt).read_text(encoding="utf-8")
    rd = RUNS_DIR / f"smoke_{datetime.now():%Y-%m-%d_%H%M%S}_ollama"
    rd.mkdir(parents=True)
    subs = [s for s in PILOT_SUBMISSIONS if text_for(s)][:2]
    for tag in a.models:
        for sub in subs:
            row, dev = classify(a, tag, prompt, sub)
            with open(rd / f"results_{label(tag)}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            lab = f"{'|'.join(dev.ai_function)} / {'|'.join(dev.ai_subclass)}" if dev else f"FAILED: {row['error'][:150]}"
            print(f"  {tag} {sub}: {lab}  ({row.get('duration_s')}s, {(row.get('usage') or {}).get('input_tokens')} in-tokens)", flush=True)
    print(f"Results: {build_workbook(rd, subs, [label(t) for t in a.models]).relative_to(HERE.parent)}")


def cmd_status(a):
    runs = sorted(RUNS_DIR.glob("*_ollama"))
    if not runs:
        sys.exit("No Ollama runs yet.")
    print_status(RUNS_DIR / a.run if a.run else runs[-1])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("step", choices=["smoke", "run", "status"])
    p.add_argument("--models", nargs="+", default=["qwen3:4b-instruct"], help="Ollama tags")
    p.add_argument("--set", choices=["pilot", "all", "new"], default="all")
    p.add_argument("--prompt", default=str(PROMPT_FILE))
    p.add_argument("--num-ctx", type=int, default=32768)
    p.add_argument("--host", default="http://localhost:11434")
    p.add_argument("--run")
    p.add_argument("--new", action="store_true")
    a = p.parse_args()
    globals()[f"cmd_{a.step}"](a)


if __name__ == "__main__":
    main()
