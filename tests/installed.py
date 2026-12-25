"""The installed `comms` in a new project, with real models (the cheapest ones): the hub starts an agent of each tool with `write` and with `read`. Each gets
a question, a mail so long that it is passed on as a file, and a file of the project. A second project must see none of it.
usage: installed.py [TOOL ...]   Run it inside an agent session; that session joins the new team as `lead`. The projects are new temporary folders. If all
passes, the test stops its hub and deletes the folders and the team. After a failure it leaves them and says how to stop the hub."""
import json, os, secrets, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
F = Path(tempfile.mkdtemp(prefix="comms-installed-")).resolve(); A, B = F / "proj-a", F / "proj-b"; tools = sys.argv[1:] or ["claude", "codex", "muse", "agy", "grok"]; T0 = time.time(); bad = 0
MODEL = {"claude": ("haiku", "low"), "codex": ("gpt-6-luna", "low"), "muse": ("muse-spark-1.3", "low"), "agy": ("gemini-4-hydrogen-low", None), "grok": ("grok-4.7-build-fast", "low")}
os.environ.pop("COMMS_HOME", None)
def c(*a, cwd=A, ok=True, t=200):
    p = subprocess.run(["comms", "--json", *map(str, a)], cwd=cwd, capture_output=True, text=True, timeout=t)
    if ok and p.returncode not in (0, 3, 4): raise RuntimeError(f"comms {a[0]}: {p.stderr.strip()[:400]}")
    try: return json.loads(p.stdout)
    except ValueError: return {"out": p.stdout + p.stderr, "rc": p.returncode}
def say(ok, tool, what, d=""):
    global bad; bad += not ok; print(f"{'pass' if ok else 'FAIL'} [{time.time() - T0:5.1f}] {tool:<7} {what}  {str(d)[:330]}", flush=True)
def ask(n, text, *a): r = c("ask", n, text, "--wait", "150", *a); return ((r.get("reply") or {}).get("body") or f"no answer: {r}").strip()
def one(tool):
    m, e = MODEL[tool]; n = f"w-{tool}"; W = A / tool; W.mkdir(exist_ok=True)
    try:
        for acc in ("write", "read"):
            k = f"{n}-{acc}"; c("spawn", tool, k, "--model", m, *(["--effort", e] if e else []), "--cwd", W, "--access", acc)
            b = ask(k, "This is a connection test. Reply with only the word ALPHA."); say("ALPHA" in b, tool, f"{acc}: question and answer", repr(b))
            s = secrets.token_hex(4); long = "\n".join(f"line {i}: nothing of interest here, only filler text for the length of this mail" for i in range(400)) + f"\nThe code at the end of this mail is {s}."
            b = ask(k, "Read this whole mail; it is long. Reply with only the code that stands at its end.\n" + long); say(s in b, tool, f"{acc}: long mail that is passed on as a file", repr(b))
            s = secrets.token_hex(4); f = W / f"note-{acc}.txt"; f.write_text(f"code {s}\n"); b = ask(k, "Reply with only the code in the attached file.", "--file", f); say(s in b, tool, f"{acc}: file of the project", repr(b))
    except Exception as x: say(False, tool, "stopped", f"{type(x).__name__}: {x}")
for p in (A, B):
    p.mkdir(); (p / "AGENTS.md").touch(); r = str(c("agents", cwd=p, ok=False))
    if "no team yet" not in r or f"the project {p} " not in r: sys.exit(f"{p} is not a project of its own, so nothing was started: {r}")
c("join", "lead"); home = Path(next(t["home"] for t in c("teams") if t["project"] == str(A)))
with ThreadPoolExecutor(5) as ex: list(ex.map(one, tools))
r = c("agents", cwd=B, ok=False); say(isinstance(r, dict) and "no team yet" in str(r), "-", "the other project sees none of it", r)
if bad: print(f"FAIL {bad}. The team is kept: {home}\nStop it with: comms --home {home} hub stop")
elif c("hub", "stop") and (home / "project").read_text().strip() == str(A): shutil.rmtree(home); shutil.rmtree(F); print("pass")
sys.exit(bool(bad))
