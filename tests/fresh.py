"""An agent that was started, never got a message, and is started again: does its first message work? One tiny turn per tool."""
import json, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent; CLI = [sys.executable, f"{ROOT}/bin/comms", "--home", f"{ROOT}/state-live", "--as", "tester", "--json"]; u = int(time.time()) % 10000
MODEL = {"claude": ("haiku", "low"), "codex": ("gpt-6-luna", "low"), "muse": ("muse-spark-1.3", "low"), "agy": ("gemini-4-hydrogen-low", None), "grok": ("grok-4.7-build-fast", "low")}
def c(*a):
    p = subprocess.run([*CLI, *a], capture_output=True, text=True, timeout=120)
    if p.returncode: raise SystemExit(p.stderr)
    try: return json.loads(p.stdout)
    except ValueError: return p.stdout
def one(tool):
    n = f"{tool}-fresh-{u}"; cwd = ROOT / "scratch" / "fresh" / n; cwd.mkdir(parents=True); m, e = MODEL[tool]; t = time.time()
    c("spawn", tool, n, "--model", m, *(["--effort", e] if e else []), "--cwd", str(cwd)); c("wait", "--idle", n, "--timeout", "30"); time.sleep(4); c("stop", n); c("start", n)
    r = c("ask", n, f"Reply with exactly one word: KIWI{u}", "--wait", "60")["reply"]; b = " ".join(((r or {}).get("body") or str(r)).split()); c("retire", n)
    return f"{'pass' if b.strip('.') == f'KIWI{u}' else 'FAIL'} {tool:<6} [{time.time() - t:3.0f}s] {b[:160]}"
with ThreadPoolExecutor(5) as ex: res = list(ex.map(one, sys.argv[1:] or list(MODEL)))
print("\n".join(res)); sys.exit(any(not r.startswith("pass") for r in res))
