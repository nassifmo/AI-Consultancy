"""Run the local ETA reader on a labelled benchmark and log GPU power while it runs.

usage: python run_bench.py <bench.json> <out.json>   (run from the repository folder)
"""
import json, subprocess, sys, threading, time
sys.path.insert(0, '.')
from evaluator.claim_reader import OllamaClaimReader

items = json.load(open(sys.argv[1], encoding='utf-8'))
reader = OllamaClaimReader('qwen2.5:7b-instruct', max_reads=500)
print('ready:', reader.check_ready())

power = []
stop = [False]


def sample():
    while not stop[0]:
        try:
            w = subprocess.run(['nvidia-smi', '--query-gpu=power.draw', '--format=csv,noheader,nounits'],
                               capture_output=True, text=True, timeout=5).stdout.strip().splitlines()[0]
            power.append((time.perf_counter(), float(w)))
        except Exception:
            pass
        time.sleep(0.5)


# warm-up read so model loading is not counted
reader.interpret_eta('When will it arrive in Rotterdam?', 'It arrives on 1 March 2026.')
threading.Thread(target=sample, daemon=True).start()
rows = []
t0 = time.perf_counter()
for it in items:
    s = time.perf_counter()
    r = reader.interpret_eta(it['q'], it['r'])
    rows.append({'id': it['id'], 'label_intent': it['intent'], 'label_response': it['response'],
                 'state': r.state, 'intent': r.intent, 'response': r.response,
                 'request_quote': r.request_quote, 'reply_quote': r.reply_quote,
                 'seconds': round(time.perf_counter() - s, 2)})
dt = time.perf_counter() - t0
stop[0] = True
watts = [w for _, w in power]
out = {'rows': rows, 'total_seconds': dt, 'reads': reader.reads, 'failures': dict(reader.failures),
       'mean_power_w': sum(watts) / len(watts) if watts else None, 'max_power_w': max(watts) if watts else None,
       'power_samples': len(watts)}
json.dump(out, open(sys.argv[2], 'w', encoding='utf-8'), indent=1)

ok_i = sum(r['intent'] == r['label_intent'] for r in rows)
arr = [r for r in rows if r['label_intent'] == 'arrival_time']
ok_r = sum(r['response'] == r['label_response'] for r in arr)
review = sum(r['state'] != 'classified' for r in rows)
print(f'items {len(rows)}; intent correct {ok_i}/{len(rows)}; reply type correct {ok_r}/{len(arr)}; '
      f'needs review/unavailable {review}; {dt:.1f} s total, {dt / len(rows):.2f} s per pair; '
      f'GPU mean {out["mean_power_w"]} W max {out["max_power_w"]} W over {len(watts)} samples; failures {out["failures"]}')
for r in rows:
    if r['intent'] != r['label_intent'] or (r['label_intent'] == 'arrival_time' and r['response'] != r['label_response']):
        print('  MISS', r['id'], r['state'], r['intent'], r['response'], '| label', r['label_intent'], r['label_response'])
