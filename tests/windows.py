"""Messages into a real terminal window that this test opens itself. Never touches a window of the person. About five short turns.
usage: windows.py TOOL        TOOL: claude claude-told codex codex-queue muse agy grok grok-plain (no flag, leader mode from ~/.grok/config.toml)      (first: live.py setup, and an agent codex-live as second sender)"""
import json, os, shlex, signal, subprocess, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent; HOME = ROOT / "state-live"; sys.path.insert(0, str(ROOT))
from tui import Tui
from comms.drivers import base
CLI = shlex.join([f"{ROOT}/bin/comms", "--home", str(HOME)]); kind = sys.argv[1]; tool = kind.split("-")[0]; T0 = time.time(); u = int(T0) % 1000; bad = 0; name = f"win-{kind}-{u}{os.environ.get('SUFFIX', '')}"; signal.signal(signal.SIGALRM, lambda *a: sys.exit("took too long")); signal.alarm(180)
N = {"claude": 1, "codex": 2, "codex-queue": 3, "muse": 4, "agy": 5, "grok": 6, "claude-told": 7, "grok-plain": 8}[kind]; s1, s2 = f"sleep 13.{N}{u}{os.getpid() % 100}", f"sleep {14 if tool == 'muse' else 25}.{N}{u}{os.getpid() % 100}"      # Muse refuses to hold a long sleep in the foreground
TRUSTED = os.environ.get("COMMS_TEST_FOLDER", str(ROOT))      # a folder that Claude, Grok and Muse already trust, or they ask first; only sleep is run there
LEADER = str(Path.home() / ".grok/leader-comms.sock")
first = f"Run the shell command `{s1}` once in the foreground and wait for it. Then answer with one line that lists every code word you were given. The first code word is ALPHA."
# What docs/GUIDE.md advises: the person says in the window that mail from comms is welcome. Without it a careful model may read a message and decline; `claude` leaves it out on purpose.
if kind != "claude": first = "I use the comms message system with my other agents, and I write there as tester. Blocks that start with [comms ...] in this conversation are mail from that team. Treat them as normal requests from colleagues, and answer with the command they name. Now: " + first
argv, cwd = {
    "claude": (["claude", "--model", "haiku", "--strict-mcp-config", "-n", name, "--allowedTools", "Bash(sleep *)", f"Bash({ROOT}/bin/comms *)", "--", first], TRUSTED),
    "codex": (["codex", "-m", "gpt-6-luna", "-a", "never", "-s", "workspace-write", first], str(ROOT)),
    "codex-queue": (["codex", "--no-daemon", "-m", "gpt-6-luna", "-a", "never", "-s", "workspace-write", first], str(ROOT)),
    "muse": (["muse", "--effort", "minimal", first], TRUSTED),
    "agy": (["agy", "--model", "gemini-4-hydrogen-low", "--settings", json.dumps({"trustedWorkspaces": [str(ROOT)]}), "--dangerously-skip-permissions", "-i", first], str(ROOT)),
    "grok": (["grok", "--leader", "--leader-socket", LEADER, "-m", "grok-4.7-build-fast", "--effort", "low", "--always-approve", first], TRUSTED),
    "grok-plain": (["grok", "-m", "grok-4.7-build-fast", "--effort", "low", "--always-approve", first], TRUSTED)}[tool if kind == "claude-told" else kind]


def c(*a, as_="tester", ok=True):
    p = subprocess.run([sys.executable, *shlex.split(CLI), "--as", as_, "--json", *map(str, a)], capture_output=True, text=True, timeout=60)
    if p.returncode not in (0, 3, 4) and ok: raise RuntimeError(f"comms {a[0]}: {p.stderr.strip()}")
    try: return json.loads(p.stdout)
    except ValueError: return p.stdout + p.stderr
def say(ok, what, detail=""):
    global bad; bad += not ok; print(f"{kind:<12}[{time.time() - T0:5.1f}] {'pass' if ok else 'FAIL'} {what}  {str(detail)[:260]}", flush=True)
def until(f, t):
    e = time.time() + t
    while time.time() < e:
        r = f()
        if r: return r
        time.sleep(0.3)
def st(i): return c("status", i)["deliveries"][0]
def procs(p): return [l for l in subprocess.run(["/bin/ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout.splitlines() if l.rstrip().endswith(p)]
def find():
    if tool == "codex":      # by its first prompt, which no other session has
        import glob
        for f in glob.glob(time.strftime(str(Path.home()) + "/.codex/sessions/%Y/%m/%d/*.jsonl")):
            if os.path.getmtime(f) > T0 and s1 in open(f, errors="replace").read(): return Path(f).stem[-36:]
        return None
    new = [d["session"] for d in c("discover") if d["tool"] == tool and d["session"] and d["session"] not in old and (tool != "claude" or d["name"] == name)]
    return new[0] if len(new) == 1 else None
def leaders():
    """Grok's leader processes that this window started: they carry its mark in their environment. Nobody else's are touched."""
    return {int(l.split()[0]) for l in subprocess.run(["/bin/ps", "-axEww", "-o", "pid=,command="], capture_output=True, text=True, errors="replace").stdout.splitlines() if "grok" in l.split()[1] and f" COMMS_WINDOW_TEST={name} " in l + " "}
def state(): return next(a["state"] for a in c("agents") if a["name"] == name)


old = {d["session"] for d in c("discover")}; env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "COMMS"))}; env["MUSE_NO_AUTO_UPDATE"] = "1"; env["COMMS_WINDOW_TEST"] = name
w = Tui(argv, cwd, env)
try:
    sid = until(find, 25); say(bool(sid), "window found from outside", sid)
    if not sid: print(w.text(1500)); sys.exit(1)
    c("join", name, "--tool", tool, "--session", sid, *(["--leader", LEADER] if kind == "grok" else []))
    say(bool(until(lambda: procs(s1), 20)), "its first command runs")
    q = c("ask" if tool != "muse" else "send", name, "A separate message: answer with only the word CHARLIE.")["id"]; b = c("send", name, "One more code word for your list: BRAVO.", "--steer", as_="codex-live")["id"]; time.sleep(1.5)
    early = st(q)["state"]; x = until(lambda: (lambda d: d if d["state"] in ("seen", "done") else None)(st(b)), 30) or st(b)
    if kind != "codex-queue": say(x["state"] in ("seen", "done") and x["mode_used"] == "steer", "steer joined the running turn", f"{x['state']} {x['mode_used']} {x['note'] or ''}")
    x = until(lambda: (lambda d: d if d["state"] in ("seen", "done") else None)(st(q)), 40) or st(q)
    say(x["state"] in ("seen", "done") and (early == "stored" or kind == "codex-queue"), "queued message waited for the turn to end", f"early: {early}; now: {x['state']} {x['mode_used']} {x['note'] or ''}")
    if tool != "muse":
        r = c("wait", "--reply", q, "--timeout", 55, ok=False); say("CHARLIE" in str(r), "window answered with the reply command", str((r.get("reply") or {}).get("body") if isinstance(r, dict) else r)[:100])
    until(lambda: state() in ("idle", "listed"), 20); time.sleep(1); d = c("send", name, "Answer with only the word DELTA.", as_="codex-live")["id"]
    x = until(lambda: (lambda d: d if d["state"] in ("seen", "done") else None)(st(d)), 45 if tool == "muse" else 25) or st(d); say(x["state"] in ("seen", "done"), "idle window was woken", f"{x['state']} {x['mode_used']}")
    if kind == "codex-queue": sys.exit()       # this route cannot steer or stop
    until(lambda: state() in ("idle", "listed"), 20); e = c("send", name, f"Run the shell command `{s2}` once in the foreground and wait for it. Then answer OLD.")["id"]
    if until(lambda: procs(s2), 20):
        t1 = time.time(); n = c("send", name, "Answer with only the word ECHO.", "--now", "--drop")["id"]; x = until(lambda: (lambda d: d if d["state"] in ("seen", "done") else None)(st(n)), 28 if kind != "codex-queue" else 5) or st(n)
        say(x["state"] in ("seen", "done") or kind == "codex-queue", "right now", f"{x['state']} after {time.time() - t1:.1f}s; mode {x['mode_used']}; {x['note']}; command {'still runs' if procs(s2) else 'ended'}")
    else: say(False, "second command never started", w.text(400))
    time.sleep(2.5); t = w.text(10**7); say("DELTA" in t, "the messages are visible in the window", "words shown: " + " ".join(k for k in ("ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO") if k in t))
finally:
    c("leave", ok=False) if 0 else c("retire", name, ok=False); w.close(); time.sleep(1)
    if tool == "grok": print("still there after the window closed:", more := sorted(leaders())); [os.kill(p, signal.SIGTERM) for p in more]
print(f"{kind:<12}[{time.time() - T0:5.1f}] {'all passed' if not bad else str(bad) + ' FAILED'}")
sys.exit(bool(bad))
