"""Windows a person opened themselves: Claude Code and Antigravity. The hub never answers their permission questions."""
import glob, http.client, json, os, socket, subprocess, threading, time, urllib.error, urllib.request
from .base import Driver, DriverError, claude_dir

H = os.path.expanduser("~")


class Window(Driver):
    """Shared part: a small thread reads the window's own state while the hub has business with it."""
    owned = False
    watches = True
    every = 0.7
    cut = False         # the hub is stopping the running turn

    def open(self):
        self.find()
        self.stop_ev = threading.Event()
        self.busy = self.is_busy()
        if self.busy: self.set_busy()
        self.waiting = []; self.sent_at = 0
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        bad = 0
        while not self.stop_ev.wait(self.every):
            try: b = self.is_busy(); bad = 0
            except DriverError as e:
                bad += 1        # one failed look is not the end of a session: its files may be half written at that moment
                if bad < 4 and self.alive(): continue
                self.busy = False; self.idle_ev.set(); self.emit("exit", expected=False, detail=str(e)); return
            if self.waiting:
                hit = self.seen(self.waiting)
                if hit:
                    self.waiting = [i for i in self.waiting if i not in hit]; self.emit("seen", ids=list(hit)); continue      # `b` is older than this turn
            if b and not self.busy: self.set_busy()
            elif not b and self.busy and not (self.waiting and time.time() - self.sent_at < (3 if self.cut else 15)):
                how = "stopped" if self.cut else "ok"
                if self.cut: self.waiting = []      # what it had not read yet is given out again
                self.set_idle(how, "")

    def alive(self):
        try: os.kill(self.pid or 0, 0) if self.pid else None; return bool(self.pid)
        except OSError: return False

    def track(self, ids):
        self.waiting += list(ids); self.sent_at = time.time()
        if not self.busy: self.set_busy()

    def interrupt(self, wait=10.0):
        self.cut = True
        try: self.halt(); return self.idle_ev.wait(wait)
        finally: self.cut = False       # a turn that did not stop ends like any other

    def halt(self): raise DriverError("this route cannot stop a turn")

    def close(self): self.stop_ev.set() if hasattr(self, "stop_ev") else None


def claude_registry(session=None):
    """Claude Code's own list of running sessions. Only sessions whose process is alive."""
    out = []
    for f in glob.glob(f"{glob.escape(claude_dir())}/sessions/*.json"):
        try:
            d = json.load(open(f)); os.kill(d["pid"], 0)
        except (OSError, ValueError, KeyError): continue
        if session in (None, d.get("sessionId")): out.append(d)
    return out


class ClaudeInbox(Window):
    """Claude Code's documented per-session inbox socket. Text joins the running turn between tool calls, or starts one."""
    can_interrupt = False

    def find(self):
        r = claude_registry(self.session)
        if not r: raise DriverError("this Claude session is not running", gone=True)
        self.reg = r[0]; self.pid = self.reg["pid"]; self.sock = self.reg.get("messagingSocketPath")
        if not self.sock or not os.path.exists(self.sock) or os.stat(self.sock).st_uid != os.getuid():
            raise DriverError("this Claude session has no inbox socket")

    def is_busy(self):
        r = claude_registry(self.session)
        if not r: raise DriverError("the Claude session has ended", gone=True)
        return r[0].get("status") != "idle"

    def _post(self, text, ids, by_human=False):
        s = socket.socket(socket.AF_UNIX); s.settimeout(5)
        try:
            s.connect(self.sock)
            s.sendall((json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n").encode())
            s.shutdown(socket.SHUT_WR)
        except OSError as e: raise DriverError(f"inbox socket: {e}", gone=True)
        finally: s.close()
        self.track(ids)

    turn = _post
    steer = _post


LS = "exa.language_server_pb.LanguageServerService"


class AgyApi:
    """The local address that every Antigravity window publishes for its own helper command."""
    def __init__(self, d): self.port, self.token, self.pid = d["httpPort"], d["csrfToken"], d["pid"]

    def call(self, svc, method, body, wait=6):
        h = {"Content-Type": "application/json", "x-codeium-csrf-token": self.token, "x-antigravity-csrf-token": self.token}
        q = urllib.request.Request(f"http://127.0.0.1:{self.port}/{svc}/{method}", json.dumps(body).encode(), h)
        try:
            with urllib.request.urlopen(q, timeout=wait) as r: return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e: raise DriverError(f"agy {method}: {e.read().decode()[:200]}")
        except (OSError, ValueError, http.client.HTTPException) as e: raise DriverError(f"agy window not reachable: {e!r}", gone=True)

    def live(self) -> dict:
        """Only the process that holds a conversation lists it here. Others would wrongly report it as idle."""
        return self.call(LS, "GetAllCascadeTrajectories", {}).get("trajectorySummaries") or {}


def agy_windows():
    out = []
    for f in glob.glob(f"{H}/.gemini/antigravity-cli/daemon/cli*.json"):
        try:
            d = json.load(open(f)); os.kill(d["pid"], 0)
            if os.stat(f).st_uid == os.getuid(): out.append(AgyApi(d))
        except (OSError, ValueError, KeyError): continue
    return out


class AgyWindow(Window):
    def find(self):
        for w in agy_windows():
            try:
                if self.session in w.live(): self.api, self.pid = w, w.pid; return
            except DriverError: continue
        raise DriverError("this Antigravity conversation is not open in a running window", gone=True)

    def is_busy(self):
        s = self.api.live().get(self.session)
        if s is None: raise DriverError("the conversation is no longer open", gone=True)
        return "IDLE" not in (s.get("status") or "")

    def _post(self, text, ids, by_human=False):
        # The shipped helper command. The text enters as a message, not as the person's own typing.
        env = {**self.child_env(), "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{self.api.port}", "ANTIGRAVITY_CSRF_TOKEN": self.api.token}
        r = subprocess.run([f"{H}/.gemini/antigravity-cli/bin/agentapi", "send-message", self.session, text],
                           env=env, capture_output=True, text=True, timeout=20)
        if r.returncode or '"error"' in r.stdout: raise DriverError("agentapi: " + (r.stdout + r.stderr).strip()[-200:])
        self.track(ids)

    turn = _post
    steer = _post

    def halt(self): self.api.call(LS, "CancelCascadeInvocation", {"cascadeId": self.session, "killBackgroundTasks": False})


class StubWindow(Window):
    """Test double for a window: a folder with a `state` file and an `in` file."""
    every = 0.1
    def find(self):
        self.d = f"/tmp/comms-stub/{self.session}"
        if not os.path.isdir(self.d): raise DriverError("stub window closed", gone=True)
        self.can_interrupt = os.path.exists(self.d + "/can_interrupt")
    def is_busy(self):
        try: return open(self.d + "/state").read().strip() != "idle"
        except OSError: raise DriverError("stub window closed", gone=True)
    def _post(self, text, ids, by_human=False):
        with open(f"/tmp/comms-stub/{self.session}.jsonl", "a") as f: f.write(json.dumps({"t": time.time(), "text": text}) + "\n")
        self.track(ids)
    turn = _post
    steer = _post
    def halt(self): open(self.d + "/state", "w").write("idle")
