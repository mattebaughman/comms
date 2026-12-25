"""Live check of one real tool on its cheapest model. Uses about six very short turns.
usage: live.py TOOL [step ...]   steps: ask busy now late both twice out memory (default: all)
It uses its own team folder, state-live, where the person is called `tester`. Prepare it once with: live.py setup"""
import json, os, re, shlex, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent; HOME = ROOT / "state-live"; sys.path.insert(0, str(ROOT)); CLI = shlex.join([f"{ROOT}/bin/comms", "--home", str(HOME)])
if sys.argv[1] == "setup":
    from comms.store import Store
    s = Store(HOME); [s.x("insert or replace into config values(?,?)", k, v) for k, v in {"human": "tester", "trust_as": "1", "sends_per_10min": "1000", "nows_per_hour": "100", "wakes_per_hour": "200"}.items()]; s.db.close()
    subprocess.run([*shlex.split(CLI), "hub", "start"], check=True); subprocess.run([*shlex.split(CLI), "--as", "tester", "topic", "new", "live"]); sys.exit()
MODEL = {"claude": ("haiku", "low"), "codex": ("gpt-6-luna", "low"), "muse": ("muse-spark-1.3", "low"), "agy": ("gemini-4-hydrogen-low", None), "grok": ("grok-4.7-build-fast", "low")}
tool = sys.argv[1]; steps = sys.argv[2:] or ["ask", "busy", "now", "late", "both", "twice", "out", "memory"]; name = os.environ.get("LIVE_NAME", f"{tool}-live"); T0 = time.time(); bad = 0
WORK = ROOT / "scratch" / name; WORK.mkdir(parents=True, exist_ok=True)


def c(*a, ok=True, t=150):
    p = subprocess.run([sys.executable, *shlex.split(CLI), "--as", os.environ.get("LIVE_AS", "tester"), "--json", *map(str, a)], capture_output=True, text=True, timeout=t)
    if p.returncode not in (0, 3, 4) and ok: raise SystemExit(f"{tool}: comms {a[0]} failed: {p.stderr.strip()}")
    try: return json.loads(p.stdout)
    except ValueError: return p.stdout + p.stderr
def say(ok, what, detail=""):
    global bad; bad += not ok; print(f"{tool:<7}[{time.time() - T0:5.1f}] {'pass' if ok else 'FAIL'} {what}  {str(detail)[:300]}", flush=True)
def st(i): return c("status", i)["deliveries"][0]
def until(f, t):
    e = time.time() + t
    while time.time() < e:
        r = f()
        if r: return r
        time.sleep(0.3)
def acted(since): return [e for e in c("log", name, "--limit", 60) if e["what"] == "act" and e["ts"] > since]
def answer(i, t):
    """Wait for the answer here, so that it is not pushed into the session that runs this test."""
    r = c("wait", "--reply", i, "--timeout", t, ok=False, t=t + 30); return ((r.get("reply") if isinstance(r, dict) else None) or {}).get("body") or ""
def procs(p): return [l for l in subprocess.run(["/bin/ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout.splitlines() if l.rstrip().endswith(p)]    # pgrep cannot read sandboxed processes


if not any(a["name"] == name for a in c("agents")):
    m, e = MODEL[tool]; c("spawn", tool, name, "--model", m, *(["--effort", e] if e else []), "--cwd", WORK, "--topic", "live")
if "ask" in steps:
    t = time.time(); r = c("ask", name, "This is a connection test. Reply with only the word ALPHA.", "--wait", "70"); b = (r["reply"] or {}).get("body", "")
    say("ALPHA" in b, "ask and answer", f"{time.time() - t:.1f}s {b!r} {st(r['id'])['state']}")
if "busy" in steps:
    n = 9; t = time.time(); a = c("ask", name, f"Run the shell command `sleep {n}` once and wait until it has finished. Then answer with one line that lists every code word you were given in this test. The first code word is ALPHA.")["id"]
    until(lambda: acted(t), 25); t1 = time.time(); s = c("send", name, "One more code word for your list: BRAVO.", "--steer")["id"]; q = c("ask", name, "This is a separate message. Reply with only the word CHARLIE.")["id"]; early = st(q)["state"]
    with ThreadPoolExecutor(2) as ex: body, second = ex.map(lambda i: answer(i, 90), (a, q))
    ta, tq = st(a)["turn"], st(q)["turn"]; say("BRAVO" in body and "ALPHA" in body and st(s)["turn"] == ta, "steer joined the running turn", f"{body[-120:]!r} {st(s)['mode_used']}")
    say(early == "stored" and "CHARLIE" in second and ta != tq, "queued message waited and got its own turn", repr(second)[:100])
if "now" in steps:
    n = f"8.{list(MODEL).index(tool) + 1}{int(T0) % 100:02d}"; t = time.time()     # unique, so that no other agent's command is counted
    a = c("ask", name, f"Run the shell command `sleep {n}` once and wait until it has finished. Then reply with only OLD-WORK-DONE.")["id"]; until(lambda: procs(f"sleep {n}"), 25); time.sleep(0.5)
    if os.environ.get("TREE"):
        import sqlite3; from comms import who
        me = sqlite3.connect(f"file:{HOME}/comms.db?mode=ro", uri=True).execute("select pid from agent where name=?", (name,)).fetchone()[0]
        print("\n".join(f"{tool:<7}  {k} parent {v[0]} {v[2]}" for k, v in who.process_table().items() if k in who.children(me)))
    t1 = time.time()
    u = c("ask", name, "Urgent test. Reply with only the word DELTA.", "--now", "--wait", "60"); dt = time.time() - t1; d = st(u["id"]); left = procs(f"sleep {n}")
    say("DELTA" in ((u["reply"] or {}).get("body") or ""), "right now: turn stopped, message answered", f"answer after {dt:.1f}s; {d['note']}; sleep process {'still alive' if left else 'ended'}")
    body = answer(a, 90); d = st(a); say(body.strip(" .`*\n") == "OLD-WORK-DONE" and d["reminder"] == 1, "stopped work was resumed", f"{body[:120]!r} attempts {d['attempts']}")
def cmd(k): return f"{k}.{list(MODEL).index(tool) + 1}{int(T0) % 100:02d}"
if "late" in steps:      # a steered request that comes in while the last answer is being written
    n = cmd(4); a = c("ask", name, f"Run the shell command `sleep {n}` once and wait until it has finished. Then reply with only TIDE.")["id"]; until(lambda: procs(f"sleep {n}"), 25); until(lambda: not procs(f"sleep {n}"), 20); time.sleep(0.4)
    b = c("ask", name, "A separate question. Reply with only the word GAMMA.", "--steer")["id"]
    with ThreadPoolExecutor(2) as ex: x, y = ex.map(lambda i: answer(i, 60), (a, b))
    say("TIDE" in x and "GAMMA" in y, "request at the end of a turn got its own answer", f"{x[-60:]!r} and {y[-60:]!r}, {'one turn' if st(a)['turn'] == st(b)['turn'] else 'two turns'}")
if "both" in steps:      # a steered request is still waiting when the turn is stopped
    n = cmd(16); t = time.time(); a = c("ask", name, f"Run the shell command `sleep {n}` once and wait until it has finished. Then reply with only SLEPT.")["id"]; until(lambda: procs(f"sleep {n}"), 25); time.sleep(0.5)
    b = c("ask", name, "A separate question. Reply with only the word ECHO.", "--steer")["id"]; time.sleep(0.7); u = c("ask", name, "Urgent test. Reply with only the word FOXTROT.", "--now")["id"]
    with ThreadPoolExecutor(3) as ex: x, y, z = ex.map(lambda i: answer(i, 80), (a, b, u))
    when = {k: c("status", c("status", m)["answered_by"])["created"] - t for k, m in (("FOXTROT", u), ("ECHO", b), ("SLEPT", a))}; first = min(when, key=when.get)      # the stored answers count, not what the agent says in between
    say("SLEPT" in x and "ECHO" in y and "FOXTROT" in z and "ECHO" not in z and first == "FOXTROT", "steer, then right now: urgent first, nothing lost", ", ".join(f"{k} after {v:.0f} s" for k, v in sorted(when.items(), key=lambda q: q[1])))
if "twice" in steps:     # two urgent messages shortly after each other: the second stops the first, which then comes back once
    c("wait", "--idle", name, "--timeout", "40"); n = cmd(6); t = time.time(); a = c("ask", name, f"Urgent test. Run the shell command `sleep {n}` once and wait until it has finished. Then reply with only HOTEL.", "--now")["id"]; until(lambda: procs(f"sleep {n}"), 25); time.sleep(0.5)
    b = c("ask", name, "Urgent test. Reply with only the word INDIA.", "--now")["id"]
    with ThreadPoolExecutor(2) as ex: x, y = ex.map(lambda i: answer(i, 60), (a, b))
    k = sum(e["what"] == "interrupt" and e["ts"] > t for e in c("log", name, "--limit", 200)); say("HOTEL" in x and "INDIA" in y and k == 1, "two urgent messages: each answered, one stop", f"{x[-40:]!r} {y[-40:]!r} stops {k}")
if "out" in steps:
    w = f"hello-from-{tool}-{int(T0) % 10000}"; r = c("ask", name, f"Run exactly this shell command once and tell me its output: {CLI} post live \"{w}\"" if tool != "agy" else f"Send this exact text to topic:live, then answer with SENT: {w}", "--wait", "80"); b = (r["reply"] or {}).get("body", ""); p = [x for x in c("board", "live", "--limit", 30)["posts"] if w in x["body"]]
    say(bool(p) and p[0]["sender"] == name, "agent reached the hub from its own shell" if tool != "agy" else "agent sent mail although its sandbox blocks the command", f"sender {p[0]['sender'] if p else None}; it said {b[-160:]!r}")
if "memory" in steps:
    c("stop", name); c("start", name); r = c("ask", name, "What was the very first code word in this conversation? Reply with only that word.", "--wait", "70"); b = (r["reply"] or {}).get("body", ""); say("ALPHA" in b, "remembers after stop and start", repr(b)[:100])
den = [e["detail"] for e in c("log", name, "--limit", 200) if e["what"] in ("denied", "bug", "died", "start failed", "hand-over failed")]
print(f"{tool:<7}[{time.time() - T0:5.1f}] {'all passed' if not bad else str(bad) + ' FAILED'}" + (f"; notable events: {den[:4]}" if den else "")); sys.exit(bool(bad))
