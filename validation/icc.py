"""One-way ANOVA ICC of verified resolution within customers (demo analysis)."""
import json, sys, collections
d = json.load(open(sys.argv[1], encoding='utf-8'))
ids = set()
for rec in d['comparison_records']:
    for arm, lst in rec['population_ids'].items():
        ids.update(lst)
by = collections.defaultdict(list)
for e in d['enquiries']:
    if e['enquiry_id'] in ids and e['outcome']['state'] in ('resolved', 'failed', 'closed_unresolved', 'escalated_open'):
        by[e['customer_id']].append(1.0 if e['outcome']['state'] == 'resolved' else 0.0)
groups = [g for g in by.values() if g]
N = sum(len(g) for g in groups); k = len(groups)
mean = sum(sum(g) for g in groups) / N
ssb = sum(len(g) * (sum(g) / len(g) - mean) ** 2 for g in groups)
ssw = sum(sum((x - sum(g) / len(g)) ** 2 for x in g) for g in groups)
msb = ssb / (k - 1); msw = ssw / (N - k)
n0 = (N - sum(len(g) ** 2 for g in groups) / N) / (k - 1)
icc = (msb - msw) / (msb + (n0 - 1) * msw)
print(f'customers {k}, enquiries {N}, mean m {N / k:.2f}, n0 {n0:.2f}, resolved {mean:.3f}, ICC {icc:.3f}')
