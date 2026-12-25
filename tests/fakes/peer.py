"""Stand-ins for Codex, Muse and Grok (no model). They behave as the real tools did when we looked in December 2026. Used by races.py."""
import json, os, sys, threading, time, uuid
tool, av = sys.argv[1], sys.argv[2:]; H = os.environ["HOME"]; assert "/vdrv-" in H
L = threading.RLock()
def log(*x):
    with open(f"{H}/{tool}.log", "a") as f: f.write(f"{time.time()%1000:.4f} {os.getpid()} " + " ".join(map(str, x)) + "\n")
def out(m):
    with L: sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
def get(t, k, d):
    r = [l.split(None, 1)[1] for l in map(str.strip, t.splitlines()) if l.startswith(k + " ")]; return r[-1] if r else d
log("argv", " ".join(a[:40] for a in av))
if tool == "codex" and av[:1] == ["queue"]:
    log("queued text", av[-1][:30]); time.sleep(45); sys.exit(0)
if tool == "codex":      # natural order: one lock, turns end on their own clock, turn/start joins if a turn is active when it is READ
    S = {"t": None, "say": []}; sid = str(uuid.uuid4())
    def end(t):
        with L:
            if S["t"] != t: return
            text = " + ".join(S["say"]); S["t"] = None
            out({"method": "item/completed", "params": {"threadId": sid, "item": {"type": "agentMessage", "text": text}}})
            out({"method": "turn/completed", "params": {"threadId": sid, "turn": {"id": t, "status": "completed"}}})
    for raw in sys.stdin:
        m = json.loads(raw); k, i, p = m.get("method"), m.get("id"), m.get("params") or {}
        if k == "thread/start": out({"id": i, "result": {"thread": {"id": sid}}})
        elif k == "thread/resume": sid = p["threadId"]; out({"id": i, "result": {}})
        elif k == "turn/start":
            x = (p.get("toolOutput") or {}).get("output") or p["input"][0]["text"]
            with L:
                if S["t"]: S["say"].append(get(x, "SAY", "?")); out({"id": i, "result": {"turn": {"id": S["t"]}}}); log("JOINED", get(x, "SAY", "?"))
                else:
                    t = S["t"] = uuid.uuid4().hex[:6]; S["say"] = [get(x, "SAY", "?")]; out({"id": i, "result": {"turn": {"id": t}}}); log("NEW TURN", get(x, "SAY", "?"))
                    out({"method": "turn/started", "params": {"threadId": sid, "turn": {"id": t}}})
                    threading.Timer(float(get(x, "SLEEP", "0.2")), end, (t,)).start()
                out({"method": "item/completed", "params": {"threadId": sid, "item": {"type": "functionCallOutput" if p.get("toolOutput") else "userMessage", "output": x}}})
        elif i is not None: out({"id": i, "result": {}})
if tool == "claude":
    sid = av[av.index("--session-id") + 1] if "--session-id" in av else av[av.index("--resume") + 1]; tr = f"{H}/.claude/projects/x/{sid}.jsonl"
    if "--resume" in av and not os.path.exists(tr): print(f"No conversation found with session ID: {sid}", file=sys.stderr); sys.exit(1)
    if "--session-id" in av and os.path.exists(tr): print(f"Error: Session ID {sid} is already in use.", file=sys.stderr); sys.exit(1)
    for raw in sys.stdin:
        m = json.loads(raw)
        if m.get("type") != "user": continue
        os.makedirs(os.path.dirname(tr), exist_ok=True); open(tr, "a").write(raw)
        for o in ({"type": "system", "subtype": "session_state_changed", "state": "running"}, {**m, "isReplay": True}, {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}},
                  {"type": "result", "result": "ok"}, {"type": "system", "subtype": "session_state_changed", "state": "idle"}): out(o)
if tool == "muse":
    if "-c" in av: print("error: unknown setting", file=sys.stderr); sys.exit(2)
    for raw in sys.stdin:
        m = json.loads(raw); i, k = m.get("id"), m.get("method")
        if k == "turn/start":
            t = str(uuid.uuid4()); log("turn/start"); out({"id": i, "result": {"turnId": t, "disposition": "started"}}); out({"method": "turn/started", "params": {"turnId": t}})
            def fin(t=t): out({"method": "item/completed", "params": {"item": {"kind": "agentMessage", "text": "muse ok"}}}); out({"method": "turn/completed", "params": {"turnId": t, "terminal": "completed"}})
            threading.Timer(1, fin).start()
        elif i is not None: out({"id": i, "result": {}})
    log("stdin closed")
if tool == "agy":
    cli = open(H + "/cli").read(); cmds = json.load(open(H + "/cmds")); P = None; n = 0
    def ask(n): out({"id": 900 + n, "method": "session/request_permission", "params": {"sessionId": "s1", "toolCall": {"kind": "execute", "title": "run", "rawInput": {"command": cmds[n].replace("CLI", cli)}},
        "options": [{"kind": "allow_once", "optionId": "YES"}, {"kind": "reject_once", "optionId": "no"}]}})
    for raw in sys.stdin:
        m = json.loads(raw); i, k = m.get("id"), m.get("method")
        if k == "session/new": out({"id": i, "result": {"sessionId": "s1"}})
        elif k == "session/prompt": P = i; ask(0)
        elif k is None and i is not None and i >= 900:
            n = i - 900; log(m["result"]["outcome"].get("optionId"), "<-", repr(cmds[n]))
            if n + 1 < len(cmds): ask(n + 1)
            else: out({"id": P, "result": {"stopReason": "end_turn"}})
        elif i is not None: out({"id": i, "result": {}})
if tool == "grok":
    S = {"p": None, "text": ""}
    ch = lambda t: out({"method": "session/update", "params": {"sessionId": "G", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": t}}}})
    def endp(i):
        with L:
            if S["p"] == i: S["p"] = None; ch(S["text"]); out({"id": i, "result": {"stopReason": "end_turn"}})
    for raw in sys.stdin:
        m = json.loads(raw); i, k, p = m.get("id"), m.get("method"), m.get("params") or {}
        if k == "session/new": out({"id": i, "result": {"sessionId": "G"}})
        elif k == "session/prompt":
            x = p["prompt"][0]["text"]; S["p"] = i; S["text"] = get(x, "SAY", "?"); log("PROMPT", S["text"]); threading.Timer(float(get(x, "SLEEP", "0.2")), endp, (i,)).start()
        elif k == "_x.ai/interject":
            time.sleep(float(os.environ.get("LAG", "0")))
            with L:
                x = get(p["text"], "SAY", "?")
                if S["p"]:
                    S["text"] += " + " + x; log("JOINED", x); d = os.path.expanduser("~/.grok/sessions/x/G"); os.makedirs(d, exist_ok=True)
                    open(d + "/updates.jsonl", "a").write(json.dumps({"text": p["text"], "_meta": {"interjection": True}}) + "\n")      # real Grok marks what joined
                else: log("IDLE: runs as its own turn", x); threading.Timer(0.3, lambda: (ch(x), out({"method": "_x.ai/session/prompt_complete", "params": {"sessionId": "G", "stopReason": "end_turn"}}))).start()
            out({"id": i, "result": {}})
        elif i is not None: out({"id": i, "result": {}})
