"""A scripted agent that speaks the Agent Client Protocol. No model, no cost.
Lines in a prompt that it obeys:  SLEEP n | SAY text | TELL text (says it at once) | MUTE (ends without any text) | DEAF (does not end when its input is closed) | DENY command (asks for permission) | RUN shell command | CRASH | FAIL n text (reports an error n times) | HANG (ignores cancel)
STUB_BUSY=steer (default, a second prompt joins the turn) or queue (it waits)."""
import json, os, subprocess, sys, threading, time, uuid
if os.environ.get("COMMS_SMART"): os.execv(sys.executable, [sys.executable, os.path.join(os.path.dirname(os.path.realpath(__file__)), "random_teams", "smart.py")])      # for tests/random_teams
D = "/tmp/comms-stub"; os.makedirs(D, exist_ok=True)
out = threading.Lock(); S = {"sid": None, "busy": False, "cancel": False, "joined": [], "ids": []}; lock = threading.Lock()


def send(m):
    with out: sys.stdout.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n"); sys.stdout.flush()


def record(kind, text):
    with open(f"{D}/{S['sid']}.jsonl", "a") as f: f.write(json.dumps({"t": time.time(), "pid": os.getpid(), "kind": kind, "text": text}) + "\n")


def say(t): send({"method": "session/update", "params": {"sessionId": S["sid"], "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": t}}}})


def act(t): send({"method": "session/update", "params": {"sessionId": S["sid"], "update": {"sessionUpdate": "tool_call", "kind": "execute", "title": t}}})


def work(text):
    said, todo, hang = [], [text], False
    while todo:
        t = todo.pop(0); record("input", t)
        for line in (t if "RUN" in t else t.replace("¦", "\n")).splitlines():
            line = line.strip(); w = line.split(None, 1); c = w[0] if w else ""; arg = w[1] if len(w) > 1 else ""
            if c == "SLEEP":
                act(line); end = time.time() + float(arg)
                while time.time() < end and (hang or not S["cancel"]): time.sleep(0.02)
            elif c == "HANG": hang = True
            elif c == "MUTE": S["mute"] = True
            elif c == "TELL": say(arg.replace("~", "\n").replace("%%", ""))
            elif c == "DEAF": S["deaf"] = True
            elif c == "DENY": send({"id": "perm", "method": "session/request_permission", "params": {"sessionId": S["sid"], "toolCall": {"kind": "execute", "title": arg, "rawInput": {"command": arg}}, "options": [{"optionId": "y", "kind": "allow_once", "name": "yes"}, {"optionId": "n", "kind": "reject_once", "name": "no"}]}}); time.sleep(0.2)
            elif c == "FAIL":      # FAIL n text: the first n times this line is read, the tool reports an error
                k, why = arg.split(None, 1); f = f"{D}/{S['sid']}.fail"; seen = open(f).read().count(line + "\n") if os.path.exists(f) else 0
                if seen < int(k):
                    open(f, "a").write(line + "\n")
                    with lock: ids, S["ids"] = S["ids"], []; S["busy"] = False
                    for i in ids: send({"id": i, "error": {"code": 429, "message": why}})
                    return
            elif c == "CRASH": os._exit(9)
            elif c == "SAY": said.append(arg.replace("~", "\n").replace("^^", "@@"))
            elif c == "JSAY": said.append(json.loads('"' + arg + '"'))      # text with JSON escapes, as a tool may send it
            elif c == "RUN":
                act(arg); p = subprocess.Popen(arg, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True); got = []
                r = threading.Thread(target=lambda: got.append(p.communicate()[0]), daemon=True); r.start()
                while r.is_alive() and (hang or not S["cancel"]): r.join(0.02)     # like Antigravity and Grok, a cancelled turn leaves the command running
                if got: said.append(got[0].strip())
            if S["cancel"] and not hang: break
        with lock:
            todo += S["joined"]; S["joined"] = []
            if S["cancel"] or not todo:      # one step, so a prompt that arrives now either joined before or starts its own turn after
                stop = S["cancel"]; S["cancel"] = False; ids, S["ids"] = S["ids"], []
                if not stop:
                    a = "" if S.pop("mute", False) else "\n".join(said) or "done"; record("output", a); a and say(a)
                else: record("cancelled", "")
                for i in ids: send({"id": i, "result": {"stopReason": "cancelled" if stop else "end_turn"}})
                S["busy"] = False; return


for raw in sys.stdin:
    m = json.loads(raw); k, i, p = m.get("method"), m.get("id"), m.get("params") or {}
    if k is None: continue      # an answer to a question of ours
    if k == "initialize": time.sleep(float(os.environ.get("STUB_START", "0"))); send({"id": i, "result": {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}})
    elif k == "session/new": S["sid"] = str(uuid.uuid4()); record("new", ""); send({"id": i, "result": {"sessionId": S["sid"]}})
    elif k == "session/load": S["sid"] = p["sessionId"]; record("load", ""); send({"id": i, "result": {}})
    elif k == "session/cancel":
        with lock:
            if S["busy"]: S["cancel"] = True
    elif k == "session/prompt":
        t = p["prompt"][0]["text"]
        with lock:
            S["ids"].append(i); join = S["busy"]
            if join: S["joined"].append(t)
            else: S["busy"] = True
        if not join: threading.Thread(target=work, args=(t,), daemon=True).start()
    elif i is not None: send({"id": i, "error": {"code": -32601, "message": "no such method"}})
while S.get("deaf"): time.sleep(1)
