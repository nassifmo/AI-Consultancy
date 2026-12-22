"""Figure: Fall test results (local reader benchmark and seeded-defect recall). usage: python fig_tests.py <out.pdf>"""
import sys
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

TEXT, TEXT2, GRID = '#191919', '#666666', '#e6e6e6'
GOOD, WARN, CRIT, BLUE = '#0aac23', '#fbb315', '#dc3c3d', '#257de0'
plt.rcParams.update({'font.family': 'serif', 'font.size': 8.5, 'axes.edgecolor': TEXT2,
                     'axes.labelcolor': TEXT, 'xtick.color': TEXT2, 'ytick.color': TEXT,
                     'pdf.fonttype': 42})

fig, (a, b) = plt.subplots(2, 1, figsize=(6.3, 5.0), gridspec_kw={'height_ratios': [4, 9], 'hspace': 0.55})

# (a) local reader, 48 labelled pairs
classes = ['ETA given (16)', 'ETA declared unavailable (10)', 'ETA omitted (12)', 'Other question (10)']
correct = [16, 9, 1, 7]
review = [0, 1, 9, 3]
wrong = [0, 0, 2, 0]
y = range(len(classes))[::-1]
left = [0] * 4
for vals, col, name, hatch in ((correct, GOOD, 'correct label', None), (review, WARN, 'sent to human review', None),
                               (wrong, CRIT, 'wrong label', '////')):
    bars = a.barh(list(y), vals, left=left, color=col, height=0.62, edgecolor='white', linewidth=1.0,
                  label=name, hatch=hatch)
    for yi, v, l in zip(y, vals, left):
        if v >= 2:
            a.text(l + v / 2, yi, str(v), ha='center', va='center', color=TEXT, fontsize=8)
    left = [l + v for l, v in zip(left, vals)]
a.set_yticks(list(y), classes)
a.set_xlim(0, 16)
a.set_xlabel('replies (pairs)')
a.set_title('(a) Local reader (Qwen2.5-7B) on 48 labelled question/reply pairs', loc='left', fontsize=9, color=TEXT)
a.legend(ncol=3, frameon=False, loc='lower left', bbox_to_anchor=(0, 1.13), fontsize=8)
a.grid(axis='x', color=GRID, linewidth=0.6)
a.set_axisbelow(True)
for s in ('top', 'right'):
    a.spines[s].set_visible(False)

# (b) seeded-defect recall, damaged dataset
types = [('Exact duplicate rows', 9025, 100.0), ('Identifier typos', 377, 100.0), ('Orphan records', 331, 100.0),
         ('Missing fields', 757, 42.1), ('Technical retry rows', 311, 21.2), ('Rows out of time order', 1429, 12.2),
         ('Dropped UTC offsets', 546, 9.0), ('Missing tracking history', 305, 0.0), ('Conflicting closures', 27, 0.0)]
yb = range(len(types))[::-1]
b.barh(list(yb), [t[2] for t in types], color=BLUE, height=0.62)
for yi, (name, n, r) in zip(yb, types):
    b.text(r + 1.2, yi, f'{r:.0f}%', va='center', color=TEXT, fontsize=8)
b.set_yticks(list(yb), [f'{t[0]} ({t[1]:,})' for t in types])
b.axvline(99, color=TEXT2, linestyle='--', linewidth=0.9)
b.text(98, len(types) - 0.35, 'R1 target 99%', ha='right', va='bottom', color=TEXT2, fontsize=7.5)
b.set_xlim(0, 108)
b.set_xticks([0, 20, 40, 60, 80, 100])
b.set_xlabel('seeded defects listed with their source record (%)')
b.set_title('(b) Seeded-defect recall on the damaged dataset (13,108 defects; overall 78.9%)', loc='left',
            fontsize=9, color=TEXT)
b.grid(axis='x', color=GRID, linewidth=0.6)
b.set_axisbelow(True)
for s in ('top', 'right'):
    b.spines[s].set_visible(False)

fig.savefig(sys.argv[1], bbox_inches='tight')
fig.savefig(sys.argv[1].replace('.pdf', '.png'), bbox_inches='tight', dpi=110)
