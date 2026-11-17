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
| `fda_classifier/prompt_updated.txt` | The prompt used by default |
| `fda_classifier/prompt.txt` | An earlier, simpler prompt, for comparison (`--prompt`) |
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
| Prompt | `prompt_updated.txt` | `--prompt file.txt` |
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

## Source

Singh, R., Bapna, M., Diab, A. R., Ruiz, E. S., & Lotter, W. (2025). How AI is
used in FDA-authorized medical devices: A taxonomy across 1,016 authorizations.
*npj Digital Medicine, 8*, 388. <https://doi.org/10.1038/s41746-025-01800-1>
The database in `data/` is the paper's supplementary file 2.
