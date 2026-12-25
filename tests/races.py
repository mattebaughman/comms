"""Messages aimed at the exact moment a turn ends (10 ms before to 12 ms after), with stand-ins for Codex and Grok that end their turns on
their own clock. Free, about 45 s.   usage: races.py [codex|grok]"""
import json, os, random, shutil, socket, sys, tempfile, threading, time
from pathlib import Path
HERE = Path(__file__).resolve().parent; FH = os.path.realpath(tempfile.mkdtemp(prefix="vdrv-", dir="/tmp"))
os.environ.update(HOME=FH, PATH=f"{HERE}/fakes:/usr/bin:/bin:/usr/sbin:/sbin", FAKEPY=sys.executable)
from harness import Team, paths
tool = sys.argv[1] if len(sys.argv) > 1 else "codex"; N = 6; rows = []; L = threading.Lock(); t = Team(dup_window=0, wakes_per_hour=100000)
def op(name, **a):
    s = socket.socket(socket.AF_UNIX); s.connect(str(paths.run_dir(t.home) / "hub.sock")); s.sendall((json.dumps({"op": name, "args": a, "as": "matt", "env": {}}) + "\n").encode()); b = b""
    while not b.endswith(b"\n"): b += s.recv(1 << 20)
    s.close(); r = json.loads(b); assert "ok" in r, r; return r["ok"]
try:
    for n in range(N): t.m("spawn", tool, f"cx{n}", "--cwd", FH)
    time.sleep(1.5); stop = time.time() + 38
    def lane(n):
        k = 0; rnd = random.Random(n)
        while time.time() < stop:
            k += 1; a = op("send", to=[f"cx{n}"], body=f"SLEEP 0.4\nSAY old{n}-{k}", kind="request", mode="steer")["id"]
            st = t.q("select started from turn where agent=? order by id desc limit 1", f"cx{n}")[0]["started"]; off = rnd.uniform(-0.010, 0.012)
            time.sleep(max(0, st + 0.4 + off - time.time())); b = op("send", to=[f"cx{n}"], body=f"SAY new{n}-{k}", kind="request", mode="steer")["id"]; time.sleep(0.9)
            with L: rows.extend([(off, a, f"old{n}-{k}"), (off, b, f"new{n}-{k}")])
    ts = [threading.Thread(target=lane, args=(n,)) for n in range(N)]; [x.start() for x in ts]; [x.join() for x in ts]; time.sleep(1)
    ans = lambda m: " ".join(r["body"] for r in t.q("select body from message where reply_to=? and kind='reply'", m))
    bad = [(round(o * 1000, 1), w, ans(m), t.state(m)["state"]) for o, m, w in rows if w not in ans(m)]
    good = len(rows) > 200 and not bad and not t.bugs(); print("pass" if good else "FAIL", f"{tool}: {len(rows)} questions in pairs around the end of a turn, {len(bad)} without their own answer, {len(t.bugs())} internal errors"); [print("  ", x) for x in sorted(bad)[:12]]
finally: t.close(); shutil.rmtree(FH, ignore_errors=True)
sys.exit(not good)
