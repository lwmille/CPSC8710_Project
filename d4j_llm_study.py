#!/usr/bin/env python3
"""
Defects4J + LLM debugging study runner (v2)

Key changes from v1:
- Models return deterministic source edits instead of unified git patches.
- Baseline checkout/context/testing is done ONCE per bug, not once per model.
- After an edit, triggering tests are run FIRST.
- The full Defects4J test suite runs only if all triggering tests pass.
- --trigger-only can be used for fast pilot/testing runs.
- Model responses, edits, prompts, logs, and CSV results are preserved.

IMPORTANT:
Explanation correctness is intentionally NOT scored automatically.
Fill explanation_score manually using the 0/1/2 rubric.

Requires:
    Python 3.10+
    requests
    defects4j on PATH
    git on PATH
    Java 11 for Defects4J reproducibility
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
import time

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

API_MAX_RETRIES = 3
API_RETRY_BASE_SECONDS = 2.0


# ============================================================
# MODEL CONFIG
# ============================================================

@dataclass
class ModelConfig:
    name: str
    provider: str
    model: str
    api_key: str


# ============================================================
# SHELL HELPERS
# ============================================================

def run_cmd(
    cmd: list[str],
    cwd: Path | None = None,
    timeout: int = 1800,
    check: bool = False,
) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
    )

    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stdout}"
        )

    return proc


def defects4j_export(workdir: Path, prop: str) -> str:
    proc = run_cmd(
        ["defects4j", "export", "-p", prop],
        cwd=workdir,
        timeout=300,
    )

    if proc.returncode != 0:
        raise RuntimeError(
            f"defects4j export -p {prop} failed:\n{proc.stdout}"
        )

    # Defects4J may print progress lines before the exported value.
    lines = [
        line.strip()
        for line in proc.stdout.splitlines()
        if line.strip()
    ]

    # Filter common progress output.
    clean = [
        line for line in lines
        if not line.startswith("Running ant ")
    ]

    return "\n".join(clean).strip()


def read_failing_tests(workdir: Path) -> str:
    path = workdir / "failing_tests"

    if not path.exists():
        return ""

    return path.read_text(errors="replace").strip()


def count_failing_tests(text: str) -> int:
    if not text.strip():
        return 0

    marked = [
        line
        for line in text.splitlines()
        if line.startswith("--- ")
    ]

    if marked:
        return len(marked)

    return 1


# ============================================================
# DEFECTS4J HELPERS
# ============================================================

def parse_bug_id(bug_id: str) -> tuple[str, int]:
    match = re.fullmatch(
        r"([A-Za-z][A-Za-z0-9_]*)-(\d+)",
        bug_id.strip(),
    )

    if not match:
        raise ValueError(
            f"Invalid bug ID '{bug_id}'. Expected something like Lang-1."
        )

    return match.group(1), int(match.group(2))


def checkout_bug(
    project: str,
    bug_num: int,
    dest: Path,
) -> None:
    if dest.exists():
        shutil.rmtree(dest)

    dest.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    proc = run_cmd(
        [
            "defects4j",
            "checkout",
            "-p",
            project,
            "-v",
            f"{bug_num}b",
            "-w",
            str(dest),
        ],
        timeout=1800,
    )

    if proc.returncode != 0:
        raise RuntimeError(
            f"Checkout failed:\n{proc.stdout}"
        )


def copy_bug_workdir(
    source: Path,
    dest: Path,
) -> None:
    if dest.exists():
        shutil.rmtree(dest)

    # copytree is much faster than doing a brand-new Defects4J checkout
    # for every model.
    shutil.copytree(
        source,
        dest,
        symlinks=True,
    )


def class_to_source_path(
    src_dir: str,
    class_name: str,
) -> Path:
    outer = class_name.split("$", 1)[0]

    return (
        Path(src_dir)
        / Path(*outer.split(".")).with_suffix(".java")
    )


def gather_source_context(
    workdir: Path,
    max_context_chars: int,
) -> tuple[str, list[str], list[str]]:
    modified_raw = defects4j_export(
        workdir,
        "classes.modified",
    )

    src_dir = defects4j_export(
        workdir,
        "dir.src.classes",
    )

    trigger_raw = defects4j_export(
        workdir,
        "tests.trigger",
    )

    modified_classes = [
        item.strip()
        for item in re.split(
            r"[\r\n;]+",
            modified_raw,
        )
        if item.strip()
    ]

    trigger_tests = [
        item.strip()
        for item in re.split(
            r"[\r\n;]+",
            trigger_raw,
        )
        if item.strip()
    ]

    chunks = []
    included = []
    total = 0

    for class_name in modified_classes:
        rel_path = class_to_source_path(
            src_dir,
            class_name,
        )

        full_path = workdir / rel_path

        if not full_path.exists():
            matches = list(
                workdir.rglob(rel_path.name)
            )

            if len(matches) == 1:
                full_path = matches[0]
                rel_path = full_path.relative_to(workdir)
            else:
                continue

        source_text = full_path.read_text(
            errors="replace"
        )

        block = (
            f"\n===== FILE: {rel_path.as_posix()} =====\n"
            f"{source_text}\n"
        )

        if total + len(block) > max_context_chars:
            remaining = max_context_chars - total

            if remaining > 1000:
                chunks.append(
                    block[:remaining]
                    + "\n[TRUNCATED DUE TO CONTEXT LIMIT]\n"
                )
                included.append(
                    rel_path.as_posix()
                    + " [TRUNCATED]"
                )

            break

        chunks.append(block)
        included.append(rel_path.as_posix())
        total += len(block)

    return (
        "".join(chunks),
        included,
        trigger_tests,
    )


# ============================================================
# FAST TESTING
# ============================================================

def run_one_trigger_test(
    workdir: Path,
    test_name: str,
) -> dict[str, Any]:
    """
    Run exactly one Defects4J test method using:
        defects4j test -t Class::method
    """
    # Remove an old failure file so stale failures cannot be counted.
    failure_file = workdir / "failing_tests"
    if failure_file.exists():
        failure_file.unlink()

    proc = run_cmd(
        ["defects4j", "test", "-t", test_name],
        cwd=workdir,
        timeout=1800,
    )

    failures = read_failing_tests(workdir)

    return {
        "test": test_name,
        "output": proc.stdout,
        "failing_tests": failures,
        "failing_count": count_failing_tests(failures),
        "returncode": proc.returncode,
    }


def run_trigger_tests(
    workdir: Path,
    trigger_tests: list[str],
) -> dict[str, Any]:
    results = []

    for test_name in trigger_tests:
        result = run_one_trigger_test(
            workdir,
            test_name,
        )
        results.append(result)

        # One failing trigger is enough to reject the repair.
        if result["failing_count"] > 0:
            break

    total_failures = sum(
        item["failing_count"]
        for item in results
    )

    combined_output = "\n\n".join(
        f"===== {item['test']} =====\n{item['output']}"
        for item in results
    )

    combined_failures = "\n\n".join(
        item["failing_tests"]
        for item in results
        if item["failing_tests"]
    )

    return {
        "pass": total_failures == 0 and len(results) == len(trigger_tests),
        "failing_count": total_failures,
        "output": combined_output,
        "failing_tests": combined_failures,
        "tests_run": len(results),
    }


def run_full_suite(
    workdir: Path,
) -> dict[str, Any]:
    failure_file = workdir / "failing_tests"
    if failure_file.exists():
        failure_file.unlink()

    proc = run_cmd(
        ["defects4j", "test"],
        cwd=workdir,
        timeout=3600,
    )

    failures = read_failing_tests(
        workdir
    )

    failing_count = count_failing_tests(
        failures
    )

    return {
        "pass": failing_count == 0,
        "failing_count": failing_count,
        "output": proc.stdout,
        "failing_tests": failures,
        "returncode": proc.returncode,
    }


def run_baseline_trigger_tests(
    workdir: Path,
    trigger_tests: list[str],
) -> tuple[str, str, int]:
    """
    Baseline failure capture.

    We only need the known triggering test(s), not the whole suite.
    This is much faster and gives the model the relevant failure.
    """
    result = run_trigger_tests(
        workdir,
        trigger_tests,
    )

    return (
        result["output"],
        result["failing_tests"],
        result["failing_count"],
    )


# ============================================================
# MODEL PROMPT
# ============================================================

SYSTEM_PROMPT = """
You are participating in a controlled software-debugging study.

You must analyze only the buggy source code and failure information provided.

Do not assume access to:
- the fixed revision
- the issue tracker
- the fixing commit
- the documented root cause
- any hidden ground-truth information

Your task is to:

1. Identify the root cause of the defect.
2. Explain why that root cause produces the observed failure.
3. Propose a minimal source-code repair.

Return ONLY one valid JSON object with exactly these keys:

{
  "root_cause": "one concise root-cause statement",
  "explanation": "brief technical explanation",
  "file": "project-relative path to the file to edit",
  "old_code": "the exact existing source text to replace",
  "new_code": "the exact replacement source text"
}

Edit requirements:

- "file" must be a path relative to the project root.
- "old_code" must be copied EXACTLY from the provided buggy source.
- "old_code" must identify one unique location in the file.
- "new_code" should be the smallest repair that fixes the defect.
- Do not return a unified diff.
- Do not return Markdown code fences.
- Do not modify tests.
"""


def build_user_prompt(
    bug_id: str,
    trigger_tests: list[str],
    baseline_output: str,
    failing_tests: str,
    source_context: str,
) -> str:
    trimmed_output = baseline_output[-12000:]

    return f"""
BUG:
{bug_id}

TRIGGERING TESTS:
{chr(10).join(trigger_tests)}

DEFECTS4J TRIGGER-TEST OUTPUT:
{trimmed_output}

FAILING TEST DETAILS:
{failing_tests}

BUGGY SOURCE CODE:
{source_context}

Analyze this defect and return the required JSON object.
"""


# ============================================================
# MODEL RESPONSE PARSING
# ============================================================

def extract_json_object(
    text: str,
) -> dict[str, Any]:
    cleaned = text.strip()

    if cleaned.startswith("```"):
        cleaned = re.sub(
            r"^```(?:json)?\s*",
            "",
            cleaned,
        )

        cleaned = re.sub(
            r"\s*```$",
            "",
            cleaned,
        )

    try:
        obj = json.loads(cleaned)

    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")

        if (
            start == -1
            or end == -1
            or end <= start
        ):
            raise ValueError(
                "Model response did not contain valid JSON."
            )

        obj = json.loads(
            cleaned[start:end + 1]
        )

    required = [
        "root_cause",
        "explanation",
        "file",
        "old_code",
        "new_code",
    ]

    for key in required:
        if key not in obj:
            raise ValueError(
                f"Missing key: {key}"
            )

        if not isinstance(
            obj[key],
            str,
        ):
            raise ValueError(
                f"'{key}' must be a string."
            )

    return obj


# ============================================================
# OPENAI API
# ============================================================

def call_openai(
    model: str,
    api_key: str,
    system: str,
    user: str,
) -> tuple[str, dict]:
    url = (
        "https://api.openai.com/v1/responses"
    )

    payload = {
        "model": model,
        "instructions": system,
        "input": user,
        "max_output_tokens": 4000,
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    response = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=300,
    )

    if not response.ok:
        raise RuntimeError(
            f"OpenAI API error "
            f"{response.status_code}:\n"
            f"{response.text}"
        )

    data = response.json()

    texts = []

    for item in data.get(
        "output",
        [],
    ):
        if item.get("type") != "message":
            continue

        for content in item.get(
            "content",
            [],
        ):
            if (
                content.get("type")
                in ("output_text", "text")
                and content.get("text")
            ):
                texts.append(
                    content["text"]
                )

    text = "\n".join(texts).strip()

    if not text:
        raise RuntimeError(
            "OpenAI returned no text."
        )

    return text, data


# ============================================================
# ANTHROPIC API
# ============================================================

def call_anthropic(
    model: str,
    api_key: str,
    system: str,
    user: str,
) -> tuple[str, dict]:
    url = (
        "https://api.anthropic.com/v1/messages"
    )

    payload = {
        "model": model,
        "max_tokens": 4000,
        "system": system,
        "messages": [
            {
                "role": "user",
                "content": user,
            }
        ],
    }

    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }

    response = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=300,
    )

    if not response.ok:
        raise RuntimeError(
            f"Anthropic API error "
            f"{response.status_code}:\n"
            f"{response.text}"
        )

    data = response.json()

    texts = [
        block.get("text", "")
        for block in data.get(
            "content",
            [],
        )
        if block.get("type") == "text"
    ]

    text = "\n".join(
        item
        for item in texts
        if item
    ).strip()

    if not text:
        raise RuntimeError(
            "Anthropic returned no text."
        )

    return text, data


# ============================================================
# CALL CORRECT MODEL
# ============================================================

def call_model(
    cfg: ModelConfig,
    system: str,
    user: str,
) -> tuple[str, dict]:
    """
    Call the configured provider with automatic retries.

    Retries transient API failures and empty responses up to
    API_MAX_RETRIES total attempts using exponential backoff.
    """
    provider = cfg.provider.lower()
    last_error: Exception | None = None

    for attempt in range(1, API_MAX_RETRIES + 1):
        try:
            if provider == "openai":
                return call_openai(
                    cfg.model,
                    cfg.api_key,
                    system,
                    user,
                )

            if provider == "anthropic":
                return call_anthropic(
                    cfg.model,
                    cfg.api_key,
                    system,
                    user,
                )

            raise ValueError(
                f"Unsupported provider: {cfg.provider}"
            )

        except Exception as exc:
            last_error = exc

            if attempt >= API_MAX_RETRIES:
                break

            delay = API_RETRY_BASE_SECONDS * (2 ** (attempt - 1))

            print(
                f"  API attempt {attempt} failed: "
                f"{type(exc).__name__}: {exc}"
            )
            print(
                f"  Retrying in {delay:.0f} seconds..."
            )

            time.sleep(delay)

    raise RuntimeError(
        f"API call failed after {API_MAX_RETRIES} attempts: "
        f"{type(last_error).__name__}: {last_error}"
    )


# ============================================================
# DETERMINISTIC SOURCE EDITING
# ============================================================

def _normalize_line(line: str) -> str:
    """
    Normalize a source line for fallback matching:
    - trim leading/trailing whitespace
    - collapse internal whitespace runs
    """
    return re.sub(r"\s+", " ", line.strip())


def _normalized_lines(text: str) -> list[str]:
    return [
        _normalize_line(line)
        for line in text.splitlines()
    ]


def apply_source_edit(
    workdir: Path,
    file_path: str,
    old_code: str,
    new_code: str,
) -> tuple[bool, str]:
    """
    Apply the model's source edit.

    Matching strategy:
    1. Exact text match.
    2. If exact match fails, compare line-by-line after whitespace normalization.
       The fallback is used only if exactly one unique source location matches.

    This keeps application deterministic while tolerating harmless formatting
    differences such as indentation, tabs, or extra spaces.
    """
    rel = Path(file_path)

    if rel.is_absolute() or ".." in rel.parts:
        return (
            False,
            f"Invalid project-relative file path: {file_path}",
        )

    target = (workdir / rel).resolve()
    root = workdir.resolve()

    try:
        target.relative_to(root)
    except ValueError:
        return (
            False,
            f"Edit path escapes work directory: {file_path}",
        )

    if not target.exists():
        return (
            False,
            f"File does not exist: {file_path}",
        )

    original = target.read_text(errors="replace")

    # ----------------------------------------------------------
    # Strategy 1: exact match
    # ----------------------------------------------------------
    exact_count = original.count(old_code)

    if exact_count == 1:
        updated = original.replace(
            old_code,
            new_code,
            1,
        )

        target.write_text(
            updated,
            encoding="utf-8",
        )

        return (
            True,
            "Edit applied successfully using exact match.",
        )

    if exact_count > 1:
        return (
            False,
            f"old_code matched {exact_count} exact locations; edit is ambiguous.",
        )

    # ----------------------------------------------------------
    # Strategy 2: whitespace-normalized line match
    # ----------------------------------------------------------
    source_lines = original.splitlines(keepends=True)
    old_lines_raw = old_code.splitlines()

    if not old_lines_raw:
        return (
            False,
            "old_code was empty.",
        )

    old_norm = _normalized_lines(old_code)

    # Ignore leading/trailing blank lines in the model snippet.
    while old_norm and old_norm[0] == "":
        old_norm.pop(0)
        old_lines_raw.pop(0)

    while old_norm and old_norm[-1] == "":
        old_norm.pop()
        old_lines_raw.pop()

    if not old_norm:
        return (
            False,
            "old_code contained only whitespace.",
        )

    source_norm = [
        _normalize_line(line)
        for line in source_lines
    ]

    n = len(old_norm)
    matches: list[tuple[int, int]] = []

    for i in range(0, len(source_norm) - n + 1):
        if source_norm[i:i+n] == old_norm:
            matches.append((i, i+n))

    if len(matches) == 0:
        return (
            False,
            "old_code was not found, even after whitespace-normalized matching.",
        )

    if len(matches) > 1:
        return (
            False,
            f"Whitespace-normalized old_code matched {len(matches)} locations; edit is ambiguous.",
        )

    start_line, end_line = matches[0]

    # Preserve the file's newline convention around the replacement.
    replacement = new_code

    # If the replaced source slice ended with a newline and new_code does not,
    # preserve that terminating newline.
    source_slice = "".join(source_lines[start_line:end_line])

    if source_slice.endswith("\r\n"):
        if not replacement.endswith("\r\n"):
            replacement = replacement.rstrip("\r\n") + "\r\n"
    elif source_slice.endswith("\n"):
        if not replacement.endswith("\n"):
            replacement = replacement.rstrip("\r\n") + "\n"

    updated = (
        "".join(source_lines[:start_line])
        + replacement
        + "".join(source_lines[end_line:])
    )

    target.write_text(
        updated,
        encoding="utf-8",
    )

    return (
        True,
        "Edit applied successfully using whitespace-normalized unique match.",
    )


# ============================================================
# RESULTS CSV
# ============================================================

RESULT_FIELDS = [
    "bug_id",
    "model_name",
    "provider",
    "model_id",
    "trigger_tests",
    "source_files",
    "baseline_failing_count",
    "model_root_cause",
    "model_explanation",
    "edit_file",
    "edit_applied",
    "trigger_tests_pass",
    "trigger_failing_count_after",
    "full_suite_run",
    "full_suite_pass",
    "full_suite_failing_count_after",
    "patch_passes",
    "explanation_score",
    "outcome",
    "response_file",
    "edit_file_record",
    "error",
]


def append_result(
    csv_path: Path,
    row: dict[str, Any],
) -> None:
    exists = csv_path.exists()

    with csv_path.open(
        "a",
        newline="",
        encoding="utf-8",
    ) as f:
        writer = csv.DictWriter(
            f,
            fieldnames=RESULT_FIELDS,
        )

        if not exists:
            writer.writeheader()

        writer.writerow(
            {
                key: row.get(key, "")
                for key in RESULT_FIELDS
            }
        )


def completed_pairs(
    csv_path: Path,
) -> set[tuple[str, str]]:
    done = set()

    if not csv_path.exists():
        return done

    with csv_path.open(
        newline="",
        encoding="utf-8",
    ) as f:
        for row in csv.DictReader(f):
            if (
                row.get("bug_id")
                and row.get("model_name")
            ):
                done.add(
                    (
                        row["bug_id"],
                        row["model_name"],
                    )
                )

    return done


# ============================================================
# LOAD CONFIG
# ============================================================

def load_models(
    path: Path,
) -> list[ModelConfig]:
    data = json.loads(
        path.read_text()
    )

    if (
        not isinstance(data, list)
        or len(data) < 2
    ):
        raise ValueError(
            "models.json must contain "
            "at least two model configurations."
        )

    return [
        ModelConfig(
            name=item["name"],
            provider=item["provider"],
            model=item["model"],
            api_key=item["api_key"],
        )
        for item in data
    ]


def load_bugs(
    path: Path,
) -> list[str]:
    bugs = []

    for line in path.read_text().splitlines():
        line = line.strip()

        if (
            not line
            or line.startswith("#")
        ):
            continue

        bugs.append(line)

    return bugs


def _truthy(value: str) -> bool:
    return str(value).strip().lower() in {
        "true",
        "1",
        "yes",
        "y",
    }


def load_retry_pairs(
    csv_path: Path,
) -> set[tuple[str, str]]:
    """
    Return model/bug pairs that should be rerun.

    A row is considered failed/incomplete if:
    - the error column is non-empty, OR
    - edit_applied is not True

    This targets tooling/application failures only. A legitimate repair that
    applied successfully but failed tests is NOT retried.
    """
    retry = set()

    if not csv_path.exists():
        return retry

    with csv_path.open(
        newline="",
        encoding="utf-8",
    ) as f:
        for row in csv.DictReader(f):
            bug_id = row.get("bug_id", "").strip()
            model_name = row.get("model_name", "").strip()

            if not bug_id or not model_name:
                continue

            has_error = bool(
                row.get("error", "").strip()
            )

            edit_applied = _truthy(
                row.get("edit_applied", "")
            )

            if has_error or not edit_applied:
                retry.add(
                    (
                        bug_id,
                        model_name,
                    )
                )

    return retry


def remove_retry_rows(
    csv_path: Path,
    retry_pairs: set[tuple[str, str]],
) -> None:
    """
    Remove rows for retry_pairs from results.csv so successful reruns replace
    them rather than creating duplicate observations.
    """
    if not csv_path.exists() or not retry_pairs:
        return

    with csv_path.open(
        newline="",
        encoding="utf-8",
    ) as f:
        rows = list(
            csv.DictReader(f)
        )

    kept = [
        row
        for row in rows
        if (
            row.get("bug_id", ""),
            row.get("model_name", ""),
        )
        not in retry_pairs
    ]

    with csv_path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as f:
        writer = csv.DictWriter(
            f,
            fieldnames=RESULT_FIELDS,
        )
        writer.writeheader()

        for row in kept:
            writer.writerow(
                {
                    key: row.get(key, "")
                    for key in RESULT_FIELDS
                }
            )


# ============================================================
# MAIN STUDY
# ============================================================

def main() -> int:
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--bugs",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--models",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--out",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=None,
    )

    parser.add_argument(
        "--max-context-chars",
        type=int,
        default=50000,
    )

    parser.add_argument(
        "--keep-workdirs",
        action="store_true",
    )

    parser.add_argument(
        "--overwrite",
        action="store_true",
    )

    parser.add_argument(
        "--trigger-only",
        action="store_true",
        help=(
            "Skip the full test suite after the triggering test passes. "
            "Useful for a fast pilot, but do NOT use for final patch-correctness results."
        ),
    )

    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help=(
            "Rerun only observations in the existing results.csv that had "
            "an API/parsing error or whose source edit could not be applied. "
            "Legitimate test failures are not rerun."
        ),
    )

    args = parser.parse_args()


    # --------------------------------------------------------
    # Verify required tools
    # --------------------------------------------------------

    if shutil.which("defects4j") is None:
        print(
            "ERROR: defects4j is not on PATH.",
            file=sys.stderr,
        )
        return 2

    if shutil.which("git") is None:
        print(
            "ERROR: git is not on PATH.",
            file=sys.stderr,
        )
        return 2


    # --------------------------------------------------------
    # Load experiment configuration
    # --------------------------------------------------------

    bugs = load_bugs(
        args.bugs
    )

    if args.limit is not None:
        bugs = bugs[:args.limit]

    models = load_models(
        args.models
    )


    # --------------------------------------------------------
    # Create output folders
    # --------------------------------------------------------

    args.out.mkdir(
        parents=True,
        exist_ok=True,
    )

    raw_dir = (
        args.out
        / "raw_responses"
    )

    edit_dir = (
        args.out
        / "edits"
    )

    log_dir = (
        args.out
        / "logs"
    )

    work_root = (
        args.out
        / "workdirs"
    )

    base_root = (
        args.out
        / "base_buggy"
    )

    for directory in (
        raw_dir,
        edit_dir,
        log_dir,
        work_root,
        base_root,
    ):
        directory.mkdir(
            parents=True,
            exist_ok=True,
        )

    results_csv = (
        args.out
        / "results.csv"
    )

    retry_pairs: set[tuple[str, str]] = set()

    if args.retry_failed:
        if not results_csv.exists():
            print(
                "ERROR: --retry-failed requires an existing results.csv "
                f"in {args.out}",
                file=sys.stderr,
            )
            return 2

        retry_pairs = load_retry_pairs(
            results_csv
        )

        if not retry_pairs:
            print(
                "No failed/incomplete observations found to retry."
            )
            return 0

        print(
            f"Retry mode: found {len(retry_pairs)} failed/incomplete observations."
        )

        # Remove the old failed rows first so reruns replace them cleanly.
        remove_retry_rows(
            results_csv,
            retry_pairs,
        )

        # Everything not in retry_pairs is considered done.
        done = completed_pairs(
            results_csv
        )

    else:
        done = (
            set()
            if args.overwrite
            else completed_pairs(results_csv)
        )

    total = (
        len(bugs)
        * len(models)
    )

    current = 0


    # ========================================================
    # BUG LOOP
    # ========================================================

    for bug_id in bugs:
        # In retry mode, skip the entire bug unless at least one model
        # observation for this bug actually needs to be rerun.
        if args.retry_failed:
            bug_needs_retry = any(
                retry_bug_id == bug_id
                for retry_bug_id, _ in retry_pairs
            )

            if not bug_needs_retry:
                continue

        project, bug_num = (
            parse_bug_id(bug_id)
        )

        base_workdir = (
            base_root / bug_id
        )

        print(
            f"\nPreparing baseline for {bug_id}..."
        )

        try:
            # One checkout per bug.
            checkout_bug(
                project,
                bug_num,
                base_workdir,
            )

            print(
                "  Gathering source and triggering tests..."
            )

            (
                source_context,
                source_files,
                trigger_tests,
            ) = gather_source_context(
                base_workdir,
                args.max_context_chars,
            )

            if not source_context.strip():
                raise RuntimeError(
                    "No modified source files found."
                )

            if not trigger_tests:
                raise RuntimeError(
                    "No triggering tests found."
                )

            print(
                "  Running baseline triggering test(s) once..."
            )

            (
                baseline_output,
                baseline_failures,
                baseline_count,
            ) = run_baseline_trigger_tests(
                base_workdir,
                trigger_tests,
            )

            if baseline_count == 0:
                print(
                    "  WARNING: baseline triggering tests did not fail."
                )

            # Build one identical prompt per bug; both models get same input.
            user_prompt = build_user_prompt(
                bug_id,
                trigger_tests,
                baseline_output,
                baseline_failures,
                source_context,
            )

        except Exception as exc:
            print(
                f"  BASELINE ERROR: {type(exc).__name__}: {exc}"
            )

            # Record an error row for every model so the study can resume cleanly.
            for cfg in models:
                pair = (
                    bug_id,
                    cfg.name,
                )

                if pair in done:
                    continue

                append_result(
                    results_csv,
                    {
                        "bug_id": bug_id,
                        "model_name": cfg.name,
                        "provider": cfg.provider,
                        "model_id": cfg.model,
                        "error": (
                            f"Baseline {type(exc).__name__}: {exc}"
                        ),
                    },
                )

            continue


        # ====================================================
        # MODEL LOOP
        # ====================================================

        for cfg in models:
            current += 1

            pair = (
                bug_id,
                cfg.name,
            )

            if args.retry_failed and pair not in retry_pairs:
                continue

            if pair in done:
                print(
                    f"[{current}/{total}] "
                    f"SKIP {bug_id} / {cfg.name}"
                )
                continue

            print(
                f"\n[{current}/{total}] "
                f"{bug_id} / {cfg.name}"
            )

            safe_model = re.sub(
                r"[^A-Za-z0-9_.-]+",
                "_",
                cfg.name,
            )

            run_id = (
                f"{bug_id}_{safe_model}"
            )

            workdir = (
                work_root
                / run_id
            )

            row = {
                "bug_id": bug_id,
                "model_name": cfg.name,
                "provider": cfg.provider,
                "model_id": cfg.model,
                "trigger_tests": "; ".join(
                    trigger_tests
                ),
                "source_files": "; ".join(
                    source_files
                ),
                "baseline_failing_count": (
                    baseline_count
                ),
                "explanation_score": "",
                "outcome": "",
            }

            try:
                # --------------------------------------------
                # Copy clean buggy baseline
                # --------------------------------------------

                print(
                    "  Copying clean buggy baseline..."
                )

                copy_bug_workdir(
                    base_workdir,
                    workdir,
                )


                # --------------------------------------------
                # Save prompt
                # --------------------------------------------

                prompt_file = (
                    log_dir
                    / f"{run_id}_prompt.txt"
                )

                prompt_file.write_text(
                    SYSTEM_PROMPT
                    + "\n\n"
                    + user_prompt,
                    encoding="utf-8",
                )


                # --------------------------------------------
                # Call model
                # --------------------------------------------

                print(
                    "  Calling model..."
                )

                text, raw_response = (
                    call_model(
                        cfg,
                        SYSTEM_PROMPT,
                        user_prompt,
                    )
                )


                # --------------------------------------------
                # Save raw API response
                # --------------------------------------------

                raw_json_file = (
                    raw_dir
                    / f"{run_id}_api.json"
                )

                raw_json_file.write_text(
                    json.dumps(
                        raw_response,
                        indent=2,
                    ),
                    encoding="utf-8",
                )

                response_file = (
                    raw_dir
                    / f"{run_id}_text.txt"
                )

                response_file.write_text(
                    text,
                    encoding="utf-8",
                )

                row["response_file"] = (
                    str(response_file)
                )


                # --------------------------------------------
                # Parse model output
                # --------------------------------------------

                parsed = extract_json_object(
                    text
                )

                row["model_root_cause"] = (
                    parsed["root_cause"]
                )

                row["model_explanation"] = (
                    parsed["explanation"]
                )

                row["edit_file"] = (
                    parsed["file"]
                )


                # --------------------------------------------
                # Save edit record
                # --------------------------------------------

                edit_record_file = (
                    edit_dir
                    / f"{run_id}.json"
                )

                edit_record_file.write_text(
                    json.dumps(
                        {
                            "file": parsed["file"],
                            "old_code": parsed["old_code"],
                            "new_code": parsed["new_code"],
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )

                row["edit_file_record"] = (
                    str(edit_record_file)
                )


                # --------------------------------------------
                # Apply deterministic text edit
                # --------------------------------------------

                print(
                    "  Applying model source edit..."
                )

                (
                    edit_ok,
                    edit_message,
                ) = apply_source_edit(
                    workdir,
                    parsed["file"],
                    parsed["old_code"],
                    parsed["new_code"],
                )

                row["edit_applied"] = (
                    edit_ok
                )

                (
                    log_dir
                    / f"{run_id}_edit_apply.txt"
                ).write_text(
                    edit_message,
                    encoding="utf-8",
                )

                if not edit_ok:
                    row["trigger_tests_pass"] = False
                    row["full_suite_run"] = False
                    row["patch_passes"] = False

                    print(
                        f"  Edit could not be applied: {edit_message}"
                    )

                else:
                    # ----------------------------------------
                    # FAST GATE: trigger tests first
                    # ----------------------------------------

                    print(
                        "  Running triggering test(s)..."
                    )

                    trigger_result = run_trigger_tests(
                        workdir,
                        trigger_tests,
                    )

                    row["trigger_tests_pass"] = (
                        trigger_result["pass"]
                    )

                    row[
                        "trigger_failing_count_after"
                    ] = (
                        trigger_result["failing_count"]
                    )

                    (
                        log_dir
                        / f"{run_id}_trigger_tests.txt"
                    ).write_text(
                        trigger_result["output"],
                        encoding="utf-8",
                    )

                    (
                        log_dir
                        / f"{run_id}_trigger_failures.txt"
                    ).write_text(
                        trigger_result["failing_tests"],
                        encoding="utf-8",
                    )


                    if not trigger_result["pass"]:
                        # No reason to spend time on the full suite.
                        row["full_suite_run"] = False
                        row["full_suite_pass"] = False
                        row["patch_passes"] = False

                        print(
                            "  Triggering test still fails; skipping full suite."
                        )


                    elif args.trigger_only:
                        # Fast pilot mode.
                        row["full_suite_run"] = False
                        row["full_suite_pass"] = ""
                        row["patch_passes"] = True

                        print(
                            "  Triggering test passed. --trigger-only: skipping full suite."
                        )


                    else:
                        # ------------------------------------
                        # Full suite only after trigger passes
                        # ------------------------------------

                        print(
                            "  Trigger passed; running full test suite..."
                        )

                        full_result = run_full_suite(
                            workdir
                        )

                        row["full_suite_run"] = True

                        row["full_suite_pass"] = (
                            full_result["pass"]
                        )

                        row[
                            "full_suite_failing_count_after"
                        ] = (
                            full_result["failing_count"]
                        )

                        row["patch_passes"] = (
                            full_result["pass"]
                        )

                        (
                            log_dir
                            / f"{run_id}_full_suite.txt"
                        ).write_text(
                            full_result["output"],
                            encoding="utf-8",
                        )

                        (
                            log_dir
                            / f"{run_id}_full_suite_failures.txt"
                        ).write_text(
                            full_result["failing_tests"],
                            encoding="utf-8",
                        )

                        print(
                            f"  Full suite passes: "
                            f"{row['full_suite_pass']}"
                        )


            # =================================================
            # ERROR HANDLING
            # =================================================

            except Exception as exc:
                row["error"] = (
                    f"{type(exc).__name__}: "
                    f"{exc}"
                )

                print(
                    f"  ERROR: {row['error']}"
                )


            # =================================================
            # SAVE RESULT
            # =================================================

            finally:
                append_result(
                    results_csv,
                    row,
                )

                if (
                    not args.keep_workdirs
                    and workdir.exists()
                ):
                    shutil.rmtree(
                        workdir,
                        ignore_errors=True,
                    )

                time.sleep(0.2)


        # Base checkout no longer needed after both models finish.
        if (
            not args.keep_workdirs
            and base_workdir.exists()
        ):
            shutil.rmtree(
                base_workdir,
                ignore_errors=True,
            )


    print(
        "\nStudy complete."
    )

    print(
        f"Results saved to:\n"
        f"{results_csv}"
    )

    print(
        "\nManually fill the "
        "'explanation_score' column "
        "with 0, 1, or 2."
    )

    if args.trigger_only:
        print(
            "\nNOTE: This run used --trigger-only. "
            "Use the full suite for final patch-correctness results."
        )

    if args.retry_failed:
        print(
            "\nRetry mode complete. Failed/incomplete rows were replaced "
            "in the existing results.csv."
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
