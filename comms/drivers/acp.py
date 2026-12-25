"""Tools driven through the Agent Client Protocol on stdin/stdout: Antigravity, Grok and the test stub."""
import json, os, sys, threading, time
from .. import paths
from .base import DriverError, Rpc


class Acp(Rpc):
    """Common part. Subclasses say how to start, steer and set the model."""
    ext = {}
    def argv(self): raise NotImplementedError
    def after_open(self, r): ...

    def open(self):
        self.outstanding = 0; self.buf = []
        self.start_io(self.argv())
        self.call("initialize", {"protocolVersion": 1, "clientInfo": {"name": "comms", "version": "0.1"},
                                 "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, 40)
        p = {"cwd": self.a["cwd"], "mcpServers": []}
        self.replaying = True
        if self.session:
            r = self.call("session/load", {"sessionId": self.session, **p, "_meta": {"noReplay": True, **self.ext}}, 60)
        else:
            r = self.call("session/new", {**p, "_meta": self.ext} if self.ext else p, 60); self.session = r["sessionId"]
        self.replaying = False
        self.buf = []; self.last_text = ""
        self.after_open(r)
        self.emit("session", id=self.session)

    def _prompt(self, text, ids, **meta):
        with self.tl:
            self.outstanding += 1
            if not self.busy:
                t = "".join(self.buf).strip(); self.buf = []; self.last_text = ""
                if t: self.emit("act", text="said outside a turn: " + t[:300])      # it belongs to nobody's answer
                self.set_busy()
        p = {"sessionId": self.session, "prompt": [{"type": "text", "text": text}]}
        if meta: p["_meta"] = meta
        try: self.fire("session/prompt", p, self._ended)
        except DriverError:
            with self.tl:
                self.outstanding -= 1
                if not self.outstanding: self.busy = False; self.idle_ev.set()
            raise

    def _ended(self, m):
        with self.tl: self._ended_(m)

    def _ended_(self, m):
        self.outstanding -= 1
        self._flush()
        r = m.get("result") or {}
        err = m.get("error")
        self.status = "error" if err else "stopped" if r.get("stopReason") == "cancelled" else "ok"
        if err: self.last_text = f"{err.get('message')} {self.last_text}".strip()
        if self.outstanding > 0: self.emit("part")
        else:
            self.outstanding = 0; self.set_idle(self.status)

    def turn(self, text, ids, by_human=False): self._prompt(text, ids)
    def steer(self, text, ids, by_human=False): self._prompt(text, ids)

    def interrupt(self, wait=10.0):
        if not self.busy: return True
        self.note("session/cancel", {"sessionId": self.session})
        return self.idle_ev.wait(wait)

    def _flush(self):
        t = "".join(self.buf).strip(); self.buf = []
        if t: self.said(t)

    def on_note(self, method, p):
        if method.lstrip("_") == "session/update" and p.get("sessionId") == self.session and not self.replaying:
            u = p["update"]; k = u.get("sessionUpdate")
            if k == "agent_message_chunk":
                self.buf.append((u.get("content") or {}).get("text") or "")
            elif k == "tool_call":
                self._flush(); self.emit("act", text=f"{u.get('kind') or 'tool'} {u.get('title') or ''}"[:300])
        else: self.other(method, p)

    def other(self, method, p): ...

    def on_request(self, i, method, p):
        if not self.owned: return
        if method != "session/request_permission":
            return super().on_request(i, method, p)
        c = p.get("toolCall") or {}
        ok = self.allow(c)
        want = ("allow_once",) if ok else ("reject_once", "reject_always")
        o = next((x for k in want for x in p.get("options", []) if x.get("kind") == k), None)
        self.answer(i, {"outcome": {"outcome": "selected", "optionId": o["optionId"]} if o else {"outcome": "cancelled"}})
        if not ok: self.emit("denied", text=f"{c.get('kind')} {c.get('title')}"[:300])

    def allow(self, call):
        """The answer to a permission question of an agent the hub started. It follows the access level only."""
        acc, kind = self.a["access"], call.get("kind")
        if acc == "full": return True
        raw = call.get("rawInput") or {}
        if not isinstance(raw, dict): return False      # unreadable: a request to leave the sandbox could be in it
        if raw.get("BypassSandbox"): return False       # Antigravity asks this way to leave its sandbox. The comms command works inside it
        cmd = str(raw.get("command") or raw.get("CommandLine") or raw.get("cmd") or call.get("title") or "").strip().strip("`\"")
        # Only one plain comms call. Any shell sign anywhere in it, also inside quotes, means no.
        if kind == "execute" and cmd.startswith(self.ctx["cli_path"] + " ") and not any(x in cmd for x in ";|&<>$`\n()"): return True
        if kind in ("read", "search", "think", "fetch"): return True
        if acc == "write" and kind in ("edit", "move", "delete"):
            root = os.path.realpath(self.a["cwd"]) + os.sep
            try: locs = [x["path"] for x in [*(call.get("locations") or []), *(c for c in call.get("content") or [] if c.get("type") == "diff")]]
            except (AttributeError, KeyError, TypeError): return False
            return bool(locs) and all(isinstance(l, str) and os.path.isabs(l) and os.path.realpath(l).startswith(root) for l in locs)      # every file it names, not only one
        return acc == "write" and kind == "execute" and self.sandboxed


class Agy(Acp):
    """Antigravity. A second prompt during a turn joins that turn."""
    sandboxed = True
    base = os.path.expanduser("~/.gemini/antigravity-cli")

    def argv(self):
        if self.a["access"] == "full": return ["agy", "acp", "--dangerously-skip-permissions"]
        return ["agy", "acp", "--sandbox", "--cli_dir_name", os.path.relpath(self.settings(), self.base)]

    def settings(self):
        """A settings folder of its own for this agent. The person's file may allow commands without a question, and agy runs those outside
        its sandbox too. Here every command comes to `allow`. `write` also opens the agent's own folder to its shell, which agy keeps
        read-only over this protocol, and lets it read the comms command, so that this runs inside the sandbox."""
        d = paths.make_private(paths.make_private(self.ctx["home"] / "agy") / self.a["name"])
        try: s = json.load(open(self.base + "/settings.json"))
        except (OSError, ValueError): s = {}
        if not isinstance(s, dict): s = {}
        p = s.get("permissions") if isinstance(s.get("permissions"), dict) else {}
        s |= {"toolPermission": "request-review", "enableTerminalSandbox": True}
        # A folder name with a sign that could be read as a pattern gets no rule: its shell stays read-only.
        rules = [("write_file", self.a["cwd"]), *(("read_file", str(x)) for x in (paths.CLI.parent, paths.PROJECT / "comms", self.ctx["home"] / "res"))]
        s["permissions"] = {"allow": [f"{k}({x})" for k, x in rules if not set(x) & set("*?[]{}()\\\n")] if self.a["access"] == "write" else [],
                            "ask": [*(p.get("ask") or []), "command(*)"], "deny": p.get("deny") or []}
        for f in sorted(d.glob("log/*.log"))[:-5]: f.unlink(missing_ok=True)
        t = d / "settings.tmp"; t.write_text(json.dumps(s)); t.replace(d / "settings.json")
        self.own, self.since = d, time.time()
        return d

    def open(self):
        self.ext = {"antigravity": {"systemPrompt": {"append": self.ctx["protocol"]}}}
        super().open()
        # agy writes its log beside the settings it uses. No new log there: it did not take them, and the person's rules would count.
        if self.a["access"] != "full" and not any(f.stat().st_mtime >= self.since - 2 for f in (self.own / "log").glob("*.log")):
            raise DriverError("agy did not use the settings that keep this agent in its sandbox; this version may have changed. Not started")

    refused = None      # what the hub refused, as long as nothing came after it
    again = 0

    def turn(self, text, ids, by_human=False): self.again = 0; self.refused = None; super().turn(text, ids, by_human)

    def on_request(self, i, method, p):
        super().on_request(i, method, p)
        c = p.get("toolCall") or {}
        self.refused = None if method != "session/request_permission" or self.allow(c) else str(c.get("title") or c.get("kind"))[:200]

    def on_note(self, method, p):
        u = p.get("update") or {}
        if u.get("sessionUpdate") == "tool_call":       # steps planned together with the refused one come as failed: they never ran
            self.refused = f"{self.refused}. These did not run either: {str(u.get('title'))[:200]}"[:900] if self.refused and u.get("status") == "failed" else None
        super().on_note(method, p)

    def said(self, text): self.refused = None; super().said(text)

    def set_idle(self, status="ok", text=None, late=()):
        """agy ends its turn without a word when something was refused. Tell it what happened, so that it does the rest and answers."""
        what, self.refused = self.refused, None
        if what and status == "ok" and self.again < 5 and not self.dead:
            self.again += 1
            try: return self._prompt(f"[comms] This step was refused: {what}\nYour access here is `{self.a['access']}`, and nobody can approve more. Go on with the rest of the work without the refused step. Then answer, and say what you could not do.", [])
            except DriverError: pass
        super().set_idle(status, text, late)

    def after_open(self, r):
        sid = self.session
        if self.a["model"]:
            self.call("session/set_config_option", {"sessionId": sid, "configId": "model", "value": self.a["model"]})
        if self.a["effort"]:
            try: self.call("session/set_config_option", {"sessionId": sid, "configId": "thought_level", "value": self.a["effort"]})
            except DriverError as e: self.emit("act", text=f"effort not set: {e}")


class Grok(Acp):
    """Grok. A second prompt waits its turn, so joining a turn uses Grok's own `interject` call."""
    sandboxed = True

    def argv(self):
        a = self.a
        return ["grok", "agent", "--no-leader", "--always-approve", *(["-m", a["model"]] if a["model"] else []),
                *(["--reasoning-effort", a["effort"]] if a["effort"] else []), "stdio"]

    def child_env(self):
        e = super().child_env()
        # The operating system enforces these limits; --always-approve only means that nobody is asked.
        e["GROK_SANDBOX"] = {"read": "read-only", "write": "workspace", "full": "off"}[self.a["access"]]
        return e

    def open(self):
        self.ext = {"rules": self.ctx["protocol"], "yoloMode": True}
        super().open()

    inter = ()          # messages that were sent into the running turn
    fall = {}           # Grok's id of a turn of its own -> the late messages it answers
    alone = False       # late messages now run as turns of their own, which have no reply
    over = None         # the last of them that ended
    held = None         # the end of a turn that still waits for the word on its late messages

    def steer(self, text, ids, by_human=False):
        with self.tl:
            if self.busy: self.inter = [*self.inter, *ids]
        if not set(ids) & set(self.inter): return self.turn(text, ids)
        try: self.call("_x.ai/interject", {"sessionId": self.session, "text": text, "interjectionId": ids[0]}, 15)
        except DriverError:
            with self.tl:
                self.inter = [i for i in self.inter if i not in ids]
                if self.alone and not self.inter: self.set_idle("ok", "")      # nothing else is on its way
            raise

    def joined(self, i):
        """Grok marks what the running turn took in. A message that came too late is in the record as an ordinary prompt, without the mark."""
        for f in self.transcript():
            try:
                with open(f, errors="replace") as fh:
                    if any(f"comms {i}" in l and '"interjection":true' in l.replace(" ", "") for l in fh): return True
            except OSError: pass
        return False

    def set_idle(self, status="ok", text=None, late=(), mine=()):
        """`mine`: the late messages whose own turn ends now."""
        text, self.last_text = self.last_text if text is None else text, ""
        self.inter = [i for i in self.inter if i not in mine]
        open_ = status == "ok" and not self.fall and [i for i in self.inter if not self.joined(i)]
        if not open_: return self.settle(status, text)
        # Grok writes its record up to a second or two later. Wait beside the reader, for the mark or for the report of a turn of their own.
        me = self.held = (status, text)
        def wait():
            for _ in range(60):
                time.sleep(0.05)
                if self.held is not me or self.dead or all(self.joined(i) for i in open_): break
            with self.tl:
                if self.held is me and not self.dead: self.settle(*me)
        threading.Thread(target=wait, daemon=True).start()

    def settle(self, status, text):
        self.held = None
        late = [i for i in self.inter if not self.joined(i)] if status == "ok" else []
        self.inter, self.alone = late, bool(late)
        super().set_idle(status, text, late)
        if late:
            mark = self.mark = object(); self.touched = time.time()
            def give_up():      # no sign of that turn: let the hub sort it out instead of waiting for ever
                while self.alone and self.mark is mark and not self.dead:
                    if time.time() - self.touched > 90:
                        with self.tl: self.inter = []; self._flush(); self.set_idle("ok")
                        return
                    time.sleep(1)
            threading.Thread(target=give_up, daemon=True).start()

    def on_note(self, method, p):
        self.touched = time.time(); super().on_note(method, p)

    def other(self, method, p):
        m = method.lstrip("_"); q = (p.get("params") if "params" in p and "method" in p else p) or {}; u = q.get("update") or {}
        if m == "x.ai/queue/changed" and str(q.get("runningPromptId") or "").startswith("interject-fallback"):
            self.fall = {**self.fall, q["runningPromptId"]: [i for i in self.inter if f"comms {i}" in str(q.get("runningText"))]}
            with self.tl:
                if self.held: self.settle(*self.held)
        done = m == "x.ai/session_notification" and u.get("sessionUpdate") == "turn_completed"      # the only sign of the end of a turn that nobody asked for
        if (done or m == "x.ai/session/prompt_complete") and q.get("sessionId") == self.session and self.busy and not self.outstanding:
            pid = str((u.get("prompt_id") if done else q.get("promptId")) or "interject"); why = u.get("stop_reason") if done else q.get("stopReason")
            if pid.startswith("interject") and self.owned and (self.alone or self.held) and pid != self.over:
                with self.tl:
                    if self.held: self.settle(*self.held)
                    self.over = pid if "-" in pid else None; mine = self.fall.get(pid) or self.inter[:1]; self.fall = {k: v for k, v in self.fall.items() if k != pid}; self._flush(); self.set_idle("stopped" if why == "cancelled" else "ok", mine=mine)
            elif not self.owned and not done: self._flush(); self.set_idle("stopped" if why == "cancelled" else "ok")


class GrokOutside(Grok):
    """A Grok window that was opened in leader mode (`use_leader = true` in Grok's settings, or `grok --leader`). Another Grok window has no outside door."""
    owned = False

    def child_env(self): return Rpc.child_env(self)     # the window has its own sandbox setting

    def argv(self):
        extra = json.loads(self.a["extra"] or "{}")
        return ["grok", "agent", "--leader", "--leader-socket", extra.get("leader", os.path.expanduser("~/.grok/leader.sock")), "stdio"]

    def open(self):
        extra = json.loads(self.a["extra"] or "{}")
        sock = extra.get("leader", os.path.expanduser("~/.grok/leader.sock"))
        import socket
        s = socket.socket(socket.AF_UNIX)
        try: s.connect(sock)  # test first: the grok command would start a new leader that nobody uses
        except OSError: raise DriverError("no Grok leader is running; only windows opened in leader mode can be reached (`use_leader = true` under [cli] in ~/.grok/config.toml, or `grok --leader`)", gone=True)
        finally: s.close()
        if not self.a["cwd"]:
            try: self.a["cwd"] = next(d["cwd"] for d in json.load(open(os.path.expanduser("~/.grok/active_sessions.json"))) if d.get("session_id") == self.session)
            except (OSError, StopIteration, KeyError, ValueError): raise DriverError("this Grok session is not open in a running window", gone=True)
        Acp.open(self)

    running = None      # Grok's id of the turn that runs now, whoever started it

    def after_open(self, r):
        self.running = (r.get("_meta") or {}).get("x.ai/runningPromptId")
        if self.running: self.set_busy()

    def other(self, method, p):
        m = method.lstrip("_"); q = (p.get("params") if "params" in p and "method" in p else p) or {}
        if m == "x.ai/queue/changed" and q.get("sessionId") == self.session:
            self.running = q.get("runningPromptId")
            if self.running and not self.busy: self.set_busy()
        if m == "x.ai/session/prompt_complete" and q.get("promptId") == self.running: self.running = None
        super().other(method, p)

    def set_idle(self, *a, **k):
        super().set_idle(*a, **k)
        if self.running and not self.busy: self.set_busy()      # the person's next turn began before ours was reported as over


class Stub(Acp):
    """A scripted agent for tests. It costs nothing."""
    sandboxed = True
    def argv(self): return [sys.executable, str(self.ctx["project"] / "tests" / "stub_agent.py")]
    def open(self):
        self.ext = {}
        super().open()
