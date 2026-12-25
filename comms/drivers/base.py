"""What every driver has in common, and the two JSON-RPC transports."""
import base64, collections, glob, json, os, signal, socket, struct, subprocess, threading, time

STRIP = ("CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_PLUGIN", "CODEX_COMPANION", "AI_AGENT",
         "CODEX_THREAD_ID", "MUSE_SESSION_ID", "GROK_SESSION_ID", "ANTIGRAVITY_", "COMMS_ID")


class DriverError(Exception):
    """The tool refused or is not reachable. `gone` means the session is not running."""
    def __init__(self, text, gone=False):
        super().__init__(text)
        self.gone = gone


class Driver:
    """The hub calls open, turn, steer, interrupt and close. The driver reports with emit(event, **data):
    busy, seen(ids), say(text), act(text), idle(status, text), exit(detail), session(id), denied(text)."""
    can_steer = True
    can_interrupt = True
    owned = True
    reports_seen = False    # True: the tool itself tells when the model has the message, so its files are only read as a last check
    watches = False         # True: the driver itself looks into the window's record for messages not seen yet
    helpers = None          # processes the tool itself started before the first turn, such as an MCP server
    stop_by = None          # what Claude is told about a stop: "system" (work only paused) or None (the person wants it gone)

    def __init__(self, agent, emit, ctx):
        self.a, self.emit, self.ctx = agent, emit, ctx
        self.session = agent["session"]
        self.busy = False
        self.pid = None
        self.idle_ev = threading.Event(); self.idle_ev.set()
        self.last_text = ""
        self.tl = threading.RLock()     # handing over a message and noticing the end of a turn happen on two threads; never both at once

    # -- the hub's calls
    def open(self): ...
    def turn(self, text, ids, by_human=False): raise NotImplementedError
    def steer(self, text, ids, by_human=False): raise DriverError("this route cannot join a running turn")
    def interrupt(self, wait=10.0) -> bool: raise DriverError("this route cannot stop a turn")
    def close(self): ...

    # -- helpers for drivers
    def set_busy(self):
        self.busy = True; self.idle_ev.clear(); self.emit("busy")

    def set_idle(self, status="ok", text=None, late=()):
        """The turn is over. `late`: messages that came too late for it; the tool answers them in a turn of their own, which starts now."""
        text, self.last_text = self.last_text if text is None else text, ""
        if late:
            self.emit("idle", status=status, text=text, late=list(late)); self.emit("busy", ids=list(late)); return
        self.busy = False; self.idle_ev.set()
        self.emit("idle", status=status, text=text)

    def said(self, text):
        if text and text.strip():
            self.last_text = text
            self.emit("say", text=text)

    def child_env(self):
        e = {k: v for k, v in os.environ.items() if not k.startswith(STRIP)}
        e["COMMS_ID"] = f"{self.a['name']}:{self.a['nonce']}"
        e["COMMS_HOME"] = str(self.ctx["home"])
        return e

    # -- proof that a message reached the model: its id is in the tool's own transcript
    def transcript(self) -> list:
        return transcripts(self.a["tool"], self.session)

    def seen(self, ids) -> set:
        return seen_in(self.a["tool"], self.transcript(), ids)


def claude_dir(): return os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
def codex_dir(): return os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")


def transcripts(tool, sid) -> list:
    if not sid:
        return []
    h = os.path.expanduser("~")
    pat = {"claude": f"{glob.escape(claude_dir())}/projects/*/{sid}.jsonl",
           "codex": f"{glob.escape(codex_dir())}/sessions/*/*/*/rollout-*{sid}.jsonl",
           "muse": f"{h}/.local/share/muse/sessions/*/*/*/{sid}/session.jsonl",
           "agy": f"{h}/.gemini/antigravity-cli/brain/{sid}/.system_generated/logs/transcript.jsonl",
           "grok": f"{h}/.grok/sessions/*/{sid}/updates.jsonl",
           "stub": f"/tmp/comms-stub/{sid}.jsonl"}[tool]
    return glob.glob(pat)


def seen_in(tool, files, ids) -> set:
    found, want = set(), set(ids)
    for f in files:
        try:
            with open(f, errors="replace") as fh:
                for line in fh:
                    if tool == "claude" and '"type":"queue-operation"' in line.replace(" ", "")[:400]:
                        continue  # only says the text was queued
                    if tool == "muse" and "runtime.command_intake" in line[:900]:
                        continue  # only says that Muse accepted it
                    for i in list(want):
                        if f"comms {i}" in line:
                            found.add(i); want.discard(i)
                    if not want:
                        return found
        except OSError:
            pass
    return found


class Proc:
    """A child process that speaks one JSON object per line."""
    def __init__(self, argv, cwd, env, on_line, on_exit, log):
        if cwd and not os.path.isdir(cwd): raise OSError(f"its folder {cwd} is gone")      # the plain error would read as if the program were missing
        self.p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, start_new_session=True)
        self.pid = self.p.pid
        self.err = collections.deque(maxlen=40)
        self.w = threading.Lock()
        self.closing = False
        self.log = log
        self.on_line, self.on_exit = on_line, on_exit
        threading.Thread(target=self._stderr, daemon=True).start()
        threading.Thread(target=self._read, daemon=True).start()

    def _stderr(self):
        for l in self.p.stderr:
            self.err.append(l.decode("utf-8", "replace").rstrip())

    def _read(self):
        for raw in self.p.stdout:
            try:
                m = json.loads(raw)
            except ValueError:
                continue
            self.log("<", m)
            try:
                self.on_line(m)
            except Exception as e:  # a driver bug must not stop the reader
                self.log("!", {"error": repr(e)})
        code = self.p.wait()
        self.on_exit(code, self.closing, "\n".join(self.err)[-800:])

    def send(self, m):
        self.log(">", m)
        with self.w:
            try:
                self.p.stdin.write((json.dumps(m) + "\n").encode()); self.p.stdin.flush()
            except (BrokenPipeError, ValueError, OSError):
                raise DriverError("the process has ended", gone=True)

    def close(self, grace=4.0):
        """End of input first, then TERM, then KILL, for the whole group this process started."""
        self.closing = True
        if self.w.acquire(timeout=1):       # a write that the tool does not take holds the pipe; then only a signal helps
            try: self.p.stdin.close()
            except OSError: pass
            finally: self.w.release()
        try: self.p.wait(grace)
        except subprocess.TimeoutExpired: pass
        for s in (signal.SIGTERM, signal.SIGKILL):
            try: os.killpg(self.pid, s)
            except (ProcessLookupError, PermissionError): break
            time.sleep(0.4)


class WebSocket:
    """JSON messages over a WebSocket on a Unix socket (the Codex daemon)."""
    def __init__(self, path, on_line, on_exit, log):
        self.on_line, self.on_exit, self.log, self.pid, self.closing = on_line, on_exit, log, None, False
        self.s = socket.socket(socket.AF_UNIX); self.s.settimeout(5); self.b = b""
        self.w = threading.Lock()
        try:
            self.s.connect(os.path.realpath(path))
            key = base64.b64encode(os.urandom(16)).decode()
            self.s.sendall(("GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            while b"\r\n\r\n" not in self.b:
                d = self.s.recv(4096)
                if not d: raise OSError("closed during handshake")
                self.b += d
        except OSError as e:
            raise DriverError(f"cannot reach {path}: {e}", gone=True)
        head, self.b = self.b.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise DriverError(f"{path} refused the connection")
        self.s.settimeout(None)
        threading.Thread(target=self._read, daemon=True).start()

    def _need(self, n):
        while len(self.b) < n:
            d = self.s.recv(65536)
            if not d: raise OSError("closed")
            self.b += d
        r, self.b = self.b[:n], self.b[n:]
        return r

    def _frame(self, op, data):
        m, n = os.urandom(4), len(data)
        size = bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n)
        with self.w:
            try: self.s.sendall(bytes([0x80 | op]) + size + m + bytes(c ^ m[i % 4] for i, c in enumerate(data)))
            except OSError as e: raise DriverError(f"connection lost: {e}", gone=True)

    def _read(self):
        part = b""
        try:
            while True:
                a, b = self._need(2); n = b & 127
                if n == 126: n = struct.unpack(">H", self._need(2))[0]
                elif n == 127: n = struct.unpack(">Q", self._need(8))[0]
                d = self._need(n); op = a & 15
                if op == 9: self._frame(10, d); continue
                if op == 10: continue
                if op == 8: break
                part += d
                if a & 0x80:
                    m, part = json.loads(part), b""
                    self.log("<", m)
                    try: self.on_line(m)
                    except Exception as e: self.log("!", {"error": repr(e)})
        except (OSError, ValueError, DriverError):
            pass
        self.on_exit(0, self.closing, "connection closed")

    def send(self, m):
        self.log(">", m); self._frame(1, json.dumps(m).encode())

    def close(self, grace=0):
        self.closing = True
        try: self.s.close()
        except OSError: pass


class Rpc(Driver):
    """JSON-RPC request and reply handling on top of either transport."""
    jsonrpc = True

    def __init__(self, *a):
        super().__init__(*a)
        self.n = 0; self.waiting = {}; self.cv = threading.Condition(); self.io = None; self.dead = None

    def start_io(self, argv=None, ws=None):
        log = self.ctx["log"]
        if ws:
            self.io = WebSocket(ws, self._line, self._exit, log)
        else:
            try:
                self.io = Proc(argv, self.a["cwd"], self.child_env(), self._line, self._exit, log)
            except OSError as e:
                raise DriverError(f"cannot start {argv[0]}: {e}")
            self.pid = self.io.pid

    def _exit(self, code, expected, err):
        with self.cv:
            self.dead = f"exit code {code}. {err}".strip(); self.cv.notify_all()
        self.busy = False; self.idle_ev.set()
        self.emit("exit", expected=expected, detail=self.dead)

    def _line(self, m):
        if "method" in m:
            if "id" in m: self.on_request(m["id"], m["method"], m.get("params") or {})
            else: self.on_note(m["method"], m.get("params") or {})
            return
        with self.cv:
            cb = self.waiting.get(m.get("id"))
            if callable(cb): del self.waiting[m["id"]]
            else: self.waiting[m.get("id")] = m; self.cv.notify_all()
        if callable(cb): cb(m)

    def _send(self, m):
        self.io.send({"jsonrpc": "2.0", **m} if self.jsonrpc else m)

    def fire(self, method, params, cb):
        """Send a request whose answer comes much later (a whole turn). cb runs on the reader thread."""
        with self.cv:
            self.n += 1; i = self.n; self.waiting[i] = cb
        self._send({"id": i, "method": method, "params": params}); return i

    def call(self, method, params=None, wait=30.0):
        with self.cv:
            self.n += 1; i = self.n
        self._send({"id": i, "method": method, **({} if params is None else {"params": params})})
        end = time.time() + wait
        with self.cv:
            while i not in self.waiting:
                if self.dead: raise DriverError(f"{self.a['tool']} ended: {self.dead}", gone=True)
                left = end - time.time()
                if left <= 0: raise DriverError(f"{method}: no answer in {wait:.0f} s")
                self.cv.wait(left)
            m = self.waiting.pop(i)
        if "error" in m:
            e = m["error"]
            raise DriverError(f"{method}: {e.get('message')}{' ' + json.dumps(e['data'])[:200] if e.get('data') else ''}")
        return m.get("result") or {}

    # -- which message belongs to which turn, for tools that name their turns. A message can reach the tool in the moment a turn ends.
    def no_turns(self): self.tid = None; self.sent = []; self.of = {}; self.flying = []; self.ended = None

    def start_turn(self, method, params, ids, turn_of, wait=30.0):
        """Ask for a turn, or to join the running one. The reply is read on the reader thread, in the same order as the reports about turns."""
        ev = threading.Event(); box = {}
        def reply(m):
            with self.tl: took(m)
            ev.set()
        def took(m):
            mine = [i for i in ids if i in self.flying]; self.flying = [i for i in self.flying if i not in ids]
            if "error" in m: box["error"] = m["error"]; self.sent = [i for i in self.sent if i not in ids]
            else:
                box["r"] = m.get("result") or {}; t = turn_of(box["r"])
                for i in mine: self.of[i] = t      # not when the report of its own turn came first
                if not self.ended and (not self.tid or not was): self.tid = t
            if self.ended and not self.flying: e, self.ended = self.ended, None; self.turn_over(*e)
        with self.tl:
            was = self.busy; self.sent = [*self.sent, *ids]; self.flying = [*self.flying, *ids]
            if not was: self.set_busy()
        try:
            self.fire(method, params, reply); end = time.time() + wait
            while not ev.wait(0.2):
                if self.dead: raise DriverError(f"{self.a['tool']} ended: {self.dead}", gone=True)
                if time.time() > end:
                    with self.tl:
                        if not self.begun(ids): raise DriverError(f"{method}: no answer in {wait:.0f} s")
                        self.flying = [i for i in self.flying if i not in ids]; self.of.update({i: self.tid for i in ids})      # only the acknowledgement is slow; the turn runs
                    return {}
            if "error" in box: raise DriverError(f"{method}: {box['error'].get('message')}")
        except DriverError:
            with self.tl:
                self.flying = [i for i in self.flying if i not in ids]; self.sent = [i for i in self.sent if i not in ids]
                if self.ended and not self.flying: e, self.ended = self.ended, None; self.turn_over(*e)
                elif not was: self.busy = False; self.idle_ev.set()
            raise
        return box["r"]

    def begun(self, ids): return False      # has the tool already shown that it works on these messages?

    def turn_over(self, tid, status, text):
        with self.tl: self._turn_over(tid, status, text)

    def _turn_over(self, tid, status, text):
        if self.flying: self.ended = (tid, status, text); return      # the reply to the last message tells whether it was still in time
        late = [i for i in self.sent if self.of.get(i) not in (None, tid)]
        if late and len(late) == len(self.sent): return      # the end of an older turn says nothing about our message, which waits for its own
        self.sent = late; self.tid = self.of[late[0]] if late else None
        if self.busy: self.set_idle(status, text, late)

    def new_turn(self, tid):
        with self.tl: self._new_turn(tid)

    def _new_turn(self, tid):
        if self.ended and tid != self.ended[0]:      # the old turn is over, and what was on its way starts this one
            for i in self.flying: self.of[i] = tid
            self.flying, e, self.ended = [], self.ended, None; self.turn_over(*e)
        self.tid = tid
        if not self.busy: self.set_busy()

    def note(self, method, params=None):
        self._send({"method": method, **({} if params is None else {"params": params})})

    def answer(self, i, result=None, error=None):
        self._send({"id": i, **({"error": error} if error else {"result": result or {}})})

    def on_request(self, i, method, params): self.answer(i, error={"code": -32601, "message": "not supported"})
    def on_note(self, method, params): ...

    def close(self):
        if self.io: self.io.close()
