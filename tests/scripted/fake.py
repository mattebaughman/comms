"""Scripted stand-ins for the five tools, for test_drivers.py. No model. A message body carries W=<seconds of work> and A=<answer>. SCEN picks a special behaviour."""
import json, os, re, sys, threading, time, uuid
tool, av = sys.argv[1], sys.argv[2:]; H = os.environ["HOME"]; assert "/vdrv-" in H; SC = os.environ.get("SCEN", "")
L = threading.RLock(); T0 = time.time()
def log(*x):
    with open(f"{H}/peer.log", "a") as f: f.write(f"{time.time()%1000:8.3f} {tool} " + " ".join(map(str, x)) + "\n")
def out(m):
    with L:
        sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
def ids(t): return re.findall(r"\[comms (m\d+-\w+) \|", t)
def W(t): r = re.findall(r"W=([\d.]+)", t); return float(r[-1]) if r else 0.3
def A(t): return "+".join(re.findall(r"\bA=(\w+)", t)) or "none"
def later(s, f, *a): t = threading.Timer(s, f, a); t.daemon = True; t.start(); return t
def rd():
    for raw in sys.stdin:
        m = json.loads(raw); yield m, m.get("id"), m.get("method"), m.get("params") or {}
log("start", SC, *av)
if "--cli_dir_name" in av and SC != "ownrules":      # agy writes its log beside the settings that it uses
    d = os.path.normpath(os.path.join(H, ".gemini/antigravity-cli", av[av.index("--cli_dir_name") + 1])); os.makedirs(d + "/log", exist_ok=True); open(f"{d}/log/acp-server-{os.getpid()}.log", "w").close()

if tool == "codex" and av[:1] == ["queue"]: log("queue", ids(av[av.index("--message") + 1])); sys.exit()      # the test itself writes the window's record
if tool == "codex":                       # turn/start is refused while H/refuse exists
    sid = str(uuid.uuid4())
    for m, i, k, p in rd():
        if k == "thread/start": out({"id": i, "result": {"thread": {"id": sid}}})
        elif k == "turn/start":
            x = (p.get("toolOutput") or {}).get("output") or p["input"][0]["text"]
            if os.path.exists(H + "/refuse"): log("refuse", ids(x)); out({"id": i, "error": {"code": -32001, "message": "Server overloaded; retry later."}}); continue
            t = uuid.uuid4().hex[:6]; log("turn", t, ids(x)); out({"id": i, "result": {"turn": {"id": t}}}); out({"method": "turn/started", "params": {"threadId": sid, "turn": {"id": t}}})
            out({"method": "item/completed", "params": {"threadId": sid, "item": {"type": "userMessage", "content": x, "output": x}}})
            def end(t=t, x=x):
                bad = os.path.exists(H + "/turnfail")
                if not bad: out({"method": "item/completed", "params": {"threadId": sid, "item": {"type": "agentMessage", "text": A(x)}}})
                else: log("turn fails", t)
                out({"method": "turn/completed", "params": {"threadId": sid, "turn": {"id": t, "status": "failed" if bad else "completed", **({"error": {"message": "stream disconnected"}} if bad else {})}}})
            later(W(x), end)
        elif i is not None and k: out({"id": i, "result": {}})

if tool == "muse":
    sid = None; run = {"t": None, "text": [], "timer": None}; q = []
    n = lambda k, **p: out({"jsonrpc": "2.0", "method": k, "params": {"sessionId": sid, **p}})
    r = lambda i, **p: out({"jsonrpc": "2.0", "id": i, "result": p})
    def user(t, x): n("item/completed", turnId=t, item={"kind": "userMessage", "text": x})
    def start(t, x, own=False):
        with L:
            run.update(t=t, text=[x], late=[]); log("turn/started", t[:8], ids(x) or x[:30]); n("turn/started", turnId=t)
            if not own: user(t, x)
            run["timer"] = later(W(x), end, t, "completed")
    def end(t, how):
        with L:
            if run["t"] != t: return
            run["timer"].cancel()
            if how == "completed": n("item/completed", turnId=t, item={"kind": "agentMessage", "text": A("\n".join(run["text"]))})
            log("turn/completed", t[:8], how); n("turn/completed", turnId=t, terminal=how); run["t"] = None; late = run.pop("late", [])
            def after():
                with L:
                    for f in late: q.insert(0, f())
                    if q and not run["t"]: start(*q.pop(0))
            later(0.05, after)
    for m, i, k, p in rd():
        if k in ("session/start", "session/resume"): sid = p["sessionId"]; r(i, sessionId=sid)
        elif k == "turn/start":
            x, c = p["input"][0]["text"], p["commandId"]
            with L:
                if SC == "own" and not run["t"] and not q and "OWN" in x: start("own-" + c[:9], "W=8 A=ownturn", True)
                if run["t"] and p["ifBusy"] == "steer":
                    t = run["t"]
                    if SC == "late2" and "LATE" in x:     # the reply comes only after its own turn has started
                        def two(i=i, t=t, c=c, x=x): later(0.1, lambda: (r(i, turnId=t, disposition="steered"), log("reply steered, after the start"))); return (c, x)
                        run["late"].append(two); run["timer"].cancel(); run["timer"] = later(0.01, end, t, "completed"); log("steer, reply held", ids(x)); continue
                    if SC == "late" and "LATE" in x:      # the model does not read it any more; the reply comes after the end of the turn
                        log("steer, reply held", ids(x)); run["late"].append(lambda i=i, t=t, c=c, x=x: (r(i, turnId=t, disposition="steered"), log("reply steered"), (c, x))[2])
                        run["timer"].cancel(); run["timer"] = later(0.01, end, t, "completed"); continue
                    if "UNREAD" in x:                     # ordinary order: reply first, never read, own turn afterwards
                        r(i, turnId=t, disposition="steered"); log("steered, not read", ids(x)); run["late"].append(lambda c=c, x=x: (c, x)); continue
                    r(i, turnId=t, disposition="steered"); run["text"].append(x); user(t, x); log("steered, read", ids(x)); continue
                if run["t"]: q.append((c, x)); r(i, turnId=c, disposition="queued"); log("queued", ids(x)); continue
                if "SLOWACK" in x: log("ack is slow"); later(33, lambda i=i, c=c: (log("ack"), r(i, turnId=c, disposition="started")))
                else: r(i, turnId=c, disposition="started")
                start(c, x)
        elif k == "turn/unqueue":
            hit = [y for y in q if y[0] == p["turnId"]]; log("unqueue", bool(hit))
            if hit: q.remove(hit[0]); r(i); n("turn/unqueued", turnId=p["turnId"])
            else: out({"jsonrpc": "2.0", "id": i, "error": {"message": "no such queued turn"}})
        elif k == "turn/interrupt":
            log("interrupt", p["turnId"][:8], "running", (run["t"] or "-")[:8]); r(i)
            if run["t"] == p["turnId"]: end(run["t"], "cancelled")
        elif i is not None and k: r(i)

if tool == "agy":
    P = None; note = lambda x: out({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "S1", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": x}}}})
    for m, i, k, p in rd():
        if k == "session/new": out({"id": i, "result": {"sessionId": "S1"}})
        elif k == "session/prompt":
            x = p["prompt"][0]["text"]; P = i; log("prompt", ids(x))
            if "QUOTA" in x:
                if "TALK" in x: note("I will look at the files first.")
                out({"id": i, "error": {"code": 429, "message": "RESOURCE_EXHAUSTED: quota exhausted, resets in 3 h"}}); continue
            if "RAW" in x:
                raw = {"RAWSTR": "ls -l", "RAWLIST": ["ls", "-l"]}["RAWSTR" if "RAWSTR" in x else "RAWLIST"]
                out({"jsonrpc": "2.0", "id": 900, "method": "session/request_permission", "params": {"sessionId": "S1", "toolCall": {"kind": "execute", "title": "ls -l", "rawInput": raw}, "options": [{"kind": "allow_once", "optionId": "Y"}, {"kind": "reject_once", "optionId": "N"}]}}); continue
            if "REFUSED" in x or "was refused" in x and os.path.exists(H + "/twice"):      # asks for something outside its folder, and ends without a word when it is refused
                out({"jsonrpc": "2.0", "id": 901, "method": "session/request_permission", "params": {"sessionId": "S1", "toolCall": {"kind": "edit", "title": "File x.txt", "rawInput": {}, "locations": [{"path": "/etc/x.txt"}]}, "options": [{"kind": "allow_once", "optionId": "Y"}, {"kind": "reject_once", "optionId": "N"}]}}); continue
            def fin(i=i, x=x):
                "SILENT" in x or note(A(x)); out({"id": i, "result": {"stopReason": "end_turn"}})
                if "BG" in x: later(0.5, lambda: note("[background job done] SECRETX failed. "))
            later(W(x), fin)
        elif k is None and i == 901:
            if SC == "planned": out({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "S1", "update": {"sessionUpdate": "tool_call", "status": "failed", "title": "File y.txt", "kind": "edit"}}})
            out({"id": P, "result": {"stopReason": "end_turn"}})
        elif k is None and i == 900: log("permission answer", m.get("result")); note("after permission"); out({"id": P, "result": {"stopReason": "end_turn"}})
        elif i is not None and k: out({"id": i, "result": {}})

if tool == "claude":                      # one queue; a message sent during a turn waits for the next one; GAP seconds pass between two turns
    sid = av[av.index("--session-id") + 1] if "--session-id" in av else "x"; q = []; st = {"run": None, "busy": False}; GAP = float(os.environ.get("GAP", "0"))
    def state(s): out({"type": "system", "subtype": "session_state_changed", "state": s})
    def go():
        with L:
            if st["run"] or not q: return
            u, x = q.pop(0); st["run"] = u
            if not st["busy"]: st["busy"] = True; state("running")
            out({"type": "user", "uuid": u, "isReplay": True, "message": {"content": x}}); log("reads", ids(x)); st["timer"] = later(W(x), fin, u, x, None)
    def fin(u, x, stop):
        with L:
            if st["run"] != u: return
            st["run"] = None; st["timer"].cancel()
            if stop: out({"type": "result", "subtype": "error_during_execution", "is_error": True, "terminal_reason": "aborted_tools", "result": None})
            else: out({"type": "assistant", "message": {"content": [{"type": "text", "text": A(x)}]}}); out({"type": "result", "result": A(x)}); log("result", A(x))
            if q: later(GAP, go)
            else:
                def quiet():
                    with L:
                        if st["busy"] and not st["run"] and not q: st["busy"] = False; state("idle")
                g = float(os.environ.get("IDLEGAP", "0")); later(g, quiet) if g else quiet()
    for raw in sys.stdin:
        m = json.loads(raw)
        if m["type"] == "user":
            with L: q.append((m["uuid"], m["message"]["content"])); (st["run"] or st["busy"]) or go()
        elif m["type"] == "control_request":
            with L:
                gone = [u for u, _ in q] if m["request"].get("cancel_queued") else []; q[:] = [] if gone else q; log("interrupt; running", bool(st["run"]), "cancelled", len(gone))
                out({"type": "control_response", "response": {"subtype": "success", "request_id": m["request_id"], "response": {"cancelled": gone}}})
                if st["run"]: fin(st["run"], "", True)
                elif st["busy"]: st["busy"] = False; state("idle")

if tool == "grok":
    # As in the Grok 1.0.45 source: an interjection is buffered while a turn runs. What is left at the end becomes one fallback turn each, in order.
    # A fallback turn writes its user text to updates.jsonl when it starts. REAL=1: its end is told only by turn_completed (as in the recorded traffic); else also by prompt_complete.
    REAL = os.environ.get("REAL") == "1"; ORDER = os.environ.get("ORDER", "queue-first"); S = {"run": None, "buf": [], "fb": [], "text": "", "pend": []}
    d = H + "/.grok/sessions/x/G"; os.makedirs(d, exist_ok=True)
    def rec(x, joined=False):
        with open(d + "/updates.jsonl", "a") as f: f.write(json.dumps({"kind": "user_message_chunk", "text": x, "_meta": {"interjection": True} if joined else {"promptIndex": 1}}) + "\n")
    ex = lambda k, **p: out({"jsonrpc": "2.0", "method": "_x.ai/" + k, "params": {"sessionId": "G", **p}})
    def chunk(x, pid): out({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "G", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": x}}, "_meta": {"promptId": pid}}})
    def act(pid): out({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "G", "update": {"sessionUpdate": "tool_call", "kind": "execute", "title": "rm -r runs/*"}, "_meta": {"promptId": pid}}})
    def nxt():
        with L:
            if S["run"]: return
            if S["fb"]: x = S["fb"].pop(0); pid, i = "interject-fallback-" + uuid.uuid4().hex[:8], None
            elif S["pend"]: i, x = S["pend"].pop(0); pid = uuid.uuid4().hex[:8]
            else: return
            S.update(run=pid, text=x, i=i); log("turn", pid, ids(x)); ex("queue/changed", entries=[], runningPromptId=pid, runningText=x); rec(x)
            later(W(x), end, pid, "end_turn")
    def end(pid, why):
        with L:
            if S["run"] != pid: return
            i, x = S["i"], S["text"]; S["run"] = None
            if why == "end_turn": chunk(A(x), pid)
            log("end", pid, why, A(x)); S["fb"] += S["buf"]; S["buf"] = []
            def reply():
                if i is not None: ex("session/prompt_complete", promptId=pid, stopReason=why); out({"jsonrpc": "2.0", "id": i, "result": {"stopReason": why}})
                elif not REAL: ex("session/prompt_complete", promptId=pid, stopReason=why)
            ex("session_notification", update={"sessionUpdate": "turn_completed", "prompt_id": pid, "stop_reason": why})
            if ORDER == "queue-first": nxt(); reply()
            else: reply(); later(0.003, nxt)
    if "--leader" in av:      # the window
        def person():
            while not os.path.exists(H + "/go"): time.sleep(0.02)
            with L: S.update(run="person-1", text="W=6 A=persondone", i=None); ex("queue/changed", entries=[], runningPromptId="person-1", runningText="clean up"); act("person-1"); log("person's turn starts")
            def pend():
                with L:
                    if S["run"] == "person-1": S["run"] = None; chunk("persondone", "person-1"); log("person's turn ends"); ex("session/prompt_complete", promptId="person-1", stopReason="end_turn"); nxt()
            later(6, pend)
        threading.Thread(target=person, daemon=True).start()
    for m, i, k, p in rd():
        if k in ("session/new", "session/load"): out({"id": i, "result": {"sessionId": "G"}})
        elif k == "session/prompt":
            with L: S["pend"].append((i, p["prompt"][0]["text"])); log("prompt", ids(p["prompt"][0]["text"]), "waits" if S["run"] else ""); nxt()
        elif k == "session/cancel":
            log("cancel, running", S["run"])
            with L:
                if S["run"]: end(S["run"], "cancelled")
        elif k == "_x.ai/interject":
            x = p["text"]
            if "LAG" in x:      # sent before the end of the turn, read by Grok just after it
                while S["run"]: time.sleep(0.0005)
                time.sleep(0.004)
            with L:
                if "NOINTER" in x: log("interject refused"); out({"id": i, "error": {"message": "interject failed"}}); continue
                out({"id": i, "result": {"result": {"status": "queued"}}})
                if not S["run"]: log("interject while idle", ids(x)); S["fb"].append(x); nxt()
                elif "MISS" in x: S["buf"].append(x); log("interject buffered, will miss", ids(x))
                else: S["text"] += "\n" + x; later(1.5, rec, x, True) if "SLOWREC" in x else rec(x, True); log("interject read", ids(x))
        elif i is not None and k: out({"id": i, "result": {}})
