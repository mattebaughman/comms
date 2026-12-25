"""Muse Code through its session protocol: `muse serve` for our own agents, `muse attach` for open windows."""
import os, threading, time, uuid
from .base import DriverError, Rpc


# Muse runs extra "reminder" agents after each answer. They hold the turn open for up to half a minute, cost model calls,
# and once pulled the model back to work that had just been stopped. Agents of the hub run without them; settings are untouched.
EXTRA = ["-c", 'run.reminder_roster={"agents":[]}']


def uuid7():
    n = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    n = n & ~(0xF << 76) | (0x7 << 76)
    return str(uuid.UUID(int=n & ~(0x3 << 62) | (0x2 << 62)))


class Muse(Rpc):
    reports_seen = True

    def child_env(self):
        return {**super().child_env(), "MUSE_NO_AUTO_UPDATE": "1"}

    def hello(self):
        self.call("initialize", {"clientInfo": {"name": "comms_hub", "version": "0.1"},
                                 "capabilities": {"experimentalApi": False, "userInputDialogs": False}})
        self.note("initialized")
        self.no_turns(); self.cmd = {}; self.got = set(); self.runs = None

    def open(self):
        a = self.a
        argv = ["muse", "serve", "--disable-request-user-input", *EXTRA]
        if a["model"]: argv += ["--model", a["model"]]
        if a["access"] == "read": argv += ["--disable-write"]
        if a["access"] == "full": argv += ["--disable-sandbox"]
        try: self.start_io(argv); self.hello()
        except DriverError:     # another Muse version may not know the setting
            if not EXTRA: raise
            if self.io: self.io.on_exit = lambda *a: None; self.io.close(1)       # its end is not the end of this agent
            self.dead = None; self.waiting = {}; self.start_io([x for x in argv if x not in EXTRA]); self.hello()
        cfg = {"config": {"developerPrompt": self.ctx["protocol"]}}
        # Shell commands run in Muse's own sandbox unless access is "full", so nothing waits for an approval.
        mode = "denyUnmatched" if a["access"] == "read" else "allowAll"
        if self.session:
            self.call("session/resume", {"commandId": uuid7(), "sessionId": self.session, "excludeItems": True, **cfg}, 40)
            self.call("session/setApprovalMode", {"commandId": uuid7(), "sessionId": self.session, "mode": mode})
        else:
            self.session = uuid7()
            self.call("session/start", {"commandId": uuid7(), "sessionId": self.session, "workspaceRoot": a["cwd"], "approvalMode": mode, **cfg}, 40)
        self.emit("session", id=self.session)

    def _put(self, text, ids, if_busy):
        p = {"commandId": uuid7(), "sessionId": self.session, "input": [{"type": "text", "text": text}], "ifBusy": if_busy}
        if self.a["effort"]: p["reasoningEffort"] = self.a["effort"]
        self.got -= set(ids); self.cmd.update({i: p["commandId"] for i in ids})
        return self.start_turn("turn/start", p, list(ids), lambda r: r.get("turnId")).get("disposition")

    def begun(self, ids): return self.busy and set(ids) <= self.got

    def _turn_over(self, tid, st, text):
        # "steered" is only an intention: text that comes while the last answer is being written gets a turn of its own afterwards.
        # Only a userMessage item shows that the model read it.
        if not self.flying and st == "ok": self.of.update({i: self.cmd[i] for i in self.sent if i not in self.got and self.of.get(i) == tid})
        super()._turn_over(tid, st, text)

    def turn(self, text, ids, by_human=False): return self._put(text, ids, "queue")
    def steer(self, text, ids, by_human=False): return self._put(text, ids, "steer")

    def interrupt(self, wait=10.0):
        if not self.busy: return True
        # Text that waits to join would run as a turn of its own right after the stop, before anything urgent. Take it back; the hub sends it again.
        for i in [i for i in self.sent if i not in self.got and i in self.cmd]:
            try: self.call("turn/unqueue", {"commandId": uuid7(), "sessionId": self.session, "turnId": self.cmd[i]}, 3)
            except DriverError: pass       # it has started already
        t = self.runs or self.tid      # what runs may be a turn that Muse started itself, while ours still waits behind it
        if t: self.call("turn/interrupt", {"commandId": uuid7(), "sessionId": self.session, "turnId": t}, wait)
        return self.idle_ev.wait(wait)

    def on_request(self, i, method, params):
        if not self.owned: return
        self.answer(i, {})
        if method == "approval/request":
            self.emit("denied", text=str(params)[:300])
            no = next((c for c in params.get("availableChoices", []) if "rej" in str(c).lower() or "den" in str(c).lower()), None)
            if no and params.get("currentRequirementId"):
                self.fire("approval/decide", {"commandId": uuid7(), "sessionId": self.session, "approvalId": params.get("approvalId"),
                                              "requirementId": params["currentRequirementId"], "choiceId": no.get("id") or no.get("choiceId")}, lambda m: None)

    def on_note(self, method, p):
        if p.get("sessionId") not in (None, self.session): return
        if method == "turn/started":
            self.runs = p.get("turnId"); self.new_turn(self.runs)
            hit = [i for i in self.sent if self.cmd.get(i) == self.tid]
            if hit: self.got |= set(hit); self.emit("seen", ids=hit)
        elif method == "item/started" and (p.get("item") or {}).get("kind") == "toolCall":
            it = p["item"]; self.emit("act", text=f"{it.get('toolName') or it.get('title') or 'tool'} {str(it.get('args') or it.get('rawArgs') or it.get('command') or it.get('input') or '')[:300]}")
        elif method == "item/completed":
            it = p.get("item") or {}
            if it.get("kind") == "agentMessage": self.said(it.get("text") or "")
            elif it.get("kind") == "userMessage":
                hit = [i for i in self.sent if f"comms {i}" in str(it)]
                if hit: self.got |= set(hit); self.emit("seen", ids=hit)
            elif it.get("kind") not in (None, "toolCall", "reasoning"): self.emit("act", text=f"{it['kind']} {str(it.get('command') or it.get('title') or it.get('toolName') or '')[:300]}")
        elif method in ("turn/completed", "turn/unqueued"):
            if p.get("turnId") == self.runs: self.runs = None
            if p.get("turnId") == self.tid or method == "turn/completed":
                st = "stopped" if method == "turn/unqueued" else {"completed": "ok", "cancelled": "stopped"}.get(p.get("terminal"), "error")
                self.turn_over(p.get("turnId"), st, None if st != "error" else f"{p.get('error') or p.get('reason') or ''} {self.last_text}".strip())


class MuseOutside(Muse):
    """A Muse window a person opened. `muse attach` joins it as a second client. Its reminder agents run after every answer and hold the
    turn open. So the window counts as free when Muse says that the real work is done, and mail then joins what is left of the turn."""
    owned = False
    soft = newer = False

    def on_note(self, method, p):
        if p.get("sessionId") not in (None, self.session): return
        if method == "turn/foregroundCompleted": self.newer = False
        elif method == "turn/modelAttemptStarted": self.newer = True      # the model went on after all
        if method == "turn/foregroundCompleted":
            # Often the turn ends a moment later by itself. Only if it does not, the reminder agents are holding it.
            t = threading.Timer(1.5, self._free, (self.tid,)); t.daemon = True; t.start()
            return
        kind = (p.get("item") or {}).get("kind")
        if method in ("turn/started", "turn/completed", "turn/unqueued"): self.soft = False
        elif self.soft and not self.busy and method == "item/started" and kind in ("agentMessage", "toolCall", "reasoning"): self.soft = False; self.set_busy()
        super().on_note(method, p)

    def _free(self, tid):
        if self.busy and self.tid == tid and not self.newer: self.soft = True; self.set_idle("ok")

    def turn(self, text, ids, by_human=False): return self._put(text, ids, "steer" if self.soft else "queue")

    def open(self):
        self.start_io(["muse", "attach", "--stdio", self.session]); self.hello()
        r = self.call("session/resume", {"commandId": uuid7(), "sessionId": self.session, "excludeItems": True}, 20)
        self.tid = (r.get("session") or {}).get("activeTurnId")
        if self.tid: self.runs = self.tid; self.set_busy()
