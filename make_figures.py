import csv
from pathlib import Path
from collections import Counter
import matplotlib.pyplot as plt

# =========================
# Configuration
# =========================

INPUT_FILE = "results.csv"
OUTPUT_DIR = Path("figures")

OUTPUT_DIR.mkdir(exist_ok=True)

MODELS = [
    "Claude Haiku 5.5",
    "GPT-6 Luna",
]

EXPLANATION_LABELS = {
    "2": "Correct",
    "1": "Partial",
    "0": "Incorrect",
}


# =========================
# Load data
# =========================

with open(INPUT_FILE, newline="", encoding="utf-8") as f:
    rows = list(csv.DictReader(f))


# =========================
# Helper functions
# =========================

def explanation_label(row):
    score = str(row["explanation_final"]).strip()

    if score not in EXPLANATION_LABELS:
        raise ValueError(
            f"Unexpected explanation_final value: {score}"
        )

    return EXPLANATION_LABELS[score]


def patch_status(row):
    """
    Combined patch status.

    Application failures are counted as Patch fail.
    """

    outcome = str(row["outcome_final"]).strip().lower()

    if "patch pass" in outcome:
        return "Patch pass"

    if (
        "patch fail" in outcome
        or "application failure" in outcome
    ):
        return "Patch fail"

    raise ValueError(
        f"Could not determine patch outcome from: "
        f"{row['outcome_final']}"
    )


def add_segment_label(
    ax,
    bar,
    bottom,
    percentage,
    count,
):
    """
    Add a label inside a stacked bar segment.

    Small segments use a single line to avoid clipping.
    """

    if count == 0:
        return

    if percentage < 8:
        label = f"{count} ({percentage:.0f}%)"
    else:
        label = f"{count}\n({percentage:.0f}%)"

    ax.text(
        bar.get_x() + bar.get_width() / 2,
        bottom + percentage / 2,
        label,
        ha="center",
        va="center",
        fontsize=9,
        clip_on=False,
    )


# ============================================================
# Figure 1
# Final Explanation Correctness by Model
# ============================================================

categories = [
    "Correct",
    "Partial",
    "Incorrect",
]

model_scores = {}

for model in MODELS:

    model_rows = [
        row for row in rows
        if row["model_name"] == model
    ]

    counts = Counter(
        explanation_label(row)
        for row in model_rows
    )

    model_scores[model] = {
        category: counts[category]
        for category in categories
    }


fig, ax = plt.subplots(figsize=(6.5, 4))

bottoms = [0] * len(MODELS)

for category in categories:

    values = []

    for model in MODELS:

        total = sum(
            model_scores[model].values()
        )

        percentage = (
            model_scores[model][category]
            / total
            * 100
        )

        values.append(percentage)

    bars = ax.bar(
        MODELS,
        values,
        bottom=bottoms,
        label=category,
    )

    for i, bar in enumerate(bars):

        count = model_scores[
            MODELS[i]
        ][category]

        add_segment_label(
            ax,
            bar,
            bottoms[i],
            values[i],
            count,
        )

    bottoms = [
        bottoms[i] + values[i]
        for i in range(len(MODELS))
    ]


ax.set_ylabel(
    "Share of explanations (%)"
)

ax.set_ylim(0, 103)

ax.set_title(
    "Final Explanation Correctness by Model"
)

ax.legend(
    title="Final score",
    frameon=False,
    ncol=3,
    loc="upper center",
    bbox_to_anchor=(0.5, -0.15),
)

fig.tight_layout()

fig.savefig(
    OUTPUT_DIR / "figure1_explanation_by_model.pdf",
    bbox_inches="tight",
)

fig.savefig(
    OUTPUT_DIR / "figure1_explanation_by_model.png",
    dpi=300,
    bbox_inches="tight",
)

plt.close(fig)


# ============================================================
# Figure 2
# Patch Outcomes by Model
#
# Application failures are counted as Patch fail.
# ============================================================

patch_categories = [
    "Patch pass",
    "Patch fail",
]

patch_counts = {}

for model in MODELS:

    model_rows = [
        row for row in rows
        if row["model_name"] == model
    ]

    counts = Counter(
        patch_status(row)
        for row in model_rows
    )

    patch_counts[model] = {
        category: counts[category]
        for category in patch_categories
    }


fig, ax = plt.subplots(figsize=(6.5, 4))

bottoms = [0] * len(MODELS)

for category in patch_categories:

    values = []

    for model in MODELS:

        total = sum(
            patch_counts[model].values()
        )

        percentage = (
            patch_counts[model][category]
            / total
            * 100
        )

        values.append(percentage)

    bars = ax.bar(
        MODELS,
        values,
        bottom=bottoms,
        label=category,
    )

    for i, bar in enumerate(bars):

        count = patch_counts[
            MODELS[i]
        ][category]

        add_segment_label(
            ax,
            bar,
            bottoms[i],
            values[i],
            count,
        )

    bottoms = [
        bottoms[i] + values[i]
        for i in range(len(MODELS))
    ]


ax.set_ylabel(
    "Share of observations (%)"
)

ax.set_ylim(0, 103)

ax.set_title(
    "Patch Outcomes by Model"
)

ax.legend(
    frameon=False,
    ncol=2,
    loc="upper center",
    bbox_to_anchor=(0.5, -0.15),
)

fig.tight_layout()

fig.savefig(
    OUTPUT_DIR / "figure2_patch_outcomes_by_model.pdf",
    bbox_inches="tight",
)

fig.savefig(
    OUTPUT_DIR / "figure2_patch_outcomes_by_model.png",
    dpi=300,
    bbox_inches="tight",
)

plt.close(fig)


# ============================================================
# Figure 3
# Final Explanation Correctness by Patch Outcome
#
# Application failures are counted as Patch fail.
# ============================================================

statuses = [
    "Patch pass",
    "Patch fail",
]

cross_counts = {}

for status in statuses:

    status_rows = [
        row for row in rows
        if patch_status(row) == status
    ]

    counts = Counter(
        explanation_label(row)
        for row in status_rows
    )

    cross_counts[status] = {
        category: counts[category]
        for category in categories
    }


totals = {
    status: sum(
        cross_counts[status].values()
    )
    for status in statuses
}


fig, ax = plt.subplots(figsize=(6.5, 4.2))

bottoms = [0] * len(statuses)

for category in categories:

    values = []

    for status in statuses:

        total = totals[status]

        if total == 0:
            percentage = 0
        else:
            percentage = (
                cross_counts[status][category]
                / total
                * 100
            )

        values.append(percentage)

    bars = ax.bar(
        statuses,
        values,
        bottom=bottoms,
        label=category,
    )

    for i, bar in enumerate(bars):

        count = cross_counts[
            statuses[i]
        ][category]

        add_segment_label(
            ax,
            bar,
            bottoms[i],
            values[i],
            count,
        )

    bottoms = [
        bottoms[i] + values[i]
        for i in range(len(statuses))
    ]


ax.set_ylabel(
    "Explanation correctness (%)"
)

ax.set_ylim(0, 103)

ax.set_title(
    "Final Explanation Correctness by Patch Outcome"
)

ax.legend(
    title="Final score",
    frameon=False,
    ncol=3,
    loc="upper center",
    bbox_to_anchor=(0.5, -0.15),
)

fig.tight_layout()

fig.savefig(
    OUTPUT_DIR / "figure3_explanation_by_patch_outcome.pdf",
    bbox_inches="tight",
)

fig.savefig(
    OUTPUT_DIR / "figure3_explanation_by_patch_outcome.png",
    dpi=300,
    bbox_inches="tight",
)

plt.close(fig)


# ============================================================
# Figure 4
# Joint Patch + Explanation Outcomes
#
# Application failures are counted as Patch fail.
# ============================================================

joint_categories = [
    ("Patch pass", "Correct"),
    ("Patch pass", "Partial"),
    ("Patch pass", "Incorrect"),
    ("Patch fail", "Correct"),
    ("Patch fail", "Partial"),
    ("Patch fail", "Incorrect"),
]

labels = [
    "Pass + Correct",
    "Pass + Partial",
    "Pass + Incorrect",
    "Fail + Correct",
    "Fail + Partial",
    "Fail + Incorrect",
]

joint_counts = []

for patch_result, explanation_result in joint_categories:

    count = sum(
        1
        for row in rows
        if (
            patch_status(row)
            == patch_result
            and explanation_label(row)
            == explanation_result
        )
    )

    joint_counts.append(count)


fig, ax = plt.subplots(
    figsize=(7.5, 4.5)
)

bars = ax.barh(
    labels,
    joint_counts,
)

ax.invert_yaxis()

ax.set_xlabel(
    "Number of observations"
)

ax.set_title(
    "Joint Patch and Final Explanation Outcomes"
)

for bar, count in zip(
    bars,
    joint_counts,
):

    ax.text(
        bar.get_width() + 0.4,
        bar.get_y()
        + bar.get_height() / 2,
        str(count),
        va="center",
        fontsize=9,
        clip_on=False,
    )


ax.set_xlim(
    0,
    max(joint_counts) + 8,
)

fig.tight_layout()

fig.savefig(
    OUTPUT_DIR / "figure4_joint_outcomes.pdf",
    bbox_inches="tight",
)

fig.savefig(
    OUTPUT_DIR / "figure4_joint_outcomes.png",
    dpi=300,
    bbox_inches="tight",
)

plt.close(fig)


# ============================================================
# Print final dataset summary
# ============================================================

final_scores = Counter(
    explanation_label(row)
    for row in rows
)

print()
print("Final explanation scores:")
print(
    f"Correct:   {final_scores['Correct']}"
)
print(
    f"Partial:   {final_scores['Partial']}"
)
print(
    f"Incorrect: {final_scores['Incorrect']}"
)

print()

patch_totals = Counter(
    patch_status(row)
    for row in rows
)

print("Patch outcomes:")
print(
    f"Patch pass: {patch_totals['Patch pass']}"
)
print(
    f"Patch fail: {patch_totals['Patch fail']}"
)

print()

print("Explanation correctness by patch outcome:")

for status in statuses:

    print(status)

    for category in categories:

        print(
            f"  {category}: "
            f"{cross_counts[status][category]}"
        )

print()

print("Joint outcomes:")

for label, count in zip(
    labels,
    joint_counts,
):

    print(
        f"{label}: {count}"
    )

print()
print(
    f"Figures saved to: "
    f"{OUTPUT_DIR.resolve()}"
)