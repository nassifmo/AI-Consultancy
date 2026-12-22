"""Run a command, report wall time and peak resident memory of it and its children.

usage: python timed.py <stdout_file> -- <command ...>
"""
import subprocess, sys, time, psutil

out = sys.argv[1]
cmd = sys.argv[sys.argv.index('--') + 1:]
t0 = time.perf_counter()
with open(out, 'wb') as fh:
    p = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.PIPE)
    proc = psutil.Process(p.pid)
    peak = 0
    while p.poll() is None:
        try:
            rss = proc.memory_info().rss + sum(c.memory_info().rss for c in proc.children(recursive=True))
            peak = max(peak, rss)
        except psutil.Error:
            pass
        time.sleep(0.05)
    err = p.stderr.read().decode('utf-8', 'replace')
dt = time.perf_counter() - t0
print(f'exit {p.returncode} wall {dt:.1f} s peak {peak / 2**20:.0f} MiB')
if err.strip():
    print(err[-800:])
