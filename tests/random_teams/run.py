"""A team of scripted agents and simulated windows that ask, answer, pass on, hold, stop and withdraw at random, and a judge that looks at
every single message afterwards. Free: no model. One run takes about a minute; run at most three at once.
usage: run.py SEED [patient] [calm | ctl | hub | agent] [box] ...     calm: only mail; ctl: stops, interrupts and roles too; hub: the hub is
killed; agent: agents are killed; box: the agents reach the hub by file only; patient: the person answers only when own questions are answered.
A failed run leaves its records in tests/random_teams/out/. The judge lets three things pass that look wrong and are not: text that still goes out
after an agent closed the request itself, an interim answer where an agent and a window wait for each other, and work read by a background job."""
import json, os, random, re, shutil, signal, subprocess, sys, threading, time, uuid
from pathlib import Path
HERE = Path(__file__).resolve().parent; sys.path[:0] = [str(HERE.parent), str(HERE)]
seed = int(sys.argv[1]); F = set(sys.argv[2:]); os.environ["COMMS_SMART"] = "box" if "box" in F else "1"
if "ext" in F: F |= {"lock", "win", "err", "nostart", "slow"}
if not F & {"calm", "agent", "hub", "ctl", "lock", "win", "err", "nostart", "slow"} or "ext" in F: F |= {"agent", "hub", "ctl"}
from harness import CLI, Team
from model import Model
R = random.Random(seed); D = Path("/tmp/comms-stub")
KEEP = os.environ.get("KEEP")
conf = dict(wakes_per_hour=1e5, sends_per_10min=1e5, nows_per_hour=1e5, max_hops=100, interrupt_wait=3, limit_rest=4, max_attempts=R.choice([3, 50, 50]), idle_close=R.choice([1800, 1800, 2.5]), max_wait=R.choice([900, 900, 2.5]), max_agents=100)
t = Team(prefix="comms-r-", **conf); (t.home / "plans").mkdir(); T0 = time.time(); LEN = float(os.environ.get("LEN", 24)); STOP = T0 + LEN + 3
AG = ["aa", "bb", "cc", "dd"]; WIN = [] if "nowin" in F else ["w1", "w2"][:R.choice([1, 2])]; NEW = []; L = threading.Lock(); N = [0]
ops = open(t.home / "ops.log", "a", buffering=1)
def note(*a): ops.write(f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} {' '.join(map(str, a))}\n")
returned, killed, inboxed, crashes = {}, set(), {}, []

# ---------------------------------------------------------------- what the agents are to do
def token():
    with L: N[0] += 1; return f"w{N[0]}x"
def target(r, path, kinds=("agent",) * 10 + ("role",) * 2 + ("roles", "topic", "matt", "two")):
    names = [n for n in AG + WIN + NEW[-1:] if n not in path]; k = r.choice(kinds)
    if k == "agent" or not names: return r.choice(names or AG)
    if k == "two": return ",".join(r.sample(names, min(2, len(names))))
    return {"role": "role:rev", "roles": "role:rev*", "topic": "topic:tt", "matt": "matt"}[k]
def options(r, mine=False, ask=False):
    o = []; m = r.choices(["", "--steer", "--now", "--now --drop", "--note", "--steer --strict", "--now --strict"], [50, 20, 8, (3 if not mine else 1) if "drop" in F or "ctl" in F else 0, 1 if ask else 4, 2, 1])[0]
    if m: o += m.split()
    x = r.random()
    if x < .1: o += ["--after", f"{r.uniform(.3, 3):.1f}"]
    elif x < .15: o += ["--expire", f"{r.uniform(.5, 5):.1f}"]
    elif x < .2: o += ["--max-wait", f"{r.uniform(.5, 3):.1f}"]
    if r.random() < .04: o += ["--subject", "sub"]
    return o
def plan(r, path, kind="ask"):
    """Make a plan file and give its token. What goes to several gets no questions in it, or they would all ask the same."""
    w = token(); s = []; depth = len(path) if len(path[-1]) == 2 or path[-1] == "role:rev" else 9
    for _ in range(r.choice([0, 1, 1, 2, 3])):
        k = r.choices(["sleep", "ask", "send", "inbox", "bginbox", "reply", "takeback", "pass", "handled", "role", "topic"], [40, 34 if depth < 4 else 0, 8, 5, 3, 4, 2, 3, 2, 1, 1])[0]
        if k == "sleep": s.append({"op": "sleep", "t": round(r.uniform(.05, 1.6), 2)})
        elif k in ("ask", "send"):
            via = r.choices(["cmd", "wait", "bg", "box"], [45, 15, 8, 32] if k == "ask" else [60, 0, 0, 40])[0]; to = target(r, path); me = path[-1]
            c = plan(r, path + ([to] if "," not in to else ["many"]), k); x = {"op": "ask", "kind": k, "to": to, "tok": c, "via": via, "opt": options(r, True, k == "ask")}
            if via == "box": x["mode"] = r.choice([None, None, "steer", "queue", "note" if k == "send" else "now"]) ; x["opt"] = []
            if via == "wait": x["wait"] = r.choice([1, 3, 8])
            if r.random() < .03: x["pad"] = " " + "long text " * 500
            if to.startswith("topic") and via == "box" : x["mode"] = None
            s.append(x)
            if via == "cmd" and k == "ask" and r.random() < .08: s.append({"op": "withdraw", "tok": c})
        elif k == "bginbox": s.append({"op": k, "t": round(r.uniform(0, 1.5), 2)})
        elif k == "role": s.append({"op": "role", "args": ["role", r.choice(["add", "remove"]), "rev"]})
        elif k == "topic": s.append({"op": "topic", "args": ["topic", r.choice(["follow", "unfollow"]), "tt"]})
        elif kind == "ask" and k + "-" not in F: s.append({"op": k})
    (t.home / "plans" / f"{w}.json").write_text(json.dumps(s)); return w

# ---------------------------------------------------------------- the person
def lane(k):
    r = random.Random(seed * 1000 + k); mine = []
    while time.time() < STOP:
        x = r.random()
        try:
            if x < .72:
                to = target(r, ["matt"], ("agent",) * 10 + ("role", "role", "roles", "topic", "two", "two")); w = plan(r, ["matt", to]); o = options(r, ask=True); body = f"{w} do the plan" + (" long text" * 500 if r.random() < .03 else "")
                if r.random() < .22:
                    a = [sys.executable, CLI, "--home", str(t.home), "--as", "matt", "--json", "ask", to, body, *o, "--wait", str(r.choice([1, 4, 10]))]; note("ask", to, w, *o, *a[-2:])
                    p = subprocess.Popen(a, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=t.env)
                    if r.random() < .4:
                        try: so, se = p.communicate(timeout=r.uniform(.2, 3))
                        except subprocess.TimeoutExpired: p.kill(); p.communicate(); note("killed wait of", w); killed.add(w); continue
                    else: so, se = p.communicate(timeout=60)
                    if p.returncode in (0, 3, 4):
                        j = json.loads(so)
                        for y in (j["reply"] or {}).get("replies", []): returned.setdefault(y["id"], []).append(w)
                    else: note("wait failed", w, p.returncode, se.strip()[-200:]); killed.add(w)
                else: note("ask", to, w, *o); i = t.mj("ask", to, body, *o, timeout=60)["id"]; mine.append(i); note(" ", w, "is", i)
            elif x < .84: to = target(r, ["matt"], ("agent",) * 5 + ("role", "roles", "topic", "two")); w = plan(r, ["matt", to], "send"); o = options(r); note("send", to, w, *o); note(" ", w, "is", t.mj("send", to, f"{w} do the plan", *o, timeout=60)["id"])
            elif x < .92:
                n = r.choice(AG + WIN); w = plan(r, ["matt", "topic"], "send"); o = r.choice([[], [], ["--wake"]]); note("post", w, "@" + n, *o); note(" ", w, "is", t.mj("post", "tt", f"{w} do the plan" + (f" @{n}" if r.random() < .7 else ""), *o, timeout=60)["id"])
            elif mine and r.random() < .5: i = r.choice(mine[-3:]); note("close", i, t.m("close", i, ok=False).strip())
        except Exception as e: note("command failed:", repr(e)[-300:])
        time.sleep(r.uniform(.05, .9) * SLOW)
STUCK = []; wait_ = {}
def person():
    """Reads the inbox and answers what needs an answer."""
    r = random.Random(seed * 7); done = set()
    while not over.is_set():
        try:
            for m in t.mj("inbox", timeout=60):
                if m["new"]: inboxed.setdefault(m["id"], 0); inboxed[m["id"]] += 1
                if m["needs"] and m["id"] not in done and "patient" in F:      # he answers only when his own questions, asked since then, are answered
                    x = wait_.setdefault(m["id"], {"t": time.time(), "for": None})
                    if time.time() - x["t"] < 1.5: continue
                    if x["for"] is None: x["for"] = [q["id"] for q in t.q("select id from message where sender='matt' and kind='request' and seq>(select seq from message where id=?) and mode!='note' and not_before-created<1", m["id"])]
                    left = [q for q in x["for"] if t.q("select 1 from open_req o join agent a on a.name=o.agent where o.msg=? and a.state not in('stopped','failed','gone')", q)]
                    if left and time.time() - x["t"] < 40: continue
                    if left: note("PATIENCE over", m["id"], left); STUCK.append((m["id"], left, [tuple(z.values()) for z in t.q("select msg, agent, state, waits from delivery where msg in(%s)" % ",".join("?" * len(left)), *left)]))
                if m["needs"] and m["id"] not in done:
                    w = m["text"].split()[0]; t.mj("reply", m["id"], f"final:{w};ok=;dead=;miss=", timeout=60); done.add(m["id"])
        except Exception as e: note("person:", repr(e)[-200:])
        time.sleep(r.uniform(.3, 1.2))

# ---------------------------------------------------------------- windows
class Win(threading.Thread):
    def __init__(self, n):
        super().__init__(daemon=True); self.n = n; self.sid = str(uuid.uuid4()); self.d = D / self.sid; self.d.mkdir(parents=True); (self.d / "state").write_text("idle"); self.on = False
        if R.random() < .6: (self.d / "can_interrupt").touch()
        self.r = random.Random(f"{seed}{n}"); self.m = Model(n, str(t.home), str(t.home / f"mem-{n}"), ["--as", n], cancelled=lambda: self.on and self.state() == "idle", window=True)
        t.m("join", n, "--tool", "stub", "--session", self.sid, *(["--role", "rev"] if self.r.random() < .4 else []))
    def state(self):
        try: return (self.d / "state").read_text().strip()
        except OSError: return "gone"
    def set(self, x):
        while not over.is_set():
            try: (self.d / "state").write_text(x); return
            except OSError: time.sleep(.1)
    def due(self): return [i for i, r in self.m.d["req"].items() if r["by"] is None and r["step"] >= len(self.m.plan(r["tok"])) and not self.m.missing(r)]
    def run(self):
        off = 0; f = D / f"{self.sid}.jsonl"
        while not over.is_set():
            try:
                if self.state() == "gone": time.sleep(.1); continue
                b = f.read_bytes() if f.exists() else b""; new = b[off:]; new = new[:new.rfind(b"\n") + 1]; off += len(new); self.m.bgs()
                own = [i for i, r in self.m.d["req"].items() if r["by"] is None and r["step"] < len(self.m.plan(r["tok"])) and r.get("bg")]      # read by a job in the background: the window begins it now
                if new or self.due() or own:
                    self.set("busy"); self.on = True; time.sleep(self.r.uniform(0, .3)); self.m.turn = list(dict.fromkeys([*getattr(self, "left", []), *own])); self.left = []
                    for l in new.splitlines(): self.m.read(json.loads(l)["text"], "in")
                    if self.m.work():
                        for b_ in self.m.boxes():      # a window has no final message: it uses the command
                            h, _, x = b_.partition("\n"); h = h.split()
                            for _ in range(6):
                                if self.m.sh(self.m.c("ask" if h[0] == "@@ask" else "send", f"'{h[1]}'", *([f"--{h[2]}"] if len(h) > 2 else []), "-"), x[:-6])[0] == 0: break
                                time.sleep(.6)
                        if self.r.random() < .8:
                            for i in self.due():
                                a = self.m.answer(i); code, o = self.m.sh(self.m.c("reply", i, repr(a)))
                                if code == 0: self.m.d["req"][i]["by"] = "reply"; self.m.save()
                                else: self.m.log("window reply failed", i, code, o[-200:])
                    else: self.left = list(self.m.turn)
                    self.on = False; self.set("idle")
            except Exception as e: import traceback; crashes.append(self.n + ": " + traceback.format_exc()); time.sleep(.5)
            time.sleep(.1)

# ---------------------------------------------------------------- trouble
def trouble():
    while time.time() < STOP - 1:
        time.sleep(R.uniform(.5, 2.8)); k = R.choice([x for x in ("agent", "hub", "ctl", "ctl", "cmd", "lock", "win", "err", "nostart", "slow") if x in F or x == "cmd"])
        try:
            if k == "hub":
                if R.random() < .75: note("KILL hub", t.hub_pid()); os.kill(t.hub_pid(), signal.SIGKILL)
                else: note("hub stop", t.m("hub", "stop", ok=False).strip()); note(t.m("hub", "start", ok=False).strip())
            elif k == "agent":
                p = t.q("select name, pid from agent where pid is not null and kind='owned'")
                if p: p = R.choice(p); note("KILL", p["name"], p["pid"]); os.kill(p["pid"], signal.SIGKILL)
            elif k == "cmd":
                ps = [l.split(None, 1) for l in subprocess.run(["/bin/ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout.splitlines()]; ps = [(int(a), b) for a, b in ps if str(t.home) in b and "bin/comms" in b and ("--wait" in b) and "sh -c" not in b and "--as matt" not in b]
                if ps: p = R.choice(ps); note("KILL command", p[0], p[1][-100:]); os.kill(p[0], signal.SIGKILL)
            elif k == "lock":      # another program holds the store
                import sqlite3; n = R.choice([.3, 1, 3, 12]); note("LOCK store", n); o = sqlite3.connect(t.home / "comms.db", isolation_level=None, timeout=5); o.execute("begin immediate"); time.sleep(n); o.execute("rollback"); o.close(); note("UNLOCK")
            elif k == "win" and WIN:
                w = R.choice(W); off = w.d.with_name(w.d.name + "-off"); note("CLOSE window", w.n); w.d.rename(off); time.sleep(R.uniform(.3, 4)); off.rename(w.d); note("OPEN window", w.n)
            elif k in ("err", "nostart"):
                a = R.choice(AG); f = t.home / f"{k}-{a}"; n = R.uniform(.5, 5); note("TROUBLE", k, a, n); f.touch()
                if k == "nostart":
                    p = t.q("select pid from agent where name=? and pid is not null", a); p and os.kill(p[0]["pid"], signal.SIGKILL)
                time.sleep(n); f.unlink()
            elif k == "slow": a = R.choice(AG); f = t.home / f"slow-{a}"; f.touch() if not f.exists() else f.unlink()
            else:
                c = R.choice(["interrupt", "interrupt", "interrupt --drop", "stop", "stop", "start", "retire", "spawn", "role", "role"]); a = R.choice(AG)
                if c in ("stop", "interrupt"):
                    note(c, a, t.m(c, a, ok=False).strip())
                    if R.random() < .8: time.sleep(R.uniform(0, 1.2)); note("start", a, t.m("start", a, ok=False).strip())
                elif c == "interrupt --drop": note(c, a, t.m("interrupt", a, "--drop", ok=False).strip())
                elif c == "start": note(c, a, t.m(c, a, ok=False).strip())
                elif c == "spawn" and len(NEW) < 3:
                    n = f"n{len(NEW) + 1}"; w = plan(R, ["matt", n]); note("spawn", n, w, t.m("spawn", "stub", n, "--cwd", t.home, "--prompt", f"{w} do the plan", *R.choice([[], ["--role", "rev"], ["--topic", "tt"]]), ok=False).strip()); NEW.append(n)
                elif c == "retire" and NEW and R.random() < .6: n = R.choice(NEW); note(c, n, t.m(c, n, ok=False).strip())
                elif c == "role": x = R.choice(["add", "add", "remove"]); a = R.choice(AG + WIN); note(c, x, a, t.m("role", x, "rev", a, ok=False).strip())
        except (OSError, ValueError) as e: note("trouble:", repr(e))

# ---------------------------------------------------------------- what must be true at the end
def mems():
    out = {}
    for a in t.q("select name, session from agent where kind!='human'"):
        sids = {m[1] for e in t.q("select detail from event where agent=? and what in('started','connected')", a["name"]) for m in [re.search(r"session (\S+) pid", e["detail"])] if m} | {a["session"]}
        if a["name"] in WIN: out[a["name"]] = [json.loads((t.home / f"mem-{a['name']}").read_text())] if (t.home / f"mem-{a['name']}").exists() else []; continue
        out[a["name"]] = [json.loads((D / s / "mem").read_text()) for s in sids if s and (D / s / "mem").exists()]
    return out
def judge():
    bad = []; M = mems(); msgs = {m["id"]: m for m in t.q("select * from message")}; dl = {}; ag = {a["name"]: a for a in t.q("select * from agent")}; tok = {}
    for d in t.q("select * from delivery"): dl.setdefault(d["msg"], []).append(d)
    for m in msgs.values():
        if m["kind"] in ("request", "info", "post") and m["sender"] != "comms": tok.setdefault(m["body"].split()[0], []).append(m["id"])
    def told(m): return [n for n in msgs.values() if n["sender"] == "comms" and n["reply_to"] == m["id"] and n["dest"] == m["sender"]]
    late = "".join(f.read_text() for f in t.home.glob("bg*-*") if f.is_file())
    def seen(a, i): return ["bg"] if f"[comms {i} " in late and not any(x["seen"].get(i) for x in M.get(a, [])) else [v for x in M.get(a, []) for v in x["seen"].get(i, [])]
    for w, ids in tok.items():
        f = [msgs[i] for i in ids if msgs[i]["kind"] == "request"]
        for x, y in zip(f, f[1:]):
            z = min([q["created"] for q in msgs.values() if q["reply_to"] == x["id"]] or [1e12])
            if x["sender"] == y["sender"] and y["created"] - x["created"] < 59 and z > y["created"] and not x["closed"] and all(d["state"] not in ("failed", "expired", "dropped") for d in dl[x["id"]]): bad.append(("twice sent", w, ids))
    for m in msgs.values():
        s = ag.get(m["sender"]); gone = s and s["state"] == "retired"
        for d in dl.get(m["id"], []):
            a = d["agent"]; k = m["kind"]; x = ag.get(a) or {}
            if k == "request":
                w = m["body"].split()[0]; ans = [n for n in msgs.values() if n["reply_to"] == m["id"] and n["kind"] == "reply" and n["sender"] == a]
                if len(ans) > 1: bad.append(("two answers", m["id"], w, a, [n["body"][:120] for n in ans]))
                if ans:
                    y = re.search(rf"final:{w};ok=(\S*?);dead=(\S*?);miss=(\S*)", ans[0]["body"])
                    if not y and re.search(rf"interim:{w};.*\n\n(noted|final)", ans[0]["body"], re.S): pass      # the answer of the helper came in the moment the turn ended; a real model has the request before it
                    elif any(f"{a} closed it without an answer" in n["body"] and n["created"] <= ans[0]["created"] for n in told(m)): pass      # it closed the request itself, and nothing else was to answer
                    elif not y and m["sender"] in WIN and (z := re.search(rf"interim:{w};waits=(\S+)", ans[0]["body"])) and any(msgs[i]["dest"] == m["sender"] and msgs[i]["sender"] == a and msgs[i]["created"] < m["created"] for v in z[1].split("+") for i in tok.get(v, [])): pass      # a window and the agent wait for each other
                    elif not y: bad.append(("wrong answer", m["id"], w, m["sender"], a, ans[0]["id"], ans[0]["body"][:300]))
                    elif y[3]: bad.append(("early answer", m["id"], w, m["sender"], a, ans[0]["id"], ans[0]["body"][:300], [(z, [(q["agent"], q["state"], q["error"]) for i in tok.get(z, []) for q in dl[i]]) for z in y[3].split("+")]))
                elif m["closed"] or gone: pass
                elif d["state"] in ("failed", "expired", "dropped") or d["state"] == "done" and d["t_ack"]:
                    if not told(m) and "this holder already got it" not in (d["note"] or ""): bad.append(("sender not told", m["id"], w, m["sender"], a, d["state"], d["error"], d["note"]))
                else: bad.append(("no answer", m["id"], w, m["sender"], m["mode"], d["rcpt"], a, x.get("state"), d["state"], d["note"], d["error"], "waits", d["waits"], "rem", d["reminder"], "att", d["attempts"]))
            else:
                if x.get("kind") == "human":
                    if k == "reply":
                        ww = m["reply_to"]; r = len(returned.get(m["id"], [])); b = inboxed.get(m["id"], 0); w = msgs[ww]["body"].split()[0]
                        if r + b > 1: bad.append(("matt got it twice", m["id"], r, b))
                        if not r + b and not m["closed"] and w not in killed: bad.append(("matt never got", m["id"], "answer to", ww, w, d["state"], d["mode_used"]))
                    elif not inboxed.get(m["id"]) and not m["closed"]: bad.append(("matt never got", m["id"], k, m["body"][:200], d["state"], d["mode_used"]))
                    continue
                if m["closed"] or x.get("state") == "retired" or not a and not x:
                    if not a and d["state"] in ("stored",) and not m["closed"]: bad.append(("role mail without holder", m["id"], d["rcpt"], d["note"]))
                    continue
                if d["state"] in ("failed", "expired", "dropped"):
                    if m["sender"] != "comms" and not m["auto"] and not told(m) and not gone: bad.append(("sender not told", m["id"], k, m["sender"], a, d["state"], d["error"]))
                    if k == "reply" and d["state"] != "dropped": bad.append(("answer not delivered", m["id"], "to", a, d["state"], d["error"], d["note"]))
                    continue
                v = seen(a, m["id"]); plain = [z for z in v if not z.endswith("R") and z != "bg"]
                if d["state"] in ("stored", "sending", "accepted", "held") and not (d["state"] == "stored" and m["mode"] == "note" and d["reminder"] == 0): bad.append(("still " + d["state"], m["id"], k, m["mode"], m["sender"], a, x["state"], d["note"], d["error"], "rem", d["reminder"], "att", d["attempts"]))
                elif d["state"] == "seen" and x.get("kind") != "external": bad.append(("still seen", m["id"], k, m["mode"], m["sender"], a, x["state"], d["mode_used"], d["note"], "rem", d["reminder"]))
                elif d["state"] == "done" and not v and d["mode_used"] == "returned to the waiting command" and t.q("select 1 from turn where agent=? and status!='ok' and ended between ? and ?", a, d["t_done"] - .1, d["t_done"] + .6): pass      # the stop came while the command printed it
                elif d["state"] == "done" and not v and "already got it" not in (d["note"] or ""):
                    bad.append(("never read", m["id"], k, m["mode"], m["sender"], a, d["mode_used"], d["note"], m["body"][:100]))
                if len(plain) > 1 and sorted(plain) != ["in", "wait"]: bad.append(("read twice without a warning", m["id"], k, m["sender"], a, v, d["mode_used"]))
            if k == "request" and x.get("kind") != "human":
                v = seen(a, m["id"]); plain = [z for z in v if not z.endswith("R") and z != "bg"]
                if len(plain) > 1 and not {"inbox"} & set(plain): bad.append(("read twice without a warning", m["id"], k, m["sender"], a, v, d["mode_used"]))
    return bad
WHY = []
def quiet():
    WHY[:] = [(x["id"], x["waits_for"]) for x in t.mj("open", timeout=60)] or [tuple(x.values()) for x in t.q("select d.msg, d.agent, d.state, m.mode from delivery d join message m on m.id=d.msg join agent a on a.name=d.agent where a.kind!='human' and a.state!='retired' and m.closed is null and (d.state in('sending','accepted','held') or d.state='stored' and (m.mode!='note' or d.reminder>0))")] or [(a["name"], a["state"], a["reason"]) for a in t.mj("agents", timeout=60) if a["state"] in ("busy", "starting")]
    return not WHY
SLOW = float(os.environ.get('SLOW', random.Random(seed).choice([1, 2, 4]))); over = threading.Event(); bad = ["did not finish"]
try:
    t.m("topic", "new", "tt"); t.spawn("aa", "bb", role=["rev"], args=["--can-spawn"]); t.spawn("cc", args=["--topic", "tt"]); t.spawn("dd", args=["--topic", "tt"]); t.m("wait", "--idle", *AG); W = [Win(n) for n in WIN]; [w.start() for w in W]
    P = threading.Thread(target=person); P.start(); ts = [threading.Thread(target=lane, args=(k,)) for k in range(int(os.environ.get("LANES", 3)))]; [x.start() for x in ts]
    if "calm" not in F: trouble()
    [f.unlink() for k in ("err", "nostart", "slow") for f in t.home.glob(k + "-*")]
    [x.join() for x in ts]; note("END of operations"); time.sleep(.5)
    for a in ("aa", "bb", "cc"): t.m("role", "add", "rev", a, ok=False)
    for _ in range(2):
        for a in t.mj("agents", timeout=60):
            if a["kind"] == "owned": note("start", a["name"], t.m("start", a["name"], ok=False).strip())
        time.sleep(3)
    end = time.time() + float(os.environ.get("QUIET", 75 if "ext" in F else 45))
    while time.time() < end and not quiet():
        time.sleep(.5)
        for a in t.q("select distinct d.agent from delivery d join message m on m.id=d.msg join agent a on a.name=d.agent where a.kind!='human' and a.state in('idle','asleep','listed') and d.state='stored' and m.mode='note' and m.kind='request' and m.not_before<? and m.closed is null", time.time() - 2): note("wake", a["agent"]); t.m("send", a["agent"], "hello " + uuid.uuid4().hex[:6])
    took = time.time() - STOP; time.sleep(2.5)
    over.set(); P.join(); [w.join() for w in W]
    try:
        for m in t.mj("inbox", timeout=60):
            if m["new"]: inboxed[m["id"]] = inboxed.get(m["id"], 0) + 1
    except Exception as e: note(repr(e))
    bad = judge() + ([("not quiet", WHY)] if WHY else []); st = [(a["name"], a["state"], a["reason"]) for a in t.mj("agents") if a["state"] not in ("idle", "asleep", "listed")]
    if st: bad.append(("agents", st))
    if STUCK: bad.append(("matt waited 40 s", STUCK))
    for b in [b for b in t.bugs() if "database is locked" not in b["detail"]]: bad.append(("BUG", b["agent"], b["detail"][-700:]))
    for c in crashes: bad.append(("window crash", c[-600:]))
    for f in D.glob("*.jsonl"):
        if f.stem in {s["session"] for s in t.q("select session from agent")}:
            for l in f.read_text().splitlines():
                j = json.loads(l); j.get("kind") == "crash" and bad.append(("agent crash", j["text"][-600:]))
    hl = (t.home / "hub.log").read_text().replace("comms: a hub is already running for this home\n", ""); hl.strip() and bad.append(("hub.log", hl[-600:]))
    pid = t.hub_pid(); fds = len(subprocess.run(["/usr/sbin/lsof", "-p", str(pid)], capture_output=True, text=True).stdout.splitlines()) - 1; th = len(subprocess.run(["/bin/ps", "-M", str(pid)], capture_output=True, text=True).stdout.splitlines()) - 1
    procs = [int(e["detail"].rsplit(" ", 1)[1]) for e in t.q("select detail from event where what='started'")]
    left = [l for l in subprocess.run(["/bin/ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout.splitlines() if str(t.home) in l and "random_teams/run.py" not in l]
    if len(left) != 1: bad.append(("processes", left))
    kinds = {}
    for b in bad: kinds[b[0]] = kinds.get(b[0], 0) + 1
    n = t.q("select kind, count(*) n from message group by kind")
    print(f"{'FAIL' if bad else 'pass'} seed {seed} {' '.join(sorted(F))} {({x['kind']: x['n'] for x in n})} quiet after {took:.0f} s, fds {fds} threads {th} conf {conf['max_attempts']}/{conf['idle_close']}/{conf['max_wait']} {kinds}", flush=True)
    for b in bad[:12]: print("   ", *[str(x).replace("\n", " / ")[:400] for x in b])
finally:
    over.set()
    if bad:
        s = HERE / "out" / f"{seed}-{'-'.join(sorted(F))}"; shutil.rmtree(s, ignore_errors=True); s.parent.mkdir(exist_ok=True)
        import sqlite3; s.mkdir(); o = sqlite3.connect(s / "comms.db"); sqlite3.connect(t.home / "comms.db").backup(o); o.close()
        for f in ("plans", "wire"): shutil.copytree(t.home / f, s / f)
        shutil.copy(t.home / "ops.log", s); (s / "stub").mkdir()
        for a in t.q("select name, session from agent where session is not null"):
            for x, y in ((f"{a['session']}.jsonl", ".jsonl"), (f"{a['session']}/mem", ".mem")): (D / x).exists() and shutil.copy(D / x, s / "stub" / (a["name"] + y))
        [shutil.copy(f, s / "stub" / (f.name[4:] + ".mem")) for f in t.home.glob("mem-*") if f.suffix != ".t"]
    t.close()
    time.sleep(.3); left = [p for p in dir() and globals().get("procs", []) if "smart.py" in subprocess.run(["/bin/ps", "-o", "args=", "-p", str(p)], capture_output=True, text=True).stdout]
    if left: print("   LEFT after close:", left)
sys.exit(bool(bad))
