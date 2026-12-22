"""Compare one evaluator analysis with the generator's ground truth.

usage: python measure.py <analysis.json> <ground_truth_dir>
"""
import csv, json, sys, collections

an = json.load(open(sys.argv[1], encoding='utf-8'))
gt_dir = sys.argv[2]
truth = {r['enquiry_id']: r for r in csv.DictReader(open(gt_dir + '/true_outcome.csv', encoding='utf-8'))}
state = {e['enquiry_id']: e['outcome']['state'] for e in an['enquiries']}

# 1. evaluator state vs the state the generator expects it to report
agree = tot = 0
conf = collections.Counter()
for eid, s in state.items():
    t = truth.get(eid)
    if not t or not t.get('expected_evaluator_state'):
        continue
    tot += 1
    agree += s == t['expected_evaluator_state']
    conf[(t['expected_evaluator_state'], s)] += 1
print(f'evaluator state = expected state: {agree}/{tot} = {agree / max(tot, 1):.4f}')
for k, v in sorted(conf.items(), key=lambda kv: -kv[1])[:12]:
    print('   expected', k[0], '-> got', k[1], v)

# 2. known verdicts vs the true outcome
kn = ok = 0
for eid, s in state.items():
    t = truth.get(eid)
    if not t or s not in ('resolved', 'failed'):
        continue
    kn += 1
    ok += (s == 'resolved') == (t['true_outcome'] == 'resolved')
print(f'known verdicts matching the true outcome: {ok}/{kn} = {ok / max(kn, 1):.4f}')

# 3. each comparison: estimate, interval, bounds, and the true difference on the same enquiries
for rec, cmp_ in zip(an['comparison_records'], an['comparisons']):
    ids = rec['population_ids']
    a, b = rec['comparator'], rec['candidate']
    m = cmp_['metrics'].get('verified_resolution_rate', {})
    line = {}
    for arm in (a, b):
        st = collections.Counter(state[i] for i in ids[arm])
        true_rate = sum(truth[i]['true_outcome'] == 'resolved' for i in ids[arm]) / len(ids[arm])
        line[arm] = true_rate
        print(f'  {arm}: n={len(ids[arm])} states={dict(st)} true resolution={true_rate:.4f}')
    td = 100 * (line[b] - line[a])
    iv, bd = m.get('interval'), m.get('identification_bounds')
    print(f'{b} - {a}: estimate {m.get("estimate")} interval {iv} bounds {bd} status {rec["validation"]["status"]}')
    print(f'   TRUE difference on same enquiries {td:+.2f} points; in interval: {iv and iv[0] <= td <= iv[1]}; in bounds: {bd and bd[0] <= td <= bd[1]}')
