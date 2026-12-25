"""Codex through its app-server protocol: a private child process, or the shared daemon that terminal windows use."""
import os, re, subprocess, time, uuid
from pathlib import Path
from .base import DriverError, Rpc, codex_dir

SOCK = os.path.join(codex_dir(), "app-server-control/app-server-control.sock")
SANDBOX = {"read": "read-only", "write": "workspace-write", "full": "danger-full-access"}


def approved(cwd) -> list:
    """Files with saved rules that let commands run outside the sandbox. `codex app-server` has no switch to ignore them, as `codex exec` has."""
    out = []; dirs = [Path(codex_dir()), *(p / ".codex" for p in (Path(cwd), *Path(cwd).parents))]
    for f in dict.fromkeys(f for d in dirs for f in sorted(d.glob("rules/*.rules"))):
        try: s = re.sub(r"(?m)^\s*#.*", "", f.read_text(errors="replace"))
        except OSError: out.append(str(f)); continue
        if len(re.findall(r"\bprefix_rule\s*\(", s)) > len(re.findall(r"""decision\s*=\s*["'](?:prompt|forbidden)["']""", s)): out.append(str(f))
    return out


class Codex(Rpc):
    jsonrpc = False
    reports_seen = True

    def connect(self):
        if self.a["shared"] or not self.owned: self.start_io(ws=SOCK)
        else: self.start_io(["codex", "app-server", "-c", "features.shell_snapshot=false"])      # a snapshot would write our environment, with the agent's key, to a file others can read
        self.call("initialize", {"clientInfo": {"name": "comms", "title": "comms hub", "version": "0.1"},
                                 "capabilities": {"experimentalApi": True}})
        self.note("initialized")
        self.no_turns(); self.items = set()

    def running(self, r):
        """Take over a turn that already runs in the daemon."""
        if ((r.get("thread") or {}).get("status") or {}).get("type") != "active": return
        t = self.call("thread/turns/list", {"threadId": self.session, "limit": 1, "itemsView": "full"}).get("data") or []
        self.tid = t[0]["id"] if t else None
        self.items = {i.get("id") for i in (t[0].get("items") or []) if i.get("type") == "commandExecution"} if t else set()
        self.set_busy()

    def open(self):
        a = self.a
        self.connect()
        p = {"cwd": a["cwd"], "approvalPolicy": "never", "sandbox": SANDBOX[a["access"]], "developerInstructions": self.ctx["protocol"]}
        if a["model"]: p["model"] = a["model"]
        if a["effort"]: p["config"] = {"model_reasoning_effort": a["effort"]}
        if self.session:
            self.running(self.call("thread/resume", {"threadId": self.session, "excludeTurns": True, **p}, 40))
        else:
            self.session = self.call("thread/start", {**p, "serviceName": "comms"}, 40)["thread"]["id"]
            self.call("thread/name/set", {"threadId": self.session, "name": f"comms {a['name']}"})
        self.emit("session", id=self.session)

    def _put(self, text, ids, by_human):
        p = {"threadId": self.session}
        if by_human:
            p["input"] = [{"type": "text", "text": text}]
        else:  # mail from another agent enters as tool output, so Codex never takes it for the person
            p.update(input=[], toolOutput={"name": "agent_mail", "namespace": "comms", "kind": "delegation", "retain": True, "output": text})
        if self.busy and by_human: self.early = getattr(self, "early", set()) | set(ids)
        self.start_turn("turn/start", p, list(ids), lambda r: r["turn"]["id"])

    # turn/start joins a running turn by itself, so there is no gap between "is it busy" and "send".
    turn = _put
    steer = _put

    def interrupt(self, wait=10.0):
        if not self.busy: return True
        mine = set(self.items)
        self.call("turn/interrupt", {"threadId": self.session, "turnId": self.tid or ""}, wait)
        ok = self.idle_ev.wait(3)
        # Codex stops the turn but leaves its shell command running. End exactly the commands of this turn, not older jobs.
        try:
            for t in self.call("thread/backgroundTerminals/list", {"threadId": self.session}, 5).get("data", []):
                if t["itemId"] in mine:
                    self.call("thread/backgroundTerminals/terminate", {"threadId": self.session, "processId": t["processId"]}, 5)
                    self.emit("ended commands", text=t["command"][:200])
        except DriverError as e: self.emit("act", text=f"commands of the stopped turn may still run: {e}")
        return ok

    def on_request(self, i, method, params):
        if not self.owned: return  # a person's session: the person answers
        self.emit("denied", text=f"{method} {str(params.get('command') or params.get('reason') or '')[:300]}")
        if "requestApproval" in method: self.answer(i, {"decision": "decline"})
        else: super().on_request(i, method, params)

    def on_note(self, method, p):
        if p.get("threadId") not in (None, self.session): return
        if method == "turn/started":
            self.items = set(); self.new_turn(p["turn"]["id"])
        elif method in ("item/started", "item/completed"):
            it = p.get("item") or {}; t = it.get("type")
            if t in ("userMessage", "functionCallOutput"):
                blob = str(it.get("output") or it.get("content"))
                hit = [i for i in getattr(self, "sent", []) if f"comms {i}" in blob]
                # Text that joins a running turn is listed at once, but the model reads it only at its next step.
                early = getattr(self, "early", set()); self.listed = [*getattr(self, "listed", []), *[i for i in hit if i in early]]
                hit = [i for i in hit if i not in early]
                if hit: self.emit("seen", ids=hit)
                return
            if method == "item/started" and getattr(self, "listed", None):
                self.emit("seen", ids=self.listed); self.early -= set(self.listed); self.listed = []
            if t == "agentMessage" and method == "item/completed": self.said(it.get("text"))
            elif t == "commandExecution" and method == "item/started": self.items.add(it.get("id")); self.emit("act", text=f"shell {str(it.get('command'))[:300]}")
        elif method == "turn/completed":
            t = p["turn"]; st = {"completed": "ok", "interrupted": "stopped"}.get(t.get("status"), "error"); e = t.get("error") or {}
            self.turn_over(t["id"], st, None if st != "error" else f"{e.get('message') or self.last_text} {e.get('codexErrorInfo') or ''}".strip())


    def close(self):
        if self.a["shared"] and self.busy and self.io and not self.dead:      # the daemon would go on with the turn without us
            try: self.interrupt(5)
            except DriverError as e: self.emit("act", text=f"the turn may still run in the daemon: {e}")
        super().close()


class CodexOutside(Codex):
    """A Codex window a person opened. On the daemon: full control. Outside it: only `codex queue`."""
    owned = False

    def open(self):
        self.on_daemon = False
        try:
            self.connect()
            loaded = self.call("thread/loaded/list", {}).get("data", [])
            self.on_daemon = self.session in loaded
        except DriverError:
            pass
        if self.on_daemon:
            r = self.call("thread/resume", {"threadId": self.session, "excludeTurns": True}, 20)
            th = r.get("thread") or {}
            if th.get("canAcceptDirectInput") is False:
                raise DriverError("this Codex thread is a sub-agent and takes no direct messages; address its parent")
            self.running(r)
        else:
            self.can_steer = self.can_interrupt = self.reports_seen = False
            if self.io: self.io.on_exit = lambda *a: None; self.io.close()      # not needed here; closing it is not a crash

    def turn(self, text, ids, by_human=False):
        if self.on_daemon: return self._put(text, ids, by_human)
        r = subprocess.run(["codex", "queue", "--thread", self.session, "--message", text], capture_output=True, text=True, timeout=30)
        if r.returncode: raise DriverError("codex queue: " + r.stderr.strip()[-300:])
        # That window picks the message up by itself, at most about ten seconds after its turn ends.
        self.queued = time.time()

    def close(self):
        if not self.on_daemon: return
        if self.on_daemon:
            try: self.call("thread/unsubscribe", {"threadId": self.session}, 3)
            except DriverError: pass
        Rpc.close(self)
