"""Work out which agent is calling, from its process and session, not from what it says about itself."""
import ctypes, hmac, json, os, re, signal, socket, struct, subprocess, time

# Session ids that the tools put in the environment of the commands their agents run.
SESSION_ENV = {
    "CLAUDE_CODE_SESSION_ID": "claude", "CODEX_THREAD_ID": "codex", "MUSE_SESSION_ID": "muse",
    "ANTIGRAVITY_CONVERSATION_ID": "agy", "GROK_SESSION_ID": "grok"}
TOOL_PROGRAMS = {"claude", "codex", "muse", "agy", "grok"}


def caller_env() -> dict:
    """The few variables the command line passes to the hub. `request` takes the key out of COMMS_ID before anything is sent."""
    keep = [*SESSION_ENV, "COMMS_ID", "CLAUDECODE"]
    return {k: os.environ[k] for k in keep if os.environ.get(k)}


def sign(q: dict, key: str) -> str:
    """Only who has the key of an agent can make this for a request. The key itself is never sent, because request files can be read by others."""
    return hmac.new(key.encode(), json.dumps([q.get(k) for k in ("op", "args", "env", "pid", "as", "id", "t")], sort_keys=True).encode(), "sha256").hexdigest()


def peer_pid(conn: socket.socket) -> int | None:
    try:  # macOS: SOL_LOCAL=0, LOCAL_PEERPID=2
        return struct.unpack("i", conn.getsockopt(0, 2, 4))[0]
    except OSError:
        return None


def process_table() -> dict:
    out = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,uid=,comm="], capture_output=True, text=True).stdout
    t = {}
    for line in out.splitlines():
        p = line.split(None, 3)
        if len(p) == 4:
            t[int(p[0])] = (int(p[1]), int(p[2]), os.path.basename(p[3]))
    return t


def ancestors(pid, table=None) -> list:
    table = table or process_table()
    out = []
    while pid and pid in table and pid not in out and len(out) < 60:
        out.append(pid)
        pid = table[pid][0]
    return out


def terminal(pid) -> bool:
    """Does this process belong to a terminal? A person's command does. This is a check against mistakes, not against an agent that
    sets out to cheat: every process of this user could in the end pretend to be the user."""
    return subprocess.run(["/bin/ps", "-o", "tty=", "-p", str(pid)], capture_output=True, text=True).stdout.strip() not in ("", "??", "?")


def sandboxed(pid) -> bool:
    """Does this process run in a macOS sandbox? It is inherited and cannot be dropped, so it still shows on a command that left its agent's
    process tree. A process that is gone counts as sandboxed too: nothing can be said about it."""
    try: return ctypes.CDLL(None).sandbox_check(int(pid), None, 0) != 0
    except (AttributeError, OSError, ctypes.ArgumentError): return False      # not a Mac


def children(pid, table=None) -> list:
    table = table or process_table()
    kids, todo = [], [pid]
    while todo:
        p = todo.pop()
        for k, v in table.items():
            if v[0] == p and k not in kids:
                kids.append(k); todo.append(k)
    return kids


SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh"}


def commands(pid, known=(), tool=None) -> dict:
    """Commands running below pid that were not there before: {pid: start time}. A tree counts when its top is a shell, so helpers such
    as MCP servers are left out. Codex starts commands without a shell, so there everything new counts except its own helpers."""
    t = process_table(); out = []
    for k in children(pid, t):
        n = t[k][2].lstrip("-"); own = n in SHELLS or tool == "codex" and t[k][0] == pid and not n.startswith(("codex", "node_repl"))
        if k not in known and own and k not in out: out += [k, *children(k, t)]
    return {k: start_time(k) for k in dict.fromkeys(out)}


def marked(home):
    """{agent: [pid]} for every process that carries the mark of an agent of this team in its environment, or None if the look failed. This also
    finds a job that left the agent's processes (`python train.py &` in a shell that has ended). macOS hides the environment of its own programs,
    such as sleep and bash."""
    p = subprocess.run(["/bin/ps", "-axEww", "-o", "pid=,command="], capture_output=True, text=True, errors="replace"); found = {}
    for l in p.stdout.splitlines():
        m = re.search(r" COMMS_ID=([a-z][a-z0-9_-]*)", l) if f" COMMS_HOME={home} " in l + " " else None
        if m: found.setdefault(m[1], []).append(int(l.split(None, 1)[0]))
    return None if p.returncode else found


def look(home):
    """All processes and those with a mark, or None if that failed: then nobody can say what runs."""
    try: m = marked(home); t = process_table()
    except OSError: return None
    return (t, m) if m is not None and 1 in t else None


def end(procs: dict) -> list:
    """End these processes, each only if pid and start time still match."""
    alive = lambda: [p for p, s in procs.items() if s and start_time(p) == s]
    ended = alive()
    for sig, wait in ((signal.SIGTERM, 1.0), (signal.SIGKILL, 0.3)):
        for p in reversed(alive()):
            try: os.kill(p, sig)
            except OSError: pass
        stop = time.time() + wait
        while alive() and time.time() < stop: time.sleep(0.05)
        if not alive(): break
    return ended


def start_time(pid) -> str:
    """Start time as text. pid plus start time names one process for good; a pid alone can be reused."""
    # Fixed language and time zone, so the text is the same after a trip or a change of settings.
    return subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, env={"LC_ALL": "C", "TZ": "UTC"}).stdout.strip()


def tool_of(name: str) -> str | None:
    for t in TOOL_PROGRAMS:
        if name == t or name.startswith((t + "-", t + "_")):
            return t
    return None


def born(pid):
    """When this process was forked, to the microsecond, or None. `ps` knows only full seconds."""
    import ctypes
    b = ctypes.create_string_buffer(136)
    try: n = ctypes.CDLL(None).proc_pidinfo(int(pid), 3, ctypes.c_uint64(0), b, 136)      # PROC_PIDTBSDINFO
    except (AttributeError, OSError, ValueError, TypeError, OverflowError, ctypes.ArgumentError): return None
    return (lambda s, u: s + u / 1e6)(*struct.unpack_from("QQ", b, 120)) if n == 136 else None
