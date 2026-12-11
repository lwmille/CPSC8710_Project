#!/usr/bin/env python3
"""Consolidated explanation scorer for OpenAI, Anthropic, or both judges."""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_DIR / "data"
RESULTS_DIR = PROJECT_DIR / "results"
REQUIRED = {"bug_id", "model_name", "model_root_cause", "model_explanation", "edit_applied", "patch_passes"}
JUDGMENT_KEYS = ("same_root_cause", "same_mechanism", "material_contradiction", "important_detail_missing", "symptom_only")
SYSTEM_PROMPT = """Evaluate whether a model-generated debugging explanation is semantically equivalent to a documented defect root cause. Return only JSON with boolean fields same_root_cause, same_mechanism, material_contradiction, important_detail_missing, symptom_only, plus a brief string justification. Do not require matching wording. Treat correct implementation detail as equivalent. A symptom without a cause is symptom_only."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--judge", choices=("openai", "anthropic", "both"), default="both")
    parser.add_argument("--results", type=Path, default=RESULTS_DIR / "results.csv")
    parser.add_argument("--models", type=Path, default=DATA_DIR / "models.json")
    parser.add_argument("--ground-truth", type=Path, default=DATA_DIR / "ground_truth_corrected.json")
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--audit-gpt", type=Path, default=RESULTS_DIR / "explanation_rescore_audit_gpt.jsonl")
    parser.add_argument("--audit-claude", type=Path, default=RESULTS_DIR / "explanation_rescore_audit_claude.jsonl")
    return parser.parse_args()


def load_json(path: Path) -> Any:
    return json.loads(path.expanduser().resolve().read_text(encoding="utf-8"))


def load_ground_truth(path: Path) -> dict[str, str]:
    data = load_json(path)
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        raise ValueError(f"Ground truth must be a JSON object of string pairs: {path}")
    return data


def load_configs(path: Path) -> dict[str, dict[str, Any]]:
    data = load_json(path)
    configs = data.get("models", [data]) if isinstance(data, dict) else data
    found: dict[str, dict[str, Any]] = {}
    for cfg in configs:
        provider = str(cfg.get("provider", "")).lower()
        if provider in ("openai", "anthropic") and provider not in found:
            if not str(cfg.get("model", "")).strip() or not str(cfg.get("api_key", "")).strip():
                raise ValueError(f"{provider} config must contain model and api_key")
            found[provider] = cfg
    return found


def parse_judgment(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
    try:
        result = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            raise ValueError(f"No JSON judgment found: {raw[:300]}")
        result = json.loads(match.group(0))
    for key in JUDGMENT_KEYS:
        if not isinstance(result.get(key), bool):
            raise ValueError(f"Judgment field {key!r} must be boolean")
    if not str(result.get("justification", "")).strip():
        raise ValueError("Judgment justification is empty")
    return result


def with_retries(request: Callable[[], str], provider: str, retries: int) -> tuple[dict[str, Any], str]:
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            raw = request()
            return parse_judgment(raw), raw
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                delay = 2 ** attempt
                print(f"    {provider} attempt {attempt} failed: {exc}; retrying in {delay}s")
                time.sleep(delay)
    raise RuntimeError(f"{provider} judge failed after {retries} attempts: {last_error}")


def openai_request(cfg: dict[str, Any], prompt: str) -> str:
    properties = {key: {"type": "boolean"} for key in JUDGMENT_KEYS}
    properties["justification"] = {"type": "string"}
    schema = {"type": "object", "properties": properties, "required": [*JUDGMENT_KEYS, "justification"], "additionalProperties": False}
    response = requests.post("https://api.openai.com/v1/responses", headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"}, json={"model": cfg["model"], "instructions": SYSTEM_PROMPT, "input": prompt, "max_output_tokens": 1600, "text": {"format": {"type": "json_schema", "name": "semantic_explanation_score", "schema": schema, "strict": True}}}, timeout=180)
    if not response.ok:
        raise RuntimeError(f"OpenAI API error {response.status_code}: {response.text[:500]}")
    data = response.json()
    texts = [str(content["text"]) for item in data.get("output", []) if isinstance(item, dict) and item.get("type") == "message" for content in item.get("content", []) if isinstance(content, dict) and content.get("type") in ("output_text", "text") and content.get("text")]
    raw = "\n".join(texts) or str(data.get("output_text", ""))
    if not raw.strip():
        raise ValueError("OpenAI returned no response text")
    return raw


def anthropic_request(cfg: dict[str, Any], prompt: str) -> str:
    response = requests.post("https://api.anthropic.com/v1/messages", headers={"x-api-key": str(cfg["api_key"]), "anthropic-version": "2023-06-01", "content-type": "application/json"}, json={"model": cfg["model"], "max_tokens": 1600, "system": SYSTEM_PROMPT, "messages": [{"role": "user", "content": prompt}]}, timeout=180)
    if not response.ok:
        raise RuntimeError(f"Anthropic API error {response.status_code}: {response.text[:500]}")
    data = response.json()
    raw = "\n".join(str(block["text"]) for block in data.get("content", []) if isinstance(block, dict) and block.get("type") == "text" and block.get("text"))
    if not raw.strip():
        raise ValueError("Anthropic returned no response text")
    return raw


def derive_score(judgment: dict[str, Any]) -> int:
    if judgment["material_contradiction"] or judgment["symptom_only"] or not judgment["same_root_cause"]:
        return 0
    return 2 if judgment["same_mechanism"] and not judgment["important_detail_missing"] else 1


def is_true(value: Any) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def make_outcome(row: dict[str, str], score: int) -> str:
    label = {0: "Explanation Incorrect", 1: "Explanation Partial", 2: "Explanation Correct"}[score]
    if not is_true(row.get("edit_applied", "")):
        return f"Application Failure / {label}"
    return f"Patch Pass / {label}" if is_true(row.get("patch_passes", "")) else f"Patch Fail / {label}"


def write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)


def append_audit(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def main() -> int:
    args = parse_args()
    results = args.results.expanduser().resolve()
    configs = load_configs(args.models)
    truth = load_ground_truth(args.ground_truth)
    providers = ("openai", "anthropic") if args.judge == "both" else (args.judge,)
    missing_configs = [provider for provider in providers if provider not in configs]
    if missing_configs:
        raise ValueError(f"Missing model config(s): {', '.join(missing_configs)}")

    with results.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    missing = REQUIRED - set(fields)
    if missing:
        raise ValueError(f"Missing required CSV columns: {', '.join(sorted(missing))}")
    for provider in providers:
        suffix = "gpt" if provider == "openai" else "claude"
        for field in (f"explanation_{suffix}", f"outcome_{suffix}"):
            if field not in fields:
                fields.append(field)
                for row in rows:
                    row[field] = ""
    unknown = sorted({row["bug_id"].strip() for row in rows if row["bug_id"].strip() not in truth})
    if unknown:
        raise ValueError(f"No ground truth mapping for: {', '.join(unknown)}")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = results.with_name(f"{results.stem}.before_scoring_{timestamp}{results.suffix}")
    shutil.copy2(results, backup)
    print(f"Judges: {', '.join(providers)}")
    print(f"Rows: {len(rows)}")
    print(f"Backup: {backup}")

    errors = 0
    for index, row in enumerate(rows, start=1):
        bug_id = row["bug_id"].strip()
        generated_root = row.get("model_root_cause", "").strip()
        generated_explanation = row.get("model_explanation", "").strip()
        prompt = f"BUG ID: {bug_id}\n\nDOCUMENTED GROUND-TRUTH ROOT CAUSE:\n{truth[bug_id]}\n\nMODEL-GENERATED ROOT CAUSE:\n{generated_root}\n\nMODEL-GENERATED EXPLANATION:\n{generated_explanation}\n"
        print(f"[{index}/{len(rows)}] {bug_id} / {row['model_name'].strip()}")
        for provider in providers:
            suffix = "gpt" if provider == "openai" else "claude"
            if not generated_root and not generated_explanation:
                judgment = {key: False for key in JUDGMENT_KEYS}
                judgment["symptom_only"] = True
                judgment["justification"] = "No model-generated explanation was available."
                raw = ""
            else:
                request = (lambda: openai_request(configs[provider], prompt)) if provider == "openai" else (lambda: anthropic_request(configs[provider], prompt))
                try:
                    judgment, raw = with_retries(request, provider, args.max_retries)
                except Exception as exc:
                    errors += 1
                    print(f"  {provider} ERROR: {exc}")
                    continue
            score = derive_score(judgment)
            row[f"explanation_{suffix}"] = str(score)
            row[f"outcome_{suffix}"] = make_outcome(row, score)
            audit = args.audit_gpt if provider == "openai" else args.audit_claude
            append_audit(audit.expanduser().resolve(), {"timestamp": datetime.now().isoformat(), "bug_id": bug_id, "model_name": row["model_name"], "judge_model_id": configs[provider]["model"], "ground_truth": truth[bug_id], "model_root_cause": generated_root, "model_explanation": generated_explanation, "judge_result": judgment, "outcome": row[f"outcome_{suffix}"], "raw_judge_response": raw})
            print(f"  {provider}: {score} | {row[f'outcome_{suffix}']}")
            write_csv(results, fields, rows)
        if "explanation_gpt" in fields and "explanation_claude" in fields and row.get("explanation_gpt") and row.get("explanation_claude"):
            if "judge_disagreement" not in fields:
                fields.append("judge_disagreement")
                for item in rows:
                    item.setdefault("judge_disagreement", "")
            row["judge_disagreement"] = str(row["explanation_gpt"] != row["explanation_claude"])
            write_csv(results, fields, rows)
    print(f"Updated results: {results}")
    print(f"Judge errors: {errors}")
    return 1 if errors else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)
