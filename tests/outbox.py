"""Agents whose shell cannot reach the hub: do they send mail through their final message? One short turn each. usage: outbox.py [TOOL ...]"""
import json, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent; CLI = [sys.executable, f"{ROOT}/bin/comms", "--home", f"{ROOT}/state-live", "--as", "tester", "--json"]; u = int(time.time()) % 10000
MODEL = {"claude": ("haiku", "low"), "codex": ("gpt-6-luna", "low"), "muse": ("muse-spark-1.3", "low"), "agy": ("gemini-4-hydrogen-low", None), "grok": ("grok-4.7-build-fast", "low")}
def c(*a):
    p = subprocess.run([*CLI, *a], capture_output=True, text=True, timeout=120)
    if p.returncode not in (0, 3, 4): raise SystemExit(p.stderr)
    try: return json.loads(p.stdout)
    except ValueError: return p.stdout
def one(tool):
    n = f"{tool}-out-{u}"; cwd = ROOT / "scratch" / "outbox" / n; cwd.mkdir(parents=True); m, e = MODEL[tool]; t = time.time()
    c("spawn", tool, n, "--model", m, *(["--effort", e] if e else []), "--cwd", str(cwd), "--access", "read")
    r = c("ask", n, f"Tell the agent {peer} this exact word: PAPAYA{u}. Then answer me with the word SENT.", "--wait", "70"); end = time.time() + 20
    while True:      # until the stub has read it; it also gets the mail of the others
        ms = [c("status", x["msg"]) for x in c("log", n, "--limit", "40") if x["what"] == "sent" and peer in x["detail"]]; got = [m for m in ms if m["sender"] == n and f"PAPAYA{u}" in m["text"] and any(d["agent"] == peer and d["t_seen"] for d in m["deliveries"])]
        if got or time.time() > end: break
        time.sleep(0.3)
    b = " ".join(((r["reply"] or {}).get("body") or str(r["reply"])).split())
    how = [x["detail"][:60] for x in c("log", n, "--limit", "40") if x["what"] == "act"]; c("retire", n)
    return f"{'pass' if got and 'SENT' in b else 'FAIL'} {tool:<6} [{time.time() - t:3.0f}s] mail to the other agent: {'arrived' if got else 'missing'}; answer: {b[:140]!r}; commands: {how[:2]}"
peer = f"mailbox-{u}"; c("spawn", "stub", peer, "--cwd", "/tmp")
with ThreadPoolExecutor(5) as ex: res = list(ex.map(one, sys.argv[1:] or list(MODEL)))
c("retire", peer); print("\n".join(res)); sys.exit(any(not r.startswith("pass") for r in res))
