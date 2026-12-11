#!/usr/bin/env python3
"""
Rescore explanation correctness using BOTH GPT and Claude with a semantic-equivalence rubric.

This script:
- Reads results.csv and models.json from the same directory by default.
- Uses the OpenAI entry in models.json to fill:
    explanation_gpt
    outcome_gpt
- Uses the Anthropic entry in models.json to fill:
    explanation_claude
    outcome_claude
- OVERWRITES those four columns.
- Does NOT show either judge patch/test results while scoring.
- Creates a timestamped backup before modifying results.csv.
- Saves progress after each completed judge call.
- Writes detailed audit logs for both judges.

Usage:
    python3 rescore_explanations_semantic.py

Optional:
    python3 rescore_explanations_semantic.py --results results.csv --models models.json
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


GROUND_TRUTH = {'Lang-1': 'NumberUtils.createNumber decides hexadecimal type mainly by digit count and ignores the signed range boundary for eight- and sixteen-digit values. Hex values such as 0x80000000 therefore get sent to Integer even though they require Long; leading zeroes also need to be excluded when counting significant digits.', 'Lang-3': 'NumberUtils.createNumber tries Float and then Double without limiting those choices by decimal precision, so values with too many decimal digits can be returned in a lower-precision type instead of falling through to Double or BigDecimal.', 'Lang-4': 'LookupTranslator stores and looks up arbitrary CharSequence objects directly as HashMap keys even though CharSequence does not guarantee compatible equals/hashCode behavior across implementations. Converting lookup keys and subsequences to String is required for reliable matching.', 'Lang-5': 'LocaleUtils.toLocale lacks the special handling for locale strings that begin with an underscore, so valid forms with a missing language component such as _US or _US_VARIANT are rejected instead of producing a Locale with an empty language.', 'Lang-6': 'CharSequenceTranslator advances through consumed code points using the loop counter pt as the index into the input rather than the current position pos. This miscalculates UTF-16 advancement, especially around surrogate pairs, and can cause incorrect indexing or StringIndexOutOfBoundsException.', 'Lang-7': "NumberUtils.createNumber contains a special case that returns null for strings beginning with '--' instead of allowing normal numeric parsing to reject them with NumberFormatException as required by the method contract.", 'Lang-8': "FastDatePrinter.TimeZoneNameRule stores the formatter's construction-time timezone and uses it when formatting the 'z' pattern, ignoring the timezone of the Calendar passed to format(). The timezone name can therefore disagree with the Calendar's actual timezone.", 'Lang-9': 'FastDateParser fails to verify that its pattern parser consumed the entire format pattern. As a result, malformed patterns such as unterminated quoted sections can be accepted instead of raising an error.', 'Lang-10': "FastDateParser's regex escaping treats a single whitespace character in the format pattern as matching an arbitrary run of whitespace, unlike SimpleDateFormat, so inputs with different amounts of whitespace can be accepted incorrectly.", 'Lang-11': 'RandomStringUtils does not validate that end is greater than start before computing the random bound. It passes end - start to Random.nextInt(), so invalid ranges produce a low-level IllegalArgumentException instead of being rejected clearly at the API boundary.', 'Lang-12': 'RandomStringUtils does not correctly handle an empty supplied character array and, when start and end are both zero, fails to set end to chars.length for a non-null character array. This can produce an invalid random index or ArrayIndexOutOfBoundsException.', 'Lang-13': 'SerializationUtils.ClassLoaderAwareObjectInputStream overrides class resolution without a fallback for primitive class names. When both class-loader lookups fail, primitive Class objects such as int.class cannot be resolved during cloning.', 'Lang-14': 'StringUtils.equals calls CharSequence.equals directly for arbitrary CharSequence implementations. Because CharSequence does not define cross-implementation equality semantics, logically equal character sequences of different implementations can compare incorrectly.', 'Lang-16': 'NumberUtils.createNumber recognizes lowercase hexadecimal prefixes 0x and -0x but omits the uppercase 0X and -0X forms, even though the underlying numeric decoders support them.', 'Lang-17': 'CharSequenceTranslator uses a code-point count as the loop length while using pos as a UTF-16 char index. Mixing code-point units with char indices causes incorrect iteration when supplementary characters occupy two UTF-16 code units.', 'Lang-21': 'DateUtils.isSameLocalTime compares Calendar.HOUR, which is a 12-hour-clock field, instead of Calendar.HOUR_OF_DAY. Times twelve hours apart can therefore be treated as having the same local time.', 'Lang-22': 'Fraction.greatestCommonDivisor does not correctly special-case zero and Integer.MIN_VALUE before applying its binary GCD logic. The shortcut using Math.abs on values near the integer limit mishandles overflow-sensitive cases such as Integer.MIN_VALUE and powers of two.', 'Lang-23': 'ExtendedMessageFormat inherits MessageFormat.equals/hashCode without accounting for subclass state such as toPattern and the custom-format registry. Two ExtendedMessageFormat instances can therefore compare equal even when their added state differs.', 'Lang-24': 'NumberUtils.isNumber allows an L/l suffix whenever a digit has been found and no exponent is present, but it fails to reject values that also contain a decimal point. Decimal values such as 1.1L are therefore accepted even though the L suffix is only valid for integers.', 'Lang-26': 'FastDateFormat.format(Date) constructs a GregorianCalendar with the formatter timezone but not the formatter locale. Locale-specific Calendar settings such as first day of week and minimal days in first week therefore come from the default locale and can produce an incorrect week value.', 'Lang-28': 'NumericEntityUnescaper writes the parsed Unicode code point using Writer.write(int), which emits only one 16-bit char. Supplementary code points above U+FFFF are therefore truncated instead of being written as the required UTF-16 surrogate pair.', 'Lang-32': 'HashCodeBuilder uses a ThreadLocal registry whose buggy implementation creates an initial HashSet and never removes the ThreadLocal value when the registry becomes empty. This leaves per-thread registry state retained and can cause memory leaks in container environments.', 'Lang-34': 'ToStringStyle.getRegistry() substitutes an empty map when the ThreadLocal registry is actually absent, so the registry is never observable as null after traversal completes. isRegistered() is then written on the assumption that getRegistry() can never return null, breaking the intended registry lifecycle.', 'Lang-36': "NumberUtils rejects a valid numeric string ending in a single trailing decimal point. Its last-character handling treats '.' as an illegal suffix instead of accepting one trailing decimal point when digits have already been found and no exponent conflict exists.", 'Lang-37': "ArrayUtils.addAll creates the result array using the component type of the first input array and then copies the second array into it. When the two arrays have different but assignment-compatible declared types, values from the second array may not fit the first array's concrete component type, causing ArrayStoreException.", 'Lang-38': "FastDateFormat changes the timezone of a cloned Calendar without first forcing the original Calendar's time/fields to normalize. Certain Calendar construction paths can therefore leave stale fields, producing an incorrect timezone-adjusted formatted value.", 'Lang-40': 'StringUtils implements case-insensitive containment by converting both strings with the default-locale-sensitive toUpperCase(). Locale-specific case folding can therefore change comparison behavior; regionMatches(true, ...) avoids that dependency.', 'Lang-41': "ClassUtils.getShortClassName and getPackageName do not decode JVM array class-name syntax. They fail to strip leading '[' array markers, object-descriptor 'L...;' wrappers, and primitive abbreviations correctly, producing malformed class or package names for arrays.", 'Lang-42': 'Entities.escape processes the input one Java char at a time rather than by Unicode code point. A supplementary character represented by a surrogate pair is split and escaped as two separate values instead of one Unicode character.', 'Lang-43': "ExtendedMessageFormat's quoted-pattern parser returns an escaped quote without advancing the ParsePosition. The same quote is processed repeatedly, which can cause non-progressing parsing and eventually excessive memory use.", 'Lang-44': 'NumberUtils.createNumber lacks an early validation check for a one-character non-digit input. Inputs consisting only of a type suffix such as L/l can reach suffix-processing logic with an empty numeric portion and trigger invalid indexing instead of a clean NumberFormatException.', 'Lang-45': 'WordUtils.abbreviate fails to clamp the lower bound to the input string length. If lower is greater than the string length, later substring calculations can use an out-of-range index.', 'Lang-46': 'StringEscapeUtils uses one shared escaping routine that always escapes forward slashes. The Java escaping path therefore emits \\/ even though slash escaping is needed for JavaScript but is not a valid/necessary Java string escape.', 'Lang-47': "StrBuilder's fixed-width append methods obtain getNullText() for a null object but do not handle the case where nullText itself is null. They then call length() on a null String, causing NullPointerException.", 'Lang-49': 'Fraction.reduce does not special-case a zero numerator before entering greatest-common-divisor reduction. Zero-valued fractions can therefore enter inappropriate reduction logic and may loop instead of immediately returning the canonical ZERO fraction.', 'Lang-50': "FastDateFormat's date/date-time instance cache omits the effective default Locale from the cache key when the caller passes locale=null. If Locale.getDefault() later changes, a formatter cached under the old default locale can be incorrectly reused.", 'Lang-51': 'BooleanUtils.toBoolean is missing a return false at the end of its three-character switch case. A non-matching three-character string falls through into the four-character case, which accesses a fourth character and throws StringIndexOutOfBoundsException.', 'Lang-52': 'StringEscapeUtils.escapeJavaScript does not specially escape the forward slash character. Sequences such as </script> therefore remain intact instead of producing \\/, which can prematurely terminate script content in HTML.', 'Lang-53': 'DateUtils.modify has misplaced control-flow braces around second- and minute-level rounding. The target field is marked done only when the lower field is actually subtracted, so some rounding cases continue into higher fields and produce an incorrect rounded time.', 'Lang-54': 'LocaleUtils.toLocale rejects locale strings containing a language and variant with an empty country component, such as fr__POSIX, even though java.util.Locale permits that representation.', 'Lang-55': 'StopWatch.stop always overwrites stopTime with the current system time, even when the stopwatch is suspended. Stopping while suspended therefore includes the suspended interval instead of preserving the time at which suspension began.', 'Lang-56': 'FastDateFormat stores derived Rule[] and maximum-length fields as normal serializable fields even though the rule objects are not safely serializable. These fields should be transient and rebuilt by readObject/init after deserialization.', 'Lang-57': 'LocaleUtils.isAvailableLocale accesses the lazily initialized cAvailableLocaleSet field directly. If another accessor has not initialized that cache first, the field is null and the method throws NullPointerException.', 'Lang-58': 'NumberUtils.createNumber validates an L/l-suffixed integer by calling isDigits(numeric.substring(1)) regardless of whether the number is negative. For positive one-digit values such as 1L, substring(1) is empty, so a valid number is rejected.', 'Lang-59': 'StrBuilder.appendFixedWidthPadRight copies strLen characters when the source string is at least as wide as the requested width. It should copy only width characters; copying the full string can exceed the reserved output width and cause ArrayIndexOutOfBoundsException.', 'Lang-60': 'StrBuilder.contains(char) and indexOf(char, ...) iterate to the backing buffer capacity (buffer.length) instead of the logical character count (size). Unused capacity is therefore treated as real string content, producing incorrect matches or indices.', 'Lang-61': 'StrBuilder.indexOf(String, startIndex) computes its search limit from the backing buffer length instead of the logical size. The search can continue into unused buffer capacity and return matches outside the actual string contents.', 'Lang-62': 'StringEscapeUtils XML unescaping treats an overlong numeric-looking entity such as &12345678; as something to parse instead of leaving unsupported or invalid entity text unchanged, producing incorrect unescaping behavior.', 'Lang-64': 'ValuedEnum.compareTo compares only the numeric value after casting the other object to ValuedEnum and does not enforce that both values belong to compatible enum classes. Unrelated enum subclasses can therefore compare as equal or be compared when they should raise ClassCastException.', 'Lang-65': 'DateUtils.truncate reconstructs/truncates Calendar fields without correctly preserving the daylight-saving-time offset during a repeated DST hour. The same wall-clock hour can be resolved using the other offset, shifting the resulting instant by one hour.'}


SYSTEM_PROMPT = """You are evaluating whether a model-generated debugging explanation is
SEMANTICALLY equivalent to a documented software-defect root cause.

Do NOT assign a 0/1/2 score yourself.

Do NOT require matching wording.

Different terminology, implementation-level descriptions, repair-oriented
descriptions, and different levels of abstraction should be treated as matching
when they identify the same underlying defect and causal mechanism.

A generated explanation that restates the documented defect using different
technical wording or adds correct implementation details is still fully correct.
Do not penalize extra repair details unless they contradict the documented cause.

Evaluate ONLY these five questions:

1. same_root_cause
   Does the generated explanation identify the same underlying defect?

2. same_mechanism
   Does it correctly describe how that defect causes the observed failure?

3. material_contradiction
   Does it make any materially incorrect claim that contradicts the documented
   root cause or causal mechanism?

4. important_detail_missing
   Does it omit an important causal detail such that the explanation is only
   partially correct rather than fully correct?

5. symptom_only
   Does it merely describe what happened without identifying why it happened?

Important interpretation rule:
If same_root_cause=true and same_mechanism=true, then minor wording differences,
different terminology, or additional correct implementation detail are NOT
reasons to mark important_detail_missing=true.

Return ONLY valid JSON in exactly this form:
{
  "same_root_cause": true,
  "same_mechanism": true,
  "material_contradiction": false,
  "important_detail_missing": false,
  "symptom_only": false,
  "justification": "brief explanation"
}
"""

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--results", default="results.csv")
    p.add_argument("--models", default="models.json")
    p.add_argument(
        "--audit-gpt",
        default="explanation_rescore_audit_gpt.jsonl",
    )
    p.add_argument(
        "--audit-claude",
        default="explanation_rescore_audit_claude.jsonl",
    )
    p.add_argument(
        "--max-retries",
        type=int,
        default=3,
    )
    return p.parse_args()


def load_configs(path: Path):
    data = json.loads(path.read_text(encoding="utf-8"))

    if isinstance(data, dict):
        configs = data.get("models", [data])
    else:
        configs = data

    openai_cfg = None
    anthropic_cfg = None

    for cfg in configs:
        provider = str(cfg.get("provider", "")).lower()

        if provider == "openai" and openai_cfg is None:
            openai_cfg = cfg

        if provider == "anthropic" and anthropic_cfg is None:
            anthropic_cfg = cfg

    if not openai_cfg:
        raise ValueError("No provider='openai' entry found in models.json.")

    if not anthropic_cfg:
        raise ValueError("No provider='anthropic' entry found in models.json.")

    for label, cfg in (
        ("OpenAI", openai_cfg),
        ("Anthropic", anthropic_cfg),
    ):
        if not str(cfg.get("model", "")).strip():
            raise ValueError(f"{label} config is missing 'model'.")
        if not str(cfg.get("api_key", "")).strip():
            raise ValueError(f"{label} config is missing 'api_key'.")

    return openai_cfg, anthropic_cfg


def extract_openai_text(data: dict[str, Any]) -> str:
    texts = []

    for item in data.get("output", []):
        if not isinstance(item, dict):
            continue

        if item.get("type") != "message":
            continue

        for content in item.get("content", []):
            if not isinstance(content, dict):
                continue

            if content.get("type") in ("output_text", "text"):
                value = content.get("text")
                if value:
                    texts.append(str(value))

    if not texts and data.get("output_text"):
        texts.append(str(data["output_text"]))

    return "\n".join(texts).strip()


def parse_judge_json(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    cleaned = re.sub(
        r"^```(?:json)?\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s*```$", "", cleaned)

    try:
        obj = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            raise ValueError(
                f"No JSON object found in judge response: {raw_text[:500]}"
            )
        obj = json.loads(match.group(0))

    required = [
        "same_root_cause",
        "same_mechanism",
        "material_contradiction",
        "important_detail_missing",
        "symptom_only",
        "justification",
    ]

    for key in required:
        if key not in obj:
            raise ValueError(f"Judge response missing required field: {key}")

    for key in required[:-1]:
        if not isinstance(obj[key], bool):
            raise ValueError(
                f"Judge field {key!r} must be boolean, got {obj[key]!r}"
            )

    justification = str(obj.get("justification", "")).strip()
    if not justification:
        raise ValueError("Judge returned an empty justification.")

    return obj


def call_openai(
    cfg: dict[str, Any],
    user_prompt: str,
    max_retries: int,
) -> tuple[dict[str, Any], str]:
    url = "https://api.openai.com/v1/responses"

    schema = {
        "type": "object",
        "properties": {
            "same_root_cause": {"type": "boolean"},
            "same_mechanism": {"type": "boolean"},
            "material_contradiction": {"type": "boolean"},
            "important_detail_missing": {"type": "boolean"},
            "symptom_only": {"type": "boolean"},
            "justification": {
                "type": "string",
                "minLength": 1,
            },
        },
        "required": [
            "same_root_cause",
            "same_mechanism",
            "material_contradiction",
            "important_detail_missing",
            "symptom_only",
            "justification",
        ],
        "additionalProperties": False,
    }

    payload = {
        "model": str(cfg["model"]),
        "instructions": SYSTEM_PROMPT,
        "input": user_prompt,
        "max_output_tokens": 2000,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "semantic_explanation_score",
                "schema": schema,
                "strict": True,
            }
        },
    }

    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }

    last_error = None

    for attempt in range(1, max_retries + 1):
        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=180,
            )

            if not response.ok:
                raise RuntimeError(
                    f"OpenAI API error {response.status_code}: "
                    f"{response.text[:1000]}"
                )

            data = response.json()
            raw_text = extract_openai_text(data)

            if not raw_text:
                raise ValueError(
                    "OpenAI returned no response text. "
                    f"status={data.get('status')!r}, "
                    f"incomplete_details={data.get('incomplete_details')!r}"
                )

            obj = parse_judge_json(raw_text)
            return obj, raw_text

        except Exception as exc:
            last_error = exc

            if attempt < max_retries:
                delay = 2 ** attempt
                print(f"    GPT attempt {attempt} failed: {exc}")
                print(f"    Retrying in {delay}s...")
                time.sleep(delay)

    raise RuntimeError(
        f"GPT judge failed after {max_retries} attempts: {last_error}"
    )


def call_anthropic(
    cfg: dict[str, Any],
    user_prompt: str,
    max_retries: int,
) -> tuple[dict[str, Any], str]:
    url = "https://api.anthropic.com/v1/messages"

    payload = {
        "model": str(cfg["model"]),
        "max_tokens": 1600,
        "system": SYSTEM_PROMPT,
        "messages": [
            {
                "role": "user",
                "content": user_prompt,
            }
        ],
    }

    headers = {
        "x-api-key": str(cfg["api_key"]),
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }

    last_error = None

    for attempt in range(1, max_retries + 1):
        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=180,
            )

            if not response.ok:
                raise RuntimeError(
                    f"Anthropic API error {response.status_code}: "
                    f"{response.text[:1000]}"
                )

            data = response.json()

            texts = [
                str(block.get("text", ""))
                for block in data.get("content", [])
                if isinstance(block, dict)
                and block.get("type") == "text"
                and block.get("text")
            ]

            raw_text = "\n".join(texts).strip()

            if not raw_text:
                raise ValueError(
                    "Anthropic returned no response text. "
                    f"stop_reason={data.get('stop_reason')!r}"
                )

            obj = parse_judge_json(raw_text)
            return obj, raw_text

        except Exception as exc:
            last_error = exc

            if attempt < max_retries:
                delay = 2 ** attempt
                print(f"    Claude attempt {attempt} failed: {exc}")
                print(f"    Retrying in {delay}s...")
                time.sleep(delay)

    raise RuntimeError(
        f"Claude judge failed after {max_retries} attempts: {last_error}"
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



def derive_score(judgment: dict[str, Any]) -> int:
    """
    Deterministically convert semantic judgments to the study's 0/1/2 rubric.

    0 = wrong root cause, contradiction, or symptom-only
    2 = same root cause + same mechanism + no important missing detail
    1 = otherwise partially correct
    """
    same_root = bool(judgment["same_root_cause"])
    same_mechanism = bool(judgment["same_mechanism"])
    contradiction = bool(judgment["material_contradiction"])
    missing = bool(judgment["important_detail_missing"])
    symptom_only = bool(judgment["symptom_only"])

    if contradiction or symptom_only or not same_root:
        return 0

    if same_root and same_mechanism and not missing:
        return 2

    return 1


def make_outcome(row: dict[str, str], score: int) -> str:
    explanation = score_label(score)

    if not is_true(row.get("edit_applied", "")):
        return f"Application Failure / {explanation}"

    if is_true(row.get("patch_passes", "")):
        return f"Patch Pass / {explanation}"

    return f"Patch Fail / {explanation}"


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
            json.dumps(record, ensure_ascii=False)
            + "\n"
        )


def build_prompt(
    bug_id: str,
    row: dict[str, str],
) -> str:
    generated_root = (
        row.get("model_root_cause", "")
        or ""
    ).strip()

    generated_explanation = (
        row.get("model_explanation", "")
        or ""
    ).strip()

    return f"""BUG ID: {bug_id}

DOCUMENTED GROUND-TRUTH ROOT CAUSE:
{GROUND_TRUTH[bug_id]}

MODEL-GENERATED ROOT CAUSE:
{generated_root}

MODEL-GENERATED EXPLANATION:
{generated_explanation}
"""


def main() -> int:
    args = parse_args()

    results_path = Path(args.results).expanduser().resolve()
    models_path = Path(args.models).expanduser().resolve()
    audit_gpt = Path(args.audit_gpt).expanduser().resolve()
    audit_claude = Path(args.audit_claude).expanduser().resolve()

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

    openai_cfg, anthropic_cfg = load_configs(models_path)

    with results_path.open(
        newline="",
        encoding="utf-8",
    ) as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    required = {
        "bug_id",
        "model_name",
        "model_root_cause",
        "model_explanation",
        "edit_applied",
        "patch_passes",
    }

    missing = required - set(fieldnames)
    if missing:
        print(
            "ERROR: Missing required columns: "
            + ", ".join(sorted(missing)),
            file=sys.stderr,
        )
        return 2

    for column in (
        "explanation_gpt",
        "outcome_gpt",
        "explanation_claude",
        "outcome_claude",
        "judge_disagreement",
    ):
        if column not in fieldnames:
            fieldnames.append(column)
            for row in rows:
                row[column] = ""

    unknown = sorted({
        row["bug_id"].strip()
        for row in rows
        if row["bug_id"].strip() not in GROUND_TRUTH
    })

    if unknown:
        print(
            "ERROR: No ground truth mapping for: "
            + ", ".join(unknown),
            file=sys.stderr,
        )
        return 2

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = results_path.with_name(
        f"{results_path.stem}.before_semantic_rescore_{timestamp}"
        f"{results_path.suffix}"
    )
    shutil.copy2(results_path, backup_path)

    print(f"OpenAI judge: {openai_cfg.get('name')}")
    print(f"OpenAI model ID: {openai_cfg.get('model')}")
    print(f"Claude judge: {anthropic_cfg.get('name')}")
    print(f"Claude model ID: {anthropic_cfg.get('model')}")
    print(f"Rows: {len(rows)}")
    print(f"Backup: {backup_path}")
    print()

    gpt_errors = 0
    claude_errors = 0

    for index, row in enumerate(rows, start=1):
        bug_id = row["bug_id"].strip()
        model_name = row["model_name"].strip()

        generated_root = (
            row.get("model_root_cause", "")
            or ""
        ).strip()

        generated_explanation = (
            row.get("model_explanation", "")
            or ""
        ).strip()

        print(
            f"[{index}/{len(rows)}] {bug_id} / {model_name}"
        )

        if not generated_root and not generated_explanation:
            gpt_obj = {
                "same_root_cause": False,
                "same_mechanism": False,
                "material_contradiction": False,
                "important_detail_missing": False,
                "symptom_only": True,
                "justification": (
                    "No model-generated root-cause statement or explanation was available."
                ),
            }
            claude_obj = dict(gpt_obj)
            gpt_raw = ""
            claude_raw = ""
        else:
            prompt = build_prompt(bug_id, row)

            try:
                gpt_obj, gpt_raw = call_openai(
                    openai_cfg,
                    prompt,
                    args.max_retries,
                )

                gpt_score = derive_score(gpt_obj)
                row["explanation_gpt"] = str(gpt_score)
                row["outcome_gpt"] = make_outcome(
                    row,
                    gpt_score,
                )

                append_audit(
                    audit_gpt,
                    {
                        "timestamp": datetime.now().isoformat(),
                        "bug_id": bug_id,
                        "model_name": model_name,
                        "judge_name": openai_cfg.get("name"),
                        "judge_model_id": openai_cfg.get("model"),
                        "ground_truth": GROUND_TRUTH[bug_id],
                        "model_root_cause": generated_root,
                        "model_explanation": generated_explanation,
                        "judge_result": gpt_obj,
                        "outcome_gpt": row["outcome_gpt"],
                        "raw_judge_response": gpt_raw,
                    },
                )

                clean = re.sub(
                    r"\s+",
                    " ",
                    str(gpt_obj["justification"]),
                ).strip()
                print(
                    f"  GPT: {gpt_score} | "
                    f"{row['outcome_gpt']} | {clean}"
                )

                write_csv(
                    results_path,
                    fieldnames,
                    rows,
                )

            except Exception as exc:
                gpt_errors += 1
                print(f"  GPT ERROR: {exc}")

            try:
                claude_obj, claude_raw = call_anthropic(
                    anthropic_cfg,
                    prompt,
                    args.max_retries,
                )

                claude_score = derive_score(claude_obj)
                row["explanation_claude"] = str(
                    claude_score
                )
                row["outcome_claude"] = make_outcome(
                    row,
                    claude_score,
                )

                append_audit(
                    audit_claude,
                    {
                        "timestamp": datetime.now().isoformat(),
                        "bug_id": bug_id,
                        "model_name": model_name,
                        "judge_name": anthropic_cfg.get("name"),
                        "judge_model_id": anthropic_cfg.get("model"),
                        "ground_truth": GROUND_TRUTH[bug_id],
                        "model_root_cause": generated_root,
                        "model_explanation": generated_explanation,
                        "judge_result": claude_obj,
                        "outcome_claude": row["outcome_claude"],
                        "raw_judge_response": claude_raw,
                    },
                )

                clean = re.sub(
                    r"\s+",
                    " ",
                    str(claude_obj["justification"]),
                ).strip()
                print(
                    f"  Claude: {claude_score} | "
                    f"{row['outcome_claude']} | {clean}"
                )

                # Record whether the two independent judges produced
                # different deterministic scores for this observation.
                gpt_text = str(row.get("explanation_gpt", "")).strip()
                claude_text = str(row.get("explanation_claude", "")).strip()

                if gpt_text and claude_text:
                    row["judge_disagreement"] = (
                        "True"
                        if gpt_text != claude_text
                        else "False"
                    )

                write_csv(
                    results_path,
                    fieldnames,
                    rows,
                )

            except Exception as exc:
                claude_errors += 1
                print(f"  Claude ERROR: {exc}")

        # Handle empty explanation rows.
        if not generated_root and not generated_explanation:
            gpt_score = 0
            claude_score = 0

            row["explanation_gpt"] = "0"
            row["outcome_gpt"] = make_outcome(
                row,
                gpt_score,
            )
            row["explanation_claude"] = "0"
            row["outcome_claude"] = make_outcome(
                row,
                claude_score,
            )

            write_csv(
                results_path,
                fieldnames,
                rows,
            )

    print()
    print("Semantic rescoring complete.")
    print(f"GPT judge errors: {gpt_errors}")
    disagreements = sum(
        str(row.get("judge_disagreement", "")).strip().lower() == "true"
        for row in rows
    )

    print(f"Claude judge errors: {claude_errors}")
    print(f"Judge disagreements: {disagreements}")
    print(f"Updated results: {results_path}")
    print(f"GPT audit: {audit_gpt}")
    print(f"Claude audit: {audit_claude}")
    print(f"Backup: {backup_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
