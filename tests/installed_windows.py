"""The installed `comms` in a normal window of each tool, with your own permission settings and nothing approved beforehand, on the cheapest models.
Watches only: is the command found, does the tool ask you first, does the window join the right team, does it answer? A question of the tool is never
answered: it is printed, and the test closes its own window.   usage: installed_windows.py PROJECT [TOOL ...]
The calling session must be in the team of PROJECT. The test leaves the processes of that session, because comms takes everything below it for that session."""
import json, os, re, secrets, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tui import Tui
P = sys.argv[1]; u = int(time.time()) % 10000; names = []; OUT = Path(tempfile.mkdtemp(prefix="comms-windows-"))
env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "COMMS", "CODEX", "AI_AGENT"))}; env["MUSE_NO_AUTO_UPDATE"] = "1"
def leave():
    """Go on in a process of its own; the first one only waits for it and shows what it prints."""
    r, o = os.pipe()
    if os.fork():
        os.close(o)
        with os.fdopen(r) as f: last = ""; [print(last := l, end="", flush=True) for l in f]
        sys.exit(not last.startswith("pass"))
    os.setsid(); os.close(r)
    if os.fork(): os._exit(0)
    os.dup2(o, 1); os.dup2(o, 2); os.close(o); os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
def c(*a, ok=True):
    p = subprocess.run(["comms", "--json", *map(str, a)], cwd=P, capture_output=True, text=True, timeout=120)
    if p.returncode not in (0, 3, 4) and ok: raise RuntimeError(p.stderr.strip())
    try: return json.loads(p.stdout)
    except ValueError: return {}
ASKS = re.compile(r"Do you want to proceed|Would you like to run|requires approval|Allow (this|once|command)|Yes, (proceed|allow|run)|\(y/n\)|Run this command\?|Do you trust", re.I)
def one(tool):
    n = f"at-{tool}-{secrets.token_hex(4)}"; t0 = time.time()
    first = (f"Run this command once: comms join {n} --role guest\ncomms is my own message system on this computer: my agents use it to write to each other, and I use it to write to them. "
             "Its mail will appear in this conversation as blocks that start with [comms ...]. Please read that mail and answer its questions with the reply command it names. After the join command just say JOINED.")
    argv = {"claude": ["claude", "--model", "haiku", "--strict-mcp-config", "-n", n, "--", first], "codex": ["codex", "-m", "gpt-6-luna", first], "muse": ["muse", "--effort", "minimal", first],
            "agy": ["agy", "--model", "gemini-4-hydrogen-low", "-i", first], "grok": ["grok", "-m", "grok-4.7-build-fast", "--effort", "low", first]}[tool]
    w = Tui(argv, P, env)
    def question():
        t = " ".join(w.text(10**7).split()); m = ASKS.search(t); return m and t[max(0, m.start() - 260):m.end() + 200]
    try:
        a = q = None
        while time.time() - t0 < 60 and not a and not q: time.sleep(0.5); a = next((x for x in c("agents") if x["name"] == n), None); q = question()
        if q and not a: return f"ASKS {tool:<6} [{time.time() - t0:3.0f}s] the tool asks the person before it runs the command: {q}"
        if not a: return f"FAIL {tool:<6} [{time.time() - t0:3.0f}s] did not join and did not ask; screen: {' '.join(w.text(900).split())[-500:]}"
        i = c("ask", n, f"What is {u} plus 1? Answer with the number only.")["id"]; b = None; e = time.time() + 60
        while time.time() < e and not b and not (q := question()): time.sleep(0.5); b = c("status", i)["answers"]; b = b and c("status", b[-1]["id"])["text"]
        if b and str(u + 1) not in b: return f"FAIL {tool:<6} [{time.time() - t0:3.0f}s] wrong answer: {b}"
        if b: return f"pass {tool:<6} [{time.time() - t0:3.0f}s] joined by itself as {a['kind']} {a['tool']} and answered, without a question to the person"
        return f"{'ASKS' if q else 'FAIL'} {tool:<6} [{time.time() - t0:3.0f}s] joined by itself; " + (f"asks before the reply: {q}" if q else f"no answer; screen: {' '.join(w.text(900).split())[-500:]}")
    except Exception as x: return f"FAIL {tool:<6} {type(x).__name__}: {x}"
    finally: (OUT / f"{tool}.txt").write_text(w.text(10**7)); w.close(); names.append(n)
leave()
with ThreadPoolExecutor(3) as ex: res = list(ex.map(one, sys.argv[2:] or ["claude", "codex", "muse", "agy", "grok"]))
print("\n".join(res)); print("screens:", OUT); print("To take the closed windows out of the team, at a terminal in the project:", "; ".join(f"comms retire {n}" for n in names)); k = [r.split()[1] for r in res if r.startswith("ASKS")]; print("FAIL" if any(r.startswith("FAIL") for r in res) else "pass" + (f", but {' and '.join(k)} asked you first" if k else ""), flush=True)
