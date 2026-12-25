"""The stub agent of tests/stub_agent.py with a model behind it that follows the notes. Same protocol."""
import json, os, sys, threading, time, uuid
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from model import Model
D = "/tmp/comms-stub"; os.makedirs(D, exist_ok=True)
out = threading.Lock(); S = {"sid": None, "busy": False, "cancel": False, "joined": [], "ids": []}; lock = threading.Lock(); M = None
BOX = ["/usr/bin/sandbox-exec", "-p", "'(version 1)(allow default)(deny network*)'"] if os.environ.get("COMMS_SMART") == "box" else []
def send(m):
    with out: sys.stdout.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n"); sys.stdout.flush()
def record(kind, text):
    with open(f"{D}/{S['sid']}.jsonl", "a") as f: f.write(json.dumps({"t": time.time(), "pid": os.getpid(), "kind": kind, "text": text}) + "\n")
def up(**u): send({"method": "session/update", "params": {"sessionId": S["sid"], "update": u}})
def act(t): up(sessionUpdate="tool_call", kind="execute", title=t[:200])
def model():
    global M
    os.makedirs(f"{D}/{S['sid']}", exist_ok=True)
    M = Model(os.environ["COMMS_ID"].split(":")[0], os.environ["COMMS_HOME"], f"{D}/{S['sid']}/mem", act=act, cancelled=lambda: S["cancel"]); M.wrap = BOX
def flag(k): return os.path.exists(f"{os.environ['COMMS_HOME']}/{k}-{os.environ['COMMS_ID'].split(':')[0]}")
def work(text):
    todo = [text]; M.turn = []
    try:
        while True:
            while todo: t = todo.pop(0); record("input", t); M.read(t, "in"); ok = M.work()
            with lock:
                todo += S["joined"]; S["joined"] = []
                if S["cancel"] or not todo:
                    stop = S["cancel"]; S["cancel"] = False; ids, S["ids"] = S["ids"], []
                    if not stop and flag("err"):
                        import random; why = random.choice(["the server had an error", "the server had an error", "you hit your usage limit"]); record("error", why); S["busy"] = False
                        for i in ids: send({"id": i, "error": {"code": 500, "message": why}})
                        return
                    if not stop: a = M.final(); record("output", a); up(sessionUpdate="agent_message_chunk", content={"type": "text", "text": a})
                    else:
                        for t in todo: record("input", t); M.read(t, "in")      # it was in the context when the turn was stopped
                        record("cancelled", "")
                    for i in ids: send({"id": i, "result": {"stopReason": "cancelled" if stop else "end_turn"}})
                    S["busy"] = False; return
    except Exception:
        import traceback; record("crash", traceback.format_exc()); os._exit(7)
def main():
    for raw in sys.stdin:
        m = json.loads(raw); k, i, p = m.get("method"), m.get("id"), m.get("params") or {}
        if k is None: continue
        if k == "initialize" and flag("nostart"): sys.stderr.write("no start\n"); sys.stderr.flush(); os._exit(3)
        if k == "initialize": time.sleep(2.5 if flag("slow") else 0); send({"id": i, "result": {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}})
        elif k == "session/new": S["sid"] = str(uuid.uuid4()); record("new", ""); model(); send({"id": i, "result": {"sessionId": S["sid"]}})
        elif k == "session/load": S["sid"] = p["sessionId"]; record("load", ""); model(); send({"id": i, "result": {}})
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
if __name__ == "__main__": main()
