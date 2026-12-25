"""Helpers: every test gets its own folder, hub and stub agents, and goes through the real command line."""
import json, os, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent; sys.path.insert(0, str(ROOT))
from comms import paths, store
CLI = str(ROOT / "bin" / "comms")


class Team:
    def __init__(self, trust=1, prefix="comms-t-", **conf):
        self.home = Path(tempfile.mkdtemp(prefix=prefix, dir="/tmp")).resolve(); s = store.Store(self.home)
        s.x("insert into config values('trust_as',?)", str(trust))
        for k, v in {"human": "matt", "merge_quiet": 0.15, "merge_max": 0.6, **conf}.items(): s.set_conf(k, v)
        s.db.close(); self.env = {k: v for k, v in os.environ.items() if k != "COMMS_ID"}; self.run("hub", "start")

    def run(self, *a, as_=None, ok=True, json_=False, pre=(), timeout=60, inp=None, env=None):
        p = subprocess.run([*pre, sys.executable, CLI, "--home", str(self.home), *(["--as", as_] if as_ else []), *(["--json"] if json_ else []), *map(str, a)],
                           capture_output=True, text=True, timeout=timeout, input=inp, env=env or self.env)
        if ok and p.returncode and not (json_ and p.returncode in (3, 4)): raise AssertionError(f"comms {a} -> {p.returncode}: {p.stderr or p.stdout}")
        return json.loads(p.stdout) if json_ and ok else (p.stdout + p.stderr)

    def m(self, *a, **k): return self.run(*a, as_="matt", **k)
    def mj(self, *a, **k): return self.run(*a, as_="matt", json_=True, **k)
    def spawn(self, *names, **k):
        for n in names: self.m("spawn", "stub", n, "--cwd", str(self.home), *[x for r in k.get("role", []) for x in ("--role", r)], *k.get("args", []))
    def q(self, sql, *a):
        import sqlite3
        d = sqlite3.connect(f"file:{self.home}/comms.db?mode=ro", uri=True, timeout=10); d.row_factory = sqlite3.Row
        try: return [dict(r) for r in d.execute(sql, a)]
        finally: d.close()
    def state(self, mid, agent=None): return self.q("select * from delivery where msg=?" + (" and agent=?" if agent else ""), mid, *([agent] if agent else []))[0]
    def until(self, f, t=12, what=""):
        end = time.time() + t
        while time.time() < end:
            r = f()
            if r: return r
            time.sleep(0.05)
        raise AssertionError(f"not reached in {t} s: {what or f}\n" + self.m("log", "--limit", 25, ok=False))
    def done(self, mid, agent=None, t=12): return self.until(lambda: (lambda d: d if d["state"] == "done" else None)(self.state(mid, agent)), t, f"{mid} done")
    def inputs(self, name):
        """What the stub's model really received, from the stub's own record."""
        sid = self.q("select session from agent where name=?", name)[0]["session"]
        f = Path(f"/tmp/comms-stub/{sid}.jsonl")
        return [json.loads(l) for l in f.read_text().splitlines()] if sid and f.exists() else []
    def times_seen(self, name, mid): return sum(f"[comms {mid} " in r["text"] for r in self.inputs(name) if r.get("kind", "input") == "input")
    def turns(self, name): return self.q("select * from turn where agent=? order by id", name)
    def hub_pid(self): return int((self.home / "hub.pid").read_text())
    def kids(self): return [int(x) for x in subprocess.run(["pgrep", "-P", str(self.hub_pid())], capture_output=True, text=True).stdout.split()]
    def bugs(self): return self.q("select agent, detail from event where what='bug'")
    def close(self):
        try: pid = self.hub_pid()
        except (OSError, ValueError): pid = None
        try: self.m("hub", "stop", ok=False)
        except Exception: pass
        if pid:      # where --as is not trusted, the command above is refused: end this hub by its own pid
            try:
                os.kill(pid, signal.SIGTERM)
                for _ in range(150): os.kill(pid, 0); time.sleep(0.1)
            except ProcessLookupError: pass
        sids = [r["session"] for r in self.q("select session from agent where tool='stub'") if r["session"]]
        for s in sids: Path(f"/tmp/comms-stub/{s}.jsonl").unlink(missing_ok=True); shutil.rmtree(f"/tmp/comms-stub/{s}", ignore_errors=True)
        shutil.rmtree(paths.run_dir(self.home), ignore_errors=True); shutil.rmtree(self.home, ignore_errors=True)


def check(x, why=""):
    if not x: raise AssertionError(why or "check failed")


def short(e):
    import traceback
    f = [x for x in traceback.extract_tb(e.__traceback__) if "test_" in x.filename]
    return (f"      line {f[-1].lineno}: {f[-1].line[:200]}\n" if f else "") + f"      {type(e).__name__}: {e}"[:1500]


def main(mod):
    """Run all test_* functions of a module in parallel. Usage: file.py [name part ...]"""
    from concurrent.futures import ThreadPoolExecutor
    import traceback
    tests = [(n, f) for n, f in vars(mod).items() if n.startswith("test_") and (len(sys.argv) < 2 or any(p in n for p in sys.argv[1:]))]
    def one(nf):
        t0 = time.time()
        try: r = nf[1](); return nf[0], True, r or "", time.time() - t0
        except Exception as e: return nf[0], False, short(e), time.time() - t0
    t0 = time.time()
    with ThreadPoolExecutor(8) as ex: res = list(ex.map(one, tests))
    for n, ok, r, dt in res: print(f"{'pass' if ok else 'FAIL'}  {n[5:].replace('_', ' '):<62} {dt:5.1f}s  {r if ok else ''}" + ("" if ok else "\n" + r))
    bad = sum(not r[1] for r in res); print(f"\n{len(res) - bad} passed, {bad} failed, {time.time() - t0:.0f} s"); return 1 if bad else 0


def team(trust=1, **conf):
    """Decorator: give the test a fresh team, close it afterwards, and fail on any internal error."""
    def deco(f):
        def g():
            t = Team(trust, **conf)
            try:
                r = f(t); b = t.bugs(); check(not b, f"internal errors: {b}"); return r
            finally: t.close()
        g.__name__ = f.__name__; return g
    return deco
