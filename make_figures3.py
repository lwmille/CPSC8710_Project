import csv
from pathlib import Path
from collections import Counter
import matplotlib.pyplot as plt

INPUT_FILE = 'results.csv'
OUTPUT_DIR = Path('figures')
OUTPUT_DIR.mkdir(exist_ok=True)

# Proposed broader categories, consolidated from the original defect-type mapping.
# Each defect belongs to exactly one group. Review these before using in the paper.
GROUPS = {
    'Numeric / Calculation': [1, 3, 22, 49],
    'Parsing / Validation': [5, 9, 10, 11, 12, 16, 24, 36, 41, 43, 44, 54, 58, 62],
    'String / Unicode / Escaping': [6, 17, 28, 40, 42, 46, 52],
    'Date / Time': [8, 21, 26, 38, 53, 65],
    'State / Resource / Null': [32, 34, 47, 50, 55, 57],
    'Buffer / Bounds': [45, 59, 60, 61],
    'API / Type / Equality': [4, 14, 23, 37, 64],
    'Serialization / Class Loading': [13, 56],
    'Logic / Control Flow': [7, 51],
}
DEFECT_TYPES = {f'Lang-{n}': category for category, ids in GROUPS.items() for n in ids}
assert len(DEFECT_TYPES) == sum(map(len, GROUPS.values())) == 50
LABELS = {'2': 'Correct', '1': 'Partial', '0': 'Incorrect'}
CATEGORIES = list(LABELS.values())

with open(INPUT_FILE, newline='', encoding='utf-8-sig') as f:
    reader = csv.DictReader(f)
    if not {'bug_id', 'model_name', 'explanation_final'} <= set(reader.fieldnames or []):
        raise ValueError('results.csv must contain bug_id, model_name, and explanation_final')
    rows = [r for r in reader if any(str(v or '').strip() for v in r.values())]

counts = {group: Counter() for group in GROUPS}
seen = set()
for row in rows:
    bug = row['bug_id'].strip()
    model = row['model_name'].strip()
    score = row['explanation_final'].strip()
    if bug not in DEFECT_TYPES or score not in LABELS or not model:
        raise ValueError(f'Invalid row: {bug}, {model}, score={score!r}')
    if (bug, model) in seen:
        raise ValueError(f'Duplicate observation: {bug}, {model}')
    seen.add((bug, model))
    counts[DEFECT_TYPES[bug]][LABELS[score]] += 1

models = {model for _, model in seen}
expected = {(bug, model) for bug in DEFECT_TYPES for model in models}
if len(models) != 2 or seen != expected:
    raise ValueError('Expected two models and all 50 defects per model.')

groups = list(GROUPS)
totals = [sum(counts[group].values()) for group in groups]
fig, ax = plt.subplots(figsize=(8, 5.4))
left = [0.0] * len(groups)
for label in CATEGORIES:
    values = [100 * counts[group][label] / n for group, n in zip(groups, totals)]
    bars = ax.barh(range(len(groups)), values, left=left, label=label)
    for i, (bar, pct) in enumerate(zip(bars, values)):
        count = counts[groups[i]][label]
        if pct >= 8:
            ax.text(left[i]+pct/2, bar.get_y()+bar.get_height()/2,
                    f'{count} ({pct:.0f}%)', ha='center', va='center', fontsize=8)
    left = [a+b for a,b in zip(left, values)]
ax.set_yticks(range(len(groups)), [f'{group} (n={n})' for group, n in zip(groups, totals)])
ax.invert_yaxis()
ax.set_xlim(0, 100)
ax.set_xlabel('Share of explanations (%)')
ax.set_title('Final Explanation Correctness by Defect Type')
ax.legend(frameon=False, ncol=3, loc='upper center', bbox_to_anchor=(0.5, -0.12))
fig.tight_layout()
for ext in ('pdf', 'png'):
    fig.savefig(OUTPUT_DIR / f'figure5_explanation_by_defect_type.{ext}', dpi=300, bbox_inches='tight')
plt.close(fig)

with (OUTPUT_DIR / 'rq3_defect_type_summary.csv').open('w', newline='', encoding='utf-8') as f:
    w = csv.writer(f)
    w.writerow(['Defect type', 'Observations', 'Correct', 'Partial', 'Incorrect', 'Correct (%)', 'Partial (%)', 'Incorrect (%)'])
    for group, total in zip(groups, totals):
        c = [counts[group][label] for label in CATEGORIES]
        w.writerow([group, total, *c, *[round(100*v/total, 2) for v in c]])
        print(f'{group}: n={total}, Correct={c[0]}, Partial={c[1]}, Incorrect={c[2]}, Correct rate={100*c[0]/total:.1f}%')

with (OUTPUT_DIR / 'rq3_defect_type_mapping.csv').open('w', newline='', encoding='utf-8') as f:
    w = csv.writer(f)
    w.writerow(['bug_id', 'defect_type'])
    w.writerows(sorted(DEFECT_TYPES.items(), key=lambda item: int(item[0].split('-')[1])))
print(f'Figures and data saved to {OUTPUT_DIR.resolve()}')
