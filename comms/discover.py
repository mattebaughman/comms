"""Find agent sessions that are already running on this Mac. Reads each tool's own list. Changes nothing."""
import json, os, subprocess
from .drivers import base, codex, outside
from .store import now


def _claude():
    return [{"tool": "claude", "session": d["sessionId"], "name": d.get("name"), "state": d.get("status"), "cwd": d.get("cwd"), "pid": d["pid"], "route": "inbox socket"}
            for d in outside.claude_registry() if d.get("sessionId")]


def _codex():
    if not os.path.exists(codex.SOCK): return []
    a = {"name": "discover", "tool": "codex", "session": None, "cwd": "/", "nonce": "", "shared": 1}
    c = codex.Codex(a, lambda *x, **k: None, {"log": lambda *x: None, "home": ""}); out = []
    c.connect()
    try:
        for t in c.call("thread/loaded/list", {}).get("data", []):
            th = c.call("thread/read", {"threadId": t, "includeTurns": False}, 5).get("thread") or {}
            if th.get("parentThreadId") or th.get("canAcceptDirectInput") is False: continue
            out.append({"tool": "codex", "session": t, "name": th.get("name") or (th.get("preview") or "")[:50], "state": (th.get("status") or {}).get("type"), "cwd": th.get("cwd"), "pid": None, "route": "daemon"})
    finally: c.close()
    return out


def _muse():
    r = subprocess.run(["muse", "sessions", "--json"], capture_output=True, text=True, timeout=10, env={**os.environ, "MUSE_NO_AUTO_UPDATE": "1"})
    return [{"tool": "muse", "session": d["sessionId"], "name": d.get("name"), "state": None, "cwd": d.get("workspaceLabel"), "pid": None,
             "route": "attach" if d.get("attachable") else "none: this window does not accept a second client"} for d in json.loads(r.stdout or "{}").get("sessions", [])]


def _agy():
    out = []
    for w in outside.agy_windows():
        for sid, t in w.live().items():
            out.append({"tool": "agy", "session": sid, "name": (t.get("summary") or "")[:50], "state": (t.get("status") or "").replace("CASCADE_RUN_STATUS_", "").lower(), "cwd": None, "pid": w.pid, "route": "local address"})
    return out


def _grok():
    p = os.path.expanduser("~/.grok/active_sessions.json")
    if not os.path.exists(p): return []
    lead = os.path.exists(os.path.expanduser("~/.grok/leader.sock")); out = []
    for d in json.load(open(p)):
        try: os.kill(d["pid"], 0)
        except (OSError, KeyError): continue
        out.append({"tool": "grok", "session": d.get("session_id"), "name": None, "state": None, "cwd": d.get("cwd"), "pid": d["pid"], "route": "leader" if lead else "none: it was not opened in leader mode (`use_leader = true` under [cli] in ~/.grok/config.toml, or `grok --leader`)"})
    return out


def discover():
    out = []
    for f in (_claude, _codex, _muse, _agy, _grok):
        try: out += f()
        except FileNotFoundError: out.append({"tool": f.__name__[1:], "session": None, "name": None, "state": None, "cwd": None, "pid": None, "route": "not installed"})
        except Exception as e: out.append({"tool": f.__name__[1:], "session": None, "name": None, "state": None, "cwd": None, "pid": None, "route": f"could not look: {e}"})
    return out


def folder(tool, session):
    """The folder of one running window, where the tool tells it."""
    f = {"claude": _claude, "codex": _codex, "muse": _muse, "grok": _grok}.get(tool)
    try: d = next(os.path.expanduser(d["cwd"]) for d in (f() if f else []) if d["session"] == session and d["cwd"])
    except Exception: return None      # StopIteration too: it is not among them
    return d if os.path.isabs(d) and os.path.isdir(d) else None


def pids(tool, session):
    """The processes of one running window, where the tool tells them."""
    f = {"claude": _claude, "agy": _agy, "grok": _grok}.get(tool)
    try: return [d["pid"] for d in f() if d["session"] == session and d["pid"]] if f else []
    except Exception: return []
