# Claude models on the Lotter FDA AI-device taxonomy

Classifies the 1,016 FDA-authorized AI-enabled devices in the Lotter database
(Singh et al. 2025) into the Lotter taxonomy (data type, clinical function, AI
function and AI function subclass) with four Claude models. The models'
labels are compared with Lotter's.

`fda_classifier/claude_runner.py` sends every device to each model through the
Message Batches API, which costs half the normal price. Each request has the
prompt as the system prompt and the device's FDA summary text as the user
message. Structured outputs make every answer fit the `Device` schema in
`fda_classifier/schema.py`.

## What's in the repo

| Path | Contents |
|---|---|
| `fda_classifier/claude_runner.py` | The runner: `prepare`, `estimate`, `smoke`, `submit`, `status`, `collect` |
| `fda_classifier/schema.py` | The `Device` schema (the Lotter labels a model must return) |
| `fda_classifier/prompts/` | The six prompts P0–P5; P3 is the default |
| `fda_classifier/new_devices.py` | Builds the list of FDA-list devices Lotter lacks (`--set new`) |
| `final_report/` | The final report draft (`report.qmd`) and the data it reads (`data_raw/`) |
| `fda_classifier/cache/text_cache/` | Full text of all 1,016 FDA summaries (`<submission>.txt`) |
| `fda_classifier/fetch_fda.py` | Downloads summaries from accessdata.fda.gov and extracts their text (used by `prepare`) |
| `fda_classifier/build_workbook.py` | Builds each run's `results.xlsx` |
| `data/41746_2025_1800_MOESM2_ESM.xlsx` | The Lotter database: the device list and the reference labels |

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

All summaries are already extracted into `fda_classifier/cache/text_cache/`, so
nothing else is needed to run the models.

## Running

```bash
export ANTHROPIC_API_KEY=sk-ant-...              # Windows: set ANTHROPIC_API_KEY=sk-ant-...
                                                 # or put that line in fda_classifier/.env (git-ignored)

python fda_classifier/claude_runner.py estimate  # rough cost per model (no key needed)
python fda_classifier/claude_runner.py smoke     # 2 live calls per model, a few cents in total
python fda_classifier/claude_runner.py submit    # one batch per model, all devices
python fda_classifier/claude_runner.py status    # most batches finish within 1 h, the limit is 24 h
python fda_classifier/claude_runner.py collect   # downloads results, writes results.xlsx
```

`smoke` prints how many output tokens each model really uses (thinking
included). Pass that number to `estimate --out-tokens N` to get a better cost
figure before you `submit`.

`prepare` only matters if summaries are missing from the text cache. It
downloads and extracts them, and needs Tesseract OCR for scanned PDFs
(`brew install tesseract` / `winget install UB-Mannheim.TesseractOCR`).

### Without an API key: through a Claude subscription

`fda_classifier/claude_code_runner.py` runs the same classification through
[Claude Code](https://docs.claude.com/en/docs/claude-code) on a Claude
Pro/Max/Team subscription. Each device is one headless `claude -p` call per
model, with the same prompt, document text, output schema and effort. Claude
Code's own system prompt, tools, settings, MCP servers and CLAUDE.md files are
switched off, so the model sees the classification prompt and the document,
plus a short environment note (~650 tokens) that Claude Code always adds.

```bash
claude                                                   # once: log in with the subscription (/login), then exit
python fda_classifier/claude_code_runner.py smoke        # 2 devices per model
python fda_classifier/claude_code_runner.py run          # all devices, cheapest model first
python fda_classifier/claude_code_runner.py status       # progress (from another terminal, or after stopping)
```

- **Resumable:** `run` can be stopped (Ctrl+C) and started again at any time.
  Finished devices are skipped, and devices that failed are retried.
- **Usage limits:** subscriptions have per-5-hour and weekly limits. When a
  limit is hit, the run waits for it to reset and carries on, so expect the full
  run to take days. `--workers N` (default 2) sets how many calls run at once.
- **Model order:** Haiku, then Sonnet, then Opus, then Fable, so results for
  the cheaper models arrive first. Use `--models` to pick models.
- **API key:** an `ANTHROPIC_API_KEY` in the environment is ignored, so the
  subscription is always the one used.
- **Output:** the same as the API runner (below). The run folder ends in
  `_cc`, and its manifest records the Claude Code version.
- **Methods note:** the calls don't use the Batches API, and structured output
  goes through Claude Code's `--json-schema` option. The model, prompt, schema
  and effort are the same as the API run.

### Cost and time

| Model | Estimated cost (batch price) |
|---|---|
| `claude-fable-5-2` | ~$80 |
| `claude-opus-5-5` | ~$40 |
| `claude-sonnet-5-5` | ~$20 |
| `claude-haiku-5-5` | ~$1 |
| **Total** | **~$140** |

That is about 9.8M input tokens per model, plus an assumed 2,000 output tokens
per device; `smoke` measures the real output figure. `submit` takes seconds.
Most batches finish within an hour, and Anthropic's limit is 24 hours. The
computer doesn't need to stay on while they run.

## Defaults and options

| Setting | Default | Change with |
|---|---|---|
| Models | `claude-fable-5-2`, `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` | `--models ...` |
| Devices | all 1,016 Lotter devices that have text | `--set pilot` for a 29-device subset that covers every label |
| Effort (thinking depth) | `medium` for every model | `--effort low/medium/high/xhigh/max` |
| Prompt | `prompts/P3_rules_and_mixups.txt` | `--prompt file.txt` |
| Run | the latest | `--run <run_id>` for `status` / `collect` |

## Output

Each run gets one folder, `fda_classifier/outputs/claude_runs/<run_id>/`:

- **`results.xlsx`**: the combined result. One row per device, with Lotter's
  labels and then each model's labels and confidence. A partial match is
  yellow and no match is bold red.
- `manifest.json`: the settings, a hash of the prompt and the batch IDs.
- `prompt.txt`: a copy of the prompt.
- `results_<model>.jsonl`: the raw log, one line per device with the labels,
  the quoted indications for use, the model's notes, token usage and any error.

API batch results stay available for 29 days, so `collect` can be run again
any time before then.

## Prompt-quality experiment (the prompt ladder)

The full run showed Haiku, Sonnet and Opus within about 1 point of each other, so
the experiment holds the model fixed and changes the prompt. The ladder in
`fda_classifier/prompts/` has six prompts, each the one before plus one addition:

| Step | Adds | Words |
|---|---|---|
| P0 | label names only | 100 |
| P1 | the paper's definitions of every label | 470 |
| P2 | task framing: label the AI component, quote the indications for use (the pilot's Prompt 1) | 630 |
| P3 | no-repeat / be-conservative rules and 8 common mixups (the pilot's Prompt 2; the default prompt) | 1,530 |
| P4 | 16 worked examples with the reference labels | 2,250 |
| P5 | the authors' labelling conventions and a decision order | 2,790 |

P4's examples and P5's conventions were written only from the **dev** devices in
`fda_classifier/split.json` (258 devices, stratified by subclass and including
the 29 pilot devices; `prompt_ladder.py split` made it once and won't overwrite it). The headline accuracy is on the 758
**test** devices, which no prompt was written from. P4 examples come from product
families that have no device in the test set.

```bash
python fda_classifier/prompt_ladder.py show       # the ladder and which runs exist
python fda_classifier/prompt_ladder.py smoke      # 2 devices per prompt (Haiku, subscription)
python fda_classifier/prompt_ladder.py run        # all prompts x all devices, Haiku; resumable
python fda_classifier/prompt_ladder.py run --backend ollama --models qwen3:4b-instruct   # local model
python fda_classifier/prompt_ladder.py score      # writes outputs/prompt_ladder/results.xlsx
```

The P3 run already exists (the full Claude Code run), so `run` skips it. Each
prompt's run also gets its own `results.xlsx` in `outputs/claude_runs/<run_id>/`.

`score` combines them into `outputs/prompt_ladder/results.xlsx`:

- **Accuracy**: per model and prompt, exact-match accuracy of each field (and of
  all four together) on the test devices. `score` also prints, per step, how many
  test devices' subclass the prompt fixed or broke compared with the previous
  prompt, with an exact McNemar p-value.
- **One sheet per model**, laid out like a run's `results.xlsx`: Lotter's labels,
  then one block per prompt (yellow = partial match, bold red = no match), and a
  `split` column (dev/test).

`ollama_runner.py` (also `prompt_ladder.py smoke --backend ollama`) runs local models with the same prompt and schema
(temperature 0, `--num-ctx` 32768 by default; rows cut off by the context limit
are marked `truncated`).

## New devices (on the FDA list, not in Lotter)

The FDA's [AI-enabled device list](https://www.fda.gov/medical-devices/artificial-intelligence-enabled-medical-devices/list-artificial-intelligence-enabled-medical-devices)
keeps growing after Lotter's cutoff (2024-09-27). `new_devices.py` downloads it
and writes `data/fda_new_devices.csv`: every device Lotter doesn't have, with an
`after_lotter_cutoff` column (a few older devices were added to the FDA list
later). PMA supplements are left out because the FDA publishes no summary for
them. These devices are classified with the best ladder prompt (P5) on Haiku.
They have no reference labels, so the run gives labels but no accuracy.

```bash
python fda_classifier/new_devices.py                          # refresh the list
python fda_classifier/claude_runner.py prepare --set new      # download + extract summaries
python fda_classifier/claude_code_runner.py run --set new --new --models claude-haiku-5-5 \
    --prompt fda_classifier/prompts/P5_conventions.txt
```

The Lotter columns of that run's `results.xlsx` are blank, and the prompt
ladder's `score` ignores `--set new` runs.

## Final report

`final_report/report.qmd` is the draft of the final course report (Quarto, R). It
reads only `final_report/data_raw/`: the Lotter database, the FDA list snapshot,
the new-device list, the dev/test split, the qwen/gemma pilot workbooks and the
Claude runs' `results_*.jsonl` (renamed by model and prompt in `data_raw/runs/`).
That folder is a self-contained copy, so the report also renders inside the team
repo. `quarto render final_report/report.qmd` writes `report.html` (git-ignored).

`fda_classifier/outputs/claude_runs/2026-12-01_202251_cc/verification_sample.csv`
holds the 10 randomly sampled new devices we checked by hand (all 10 matched).

## Source

Singh, R., Bapna, M., Diab, A. R., Ruiz, E. S., & Lotter, W. (2025). How AI is
used in FDA-authorized medical devices: A taxonomy across 1,016 authorizations.
*npj Digital Medicine, 8*, 388. <https://doi.org/10.1038/s41746-025-01800-1>
The database in `data/` is the paper's supplementary file 2.
