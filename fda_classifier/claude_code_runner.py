"""
Run the Claude models over the Lotter devices through Claude Code on a Claude
subscription (Pro/Max/Team), for when there is no API key.

Each device is one headless `claude -p` call per model, with the same prompt,
document text, output schema and effort as claude_runner.py. Claude Code's own
system prompt, tools, settings, MCP servers and CLAUDE.md files are switched off,
so the call is the classification prompt plus the document. Claude Code still adds
a short environment/account note to the context (~650 tokens).

    claude                                                   # once: log in with the subscription (/login)
    python fda_classifier/claude_code_runner.py smoke        # 2 devices per model
    python fda_classifier/claude_code_runner.py run          # all devices; stop and rerun any time, it resumes
    python fda_classifier/claude_code_runner.py status       # progress of the latest run
    python fda_classifier/claude_code_runner.py workbook     # rebuild the comparison workbook

Options:
    --models ...        default: cheapest first (haiku, sonnet, opus, fable), so early results come fast
    --set pilot|all|new 29 pilot devices, all 1,016, or the FDA-list devices Lotter lacks (default all)
    --effort LEVEL      default medium
    --prompt FILE       default prompts/P3_rules_and_mixups.txt
    --workers N         calls in parallel (default 2); more finishes sooner but hits usage limits sooner
    --run RUN_ID        resume or inspect a specific run (default: the latest Claude Code run)
    --new               start a new run instead of resuming the latest

When the subscription's usage limit is hit, the run waits until it resets and
carries on; it can also be stopped (Ctrl+C) and rerun, and finished devices are
skipped. Everything for a run is in outputs/claude_runs/<run_id>/: results.xlsx (all models
next to Lotter's labels), plus manifest.json, prompt.txt and results_<model>.jsonl
(the raw log the run resumes from).
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from claude_runner import EFFORT, MODELS, PROMPT_FILE, RUNS_DIR, HERE
from claude_runner import PILOT_SUBMISSIONS, output_schema, submissions_for, text_for
from schema import Device

CHEAPEST_FIRST = list(reversed(MODELS))
CALL_TIMEOUT = 900  # seconds for one device; long documents with high effort can take minutes
MAX_ATTEMPTS = 3  # per device, for errors other than usage limits
GIVE_UP_AFTER = 5  # consecutive failed devices before skipping a model (e.g. model not on the plan)
LIMIT_WAIT = 600  # seconds to wait after a usage limit when the reset time isn't given
LIMIT_RE = re.compile(r"limit.{0,60}(reset|reached)|(usage|session|weekly|5-hour).{0,30}limit|hit your limit|rate.?limit", re.I)

# e.g. "Fable 5.2 requires usage credits. Switch to another model, or manage usage credits ..."
NOT_ON_PLAN_RE = re.compile(r"requires usage credits|switch to another model|not available on your plan|model.{0,40}not (available|found|supported)", re.I)


# Environment variables passed to each `claude` call (see call_env); everything else is dropped.
ENV_KEEP = {
    "HOME", "USER", "LOGNAME", "PATH", "SHELL", "LANG", "LC_ALL", "TMPDIR", "TERM",
    "CLAUDE_CONFIG_DIR",  # only if the login lives somewhere other than ~/.claude
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS",
    # Windows
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "SystemRoot", "WINDIR",
    "COMSPEC", "PATHEXT", "TEMP", "TMP", "PROGRAMFILES", "ProgramFiles",
}


class ModelUnavailable(Exception):
    """The subscription can't use this model (it isn't a usage limit that will reset)."""


_lock = threading.Lock()
_pause_until = 0.0


def claude_exe():
    exe = shutil.which("claude")
    if not exe:
        sys.exit("Claude Code is not installed: https://docs.claude.com/en/docs/claude-code (then run `claude` and /login)")
    return exe


def claude_cmd(exe, model, effort, prompt):
    return [
        exe, "-p",
        "--model", model,
        "--effort", effort,
        "--system-prompt", prompt,
        "--json-schema", json.dumps(output_schema()),
        "--output-format", "json",
        "--tools", "",
        "--setting-sources", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--no-chrome",
    ]


def call_env():
    # Pass only what `claude` needs to start and find its login, so every call sees the
    # same vanilla setup wherever the runner is launched from. Inheriting everything let an
    # ANTHROPIC_API_KEY be used (and billed) instead of the subscription, and, when launched
    # from inside Claude Code or its desktop app, passed on that session's CLAUDE_* and
    # ANTHROPIC_BASE_URL variables, which add text to the model's context.
    env = {k: v for k, v in os.environ.items() if k in ENV_KEEP}
    env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
    return env


def classify(exe, cwd, model, effort, prompt, sub):
    """One device -> (row for results jsonl, Device or None). Waits out usage limits."""
    global _pause_until
    cmd = claude_cmd(exe, model, effort, prompt)
    msg = f"DOCUMENT TEXT:\n\n{text_for(sub)}"
    err = None
    attempt = 0
    while attempt < MAX_ATTEMPTS:
        wait = _pause_until - time.time()
        if wait > 0:
            time.sleep(wait)
        t0 = time.time()
        try:
            p = subprocess.run(cmd, input=msg, capture_output=True, text=True, encoding="utf-8",
                               cwd=cwd, env=call_env(), timeout=CALL_TIMEOUT)
        except subprocess.TimeoutExpired:
            err, attempt = f"timed out after {CALL_TIMEOUT}s", attempt + 1
            continue
        try:
            out = json.loads(p.stdout)
        except json.JSONDecodeError:
            out = {"is_error": True, "result": (p.stdout + p.stderr).strip()[:500]}
        text = str(out.get("result") or "")
        if out.get("is_error") or out.get("subtype") != "success":
            if NOT_ON_PLAN_RE.search(text):
                raise ModelUnavailable(text[:300])
            if out.get("api_error_status") == 429 or LIMIT_RE.search(text):
                until = _reset_time(text) or time.time() + LIMIT_WAIT
                with _lock:
                    if until > _pause_until:
                        _pause_until = until
                        print(f"  usage limit hit ({text[:120]!r}); waiting until {datetime.fromtimestamp(until):%a %H:%M}", flush=True)
                continue  # not counted as an attempt
            if re.search(r"not logged in|/login|invalid api key|authentication", text, re.I):
                sys.exit(f"Claude Code is not logged in: run `claude` and /login with the subscription. ({text[:200]})")
            err, attempt = f"claude error: {text[:300]}", attempt + 1
            time.sleep(10 * attempt)
            continue
        row = {
            "submission_number": sub,
            "model": model,
            "via": "claude-code",
            "usage": out.get("usage"),
            "stop_reason": out.get("stop_reason"),
            "duration_s": round(time.time() - t0, 1),
            "list_price_usd": out.get("total_cost_usd"),
        }
        try:
            dev = Device.model_validate(out.get("structured_output") or json.loads(text))
        except Exception as e:
            err, attempt = f"invalid output: {e}", attempt + 1
            continue
        row["device"] = dev.model_dump()
        return row, dev
    return {"submission_number": sub, "model": model, "via": "claude-code", "error": err}, None


def _reset_time(text):
    m = re.search(r"\|(\d{10})\b", text)  # "...limit reached|1763405200"
    return int(m.group(1)) + 60 if m else None


def done_subs(path):
    """Submissions already classified in a results jsonl."""
    if not path.exists():
        return set()
    rows = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    return {r["submission_number"] for r in rows if "device" in r}


def run_dir(a, create):
    runs = sorted(p for p in RUNS_DIR.glob("*") if _is_cc_run(p))
    if a.run:
        return RUNS_DIR / a.run
    if runs and not getattr(a, "new", False):
        return runs[-1]
    if not create:
        sys.exit("No Claude Code runs yet; use `run` first.")
    return None


def _is_cc_run(p):
    m = p / "manifest.json"
    return m.exists() and json.loads(m.read_text()).get("via") == "claude-code"


def claude_version(exe):
    return subprocess.run([exe, "--version"], capture_output=True, text=True).stdout.strip()


def process(a, subs, rd, label):
    exe = claude_exe()
    prompt = Path(a.prompt).read_text(encoding="utf-8")
    cwd = tempfile.mkdtemp(prefix="cc_runner_")  # empty folder: no project files or git status in context
    for m in a.models:
        out = rd / f"results_{m}.jsonl"
        todo = [s for s in subs if s not in done_subs(out)]
        print(f"\n##### {m}: {len(subs) - len(todo)}/{len(subs)} already done, {len(todo)} to go", flush=True)
        if not todo:
            continue
        ok = failed = streak = 0
        t_start = time.time()
        skip = threading.Event()

        def one(sub):
            nonlocal ok, failed, streak
            if skip.is_set():
                return
            try:
                row, dev = classify(exe, cwd, m, a.effort, prompt, sub)
            except ModelUnavailable as e:
                with _lock:
                    if not skip.is_set():
                        skip.set()
                        print(f"  skipping {m}: this subscription can't use it ({e})", flush=True)
                return
            with _lock:
                with open(out, "a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                if dev:
                    ok, streak = ok + 1, 0
                    lab = f"{dev.data_type} / {dev.clinical_function} / {'|'.join(dev.ai_function)} / {'|'.join(dev.ai_subclass)}"
                else:
                    failed, streak = failed + 1, streak + 1
                    lab = f"FAILED: {row['error'][:150]}"
                    if streak >= GIVE_UP_AFTER and not skip.is_set():
                        skip.set()
                        print(f"  {GIVE_UP_AFTER} devices in a row failed; skipping {m} (is it on this plan?)", flush=True)
                n = ok + failed
                eta = (time.time() - t_start) / n * (len(todo) - n) / 60
                print(f"  [{n}/{len(todo)}] {sub}: {lab}  (~{eta:.0f} min left for {m})", flush=True)
                if label == "smoke" and dev:
                    u = row["usage"] or {}
                    print(f"      out tokens={u.get('output_tokens')} in={sum(u.get(k) or 0 for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'))} {row['duration_s']}s", flush=True)

        with ThreadPoolExecutor(max_workers=a.workers) as pool:
            list(pool.map(one, todo))
        print(f"  {m}: {ok} classified, {failed} failed this session", flush=True)


def cmd_smoke(a):
    from build_workbook import build_workbook

    # No manifest in this folder, so `run` never resumes from it.
    rd = RUNS_DIR / f"smoke_{datetime.now():%Y-%m-%d_%H%M%S}_cc"
    rd.mkdir(parents=True)
    subs = [s for s in PILOT_SUBMISSIONS if text_for(s)][:2]
    a.workers = 1
    process(a, subs, rd, "smoke")
    print(f"\nResults: {build_workbook(rd, subs, a.models).relative_to(HERE.parent)}")


def cmd_run(a):
    from build_workbook import build_workbook

    prompt = Path(a.prompt).read_text(encoding="utf-8")
    rd = run_dir(a, create=True)
    if rd is None:
        run_id = datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_cc"
        rd = RUNS_DIR / run_id
        rd.mkdir(parents=True)
        subs = [s for s in submissions_for(a.set) if text_for(s)]
        man = {
            "run_id": run_id,
            "via": "claude-code",
            "claude_code_version": claude_version(claude_exe()),
            "set": a.set,
            "effort": a.effort,
            "models": a.models,
            "prompt_file": str(Path(a.prompt).resolve().relative_to(HERE.parent)),
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "submissions": subs,
        }
        (rd / "manifest.json").write_text(json.dumps(man, indent=2))
        (rd / "prompt.txt").write_text(prompt, encoding="utf-8")
        print(f"New run {run_id}")
    else:
        man = json.loads((rd / "manifest.json").read_text())
        if man["prompt_sha256"] != hashlib.sha256(prompt.encode()).hexdigest() or man["effort"] != a.effort:
            sys.exit(f"Run {man['run_id']} used a different prompt or effort; pass --new to start a new run.")
        subs = man["submissions"]
        man["models"] += [m for m in a.models if m not in man["models"]]
        (rd / "manifest.json").write_text(json.dumps(man, indent=2))
        print(f"Resuming run {man['run_id']}")
    try:
        process(a, subs, rd, "run")
    finally:
        print(f"\nResults: {build_workbook(rd, subs, man['models']).relative_to(HERE.parent)}")
    print_status(rd)


def print_status(rd):
    man = json.loads((rd / "manifest.json").read_text())
    print(f"\nRun {man['run_id']} ({len(man['submissions'])} devices, effort {man['effort']})")
    for m in man["models"]:
        path = rd / f"results_{m}.jsonl"
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []
        ok = {r["submission_number"] for r in rows if "device" in r}
        bad = {r["submission_number"] for r in rows if "error" in r} - ok
        tout = sum((r.get("usage") or {}).get("output_tokens") or 0 for r in rows if "device" in r)
        print(f"  {m:20s} {len(ok):5d}/{len(man['submissions'])} done, {len(bad)} failed (rerun `run` to retry them), {tout:,} output tokens")


def cmd_status(a):
    print_status(run_dir(a, create=False))


def cmd_workbook(a):
    from build_workbook import build_workbook

    rd = run_dir(a, create=False)
    man = json.loads((rd / "manifest.json").read_text())
    print(f"Results: {build_workbook(rd, man['submissions'], man['models']).relative_to(HERE.parent)}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("step", choices=["smoke", "run", "status", "workbook"])
    p.add_argument("--models", nargs="+", default=CHEAPEST_FIRST)
    p.add_argument("--set", choices=["pilot", "all", "new"], default="all")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], default=EFFORT)
    p.add_argument("--prompt", default=str(PROMPT_FILE))
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--run")
    p.add_argument("--new", action="store_true")
    a = p.parse_args()
    globals()[f"cmd_{a.step}"](a)


if __name__ == "__main__":
    main()
