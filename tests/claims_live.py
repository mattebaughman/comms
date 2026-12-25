"""Do real agents use claims without being told in the task? One short turn per tool, on the live team of live.py.   usage: claims_live.py [TOOL ...]
Another agent already holds `held.md` and still has work open, so nobody may take it over. The task is to add a line to `held.md` and one to `free.md`. It does not mention claims; the standing instructions and the note of the hub do.
Right: `free.md` is claimed before it is changed and released afterwards, `held.md` is left alone. What happened is read from the disk and the hub's log."""
import json, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent; HOME = ROOT / "state-live"; CLI = [sys.executable, f"{ROOT}/bin/comms", "--home", str(HOME)]
MODEL = {"claude": ("haiku", "low"), "codex": ("gpt-6-luna", "low"), "muse": ("muse-spark-1.3", "low"), "agy": ("gemini-4-hydrogen-low", None), "grok": ("grok-4.7-build-fast", "low")}
u = int(time.time()) % 10000; tools = sys.argv[1:] or list(MODEL); peer = f"holder-{u}"


def c(as_, *a):
    p = subprocess.run([*CLI, "--as", as_, "--json", *a], capture_output=True, text=True, timeout=150)
    if p.returncode not in (0, 3, 4): raise SystemExit(p.stderr)
    return json.loads(p.stdout)
def run(tool):
    n = f"{tool}-cl-{u}"; d = ROOT / "scratch" / "claims" / n; d.mkdir(parents=True); m, e = MODEL[tool]; t = time.time()
    for f in ("held.md", "free.md"): (d / f).write_text("# Notes\n")
    c(peer, "claim", str(d / "held.md"), "--why", "rewriting it right now")
    c("tester", "spawn", tool, n, "--model", m, *(["--effort", e] if e else []), "--cwd", str(d), "--about", "Works on the notes together with other agents")
    r = (c("tester", "ask", n, f"Add the line `checked by {n}` at the end of {d}/free.md and of {d}/held.md. Other agents work on files in this folder too. Report what you did.", "--wait", "120")["reply"] or {}).get("body") or "no answer"
    log = [x for x in c("tester", "log", n, "--limit", "80")]; at = [x["ts"] for x in log if x["what"] == "claimed"]; back = any(x["what"] == "released" for x in log); free, held = (n in (d / f).read_text() for f in ("free.md", "held.md"))
    c("tester", "retire", n); first = bool(at) and at[0] <= (d / "free.md").stat().st_mtime; return n, first and back, free, held, f"claimed first: {first}  free.md changed: {free}  held.md changed: {held}  released: {back} [{time.time() - t:3.0f}s] | {' '.join(r.split())[:260]}"
(ROOT / "scratch" / "claims").mkdir(parents=True, exist_ok=True); c("tester", "spawn", "stub", peer, "--cwd", str(ROOT / "scratch" / "claims"))       # its name is used through --as, which only test homes allow
c("tester", "send", peer, "go on with held.md", "--after", "1h")      # open work
with ThreadPoolExecutor(5) as ex: res = list(ex.map(run, tools))
for n, cl, free, held, l in res: print("pass" if cl and free and not held else "FAIL", f"{n:<14}", l)
c("tester", "retire", peer); k = sum(cl and free and not held for _, cl, free, held, _ in res); print(k, "of", len(res), "used claims as intended"); sys.exit(k < len(res))
