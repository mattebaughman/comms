"""Plan limits of each tool, read without a model call."""
import json, os, shutil, subprocess, time


def _t(ts): return time.strftime("%a %b %d %H:%M", time.localtime(ts)) if ts else None


def _codex():
    from .drivers.codex import Codex
    c = Codex({"name": "usage", "tool": "codex", "session": None, "cwd": "/", "nonce": "", "shared": 0}, lambda *x, **k: None, {"log": lambda *x: None, "home": ""})
    c.connect()
    try: r = c.call("account/rateLimits/read", {}, 15)
    finally: c.close()
    out = []
    for k in ("primary", "secondary"):
        w = (r.get("rateLimits") or {}).get(k)
        if w: out.append({"tool": "codex", "window": f"{w.get('windowDurationMins', 0) // 60} h", "used": f"{w.get('usedPercent')}%", "resets": _t(w.get("resetsAt"))})
    n = (r.get("rateLimitResetCredits") or {}).get("availableCount")
    if out and n: out[0]["note"] = f"{n} unused reset credit(s); using one is the person's choice"
    return out


def _claude():
    from .drivers.base import claude_dir; f = os.path.join(claude_dir(), "usage_meter", "usage.json")
    if not os.path.exists(f): return [{"tool": "claude", "note": "not readable from outside; type /usage inside claude"}]      # Claude Code does not write this file itself; a status line script can
    d = json.load(open(f))
    age = (time.time() - d.get("fetched_at", 0)) / 60
    return [{"tool": "claude", "window": " ".join(x for x in (l["kind"].replace("_", " "), l.get("model")) if x), "used": f"{l['used_percentage']}%",
             "resets": _t(l.get("resets_at")), "note": f"read {age:.0f} min ago"} for l in d["limits"]]


def _run(*argv): return subprocess.run(argv, capture_output=True, text=True, timeout=25, env={**os.environ, "MUSE_NO_AUTO_UPDATE": "1"}).stdout


def _muse():
    r = json.loads(_run("muse", "usage", "--json")); d = r.get("allowance")
    if not d: return [{"tool": "muse", "note": " ".join(f"not known now: {r.get('reason') or 'no reason given'}. {r.get('hint') or ''}".split())[:160]}]      # for example before the first call in a new 5-hour window
    return [{"tool": "muse", "window": n, "used": f"{d[k]['usedPercent']}%", "resets": _t(d[k]["resetsAtMs"] / 1000)} for k, n in (("window", "5 h"), ("weekly", "weekly")) if d.get(k)]


def _agy():
    out = []
    for l in json.loads(_run("agy", "usage", "--json"))["response"].splitlines():
        p = l.split("\t")
        if len(p) >= 3 and p[2].endswith("%"): out.append({"tool": "agy", "window": f"{p[0]}, {p[1].replace(' Limit Remaining', '').lower()}", "used": f"{100 - int(p[2][:-1])}%", "resets": p[3] if len(p) > 3 else ""})
    return out


def usage():
    from concurrent.futures import ThreadPoolExecutor
    def one(f):
        if f is not _claude and not shutil.which(f.__name__[1:]): return [{"tool": f.__name__[1:], "note": "not installed"}]
        try: return f() or [{"tool": f.__name__[1:], "note": "nothing found"}]
        except Exception as e: return [{"tool": f.__name__[1:], "note": f"could not read: {e!r}"[:160]}]
    with ThreadPoolExecutor(4) as ex: rows = [r for x in ex.map(one, (_claude, _codex, _muse, _agy)) for r in x]
    return rows + [{"tool": "grok", "note": "not readable from outside; type /usage inside grok"}]
