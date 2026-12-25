"""One team for each project: which folder counts as the project, who makes a team, and that projects stay apart. No model, no quota."""
import json, os, shlex, shutil, sqlite3, subprocess, sys, tempfile, time
from pathlib import Path
import harness
from harness import CLI, ROOT, check
from comms import paths, store

SESSION = {"CLAUDE_CODE_SESSION_ID": "0b6f1f0e-0000-4000-8000-000000000001"}      # made up
BOX = ["/usr/bin/sandbox-exec", "-p", '(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath "/private/tmp") (literal "/dev/null"))']


class World:
    """A home folder of its own, so that the real teams in ~/.comms are never touched."""
    def __init__(self):
        self.h = Path(tempfile.mkdtemp(prefix="comms-w-", dir="/tmp")).resolve(); self.old = os.environ.get("HOME"); self.up = set()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("COMMS", "CLAUDE", "CODEX", "MUSE", "GROK", "ANTIGRAVITY", "AI_AGENT"))} | {"HOME": str(self.h)}
    def dir(self, *p):
        d = self.h.joinpath(*p); d.mkdir(parents=True, exist_ok=True); return d
    def ask(self, code, cwd, **env):
        return subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); from comms import paths; print({code})"], cwd=cwd, env=self.env | env, capture_output=True, text=True, timeout=30).stdout.strip()
    def project(self, cwd): return self.ask("paths.project()", cwd)
    def team(self, cwd): return Path(self.ask("paths.team(paths.project())", cwd))
    def run(self, *a, cwd, pre=(), ok=True, env=None):
        p = subprocess.run([*pre, sys.executable, CLI, *map(str, a)], cwd=cwd, env=self.env | (env or {}), capture_output=True, text=True, timeout=60)
        if ok and p.returncode: raise AssertionError(f"comms {a} -> {p.returncode}: {p.stderr or p.stdout}")
        return p.returncode, p.stdout + p.stderr
    def trusted(self, cwd):
        """A running team for the project of cwd in which the test may speak as the person and start stand-ins."""
        t = self.team(cwd); s = store.Store(t)
        for k, v in {"human": "pat", "merge_quiet": 0.1, "merge_max": 0.4}.items(): s.set_conf(k, v)
        s.x("insert into config values('trust_as','1')"); s.db.close(); self.run("hub", "start", cwd=cwd); self.up.add(t); return t
    def close(self):
        for t in {*self.up, *(self.h / ".comms/teams").glob("*")}:
            if (t / "hub.pid").exists(): self.run("--home", t, "--as", "pat", "hub", "stop", cwd="/tmp", ok=False)
            try: os.kill(int((t / "hub.pid").read_text()), 15); time.sleep(0.5)
            except (OSError, ValueError): pass
            shutil.rmtree(paths.run_dir(t), ignore_errors=True)
        shutil.rmtree(self.h, ignore_errors=True)


def world(f):
    def g():
        w = World()
        try: return f(w)
        finally: w.close()
    g.__name__ = f.__name__; return g


def git(*a, cwd): subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "protocol.file.allow=always", *map(str, a)], cwd=cwd, check=True, capture_output=True)


@world
def test_a_folder_belongs_to_its_git_repository(w):
    r = w.dir("code", "app"); git("init", "-q", cwd=r); d = w.dir("code", "app", "src", "deep"); (d / "CLAUDE.md").write_text("x")
    for x in (r, r / "src", d): check(w.project(x) == str(r), w.project(x))


@world
def test_a_worktree_and_a_submodule_share_the_team_of_their_repository(w):
    r = w.dir("app"); lib = w.dir("lib")
    for x in (r, lib): git("init", "-q", cwd=x); git("commit", "-q", "--allow-empty", "-m", "a", cwd=x)
    far = w.h / "elsewhere"; git("worktree", "add", "-q", far, cwd=r); near = r / ".claude/worktrees/one"; git("worktree", "add", "-q", near, cwd=r); git("submodule", "add", "-q", lib, "vendor/lib", cwd=r)
    for x in (far, near, r / "vendor/lib"): check(w.team(x) == w.team(r), f"{x}: {w.project(x)}")
    check(w.team(lib) != w.team(r))


@world
def test_more_shapes_of_git(w):
    a = w.dir("app"); lib = w.dir("lib")
    for x in (a, lib): git("init", "-q", cwd=x); git("commit", "-q", "--allow-empty", "-m", "a", cwd=x)
    git("submodule", "add", "-q", lib, "vendor/lib", cwd=a); git("commit", "-q", "-m", "s", cwd=a); wt = w.h / "wt"; git("worktree", "add", "-q", wt, cwd=a); git("submodule", "update", "-q", "--init", cwd=wt)
    check(w.project(wt / "vendor/lib") == str(a), f"submodule in a worktree: {w.project(wt / 'vendor/lib')}")
    bare = w.h / "b.git"; git("clone", "-q", "--bare", a, bare, cwd=w.h); xs = [w.h / "bw1", w.h / "bw2"]; [git("worktree", "add", "-q", "-b", x.name, x, cwd=bare) for x in xs]; check(w.team(xs[0]) == w.team(xs[1]) == w.team(bare), "worktrees of a bare repository")
    pj = w.dir("pj"); git("clone", "-q", "--bare", a, pj / ".bare", cwd=w.h); (pj / ".git").write_text("gitdir: ./.bare\n"); git("worktree", "add", "-q", "-b", "feat", pj / "feat", cwd=pj); check(w.project(pj / "feat") == str(pj), w.project(pj / "feat")); check(w.project(pj) == str(pj), w.project(pj))


@world
def test_a_git_file_cannot_lead_into_another_project(w):
    a = w.dir("victim"); lib = w.dir("lib")
    for x in (a, lib): git("init", "-q", cwd=x); git("commit", "-q", "--allow-empty", "-m", "a", cwd=x)
    git("submodule", "add", "-q", lib, "vendor/lib", cwd=a); git("commit", "-q", "-m", "s", cwd=a); git("worktree", "add", "-q", w.h / "real", cwd=a); code = w.dir("code")
    for n, t in (("fake", f"{a}/.git"), ("fake2", f"{a}/.git/modules/vendor/lib"), ("fake3", f"{a}/.git/worktrees/real"), ("gone", "/gone/.git"), ("gone2", "/gone/.git/modules/lib"), ("empty", ""), ("up", "../../.git/modules/x")):
        d = code / n; d.mkdir(); (d / ".git").write_text(f"gitdir: {t}\n"); check(w.project(d) == str(d), f"{n} leads to {w.project(d)}")
    shutil.copytree(a / "vendor/lib", code / "copied"); check(w.project(code / "copied") == str(code / "copied"), w.project(code / "copied"))


@world
def test_a_new_repository_inside_a_project_is_a_project_of_its_own(w):
    a = w.dir("big"); w.trusted(a); b = w.dir("big", "clone"); git("init", "-q", cwd=b)
    check(w.project(b) == str(b), w.project(b)); check(w.project(w.dir("big", "notes")) == str(a))


@world
def test_without_git_a_marker_file_or_a_team_above_decides(w):
    a = w.dir("work", "plan"); (a / "AGENTS.md").write_text("x"); check(w.project(w.dir("work", "plan", "x", "y")) == str(a))
    b = w.dir("work", "loose"); d = w.dir("work", "loose", "reports", "one"); check(w.project(d) == str(d)); w.trusted(b); check(w.project(d) == str(b), w.project(d))


@world
def test_folders_that_only_hold_projects_never_count_for_them(w):
    for s in ("", "Desktop", "Documents"):
        top = w.dir(*filter(None, [s])); (top / "CLAUDE.md").write_text("x"); store.Store(w.team(top)).db.close(); p = w.dir(*filter(None, [s]), "thing")
        check(w.project(p) == str(p), f"{s}: {w.project(p)}"); check(w.project(top) == str(top))
    git("init", "-q", cwd=w.h); check(w.project(w.h / "Desktop/thing") == str(w.h / "Desktop/thing"))
    lib = Path(tempfile.mkdtemp(dir="/tmp")).resolve(); git("init", "-q", cwd=lib); git("commit", "-q", "--allow-empty", "-m", "a", cwd=lib); git("submodule", "add", "-q", lib, "code/proj", cwd=w.h); shutil.rmtree(lib); check(w.project(w.h / "code/proj") == str(w.h / "code/proj"), "a home folder under git took its submodule")


@world
def test_odd_names_and_ways_to_the_same_folder(w):
    a = w.dir("My Project (v2) ü"); b = w.dir("other", "My Project (v2) ü"); link = w.h / "link"; link.symlink_to(a)
    check(w.team(a) != w.team(b)); check(w.team(link) == w.team(a)); check(w.team(w.h / "my project (V2) ü") == w.team(a)); check(w.team(a).name.startswith("my-project-v2"), w.team(a).name)


@world
def test_only_join_spawn_and_hub_start_make_a_team(w):
    p = w.dir("new")
    for a in (["agents"], ["inbox"], ["send", "bob", "hi"], ["claim"], ["log"], ["board"], ["hub", "status"], ["hub", "stop"], ["leave"], ["config"], ["role", "add", "x"], ["wait", "--idle", "bob"]):
        c, o = w.run(*a, cwd=p, ok=False); check(c == 1, f"{a}: {c} {o}")
    c, o = w.run("agents", cwd=p, ok=False); check(str(p) in o and "comms join" in o, o); check(not (w.h / ".comms").exists(), "a look made something")
    c, o = w.run("--home", w.h / "typo", "agents", cwd=p, ok=False); check(c == 1 and "no team in" in o and not (w.h / "typo").exists(), o)
    c, o = w.run("teams", cwd=p); check("none" in o, o)
    for a in (["join", "ada"], ["join", "Not A Name", "--tool", "claude", "--session", "x"], ["join", "ada", "--tool", "claude"]): c, o = w.run(*a, cwd=p, ok=False); check(c == 1 and not (w.h / ".comms").exists(), f"a refused join made a team: {a} {o}")
    c, o = w.run("join", "ada", cwd=p, ok=False, env=SESSION); check((w.team(p) / "comms.db").exists(), o)
    check(paths.owner(w.team(p)) == p, "the team does not know its project")


@world
def test_a_sandbox_cannot_make_a_team_and_says_what_to_do(w):
    p = w.dir("new"); c, o = w.run("join", "ada", cwd=p, pre=BOX, ok=False, env=SESSION); check(c == 1 and "hub start" in o and f"cd {p} && " in o, o); check(not w.team(p).exists())
    line = o.split("without a sandbox: ")[1].strip(); subprocess.run(line, shell=True, cwd="/", env=w.env, check=True, capture_output=True, timeout=60); check(paths.owner(w.team(p)) == p, "the command it named made a team that does not know its project")


@world
def test_a_sandbox_leaves_a_stopped_hub_stopped(w):
    p = w.dir("one"); t = w.trusted(p); w.run("--as", "pat", "hub", "stop", cwd=p); check((t / "stopped").exists()); c, o = w.run("hub", "start", cwd=p, pre=BOX, ok=False); check(c == 1 and (t / "stopped").exists(), o)
    c, o = w.run("agents", cwd=p, ok=False); check(c == 1 and "stopped on purpose" in o, o); w.run("hub", "start", cwd=p); check(not (t / "stopped").exists()); w.run("agents", cwd=p)


@world
def test_two_projects_do_not_see_each_other(w):
    a, b = w.dir("one"), w.dir("two"); ta, tb = w.trusted(a), w.trusted(b); P = ("--as", "pat")
    for d in (a, b): w.run(*P, "spawn", "stub", "ada", "--role", "critic", "--cwd", d, cwd=d); w.run(*P, "spawn", "stub", "bob", "--cwd", d, cwd=d)
    c, o = w.run(*P, "ask", "role:critic", "SAY here", "--wait", "20", cwd=a); check("here" in o, o); w.run(*P, "send", "all", "SAY x", cwd=a); w.run(*P, "claim", "gpu:0", cwd=a); w.run(*P, "claim", "gpu:0", cwd=b)
    n = lambda t: sqlite3.connect(f"file:{t}/comms.db?mode=ro", uri=True).execute("select count(*) from message").fetchone()[0]
    check(n(ta) == 3, f"{n(ta)}"); check(n(tb) == 0, f"{n(tb)} messages reached the other project")
    sub = w.dir("one", "sub", "sub2"); c, o = w.run(*P, "agents", cwd=sub); check("ada" in o and "bob" in o, o)      # a task in a folder below shares the team


@world
def test_a_printed_command_works_from_any_folder(w):
    a = w.dir("one with space"); t = w.trusted(a); w.run("--as", "pat", "spawn", "stub", "ada", "--cwd", a, cwd=a); w.run("--as", "pat", "ask", "ada", "SAY y", "--wait", "20", cwd=a)
    sid = sqlite3.connect(f"file:{t}/comms.db?mode=ro", uri=True).execute("select session from agent where name='ada'").fetchone()[0]; seen = Path(f"/tmp/comms-stub/{sid}.jsonl").read_text(); cmd = paths.cli_command(t); check(json.dumps(cmd)[1:-1] in seen, cmd)
    p = subprocess.run(f"{cmd} --as pat agents", shell=True, cwd="/", env=w.env, capture_output=True, text=True); check("ada" in p.stdout, p.stderr)


@world
def test_join_tells_of_a_team_in_a_folder_above_or_below(w):
    low = w.dir("plan", "reports"); top = w.h / "plan"; w.trusted(low); w.trusted(w.dir("other")); w.trusted(top)
    w.run("--as", "pat", "join", "one", "--tool", "stub", "--session", "s1", cwd=top); r = json.loads(w.run("--as", "pat", "--json", "join", "two", "--tool", "stub", "--session", "s2", cwd=top)[1])
    check(r["project"] == str(top) and r["near"] == [{"project": str(low), "home": str(w.team(low))}], r); o = w.run("--as", "pat", "join", "six", "--tool", "stub", "--session", "s3", cwd=top)[1]; check(f"NOTE: {low} has a team" in o, o)


@world
def test_a_path_with_quotes_and_spaces_in_a_hint_works(w):
    x = w.h / "it's here"; o = w.run("--home", x, "agents", cwd=w.dir("p"), ok=False)[1]; line = o.split("`")[1]; subprocess.run(line, shell=True, cwd="/", env=w.env, check=True, capture_output=True, timeout=60); w.up.add(x); check((x / "comms.db").exists(), o)


@world
def test_a_linked_home_folder(w):
    link = Path(f"{w.h}-link"); link.symlink_to(w.h); p = w.dir("one"); e = {"HOME": str(link)}
    try: w.run("hub", "start", cwd=p, env=e); check("running" in w.run("hub", "status", cwd=p, env=e)[1]); check(json.loads(w.run("--json", "teams", cwd=p, env=e)[1])[0]["hub"] == "running"); w.run("hub", "status", cwd=p)
    finally: link.unlink()


@world
def test_who_may_look_into_the_folder_of_the_teams(w):
    p = w.dir("one"); mode = lambda x: oct(x.stat().st_mode & 0o777); w.run("--home", w.h / "own", "hub", "start", cwd=p); w.up.add(w.h / "own"); check(not (w.h / ".comms").exists()); w.run("--home", w.h / "own", "agents", cwd=p)
    t = w.trusted(p); check(mode(t) == "0o700"); far = w.dir("disk"); (far / "teams").mkdir(mode=0o755); far.chmod(0o755); q = World()
    try: (q.h / ".comms").mkdir(); (q.h / ".comms/teams").symlink_to(far / "teams"); r = q.dir("two"); q.run("hub", "start", cwd=r); x = next((far / "teams").iterdir()); check(mode(x) == "0o700" and mode(far) == "0o755", f"{mode(x)} {mode(far)}"); check("running" in q.run("hub", "status", cwd=r)[1]); q.run("hub", "start", cwd=r); os.kill(int((x / "hub.pid").read_text()), 15); time.sleep(1)
    finally: q.close()


@world
def test_a_spawn_with_a_team_of_its_own_and_no_other_teams(w):
    h = w.h / "own"; s = store.Store(h); s.set_conf("human", "pat"); s.x("insert into config values('trust_as','1')"); s.db.close(); w.up.add(h); p = w.dir("p"); w.run("--home", h, "--as", "pat", "spawn", "stub", "ada", "--cwd", p, cwd=p); check("ada" in w.run("--home", h, "agents", cwd=p)[1] and not (w.h / ".comms").exists())


@world
def test_a_folder_that_is_gone_or_closed(w):
    p = w.dir("one"); t = w.trusted(p); d = w.dir("gone"); py = shlex.join([sys.executable, CLI])
    sh = lambda c: subprocess.run(f"cd {shlex.quote(str(d))} && rmdir {shlex.quote(str(d))} && {c}; r=$?; mkdir -p {shlex.quote(str(d))}; exit $r", shell=True, env=w.env, capture_output=True, text=True, timeout=60)
    r = sh(f"{py} agents"); check(r.returncode == 1 and "Traceback" not in r.stderr and "the current folder is gone" in r.stderr, r.stderr)
    w.run("--as", "pat", "hub", "stop", cwd=p); r = sh(f"{py} --home {shlex.quote(str(t))} hub start"); check(r.returncode == 0 and "started" in r.stdout, r.stdout + r.stderr); check(paths.owner(t) == p, "the project of the team changed")
    q = w.dir("shut", "in"); w.trusted(q); os.chmod(w.h / "shut", 0)
    try: r = {x["project"] for x in json.loads(w.run("--json", "teams", cwd=p)[1])}; check(r == {str(p), str(q)}, r)
    finally: os.chmod(w.h / "shut", 0o755)


@world
def test_the_project_file_is_made_again_when_it_is_empty(w):
    p = w.dir("日本"); e = {"LC_ALL": "en_US.ISO8859-1"}; w.run("hub", "start", cwd=p, env=e); t = w.team(p); check(paths.owner(t) == p, paths.owner(t)); w.run("--home", t, "hub", "status", cwd=p)
    (t / "project").write_text(""); check(paths.owner(t) is None); os.kill(int((t / "hub.pid").read_text()), 15); time.sleep(1.5); w.run("agents", cwd=p); check(paths.owner(t) == p)


@world
def test_teams_lists_every_project_and_starts_nothing(w):
    a, b = w.dir("one"), w.dir("two"); w.trusted(a); tb = w.trusted(b); w.run("--as", "pat", "spawn", "stub", "ada", "--cwd", a, cwd=a); w.run("--as", "pat", "send", "ada", "SAY z", cwd=a); w.run("--as", "pat", "hub", "stop", cwd=b); b.rename(w.h / "moved")
    r = {x["project"]: x for x in json.loads(w.run("--json", "teams", cwd="/")[1])}; check(r[str(a)]["hub"] == "running", r); check(r[f"{b} (folder is gone)"]["hub"] == "stopped", r); check(not (tb / "hub.pid").exists())
    r = {x["project"]: x for x in json.loads(w.run("--json", "teams", cwd="/", pre=BOX)[1])}; check(r[str(a)]["hub"] == "running" and r[f"{b} (folder is gone)"]["hub"] == "stopped", f"in a sandbox: {r}")
    (tb / "hub.pid").write_text("1"); check({x["home"]: x for x in json.loads(w.run("--json", "teams", cwd="/")[1])}[str(tb)]["hub"] == "stopped", "another program with the old number of the hub was taken for it")


@world
def test_the_person_keeps_the_name_the_team_was_made_with(w):
    p = w.dir("old"); t = w.team(p); s = store.Store(t); s.x("insert into agent(name,tool,kind,state,created,nonce) values('matt','person','human','here',0,'')"); s.db.close(); w.run("hub", "start", cwd=p)
    check(json.loads(w.run("--json", "config", cwd=p)[1])["human"] == "matt"); q = w.dir("fresh"); w.run("hub", "start", cwd=q); n = json.loads(w.run("--json", "config", cwd=q)[1])["human"]
    from comms.hub import person
    check(n == person() and store.DEFAULTS["human"] != "matt", n)


@world
def test_many_callers_at_once_are_not_turned_away(w):
    import errno, socket
    if int(subprocess.run(["/usr/sbin/sysctl", "-n", "kern.ipc.somaxconn"], capture_output=True, text=True).stdout) < 300: return "skipped: this system allows only short lines"
    p = w.dir("one"); t = w.trusted(p); xs = [socket.socket(socket.AF_UNIX) for _ in range(200)]; no = 0
    for s in xs: s.setblocking(False); no += s.connect_ex(str(paths.run_dir(t) / "hub.sock")) == errno.ECONNREFUSED
    for s in xs: s.close()
    check(no == 0, f"{no} of 200 refused"); w.run("agents", cwd=p)


@world
def test_an_old_python_hands_over_to_a_new_one(w):
    if not os.path.exists("/usr/bin/python3"): return "skipped: no system Python"
    p = subprocess.run([CLI, "teams"], env={"HOME": str(w.h), "PATH": "/usr/bin:/bin"}, cwd=w.h, capture_output=True, text=True, timeout=60); check(p.returncode == 0 and "none" in p.stdout, p.stdout + p.stderr)
    fake = w.dir("bin") / "python3"; fake.write_text("#!/bin/sh\nexit 1\n"); fake.chmod(0o755)
    for bad in ("x1", "x2"):      # a broken program and a folder in front of a good one
        b = w.dir(bad); (b / "python3").mkdir() if bad == "x1" else ((b / "python3").write_bytes(b"\x7fjunk"), (b / "python3").chmod(0o755))
    p = subprocess.run(["/usr/bin/python3", CLI, "teams"], env={"HOME": str(w.h), "PATH": f"{w.h}/x1:{w.h}/x2:/usr/bin"}, cwd=w.h, capture_output=True, text=True, timeout=60); check(p.returncode == 0, p.stderr)
    src = Path(CLI).read_text().replace('"/opt/homebrew/bin", "/usr/local/bin"', f'"{w.h}/bin"'); x = w.h / "bin/comms"; x.write_text(src)
    p = subprocess.run(["/usr/bin/python3", str(x), "teams"], env={"HOME": str(w.h), "PATH": f"{w.h}/bin"}, cwd=w.h, capture_output=True, text=True, timeout=60)
    check(p.returncode == 1 and "3.12 or newer" in p.stderr, p.stdout + p.stderr)
    (w.h / "bin/python3.15").symlink_to(sys.executable); p = subprocess.run(["/usr/bin/python3", str(x), "--help"], env={"HOME": str(w.h), "PATH": f"{w.h}/bin"}, cwd=w.h, capture_output=True, text=True, timeout=60); check("3.12 or newer" not in p.stderr, "a version that came later is found too: " + p.stderr)


@world
def test_tools_that_are_not_installed(w):
    e = {"PATH": "/usr/bin:/bin"}; r = {x["tool"]: x.get("note") for x in json.loads(w.run("--json", "usage", cwd=w.h, env=e)[1])}; check(r["codex"] == r["muse"] == r["agy"] == "not installed" and "type /usage" in r["claude"], r)
    p = w.dir("p"); w.trusted(p); w.run("--as", "pat", "hub", "stop", cwd=p); subprocess.run([sys.executable, CLI, "hub", "start"], cwd=p, env=w.env | e, check=True, capture_output=True); o = w.run("discover", cwd=p)[1]; check("Traceback" not in o and "Errno" not in o, o)


@world
def test_an_agent_whose_folder_is_gone_says_so(w):
    p = w.dir("p"); t = w.trusted(p); d = w.dir("work"); w.run("--as", "pat", "spawn", "stub", "ada", "--cwd", d, cwd=p); w.run("--as", "pat", "ask", "ada", "SAY hi", "--wait", "20", cwd=p); w.run("--as", "pat", "stop", "ada", cwd=p); d.rename(w.h / "moved"); w.run("--as", "pat", "send", "ada", "SAY hi", cwd=p); w.run("--as", "pat", "start", "ada", cwd=p); q = lambda: sqlite3.connect(f"file:{t}/comms.db?mode=ro", uri=True).execute("select state, reason from agent where name='ada'").fetchone(); end = time.time() + 40
    while time.time() < end and "is gone" not in (q()[1] or ""): time.sleep(0.2)
    check(f"its folder {d} is gone" in (q()[1] or ""), q())


@world
def test_the_hub_finds_tools_even_if_it_was_started_with_a_short_path(w):
    p = w.dir("one"); t = w.team(p); subprocess.run([CLI, "hub", "start"], env={"HOME": str(w.h), "PATH": "/usr/bin:/bin"}, cwd=p, check=True, capture_output=True, timeout=60); pid = int((t / "hub.pid").read_text())
    e = subprocess.run(["/bin/ps", "-Eww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout; path = e.partition(" PATH=")[2].split(" ")[0]
    if not path: return "skipped: macOS hides the environment"
    check(path.startswith("/usr/bin:/bin:") and "/opt/homebrew/bin" in path and f"{w.h}/.local/bin" in path, path)


if __name__ == "__main__": sys.exit(harness.main(sys.modules[__name__]))
