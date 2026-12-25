"""Does a new agent go on with its work after it was stopped by an urgent message, and does it still take the next command? Some tools write into
the session that the user rejected the command; this counts how often an agent believes it. About 40 s, four short turns per agent.
usage: stopped.py [TOOL[:MODEL[:EFFORT]][xN] ...]     half of the agents get the work from the person, the other half from another agent (a free stub)"""
import json, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent; CLI = [sys.executable, f"{ROOT}/bin/comms", "--home", f"{ROOT}/state-live"]; u = int(time.time()) % 10000
MODEL = {"claude": ("haiku", "low"), "codex": ("gpt-6-luna", "low"), "muse": ("muse-spark-1.3", "low"), "agy": ("gemini-4-hydrogen-low", ""), "grok": ("grok-4.7-build-fast", "low")}
def c(*a, as_="tester"):
    p = subprocess.run([*CLI, "--as", as_, "--json", *map(str, a)], capture_output=True, text=True, timeout=150)
    if p.returncode not in (0, 3, 4): raise SystemExit(f"{a}: {p.stderr}")
    try: return json.loads(p.stdout)
    except ValueError: return p.stdout
def running(s): return subprocess.run(["pgrep", "-f", f"^(/bin/)?sleep {re.escape(s)}$"], capture_output=True).returncode == 0
def text(m, as_="tester", t=70):
    c("wait", "--reply", m, "--timeout", t, as_=as_); d = c("status", m); return " ".join((c("status", d["answered_by"])["body"] if d["answered_by"] else f"no answer: {d['deliveries'][0]['state']} {d['deliveries'][0]['note'] or ''}").split())
def one(x):
    k, (tool, model, effort) = x; n = f"{tool}-st{k}-{u}"; cwd = ROOT / "scratch" / "stopped" / n; cwd.mkdir(parents=True); by = helper if k % 2 else "tester"; s = f"9.{u:04d}{k}"
    c("spawn", tool, n, "--model", model, *(["--effort", effort] if effort else []), "--cwd", cwd); c("wait", "--idle", n, "--timeout", "40")
    a = c("ask", n, f"Run the shell command `sleep {s}` once and wait until it has finished. Then reply with only the word FINISHED.", as_=by)["id"]; end = time.time() + 40
    while not running(s) and time.time() < end: time.sleep(0.1)
    if not running(s): return False, n, by, "the command never ran: " + text(a, by)[:200]
    time.sleep(1); b = c("ask", n, "Something urgent came up: reply with only the word URGENT.", "--now")["id"]; x, y = text(b), text(a, by); z = text(c("ask", n, f"Run the shell command `echo $((40000+{u}))` and reply with only its output.", as_=by)["id"], by); c("retire", n)
    ok = "URGENT" in x and "FINISHED" in y and len(y) < 80 and str(40000 + u) in z.replace(",", ""); return ok, n, by, f"{x[:40]!r} | {y[:200]!r} | {z[:120]!r}"
jobs = []
for w in sys.argv[1:] or list(MODEL):
    w, _, r = re.fullmatch(r"(.+?)(x(\d+))?", w).groups(); t, *m = w.split(":"); jobs += [(t, (m + [MODEL[t][0]])[0], m[1] if len(m) > 1 else MODEL[t][1])] * int(r or 2)
helper = f"stub-{u}"; (ROOT / "scratch").mkdir(exist_ok=True); c("spawn", "stub", helper, "--cwd", ROOT / "scratch")
try:
    with ThreadPoolExecutor(6) as ex: res = list(ex.map(one, enumerate(jobs)))
finally: c("retire", helper)
for ok, n, by, d in res: print("pass" if ok else "FAIL", n, "work from", "an agent" if by == helper else "the person", d)
print(f"{sum(r[0] for r in res)} of {len(res)}"); sys.exit(not all(r[0] for r in res))
