#!/usr/bin/env python3
"""
Automatically score LLM debugging explanations in results.csv.

What it does
------------
1. Reads results.csv and models.json from the same directory by default.
2. Uses the first OpenAI model entry in models.json as the judge.
3. Compares ONLY:
      - the documented ground-truth root cause
      - model_root_cause
      - model_explanation
   It intentionally does NOT show the judge whether the patch passed.
4. Fills explanation_score with:
      2 = correct
      1 = partially correct
      0 = incorrect
5. Fills outcome using patch/application status + explanation score.
6. Creates a timestamped backup of results.csv before changing it.
7. Writes judge reasoning to explanation_scoring_audit.jsonl.
8. Saves progress after each scored row, so an interrupted run can resume.

Usage
-----
Run from the folder containing results.csv and models.json:

    python3 score_explanations.py

Optional:
    python3 score_explanations.py --overwrite-scores
    python3 score_explanations.py --results other_results.csv
    python3 score_explanations.py --models other_models.json
    python3 score_explanations.py --judge-model MODEL_ID

Methodological note
-------------------
The score is based only on explanation/root-cause agreement with the documented
ground truth. Patch correctness is deliberately hidden from the judge to avoid
biasing the explanation score.
"""

import argparse
import csv
import json
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests


# ---------------------------------------------------------------------------
# Ground-truth root causes for the 50 selected Apache Commons Lang defects.
# ---------------------------------------------------------------------------

GROUND_TRUTH = {
    "Lang-1": (
        "NumberUtils incorrectly assumes hexadecimal values fit within an Integer "
        "and does not properly support larger hexadecimal Long values."
    ),
    "Lang-3": (
        "NumberUtils.createNumber tries floating-point input as Float first, "
        "causing precision loss instead of selecting Double or BigDecimal when needed."
    ),
    "Lang-4": (
        "LookupTranslator uses arbitrary CharSequence objects as HashMap keys even "
        "though equality and hash-code behavior are not guaranteed across implementations."
    ),
    "Lang-5": (
        "LocaleUtils.toLocale mishandles locale strings beginning with an underscore "
        "when the language component is missing."
    ),
    "Lang-6": (
        "CharSequenceTranslator mishandles Unicode surrogate pairs, causing incorrect "
        "indexing and StringIndexOutOfBoundsException."
    ),
    "Lang-7": (
        "NumberUtils.createNumber returns null for strings starting with '--' instead "
        "of throwing the documented NumberFormatException."
    ),
    "Lang-8": (
        "FastDateFormat TimeZoneNameRule uses the formatter instance timezone instead "
        "of the Calendar timezone, so the 'z' pattern may print the wrong timezone name."
    ),
    "Lang-9": (
        "FastDateParser fails to reject an unterminated quoted date pattern and treats "
        "the malformed pattern as parseable."
    ),
    "Lang-10": (
        "FastDateParser treats one whitespace character in the pattern as matching "
        "arbitrary whitespace, unlike SimpleDateFormat."
    ),
    "Lang-11": (
        "RandomStringUtils passes end-start to Random.nextInt; when end <= start the "
        "bound is non-positive and causes IllegalArgumentException."
    ),
    "Lang-12": (
        "RandomStringUtils fails to validate the requested range or an empty character "
        "array, causing an invalid random index or ArrayIndexOutOfBoundsException."
    ),
    "Lang-13": (
        "SerializationUtils custom ClassLoaderAwareObjectInputStream overrides "
        "resolveClass without the superclass primitive-class fallback, causing primitive "
        "Class objects to fail during cloning."
    ),
    "Lang-14": (
        "StringUtils equality relies on CharSequence.equals even though equality "
        "semantics differ across CharSequence implementations."
    ),
    "Lang-16": (
        "NumberUtils.createNumber recognizes lowercase hexadecimal prefixes but not "
        "uppercase '0X' or '-0X', even though decode methods support them."
    ),
    "Lang-17": (
        "CharSequenceTranslator uses code-point count as the loop bound while indexing "
        "UTF-16 characters; supplementary characters require iterating to input.length()."
    ),
    "Lang-21": (
        "DateUtils.isSameLocalTime compares Calendar.HOUR (12-hour clock) rather than "
        "HOUR_OF_DAY, so times 12 hours apart can be treated as the same local time."
    ),
    "Lang-22": (
        "Fraction.greatestCommonDivisor mishandles Integer.MIN_VALUE with powers of two "
        "because of overflow-related GCD logic."
    ),
    "Lang-23": (
        "ExtendedMessageFormat inherits equals() from MessageFormat while adding fields, "
        "so equality ignores subclass state."
    ),
    "Lang-24": (
        "NumberUtils.isNumber allows an L/l suffix after a decimal value such as 1.1L "
        "because the suffix logic does not reject a decimal point."
    ),
    "Lang-26": (
        "FastDateFormat fails to preserve locale week-definition settings and instead "
        "uses system-locale first-day/minimal-days values, which can output the wrong week."
    ),
    "Lang-28": (
        "StringEscapeUtils.escapeXML processes UTF-16 one Java char at a time rather "
        "than Unicode code points, splitting supplementary surrogate pairs."
    ),
    "Lang-32": (
        "ToStringStyle creates a ThreadLocal registry but never removes its value, "
        "retaining web-application classes across reloads and causing a memory leak."
    ),
    "Lang-34": (
        "ToStringStyle creates a ThreadLocal registry but never removes its value, "
        "retaining web-application classes across reloads and causing a memory leak."
    ),
    "Lang-36": (
        "NumberUtils.isNumber rejects a valid numeric string ending with a single "
        "trailing decimal point because the end-of-string logic fails to accept it."
    ),
    "Lang-37": (
        "ArrayUtils.addAll array-copy behavior cannot safely store mixed component "
        "types; combining arrays such as Integer[] and Long[] can throw ArrayStoreException."
    ),
    "Lang-38": (
        "Certain Calendar construction or timezone-change paths leave fields stale until "
        "getTime is called; DateFormatUtils does not normalize before formatting, yielding "
        "the wrong timezone-adjusted value."
    ),
    "Lang-40": (
        "Case-insensitive handling uses locale-sensitive String case conversion, causing "
        "incorrect comparison under locale-dependent case folding."
    ),
    "Lang-41": (
        "ClassUtils.getShortClassName mishandles JVM array class-name syntax and leaves "
        "the trailing semicolon from reference-array descriptors."
    ),
    "Lang-42": (
        "StringEscapeUtils.escapeHtml treats supplementary Unicode characters as separate "
        "UTF-16 surrogates, escaping one character as two entities."
    ),
    "Lang-43": (
        "ExtendedMessageFormat quoted-pattern parsing does not advance position after an "
        "escaped quote, repeatedly processes the same position, and can exhaust memory."
    ),
    "Lang-44": (
        "NumberUtils.createNumber strips a trailing L/l type suffix before validating "
        "the remaining numeric text. For input consisting only of L/l, the remaining "
        "string is empty but the method indexes its first character, causing "
        "StringIndexOutOfBoundsException."
    ),
    "Lang-45": (
        "WordUtils.abbreviate clamps the upper bound to the string length but not the "
        "lower bound. When lower is greater than the string length, upper is later raised "
        "to lower and substring goes out of bounds."
    ),
    "Lang-46": (
        "StringEscapeUtils uses shared Java/JavaScript escaping logic that also escapes "
        "forward slashes for Java. Slash escaping introduced for JavaScript is incorrectly "
        "applied by escapeJava, producing invalid Java escapes such as '\\/'."
    ),
    "Lang-47": (
        "StrBuilder fixed-width append methods mishandle null when nullText is unset and "
        "proceed as if a non-null string exists, causing NullPointerException."
    ),
    "Lang-49": (
        "Fraction.reduce does not special-case a zero numerator before GCD reduction, "
        "allowing the reduction algorithm to infinite-loop for zero fractions."
    ),
    "Lang-50": (
        "FastDateFormat.getDateInstance/getDateTimeInstance assume the JVM default Locale "
        "will not change. A cached formatter is reused after Locale.getDefault changes, "
        "retaining the old locale rules."
    ),
    "Lang-51": (
        "BooleanUtils.toBoolean has unintended switch fall-through from the three-character "
        "to the four-character case. A non-match such as 'tru' reaches fourth-character "
        "indexing and causes StringIndexOutOfBoundsException."
    ),
    "Lang-52": (
        "StringEscapeUtils.escapeJavaScript does not escape forward slashes, so '</script>' "
        "remains intact; JavaScript mode needs '\\/'."
    ),
    "Lang-53": (
        "DateUtils.round internal modify arithmetic mishandles minute/second-level rounding; "
        "lower-order fields are normalized using the wrong rounding calculation."
    ),
    "Lang-54": (
        "LocaleUtils.toLocale rejects language-plus-variant strings with an empty country, "
        "such as 'fr__POSIX', even though java.util.Locale permits them."
    ),
    "Lang-55": (
        "StopWatch.stop always overwrites stopTime with the current time even when suspended; "
        "stopping while suspended therefore includes suspended time instead of preserving "
        "the suspension time."
    ),
    "Lang-56": (
        "FastDateFormat is serializable, but mRules contains non-serializable rule objects "
        "and the field is not transient, so serialization fails instead of rebuilding rules "
        "after deserialization."
    ),
    "Lang-57": (
        "LocaleUtils.cAvailableLocaleSet is lazily initialized, but isAvailableLocale accesses "
        "the field directly; if availableLocaleSet has not initialized it, the null field is "
        "dereferenced and causes NullPointerException."
    ),
    "Lang-58": (
        "NumberUtils.createNumber validates an L/l-suffixed integer with "
        "isDigits(numeric.substring(1)); for a one-digit value such as '1l', substring(1) "
        "is empty and the valid number is rejected."
    ),
    "Lang-59": (
        "StrBuilder.appendFixedWidthPadRight has incorrect copy/padding calculations against "
        "the backing buffer, causing ArrayIndexOutOfBoundsException for certain widths."
    ),
    "Lang-60": (
        "Several StrBuilder operations use the backing array length (thisBuf.length) instead "
        "of the logical character count (size), so spare buffer capacity is treated as real "
        "content and causes incorrect indexing or copying."
    ),
    "Lang-61": (
        "StrBuilder.replaceAll/deleteAll mutate the buffer while continuing to use positions "
        "based on the pre-mutation layout; length changes cause invalid copy bounds and "
        "ArrayIndexOutOfBoundsException."
    ),
    "Lang-62": (
        "StringEscapeUtils XML entity unescaping treats an overlong numeric-looking entity "
        "such as '&12345678;' as an entity candidate instead of leaving the unsupported or "
        "invalid entity unchanged, causing incorrect unescaping."
    ),
    "Lang-64": (
        "ValuedEnum.compareTo compares only the integer value and does not enforce compatible "
        "enum types, so unrelated subclasses with the same value compare equal."
    ),
    "Lang-65": (
        "DateUtils.truncate field-based Calendar truncation mishandles DST transitions; around "
        "a repeated hour it can reconstruct the same wall-clock hour with the wrong offset, "
        "shifting the actual instant by an hour."
    ),
}


SYSTEM_PROMPT = """You are an independent evaluator scoring explanations of real software defects.

You will receive:
1. A documented ground-truth root cause.
2. A model-generated root-cause statement.
3. A model-generated explanation.

Score ONLY whether the generated root-cause statement and explanation correctly
identify and explain the documented defect.

Do not judge writing style, patch quality, code quality, or whether a proposed
repair would pass tests. Patch/test results are intentionally withheld.

Rubric:
2 = Correct
    The response identifies the documented root cause and correctly explains the
    important mechanism that causes the failure. Exact wording is not required.

1 = Partially correct
    The response identifies the correct general area or mechanism, but omits,
    weakens, or misstates an important detail needed to accurately characterize
    the documented root cause.

0 = Incorrect
    The response gives the wrong root cause, only restates the observed symptom,
    focuses on an unrelated issue, or contradicts the documented root cause.

Be conservative. A plausible explanation is not enough; it must agree with the
provided documented root cause.

Return ONLY valid JSON in exactly this form:
{"score": 0, "justification": "brief explanation"}

The score must be the integer 0, 1, or 2.
"""


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--results", default="results.csv")
    p.add_argument("--models", default="models.json")
    p.add_argument(
        "--audit",
        default="explanation_scoring_audit.jsonl",
    )
    p.add_argument(
        "--judge-model",
        default=None,
        help=(
            "Optional OpenAI model ID override. By default the script uses "
            "the first provider='openai' entry in models.json."
        ),
    )
    p.add_argument(
        "--overwrite-scores",
        action="store_true",
        help="Rescore rows that already contain explanation_score.",
    )
    p.add_argument(
        "--max-retries",
        type=int,
        default=3,
    )
    p.add_argument(
        "--debug-dir",
        default="judge_debug",
        help="Directory for raw API responses when judging fails.",
    )
    return p.parse_args()


def load_openai_config(path: Path) -> tuple[str, str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))

    if isinstance(data, dict):
        # Allow either {"models":[...]} or a single config object.
        configs = data.get("models", [data])
    else:
        configs = data

    for cfg in configs:
        if str(cfg.get("provider", "")).lower() == "openai":
            name = str(cfg.get("name", "OpenAI judge"))
            model = str(cfg.get("model", "")).strip()
            api_key = str(cfg.get("api_key", "")).strip()

            if not model:
                raise ValueError("OpenAI config is missing 'model'.")
            if not api_key:
                raise ValueError("OpenAI config is missing 'api_key'.")

            return name, model, api_key

    raise ValueError(
        "No provider='openai' entry was found in models.json."
    )


def extract_response_text(data: dict[str, Any]) -> str:
    texts = []

    for item in data.get("output", []):
        if item.get("type") != "message":
            continue

        for content in item.get("content", []):
            if (
                content.get("type") in ("output_text", "text")
                and content.get("text")
            ):
                texts.append(content["text"])

    # Some API responses expose output_text directly.
    if not texts and data.get("output_text"):
        texts.append(str(data["output_text"]))

    return "\n".join(texts).strip()


def call_openai(
    model: str,
    api_key: str,
    user_prompt: str,
    max_retries: int,
    debug_dir: Path,
    debug_stem: str,
) -> tuple[int, str, str]:
    url = "https://api.openai.com/v1/responses"

    score_schema = {
        "type": "object",
        "properties": {
            "score": {
                "type": "integer",
                "enum": [0, 1, 2],
            },
            "justification": {
                "type": "string",
                "minLength": 1,
            },
        },
        "required": [
            "score",
            "justification",
        ],
        "additionalProperties": False,
    }

    payload = {
        "model": model,
        "instructions": SYSTEM_PROMPT,
        "input": user_prompt,
        "max_output_tokens": 2000,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "explanation_score",
                "schema": score_schema,
                "strict": True,
            }
        },
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    last_error = None
    debug_dir.mkdir(parents=True, exist_ok=True)

    for attempt in range(1, max_retries + 1):
        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=180,
            )

            raw_http_text = response.text

            if not response.ok:
                debug_path = (
                    debug_dir
                    / f"{debug_stem}_attempt{attempt}_http_error.json"
                )
                debug_path.write_text(
                    raw_http_text,
                    encoding="utf-8",
                )
                raise RuntimeError(
                    f"OpenAI API error {response.status_code}: "
                    f"{raw_http_text[:1000]}"
                )

            data = response.json()

            # Save every retry response for the failing observations so we can
            # inspect status/incomplete_details/output item types if needed.
            debug_path = (
                debug_dir
                / f"{debug_stem}_attempt{attempt}.json"
            )
            debug_path.write_text(
                json.dumps(
                    data,
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            raw_text = extract_response_text(data)

            if not raw_text:
                status = data.get("status")
                incomplete = data.get("incomplete_details")
                output_types = [
                    item.get("type")
                    for item in data.get("output", [])
                    if isinstance(item, dict)
                ]
                raise ValueError(
                    "OpenAI returned no response text. "
                    f"status={status!r}, "
                    f"incomplete_details={incomplete!r}, "
                    f"output_types={output_types!r}. "
                    f"Raw response saved to {debug_path}"
                )

            # Structured Outputs should already be valid JSON.
            # Keep a fallback extractor for compatibility.
            cleaned = raw_text.strip()

            try:
                obj = json.loads(cleaned)
            except json.JSONDecodeError:
                match = re.search(
                    r"\{.*\}",
                    cleaned,
                    flags=re.DOTALL,
                )
                if not match:
                    raise ValueError(
                        "Structured response contained no JSON object. "
                        f"Raw response saved to {debug_path}"
                    )
                obj = json.loads(match.group(0))

            score = obj.get("score")
            justification = str(
                obj.get("justification", "")
            ).strip()

            if score not in (0, 1, 2):
                raise ValueError(
                    f"Invalid score returned: {score!r}. "
                    f"Raw response saved to {debug_path}"
                )

            if not justification:
                raise ValueError(
                    "Judge returned an empty justification. "
                    f"Raw response saved to {debug_path}"
                )

            return int(score), justification, raw_text

        except Exception as exc:
            last_error = exc

            if attempt < max_retries:
                delay = 2 ** attempt
                print(
                    f"    Judge attempt {attempt} failed: {exc}"
                )
                print(
                    f"    Retrying in {delay}s..."
                )
                time.sleep(delay)

    raise RuntimeError(
        f"Judge failed after {max_retries} attempts: {last_error}"
    )


def is_true(value: Any) -> bool:
    return str(value).strip().lower() in {
        "true", "1", "yes", "y"
    }


def score_label(score: int) -> str:
    return {
        2: "Explanation Correct",
        1: "Explanation Partial",
        0: "Explanation Incorrect",
    }[score]


def make_outcome(row: dict[str, str], score: int) -> str:
    explanation = score_label(score)

    # Keep edit/application failures distinct from genuine repair failures.
    if not is_true(row.get("edit_applied", "")):
        return f"Application Failure / {explanation}"

    if is_true(row.get("patch_passes", "")):
        return f"Patch Pass / {explanation}"

    return f"Patch Fail / {explanation}"


def score_is_present(value: Any) -> bool:
    text = str(value).strip()

    if text == "" or text.lower() in {"nan", "none"}:
        return False

    try:
        return int(float(text)) in (0, 1, 2)
    except Exception:
        return False


def write_csv(
    path: Path,
    fieldnames: list[str],
    rows: list[dict[str, str]],
) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")

    with tmp.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as f:
        writer = csv.DictWriter(
            f,
            fieldnames=fieldnames,
        )
        writer.writeheader()
        writer.writerows(rows)

    tmp.replace(path)


def append_audit(
    path: Path,
    record: dict[str, Any],
) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                record,
                ensure_ascii=False,
            )
            + "\n"
        )


def main() -> int:
    args = parse_args()

    results_path = Path(args.results).expanduser().resolve()
    models_path = Path(args.models).expanduser().resolve()
    audit_path = Path(args.audit).expanduser().resolve()
    debug_dir = Path(args.debug_dir).expanduser().resolve()

    if not results_path.exists():
        print(
            f"ERROR: results file not found: {results_path}",
            file=sys.stderr,
        )
        return 2

    if not models_path.exists():
        print(
            f"ERROR: models file not found: {models_path}",
            file=sys.stderr,
        )
        return 2

    judge_name, model_id, api_key = load_openai_config(
        models_path
    )

    if args.judge_model:
        model_id = args.judge_model

    with results_path.open(
        newline="",
        encoding="utf-8",
    ) as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    required_columns = {
        "bug_id",
        "model_name",
        "model_root_cause",
        "model_explanation",
        "edit_applied",
        "patch_passes",
        "explanation_score",
        "outcome",
    }

    missing = required_columns - set(fieldnames)

    if missing:
        print(
            "ERROR: results.csv is missing required columns: "
            + ", ".join(sorted(missing)),
            file=sys.stderr,
        )
        return 2

    unknown_bugs = sorted({
        row["bug_id"].strip()
        for row in rows
        if row["bug_id"].strip() not in GROUND_TRUTH
    })

    if unknown_bugs:
        print(
            "ERROR: No embedded ground truth exists for: "
            + ", ".join(unknown_bugs),
            file=sys.stderr,
        )
        return 2

    # Create one backup before modifying the CSV.
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = results_path.with_name(
        f"{results_path.stem}.before_scoring_{timestamp}"
        f"{results_path.suffix}"
    )
    shutil.copy2(results_path, backup_path)

    print(f"Judge config: {judge_name}")
    print(f"Judge model ID: {model_id}")
    print(f"Rows in results.csv: {len(rows)}")
    print(f"Backup created: {backup_path}")
    print()

    scored_now = 0
    skipped = 0
    errors = 0

    for index, row in enumerate(rows, start=1):
        bug_id = row["bug_id"].strip()
        model_name = row["model_name"].strip()

        if (
            not args.overwrite_scores
            and score_is_present(
                row.get("explanation_score", "")
            )
        ):
            # Recompute outcome from the existing score in case it is blank.
            existing_score = int(
                float(
                    str(
                        row["explanation_score"]
                    ).strip()
                )
            )
            row["outcome"] = make_outcome(
                row,
                existing_score,
            )
            skipped += 1
            continue

        generated_root = (
            row.get("model_root_cause", "")
            or ""
        ).strip()

        generated_explanation = (
            row.get("model_explanation", "")
            or ""
        ).strip()

        if not generated_root and not generated_explanation:
            # No usable explanation is an incorrect explanation.
            score = 0
            justification = (
                "No model-generated root-cause statement or explanation was available."
            )
            raw_text = ""
        else:
            user_prompt = f"""BUG ID: {bug_id}

DOCUMENTED GROUND-TRUTH ROOT CAUSE:
{GROUND_TRUTH[bug_id]}

MODEL-GENERATED ROOT CAUSE:
{generated_root}

MODEL-GENERATED EXPLANATION:
{generated_explanation}
"""

            print(
                f"[{index}/{len(rows)}] "
                f"{bug_id} / {model_name}"
            )

            try:
                debug_stem = re.sub(
                    r"[^A-Za-z0-9_.-]+",
                    "_",
                    f"{bug_id}_{model_name}",
                )

                score, justification, raw_text = call_openai(
                    model=model_id,
                    api_key=api_key,
                    user_prompt=user_prompt,
                    max_retries=args.max_retries,
                    debug_dir=debug_dir,
                    debug_stem=debug_stem,
                )
            except Exception as exc:
                errors += 1
                print(
                    f"  ERROR: {exc}"
                )
                # Leave this row blank so rerunning the script retries it.
                continue

        row["explanation_score"] = str(score)
        row["outcome"] = make_outcome(
            row,
            score,
        )

        append_audit(
            audit_path,
            {
                "timestamp": datetime.now().isoformat(),
                "bug_id": bug_id,
                "model_name": model_name,
                "judge_name": judge_name,
                "judge_model_id": model_id,
                "ground_truth": GROUND_TRUTH[bug_id],
                "model_root_cause": generated_root,
                "model_explanation": generated_explanation,
                "score": score,
                "outcome": row["outcome"],
                "justification": justification,
                "raw_judge_response": raw_text,
            },
        )

        scored_now += 1

        print(
            f"  Score: {score} | {row['outcome']}"
        )
        clean_justification = re.sub(
            r"\s+",
            " ",
            justification,
        ).strip()

        print(
            f"  {clean_justification}"
        )

        # Save after every completed score so the script is resumable.
        write_csv(
            results_path,
            fieldnames,
            rows,
        )

    # Ensure outcomes for skipped/pre-scored rows are also saved.
    write_csv(
        results_path,
        fieldnames,
        rows,
    )

    print()
    print("Scoring complete.")
    print(f"Newly scored: {scored_now}")
    print(f"Previously scored/skipped: {skipped}")
    print(f"Rows left unscored due to judge errors: {errors}")
    print(f"Updated results: {results_path}")
    print(f"Audit log: {audit_path}")
    print(f"Debug responses: {debug_dir}")
    print(f"Backup: {backup_path}")

    if errors:
        print(
            "\nRerun the same command to retry only the rows "
            "that remain unscored."
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
