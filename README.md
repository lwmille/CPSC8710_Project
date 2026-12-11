# Defects4J LLM Study

This project runs an LLM-assisted debugging study over selected Apache Commons Lang Defects4J bugs. For each bug/model pair it checks out the buggy version, collects source and test context, requests a root cause and deterministic edit, applies the edit, runs tests, and records the results.

## Layout

```text
CPSC8710_Project/
├── data/       bug list, ground truth, and model configuration
├── figures/    generated plots and RQ3 summary CSV files
├── results/    experiment CSV files, audits, and run outputs
├── scripts/    study runner, scorer, and figure generator
└── README.md
```

## Requirements

- Python 3.10+
- Python packages: `requests` and `matplotlib`
- Defects4J available as `defects4j` on `PATH`
- Git available as `git` on `PATH`
- Java 11 for reproducible Defects4J execution
- API access for the providers used in the study

From `CPSC8710_Project`, create an environment and install packages:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install requests matplotlib
```

Check the external tools:

```bash
python --version
defects4j -h
git --version
java -version
```

## Model configuration

Edit [data/models.json](./data/models.json). Each entry has this shape:

```json
{
  "name": "Model display name",
  "provider": "openai",
  "model": "provider-model-id",
  "api_key": "API key"
}
```

Supported providers are `openai` and `anthropic`. Do not commit real API keys. Keep credentials in a local-only configuration file or replace them before sharing the repository.

## Run the study

Run commands from `CPSC8710_Project`.

### Fast pilot

Use one bug and only its triggering tests to verify the setup:

```bash
python scripts/d4j_llm_study.py \
  --bugs data/bugs_lang50.txt \
  --models data/models.json \
  --out results/pilot \
  --limit 1 \
  --trigger-only
```

### Full study

For final patch-correctness results, omit `--trigger-only` so the full suite runs after the triggering tests pass:

```bash
python scripts/d4j_llm_study.py \
  --bugs data/bugs_lang50.txt \
  --models data/models.json \
  --out results/full
```

Useful options:

| Option | Purpose |
| --- | --- |
| `--limit N` | Process only the first `N` bugs. |
| `--max-context-chars N` | Limit source context sent to the model. Default: `50000`. |
| `--trigger-only` | Skip the full suite after triggering tests pass. Do not use for final results. |
| `--keep-workdirs` | Preserve checked-out work directories for inspection. |
| `--overwrite` | Reprocess observations already present in the output CSV. |
| `--retry-failed` | Retry API, parsing, or edit failures in an existing output directory. |

### Retry incomplete observations

Use the same output directory so the runner can find its existing CSV:

```bash
python scripts/d4j_llm_study.py \
  --bugs data/bugs_lang50.txt \
  --models data/models.json \
  --out results/full \
  --retry-failed
```

Only retryable failed rows are replaced. Legitimate test failures are not retried.

## Score explanations

Use [scripts/rescore_explanations_semantic.py](./scripts/rescore_explanations_semantic.py). It reads [data/ground_truth_corrected.json](./data/ground_truth_corrected.json) and updates the selected results CSV.

Score with both judges:

```bash
python scripts/rescore_explanations_semantic.py \
  --judge both \
  --results results/full/results.csv \
  --models data/models.json \
  --ground-truth data/ground_truth_corrected.json
```

Or select one provider:

```bash
python scripts/rescore_explanations_semantic.py --judge openai
python scripts/rescore_explanations_semantic.py --judge anthropic
```

The scorer assigns `2` for correct, `1` for partial, and `0` for incorrect explanations. It writes provider-specific scores and outcomes, records judge disagreement when both judges are used, writes audit logs under `results/`, and creates a timestamped CSV backup before modifying results.

Patch and test outcomes are not included in the judge prompt, keeping explanation scoring separate from patch correctness.

## Generate figures

The consolidated figure script reads `results/results.csv` by default and produces Figures 1–5 plus the RQ3 summary CSV files:

```bash
python scripts/make_figures.py
```

Outputs are written to [figures/](./figures). To generate figures for another run, copy that run's final CSV to `results/results.csv` or update the input path in `scripts/make_figures.py` first.

## Study outputs

For `--out results/full`, the runner creates:

```text
results/full/
├── results.csv
├── raw_responses/   raw API JSON and model text
├── edits/           applied edit records
├── logs/            test and execution logs
├── base_buggy/      one buggy checkout per defect
└── workdirs/       per-model working copies
```

The main CSV records bug/model identifiers, source context, model explanations, edit status, triggering-test results, full-suite results, patch correctness, explanation scores, and paths to saved artifacts.

## Reproducibility and troubleshooting

- Use the same Defects4J checkout and Java version for comparable runs.
- Do not use `--trigger-only` for final patch-correctness claims.
- Preserve CSV backups and audit logs with published results.
- Run the scorer only after the study CSV contains model explanations.
- Keep API credentials out of commits and shared archives.

If `defects4j` is not found, install Defects4J and add it to `PATH`; verify with `which defects4j` and `defects4j -h`. If Java or project tests fail, confirm Java 11 is active and Defects4J dependencies are installed. Test failures are distinct from API or parsing failures. For API errors, check the provider, model ID, and API key in [data/models.json](./data/models.json), then rerun with `--retry-failed` or rerun the scorer.
