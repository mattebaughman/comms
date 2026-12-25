"""The `comms` command. It only talks to the hub; the hub does the work."""
import argparse, builtins, json, math, os, re, shlex, socket, subprocess, sys, time, uuid
from . import paths, who
from .text import CONTROL, ago, by, clock, inset


class Fail(Exception): ...


def print(*a, **k): builtins.print(*(CONTROL.sub("", str(x)) for x in a), **k)      # text from an agent must not steer the terminal


def hub_pid(home):
    """The hub writes its pid into the home, where a sandboxed agent cannot write. None: this sandbox may not read it."""
    try: return int((home / "hub.pid").read_text())
    except PermissionError: return None
    except (OSError, ValueError): return 0


def request(home, op, args=None, as_=None, timeout=None, start=True):
    q = {"op": op, "args": args or {}, "env": who.caller_env(), "pid": os.getpid(), "as": as_, "id": uuid.uuid4().hex, "t": time.time()}
    name, _, key = q["env"].get("COMMS_ID", "").partition(":")
    if key: q["env"]["COMMS_ID"] = name; q["sig"] = who.sign(q, key)
    run = paths.run_dir(home); wait = (timeout or 0) + 60; data = (json.dumps(q) + "\n").encode()
    if len(data) > 7_900_000: raise Fail(f"the message is {len(data) / 1e6:.0f} MB; put it into a file and use --file")
    for attempt in (1, 2):
        s = socket.socket(socket.AF_UNIX); s.settimeout(wait)
        try:
            s.connect(str(run / "hub.sock")); real = hub_pid(home)
            if real is not None and who.peer_pid(s) not in (None, real):
                if attempt == 1 and start: time.sleep(1.5); continue      # the hub looks after its socket every second
                raise Fail(f"another program answers at {run / 'hub.sock'}, not the hub of this team; nothing was sent")
            s.sendall(data); buf = b""
            while not buf.endswith(b"\n"):
                d = s.recv(1 << 20)
                if not d: raise Fail("the hub closed the connection; `comms hub status` shows whether it runs")
                buf += d
            return unpack(json.loads(buf))
        except PermissionError: return by_file(home, q, wait)      # a sandbox blocks sockets
        except (FileNotFoundError, NotADirectoryError, ConnectionRefusedError):
            if attempt == 2 or not start: raise Fail("the hub is not running; start it with `comms hub start`")
            if (home / "stopped").exists(): raise Fail("the hub was stopped on purpose; `comms hub start` starts it again")
            if op not in ("join", "spawn") and not paths.there(home / "comms.db"): raise Fail(no_team(home))
            up = start_hub(home)
            if up is None: return by_file(home, q, wait)
            if not up: raise Fail(f"the hub did not start; see {home / 'hub.log'}")
        except TimeoutError: raise Fail("the hub did not answer in time")
        except (BrokenPipeError, ConnectionResetError): raise Fail("the hub closed the connection before the answer came; `comms status` or `comms log` shows whether the message was stored")
        except OSError as e: raise Fail(f"cannot reach the hub at {run / 'hub.sock'}: {e.strerror or e}. It looks after its socket every second, so try again")
        finally: s.close()


INSTEAD = "Tell the person who opened this window; its sandbox would have to allow that" if not os.environ.get("COMMS_ID") else """Your final message still goes back to whoever asked you. To reach somebody else, put this block into your final message, on lines of its own, and it is sent for you:
@@send NAME
the text
@@end"""


def by_file(home, q, wait):
    """Same request as a file in /tmp, for agents in a sandbox. The answer comes in the team folder, where no sandboxed agent can write."""
    try: os.listdir(home / "res")
    except PermissionError: raise Fail(f"this sandbox may not read {home / 'res'}, where the hub answers; nothing was sent. {INSTEAD}")
    except OSError: pass
    run = paths.run_dir(home); n = f"{uuid.uuid4().hex}.json"; p, t, r = run / "req" / n, run / "req" / (n + ".tmp"), home / "res" / n
    try: t.write_text(json.dumps(q)); os.chmod(t, 0o600); t.replace(p)
    except OSError as e:
        raise Fail(f"this sandbox can reach neither the hub nor {run} ({e.strerror}). {INSTEAD}")
    end = time.time() + wait; picked = time.time() + 5; hub = hub_pid(home)
    while time.time() < end:
        gone = hub and not p.exists() and hub_pid(home) != hub      # it took the request and has ended since, or a new one runs
        if r.exists():
            d = json.loads(r.read_text())
            if d.get("ack"):      # tell the hub that the answer arrived, and end only when it knows: the turn may end right after this command
                got = p.with_suffix(".got"); end = time.time() + 1
                try:
                    got.touch()
                    while got.exists() and time.time() < end: time.sleep(0.01)
                except OSError: pass
            return unpack(d)
        if time.time() > picked and p.exists():
            p.unlink(missing_ok=True); raise Fail("the hub is not running, and a sandboxed agent cannot start it")
        if gone: raise Fail("the hub ended before the answer came; `comms status` or `comms log` shows whether the message was stored")
        time.sleep(0.05)
    raise Fail("the hub did not answer in time")


def unpack(d):
    if "error" in d: raise Fail(d["error"])
    return d["ok"]


def no_team(home):
    p = paths.project(); n = len(teams())
    return (f"the project {p} has no team yet. `comms join NAME` in one of its agent sessions makes it, or `comms hub start` at a terminal" if home == paths.team(p) else f"there is no team in {home}. `{start_line(home)}` makes one") + (f"; `comms teams` lists the {n} that exist" if n else "")


def start_line(home):
    """The command that starts this hub. For the team of a project it runs in the project, so that a new team knows whose it is."""
    p = paths.owner(home) or paths.project()
    return (f"cd {shlex.quote(str(p))} && " if home == paths.team(p) else "") + f"{paths.cli_command(home)} hub start"


def near(home):
    """Teams of folders above or below this project: agents that should share one team may have started in different folders."""
    p = paths.owner(home); xs = [(paths.owner(h), h) for h in teams() if h != home] if p else []
    return [(q, h) for q, h in xs if q and paths.there(q) and (q in p.parents or p in q.parents)]


def teams():
    try: return sorted(p for p in paths.TEAMS.iterdir() if (p / "comms.db").exists())
    except OSError: return []


def show_team(h):
    """One line about a team, read from its files only, so looking starts no hub."""
    import sqlite3
    p = paths.owner(h); n = None; s = socket.socket(socket.AF_UNIX); s.settimeout(2)
    try: s.connect(str(paths.run_dir(h) / "hub.sock")); up = True
    except PermissionError:      # a sandbox without sockets: does the process exist?
        try: os.kill(hub_pid(h) or 0x7fffffff, 0); up = True
        except OSError as e: up = isinstance(e, PermissionError)
    except OSError: up = False
    finally: s.close()
    try:
        d = sqlite3.connect(f"file:{h / 'comms.db'}?mode=ro", uri=True, timeout=2)
        try: n = d.execute("select count(*) from delivery d join agent a on a.name=d.agent join message m on m.id=d.msg where a.kind='human' and m.closed is null and d.state='waiting'").fetchone()[0]
        finally: d.close()
    except sqlite3.Error: pass
    return {"project": str(p or "-") + ("" if not p or paths.there(p) else " (folder is gone)"), "hub": "running" if up else "stopped" if (h / "stopped").exists() else "not running", "for you": n, "home": str(h)}


def python():
    """The Python that runs the hub. SQLite 3.7.0 to 3.51.2 can damage a database when two connections write at once. The hub
    has only one connection, so it is safe either way, but a fixed version is used when there is one."""
    import sqlite3
    good = lambda v: v >= (3, 51, 3) or v[:2] == (3, 50) and v >= (3, 50, 7) or v[:2] == (3, 44) and v >= (3, 44, 6)
    if good(sqlite3.sqlite_version_info): return sys.executable
    for p in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3"):
        try: v = subprocess.run([p, "-c", "import sqlite3,sys;print(*sqlite3.sqlite_version_info,*sys.version_info[:2])"], capture_output=True, text=True, timeout=10).stdout.split()
        except OSError: continue
        if len(v) == 5 and good(tuple(map(int, v[:3]))) and tuple(map(int, v[3:])) >= (3, 12): return p
    return sys.executable


def start_hub(home):
    """Start the hub in the background. None if this process is not allowed to, False if it does not come up."""
    if who.sandboxed(os.getpid()):      # a hub in a sandbox could not open its socket, and all its agents would live in that sandbox
        if hub_pid(home) == 0: raise Fail(f"the hub is not running, and a command in a sandbox cannot start it. Start it at a terminal, or from a session without a sandbox: {start_line(home)}")
        return None
    try:
        paths.prepare(home); log = open(home / "hub.log", "a"); log.write(""); log.flush()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_PID", "COMMS_ID", "CODEX_THREAD", "AI_AGENT"))}
        env["PATH"] = ":".join(dict.fromkeys([*filter(None, env.get("PATH", "").split(":")), str(paths.Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]))      # the tools are often there. At the end, so nothing the person chose changes
        go = lambda py=python(): subprocess.Popen([py, "-m", "comms.hub", str(home)], cwd=paths.PROJECT, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, env=env)
        p = go()
    except OSError: return None
    # Files from a crashed hub may still lie around, so only a real connection counts.
    for i in range(400):
        s = socket.socket(socket.AF_UNIX)
        try: s.connect(str(paths.run_dir(home) / "hub.sock")); return True
        except PermissionError: return None
        except OSError: time.sleep(0.05)
        finally: s.close()
        if p.poll() is not None and i % 20 == 19: p = go()       # the old hub may still be closing its agents
    return False


def body(a):
    if a.text == ["-"]: return sys.stdin.buffer.read().decode("utf-8", "replace")
    return " ".join(a.text).encode("utf-8", "replace").decode()


def files(a): return [paths.full(f) for f in a.file or []]


def seconds(s):
    if s is None: return None
    u = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    try:
        v = float(s[:-1]) * u[s[-1]] if s[-1] in u else float(s)
        if not 0 <= v < math.inf: raise ValueError
        return v
    except (ValueError, IndexError): raise argparse.ArgumentTypeError(f"{s} is not a time like 30, 90s, 10m or 2h")


WORDS = {"stored": "stored, not delivered yet", "sending": "being handed over", "accepted": "taken by the tool, not yet seen in its transcript", "seen": "seen by the model",
         "done": "handled in a finished turn", "failed": "FAILED", "expired": "EXPIRED", "dropped": "dropped", "waiting": "in the person's inbox", "held": "goes to the command that waits", "withdrawn": "withdrawn"}


def show_status(st):
    for d in st["deliveries"]:
        who_ = d["agent"] or f"{d['rcpt']} (nobody free yet)"
        via = f" via {d['rcpt']}" if d["agent"] and d["rcpt"] != d["agent"] else ""
        extra = "; ".join(" ".join(x.split()) for x in (d["mode_used"], d["note"], d["error"]) if x)
        ask = f" [{d['why']}]" if d.get("why") else ""
        word = "read by the window, which does not show when it is finished" if d["state"] == "done" and d["mode_used"] == "queued in codex" and not d["t_ack"] else WORDS.get(d["state"], d["state"])
        print(f"  {who_}{via}: {word}{ask}{' (' + extra + ')' if extra else ''}")


def reply_code(r):
    """0: every answer is here. 3: some are missing. 4: some will never come."""
    return 3 if not r or r["missing"] else 4 if r.get("failed") else 0


def show_reply(r, mid, status):
    if not r: print(f"no answer yet; it will arrive as a message (or: comms wait --reply {mid})"); show_status(status()); return 3
    for x in r["replies"]:      # an agent gets the usual block, a person the text, set in so that nothing in it can pass for a header
        print(x["text"] if x["text"].startswith("[comms ") else f"[{x['id']} from {by(x)}, answer to {mid}]\n{inset(x['text'])}")
        if not x["text"].startswith("[comms "): show_files(json.loads(x["refs"] or "[]"), x.get("since"))
    for f in r.get("failed") or []: print(f"no answer from {f['agent']}: {f['state']}: {f['error']}")
    if r["missing"]: print(f"still open: {', '.join(r['missing'])}; their answers will arrive as messages (or: comms wait --reply {mid})")
    return reply_code(r)


def show_files(refs, since=()):
    for f in refs: print(f"  file: {f['path']}" + (f" sha256 {f['sha256'][:16]}" if f["sha256"] else "") + (f"  ** {f['now']} **" if f.get("now") else ""))
    for x in since or (): print(f"  file of the request: {x}")


def table(rows, cols):
    if not rows: print("none"); return
    rows = [cols] + [[" ".join(str(r.get(c) if r.get(c) not in (None, "") else "-").split()) for c in cols] for r in rows]      # one line each, whatever an agent put in
    w = [max(map(len, x)) for x in zip(*rows)]
    for r in rows: print("  ".join(v.ljust(x) for v, x in zip(r, w)).rstrip())


CODES = "Exit codes: 0 done, 1 refused or failed, 2 wrong usage, 3 an answer is still to come or an agent is still working, 4 an answer will never come, the message was not delivered, or (wait --idle) an agent that cannot go on by itself has open work."
ABOUT = """Wakes, asks and redirects Claude, Codex, Muse, Antigravity and Grok agents on this Mac.
Often you do not need it: workers you start return their result, and a few agents on one job share a plain BOARD.md. Use comms when somebody has to act before they next look, or to settle who holds a file."""


def parser():
    p = argparse.ArgumentParser(prog="comms", description=ABOUT, epilog=CODES, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", help="use the team in this folder instead of the one of the project you are in"); p.add_argument("--as", dest="as_", metavar="NAME", help="a person at a terminal says who they are"); p.add_argument("--json", action="store_true", help="print the result as JSON")
    s = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    def c(n, h): return s.add_parser(n, help=h, description=h, epilog=CODES if n in ("send", "ask", "wait") else None)
    def msg(q, modes=True):
        q.add_argument("text", nargs="+", help="the message, or - to read it from standard input"); q.add_argument("--file", action="append", metavar="PATH", help="point to a file; its hash is sent along")
        if modes:
            g = q.add_mutually_exclusive_group()
            g.add_argument("--queue", dest="mode", action="store_const", const="queue", help="after the current turn (default)"); g.add_argument("--steer", dest="mode", action="store_const", const="steer", help="join the running turn")
            g.add_argument("--now", dest="mode", action="store_const", const="now", help="stop the running turn, deliver, then resume the old work"); g.add_argument("--note", dest="mode", action="store_const", const="note", help="wake nobody; arrives with the next turn")
            q.add_argument("--drop", action="store_true", help="with --now: the stopped work is not resumed"); q.add_argument("--strict", action="store_true", help="fail when this mode is not possible, instead of using the next best")
            q.add_argument("--after", type=seconds, metavar="TIME", help="deliver no earlier than this from now, such as 10m"); q.add_argument("--expire", type=seconds, metavar="TIME", help="give up after this time (default 7d)")
            q.add_argument("--max-wait", type=seconds, metavar="TIME", help="a queued message joins the running turn after this long (default 15m)"); q.add_argument("--subject", help="a short title")
    q = c("spawn", "start a new agent"); q.add_argument("tool", choices=["claude", "codex", "muse", "agy", "grok", "stub"], metavar="TOOL", help="claude, codex, muse, agy or grok"); q.add_argument("name"); q.add_argument("--prompt", help="first task"); q.add_argument("--role", action="append", default=[], help="a role it holds; can be given several times"); q.add_argument("--topic", action="append", default=[], help="a topic it follows; can be given several times")
    q.add_argument("--cwd", default=".", help="the folder it works in (default: this one)"); q.add_argument("--model", help="as the tool names it"); q.add_argument("--effort", help="as the tool names it"); q.add_argument("--access", choices=["read", "write", "full"], default="write", help="what it may change: nothing, its own folder (default), everything"); q.add_argument("--about", help="standing instructions"); q.add_argument("--file", action="append", metavar="PATH", help="point to a file; goes with --prompt")
    q.add_argument("--can-spawn", action="store_true", help="it may start other agents"); q.add_argument("--shared", action="store_true", help="codex only: run on the shared daemon, so `codex resume` can open it at the same time")
    q = c("join", "register a session that is already running"); q.add_argument("name"); q.add_argument("--tool", help="with --session: register another session, from a terminal"); q.add_argument("--session", help="its id, see comms discover"); q.add_argument("--role", action="append", default=[], help="a role it holds; can be given several times"); q.add_argument("--leader", help="grok only: leader socket")
    c("discover", "list running sessions of all five tools"); q = c("agents", "list the team"); q.add_argument("--all", action="store_true", help="also the retired ones")
    q = c("send", "send a message; no answer needed"); q.add_argument("to", help=(to := "NAME, role:ROLE, 'role:ROLE*' (every holder; the quotes keep the shell from reading the star), topic:TOPIC, all; several with commas")); msg(q)
    q = c("ask", "send a request that needs an answer"); q.add_argument("to", help=to); msg(q); q.add_argument("--wait", type=seconds, metavar="TIME", help="wait here for the answer; not in a background command, there leave it out")
    q = c("reply", "answer a request"); q.add_argument("id"); msg(q, False)
    q = c("inbox", "read your messages"); q.add_argument("--all", action="store_true", help="also those you have read"); q.add_argument("--peek", action="store_true", help="do not mark as read"); q.add_argument("--agent", metavar="NAME", help="look into the inbox of an agent"); q.add_argument("--limit", type=int, default=50, metavar="N", help="at most so many (default 50)")
    q = c("status", "what happened to a message"); q.add_argument("id"); q = c("close", "withdraw a message of yours, or mark one you got as handled"); q.add_argument("id"); q.add_argument("--why", help="the reason, for the other side")
    q = c("pass", "give role mail to another holder"); q.add_argument("id"); q.add_argument("--why", help="the reason, for the next holder"); c("open", "requests without an answer")
    q = c("post", "write on the board"); q.add_argument("topic"); msg(q, False); q.add_argument("--new", action="store_true", help="make the topic"); q.add_argument("--wake", action="store_true", help="wake the followers")
    q = c("board", "read the board"); q.add_argument("topic", nargs="?"); q.add_argument("--since", type=int, metavar="N", help="only posts after number N"); q.add_argument("--limit", type=int, default=20)
    q = c("topic", "make, close or open a topic of the board, or follow and unfollow it yourself"); q.add_argument("do", choices=["new", "follow", "unfollow", "close", "open"], help="follow and unfollow count for whoever runs the command"); q.add_argument("topic"); q.add_argument("--about")
    q = c("role", "give an agent a role, or take it away"); q.add_argument("do", choices=["add", "remove"]); q.add_argument("role"); q.add_argument("agent", nargs="?", help="without a name: the agent that runs the command")
    for n, h in (("start", "start a stopped agent again, or let it continue work that is on hold"), ("stop", "stop an agent; its mail is kept"), ("interrupt", "stop the current turn and put its work on hold"), ("retire", "remove an agent for good")):
        q = c(n, h); q.add_argument("name"); q.add_argument("--drop", action="store_true", help=argparse.SUPPRESS if n != "interrupt" else "do not resume the stopped work")
    q = c("claim", "say that you work on something, so that no other agent starts on it. Without arguments: list all claims. A claim is an agreement: it stops a second claim, not a write")
    q.add_argument("what", nargs="*", metavar="PATH|NAME", help="a path (a folder covers everything in it), or a name such as exp:abc or gpu:0. You get all of them or none. A file that looks like a name is written ./exp:abc"); q.add_argument("--why", help="shown to whoever is refused")
    q.add_argument("--tell", action="store_true", help="if it is taken: send me a message when it is free (it is not reserved for you)"); q.add_argument("--take", action="store_true", help="take it over from an agent that has nothing open any more; for a file in a claimed folder this ends the claim on the folder. A person can take it from anybody")
    q = c("release", "give back what you claimed"); q.add_argument("what", nargs="*", metavar="PATH|NAME"); q.add_argument("--all", action="store_true", help="everything you hold")
    c("leave", "remove your own session from the team"); c("teams", "list the teams of all projects")
    q = c("wait", "wait without using a model"); g = q.add_mutually_exclusive_group(required=True); g.add_argument("--idle", nargs="+", metavar="NAME", help="until these agents have nothing to do"); g.add_argument("--reply", metavar="ID", help="until this request of yours is answered")
    q.add_argument("--timeout", type=seconds, default=60.0, metavar="TIME", help="give up after this time (default 60s)")
    q = c("log", "what the hub did"); q.add_argument("agent", nargs="?"); q.add_argument("--msg", metavar="ID", help="only about this message"); q.add_argument("--limit", type=int, default=40, metavar="N", help="the last N lines (default 40)"); q.add_argument("-f", "--follow", action="store_true"); q = c("turns", "recent turns of one agent"); q.add_argument("name"); q.add_argument("--limit", type=int, default=5)
    c("whoami", "which agent this command runs in"); c("usage", "plan limits of each tool, without a model call"); q = c("config", "show or change limits"); q.add_argument("key", nargs="?", help="without it: all settings"); q.add_argument("value", nargs="?", help="without it: show, do not change")
    q = c("hub", "the background process"); q.add_argument("do", choices=["start", "stop", "status", "run"], help="run: in this terminal, not in the background")
    return p


def main(argv=None):
    p = parser(); a = p.parse_args(argv)
    if a.cmd in ("send", "ask") and a.drop and a.mode != "now": p.error("--drop goes with --now")
    if a.cmd == "release" and bool(a.what) == a.all: p.error("say what to release, or --all")
    if a.cmd == "claim" and not a.what and (a.why or a.tell or a.take): p.error("say what to claim")
    try:
        try: home = paths.home(a.home)
        except OSError: raise Fail("the current folder is gone or may not be read. Go to another one with cd, or name the team with --home")
        if os.environ.get("COMMS_ID") and str(home) != os.environ.get("COMMS_HOME", str(home)): raise Fail("an agent the hub started stays in its own team")
        return run(a, home) or 0
    except Fail as e: print(f"comms: {e}", file=sys.stderr); return 1
    except (KeyboardInterrupt, BrokenPipeError): return 130


def run(a, home):
    k = a.cmd
    def go(op, _t=None, **args): return request(home, op, args, a.as_, _t)
    def out(x, f):
        if a.json: print(json.dumps(x, indent=1))
        else: return f(x)
    if k == "hub":
        def tell(up, pid, line): out({"running": up, "pid": pid, "home": str(home)}, lambda _: print(line))
        if a.do == "run":
            from .hub import main as m; paths.prepare(home); return m(home)
        if a.do in ("status", "stop") and not paths.there(home / "comms.db"): raise Fail(no_team(home))
        if a.do == "start":
            try: r = request(home, "ping", start=False); tell(True, r["pid"], f"already running, pid {r['pid']}")
            except Fail:
                if not start_hub(home): raise Fail(f"the hub did not start; see {home / 'hub.log'}")
                pid = request(home, "ping", start=False)["pid"]; tell(True, pid, f"started, pid {pid}, home {home}")
        elif a.do == "status": pid = request(home, "ping", start=False)["pid"]; tell(True, pid, f"running, pid {pid}, home {home}, board {home / 'BOARD.md'}")
        else:
            pid = request(home, "ping", start=False)["pid"]; request(home, "shutdown", {}, a.as_, start=False)
            for _ in range(200):
                if not (home / "hub.pid").exists(): break
                time.sleep(0.1)
            tell(False, pid, f"stopped (pid {pid}); mail and sessions are kept")
        return 0
    if k == "teams": return out([show_team(h) for h in teams()], lambda r: table(r, ["project", "hub", "for you", "home"]))
    if k == "usage":
        from .usage import usage
        return out(usage(), lambda r: table(r, ["tool", "window", "used", "resets", "note"]))
    if k == "spawn":
        r = go("spawn", tool=a.tool, name=a.name, prompt=a.prompt, roles=a.role, topics=a.topic, cwd=paths.full(a.cwd), model=a.model, effort=a.effort, access=a.access, about=a.about, can_spawn=a.can_spawn, shared=a.shared, files=files(a))
        return out(r, lambda r: print(f"{r['name']} is starting" + (f"; its first task is {r['id']}, and the answer comes back to you" if r.get("id") else "") + (f"\nWARNING: {r['warning']}" if r.get("warning") else "")))
    if k == "join":
        if not paths.there(home / "comms.db"):      # a refused join must not leave a new team behind
            if not (a.tool and a.session or any(x in who.caller_env() for x in who.SESSION_ENV)): raise Fail("this is not inside an agent session: give --tool and --session (see `comms discover`)")
            if not re.fullmatch(r"[a-z][a-z0-9_-]{1,30}", a.name): raise Fail("a name is 2 to 31 characters: small letters, digits, - and _, starting with a letter")
        r = go("join", name=a.name, tool=a.tool, session=a.session, roles=a.role, cwd=os.getcwd() if not a.tool else None, leader=a.leader)
        r["project"] = str(paths.owner(home) or ""); r["near"] = [{"project": str(q), "home": str(h)} for q, h in near(home)]
        return out(r, lambda r: print(f"{r['name']} is registered ({r['tool']} session {r['session']}). Its team is that of {paths.owner(home) or home}. Messages will appear in that session. Read more with: {paths.cli_command(home)} --help" + "".join(f"\nNOTE: {x['project']} has a team of its own. If you belong there: comms leave, then join again with --home {shlex.quote(x['home'])}" for x in r["near"]) + (f"\nWARNING: {r['warning']}" if r.get("warning") else "")))
    if k in ("claim", "release"):
        what = [x if paths.named(x) else paths.full(x) for x in a.what]
        if k == "claim" and not what:
            def f(rows):
                for r in rows: r["what"], r["held by"], r["since"] = r["key"], by({"sender": r["agent"], "weak": r["weak"]}), clock(r["created"]); r["state"] += ", nothing open" if r["finished"] else ""
                table(rows, ["what", "held by", "state", "since", "why"])
            return out(go("claims"), f)
        if k == "claim": return out(go("claim", what=what, why=a.why, take=a.take, tell=a.tell), lambda r: print("claimed: " + ", ".join(r["claimed"]) + "".join(f"\ntaken over from {v}: {x}" for x, v in r["taken"].items())))
        return out(go("release", what=what, all=a.all), lambda r: print("released: " + (", ".join(r) or "nothing; you hold no claim")))
    if k in ("send", "ask"):
        wait = getattr(a, "wait", None)
        r = go("send", wait, to=[t.strip() for t in a.to.split(",") if t.strip()], body=body(a), kind="request" if k == "ask" else "info", mode=a.mode, subject=a.subject, after=a.after, expire=a.expire, max_wait=a.max_wait, strict=a.strict, drop=a.drop, files=files(a), wait=wait)
        lost = 4 if any(d["state"] in ("failed", "expired") for d in r["status"]["deliveries"]) else 0
        if a.json: print(json.dumps(r, indent=1)); return reply_code(r["reply"]) if wait else lost
        if wait:
            if r.get("duplicate"): print(f"(the same question was sent a moment ago as {r['id']}; not sent twice)")
            return show_reply(r["reply"], r["id"], lambda: go("status", id=r["id"]))
        print(f"{r['id']}{' (the same message was sent a moment ago; not sent twice)' if r.get('duplicate') else ''}"); show_status(r["status"]); return lost
    if k == "reply": return out(go("reply", id=a.id, body=body(a), files=files(a)), lambda r: (print(r["id"]), show_status(r["status"])) and None)
    if k == "inbox":
        def f(rows):
            if not rows: print("nothing new")
            for r in rows:
                if r["rendered"]: print(r["text"])
                else:       # the text is set in, so nothing in it can pass for a header
                    print(f"[{r['id']} from {by(r)}, {ago(r['created'])} ago{', topic ' + r['topic'] if r['topic'] else ''}{', needs an answer' if r['needs'] else ''}]" + (f"\n  Subject: {r['subject']}" if r["subject"] else ""))
                    print(inset(r["text"])); show_files(r["refs"], r["since"])
                    if r["needs"]: print(f"  Answer with: comms reply {r['id']} \"...\"")
                print()
            if any(r.get("again") for r in rows): print("This command ran in the background, so its new messages will also come to you the usual way, in your next turn. Do that work then, not now.")
            if rows and rows[0]["left"]: print(f"{rows[0]['left']} more are not shown: " + (f"use --limit {len(rows) + rows[0]['left']}" if a.peek or a.all or not any(r["new"] for r in rows) else "run it again, or use --limit"))
        return out(go("inbox", all=a.all, peek=a.peek, agent=a.agent, limit=a.limit), f)
    if k == "status":
        def f(r):
            print(f"{r['id']} {r['kind']} {r['mode']} from {by(r)} to {r['dest']}, {ago(r['created'])} ago" + (f", an answer to {r['reply_to']}" if r["kind"] == "reply" else "") + (f", closed: {r['closed']}" if r["closed"] else "") + (f"\n  subject: {r['subject']}" if r["subject"] else "")); show_status(r)
            for x in r["answers"]: print(f"  answered by {by(x)}: {x['id']}, {ago(x['created'])} ago")
            show_files(r["refs"], r["since"]); print("  The text, set in by four spaces:\n" + inset(inset(r["text"])))      # last, and further in, so nothing in it can pass for a line of ours
        return out(go("status", id=a.id), f)
    if k in ("close", "pass"): return out(go(k, id=a.id, why=a.why), print)
    if k == "open": return out(go("open"), lambda rows: [print(f"{r['id']}  {by(r)} -> {r['dest']}  {ago(r['created'])}  waits for {r['waits_for']}  {'[' + r['subject'] + '] ' if r['subject'] else ''}{' '.join(r['body'].split())[:160]}") for r in rows] and None if rows else print("none"))
    if k == "post": return out(go("post", topic=a.topic, body=body(a), new=a.new, wake=a.wake, files=files(a)), lambda r: print(f"{r['id']} posted as number {r['seq']}{' (the same post was made a moment ago; not posted twice)' if r['duplicate'] else ''}" + (f"; woke {', '.join(r['rung'])}" if r["rung"] else "") + ("; nobody else follows this topic, so nobody was woken by --wake" if a.wake and not r["followers"] and not r["duplicate"] else "") + (f"; no agent is called {', '.join(r['unknown'])}" if r["unknown"] else "")))
    if k == "board":
        def f(r):
            for t in r["topics"] if not a.topic else []: print(f"# {t['name']}{' (closed)' if t['closed'] else ''}: {t['posts']} posts, followers {t['followers'] or 'none'}{'. ' + t['about'] if t['about'] else ''}")
            if r.get("older"): print(f"({r['older']} older posts are not shown: comms board {a.topic or ''} --since 0 --limit 100)")
            for x in r["posts"]: print(f"{x['seq']} {clock(x['created'])} [{x['topic']}] {by(x)}: {'(withdrawn) ' if x['closed'] else ''}" + inset(x["body"]).lstrip()); show_files(x["refs"])
            if r["more"]: print(f"{r['more']} more: comms board {a.topic or ''} --since {r['posts'][-1]['seq'] if r['posts'] else a.since or 0}")
        return out(go("board", topic=a.topic, since=a.since, limit=a.limit), f)
    if k == "topic": return out(go("topic", do=a.do, topic=a.topic, about=a.about), print)
    if k == "role": return out(go("role", do=a.do, role=a.role, agent=a.agent), lambda r: print("roles now: " + (", ".join(r) or "none")))
    if k in ("start", "stop", "interrupt", "retire"): return out(go("control", 20, name=a.name, do=k, drop=a.drop), print)
    if k == "leave":
        n = go("whoami")["name"]
        if not n: raise Fail("this session is not registered")
        return out(go("control", name=n, do="leave"), print)
    if k == "wait":
        r = go("wait", a.timeout, idle=a.idle, reply=a.reply, timeout=a.timeout)
        if a.json: print(json.dumps(r)); return reply_code(r["reply"]) if a.reply else 3 if not r["idle"] else 4 if r["stuck"] else 0
        if a.reply: return show_reply(r["reply"], a.reply, lambda: go("status", id=a.reply))
        more = lambda n: [*([f"still has to answer {', '.join(r['owes'][n])}"] if r["owes"][n] else []), *([f"a command it started still runs: {', '.join(r['jobs'][n])}"] if r["jobs"][n] else ["what it runs in the background is not known"] if r["jobs"][n] is None else [])]
        print(("still working: " if not r["idle"] else "not finished, and " + ", ".join(r["stuck"]) + " cannot go on by itself: " if r["stuck"] else "all idle: ") + ", ".join(f"{n} {s}" + (f" ({'; '.join(more(n))})" if more(n) else "") for n, s in r["states"].items())); return 3 if not r["idle"] else 4 if r["stuck"] else 0
    if k == "agents":
        def f(rows):
            for r in rows: r["roles"] = ",".join(r["roles"]); r["state"] += (f" {r['turn_s']:.0f}s" + (f", silent {r['quiet_s']:.0f}s" if r["quiet_s"] > 60 else "")) if r["state"] == "busy" and r["turn_s"] else f", still runs {', '.join(r['jobs'])}" if r["jobs"] else ""; r["model"] = " ".join(x for x in (r["model"], r["effort"]) if x); r["reason"] = (r["reason"] or "")[:70]
            table(rows, ["name", "tool", "kind", "state", "roles", "unread", "open", "access", "model", "reason"])
        return out(go("agents", all=a.all), f)
    if k == "discover":
        def f(rows):
            for r in rows: r["name"] = " ".join((r["name"] or "").split())[:36]
            table(rows, ["tool", "session", "state", "name", "route", "registered"])
        return out(go("discover", 30), f)
    if k == "log":
        last = 0
        while True:
            try: rows = request(home, "log", dict(agent=a.agent, msg=a.msg, limit=a.limit if not last else 500, since=last or None), a.as_, start=not last)      # watching must not start a hub again
            except Fail as e:
                if last: print(f"the hub stopped ({e})"); return 0
                raise
            if a.json: print(json.dumps(rows, indent=1))
            else:
                for r in rows: print(f"{clock(r['ts'])} {r['agent'] or '-':<12} {r['what']:<16} {r['msg'] or '':<10} {' '.join((r['detail'] or '').split())[:200]}", flush=True)
            if rows: last = rows[-1]["seq"]
            if not a.follow: return 0
            last = last or 1; time.sleep(1)
    if k == "turns":
        def f(rows):
            for r in rows: print(f"[turn {r['id']} {clock(r['started'])} {r['status']} {((r['ended'] or time.time()) - r['started']):.1f}s messages {', '.join(json.loads(r['msgs'])) or 'none'}]\n{inset(r['text'] or '')}\n")
        return out(go("turns", name=a.name, limit=a.limit), f)
    if k == "whoami": return out(go("whoami"), lambda r: print(r["name"] or "not registered"))
    if k == "config":
        r = go("config", key=a.key if a.value is not None else None, value=a.value)
        if a.key and a.key not in r: raise Fail(f"unknown setting {a.key}")
        return out(r, lambda r: [print(f"{x} = {y}") for x, y in r.items() if a.key in (None, x)] and None)
