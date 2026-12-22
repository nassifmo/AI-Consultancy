"""Time analyze_exports in-process and report peak working set before and after JSON output.

usage: python inproc.py <exports_dir>   (run from the repository folder)
"""
import json, sys, time, threading, psutil
sys.path.insert(0, '.')
from evaluator.analysis import analyze_exports
from evaluator.__main__ import main  # noqa: F401  (import check only)

proc = psutil.Process()
peak = [0]
stop = [False]


def watch():
    while not stop[0]:
        peak[0] = max(peak[0], proc.memory_info().rss)
        time.sleep(0.02)


threading.Thread(target=watch, daemon=True).start()
base = proc.memory_info().rss
t0 = time.perf_counter()
import evaluator.grading as grading  # noqa: E402
policy = json.load(open('evaluator/policy.json', encoding='utf-8'))
result = analyze_exports(sys.argv[1], policy, None)
t1 = time.perf_counter()
p_analysis = peak[0]
text = json.dumps(result, indent=2, allow_nan=False)
t2 = time.perf_counter()
stop[0] = True
print(f'enquiries {len(result["enquiries"])}; analysis {t1 - t0:.1f} s, peak {p_analysis / 2**20:.0f} MiB '
      f'(start {base / 2**20:.0f} MiB); JSON text {len(text) / 2**20:.0f} MiB in {t2 - t1:.1f} s, '
      f'peak incl. JSON {peak[0] / 2**20:.0f} MiB')
