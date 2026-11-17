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
| `fda_classifier/build_workbook.py` | Builds the comparison spreadsheet |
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
python fda_classifier/claude_runner.py collect   # JSONs, raw results, comparison workbook
```

`smoke` prints how many output tokens each model really uses (thinking
included). Pass that number to `estimate --out-tokens N` to get a better cost
figure before you `submit`.

`prepare` only matters if summaries are missing from the text cache. It
downloads and extracts them, and needs Tesseract OCR for scanned PDFs
(`brew install tesseract` / `winget install UB-Mannheim.TesseractOCR`).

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

All output goes under `fda_classifier/outputs/`:

- `claude_runs/<run_id>/` holds:
  - `manifest.json`: the settings, a hash of the prompt and the batch IDs;
  - a copy of the prompt;
  - `results_<model>.jsonl`: one line per device with the labels, token usage,
    stop reason and any error.
- `json/<submission>_<model>.json` has one file per device and model:

  ```json
  {
    "ifu_quote": "the indications-for-use text the answer is based on",
    "data_type": "Images",
    "clinical_function": "Assessment",
    "ai_function": ["Analysis"],
    "ai_subclass": ["detection/diagnosis"],
    "confidence": "high",
    "notes": "short reasoning"
  }
  ```

- `xlsx/comparison_<timestamp>.xlsx` puts Lotter's labels next to each model's.
  A partial match is yellow and no match is bold red.

Batch results stay available for 29 days, so `collect` can be run again any
time before then.

## Source

Singh, R., Bapna, M., Diab, A. R., Ruiz, E. S., & Lotter, W. (2025). How AI is
used in FDA-authorized medical devices: A taxonomy across 1,016 authorizations.
*npj Digital Medicine, 8*, 388. <https://doi.org/10.1038/s41746-025-01800-1>
The database in `data/` is the paper's supplementary file 2.
