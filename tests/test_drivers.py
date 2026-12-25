"""The five drivers against scripted stand-ins that do what the real tools do at awkward moments: late or lost steers, slow replies, refusals,
text outside a turn. Free, about 50 s.   usage: test_drivers.py [SCENARIO ...]"""
import json, os, shutil, signal, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path
HERE = Path(__file__).resolve().parent; ALL = {}
def case(tool, **env): return lambda f: ALL.setdefault(f.__name__, (f, tool, env)) and f


def until(f, s, what):
    end = time.time() + s
    while time.time() < end:
        r = f()
        if r: return r
        time.sleep(0.02)
    raise AssertionError(f"not reached in {s} s: {what}")


class Case:
    def __init__(self, tool):
        self.fh = FH; self.t = Team(dup_window=0, wakes_per_hour=100000); self.n = "gg"
        if tool: self.t.m("spawn", tool, "gg", "--cwd", FH); self.idle()
    def op(self, name, as_="matt", **a):
        s = socket.socket(socket.AF_UNIX); s.settimeout(60); s.connect(str(paths.run_dir(self.t.home) / "hub.sock")); s.sendall((json.dumps({"op": name, "args": a, "as": as_, "env": {}}) + "\n").encode()); b = b""
        while not b.endswith(b"\n"): b += s.recv(1 << 20)
        r = json.loads(b); assert "ok" in r, r; return r["ok"]
    def ask(self, body, mode="queue", to=None): return self.op("send", to=[to or self.n], body=body, kind="request", mode=mode)["id"]
    def answer(self, m): return "|".join(r["body"] for r in self.t.q("select body from message where reply_to=? and kind='reply'", m))
    def seen(self, m, s=8): until(lambda: self.op("status", id=m)["deliveries"][0]["state"] in ("seen", "done"), s, f"{m} seen; {self.t.state(m)}")      # Grok and agy report nothing: the hub looks when it is asked
    def gives(self, m, want, s=10): until(lambda: self.answer(m), s, f"answer to {m}: {self.t.state(m)} {self.state()}"); time.sleep(0.2); assert self.answer(m) == want, f"{m}: {self.answer(m)!r}, not {want!r}"
    def state(self): return self.t.q("select state from agent where name=?", self.n)[0]["state"]
    def idle(self, s=6): until(lambda: self.state() == "idle", s, f"idle, it is {self.state()}")
    def peer(self): return Path(FH + "/peer.log").read_text() if os.path.exists(FH + "/peer.log") else ""


@case("grok", ORDER="reply-first")
def grok_message_that_came_too_late(c): a = c.ask("W=1 A=old"); c.seen(a); time.sleep(0.4); b = c.ask("W=0.5 A=new MISS", "steer"); c.gives(a, "old"); c.gives(b, "new"); c.idle()
@case("grok")
def grok_record_is_written_later(c): a = c.ask("W=1.5 A=old"); c.seen(a); time.sleep(0.5); b = c.ask("A=joined SLOWREC", "steer"); c.gives(a, "old+joined"); c.gives(b, "old+joined"); c.idle()
@case("grok")
def grok_reads_a_steer_after_the_turn(c): a = c.ask("W=1 A=old"); c.seen(a); time.sleep(0.5); b = c.ask("W=0.5 A=new LAG", "steer"); c.gives(a, "old"); c.gives(b, "new"); c.idle()
def two_late(c):
    a = c.ask("W=1.2 A=old"); time.sleep(0.6); b = c.ask("W=0.5 A=first MISS", "steer"); d = c.ask("W=0.5 A=second MISS", "steer"); c.gives(a, "old"); c.gives(b, "first"); c.gives(d, "second"); e = c.ask("W=0.3 A=third"); c.gives(e, "third"); c.idle()
@case("grok")
def grok_two_late_messages(c): two_late(c)
@case("grok", REAL="1")
def grok_two_late_messages_as_recorded(c): two_late(c)
@case("grok")
def grok_refuses_a_steer(c): a = c.ask("W=2 A=old"); c.seen(a); b = c.ask("W=0.5 A=steered NOINTER", "steer"); d = c.ask("W=0.3 A=queued"); c.gives(a, "old", 15); until(lambda: c.answer(b) and c.answer(d), 25, "answers after the refusal"); assert "steered" in c.answer(b) and "queued" in c.answer(d); c.idle()
@case(None)
def grok_window_with_a_turn_of_the_person(c):
    ld = FH + "/leader.sock"; L = socket.socket(socket.AF_UNIX); L.bind(ld); L.listen(5); os.makedirs(FH + "/.grok", exist_ok=True); json.dump([{"session_id": "G", "cwd": FH}], open(FH + "/.grok/active_sessions.json", "w")); c.n = "gw"
    c.t.m("join", "gw", "--tool", "grok", "--session", "G", "--leader", ld); a = c.ask("W=0.2 A=hello"); c.seen(a); c.idle(); open(FH + "/go", "w").close(); until(lambda: c.state() == "busy", 3, "the hub sees the turn of the person"); t0 = time.time(); u = c.ask("W=0.2 A=stop", "now"); c.seen(u, 4); assert "cancelled" in c.peer(), "the turn of the person was not stopped"


def noticed(c, m, s=7): until(lambda: c.t.q("select state from delivery where msg=?", m)[0]["state"] in ("seen", "done"), s, f"the hub noticed by itself that {m} was read: {c.t.state(m)}")      # reads the store: asking the hub would make it look
@case(None)
def codex_window_with_only_a_queue(c):
    d = Path(FH + "/.codex/sessions/2026/01/01"); d.mkdir(parents=True); rec = d / "rollout-x-Q1.jsonl"; rec.write_text("{}\n"); c.n = "qw"; c.t.m("join", "qw", "--tool", "codex", "--session", "Q1")
    a = c.op("send", to=["qw"], body="for your list", kind="info", mode="queue")["id"]; until(lambda: a in c.peer(), 5, "handed to the queue command"); time.sleep(1); assert c.t.q("select state from delivery where msg=?", a)[0]["state"] == "accepted"
    with rec.open("a") as f: f.write(json.dumps({"type": "response_item", "text": f"[comms {a} | from matt]"}) + "\n")
    noticed(c, a); b = c.ask("a question"); until(lambda: b in c.peer(), 5, "handed over")
    with rec.open("a") as f: f.write(json.dumps({"type": "response_item", "text": f"[comms {b} | from matt]"}) + "\n")
    noticed(c, b); x = c.t.m("status", b); assert "does not show when it is finished" in x and "finished turn" not in x, x


@case("codex")
def codex_keeps_no_copy_of_the_key(c): assert "app-server -c features.shell_snapshot=false" in c.peer(), c.peer()      # its shell snapshot would hold COMMS_ID, and every sandbox may read that file


@case("claude")
def claude_command_outside_its_process_tree(c):
    """In a sandbox its session id proves nothing, because everybody can read it. Its key does."""
    from test_trust import detached, rogue
    a = c.t.q("select * from agent where name='gg'")[0]; k = until(lambda: subprocess.run(["/bin/ps", "eww", "-o", "command=", "-p", str(a["pid"])], capture_output=True, text=True).stdout.partition("COMMS_ID=")[2], 5, "the key in its environment").split()[0]; c.t.spawn("bob"); sid = {"CLAUDE_CODE_SESSION_ID": a["session"]}
    r = rogue(c.t, f'for w, G in (("socket", S), ("file", F)): say(w, G("send", {sid!r}, to=["bob"], body="x", kind="info"))'); assert "error" in r["socket"] and "error" in r["file"], r
    for net in (True, False): r = detached(c.t, {**sid, "COMMS_ID": k}, ["send", "bob", f"finished {net}"], ["role", "add", f"r{net}".lower()], net=net); assert [x[0] for x in r] == [0, 0], r
    assert [x["weak"] for x in c.t.q("select weak from message where sender='gg' and dest='bob'")] == [0, 0]


@case("muse", SCEN="late")
def muse_reply_after_the_end(c): a = c.ask("W=2 A=old"); c.seen(a); b = c.ask("W=0.5 A=new LATE", "steer"); c.gives(a, "old"); c.gives(b, "new"); c.idle()
@case("muse", SCEN="late2")
def muse_reply_after_the_next_start(c): a = c.ask("W=2 A=old"); c.seen(a); b = c.ask("W=0.5 A=new LATE", "steer"); c.gives(a, "old"); c.gives(b, "new"); c.idle()
@case("muse")
def muse_steer_that_was_not_read(c): a = c.ask("W=2 A=old"); c.seen(a); b = c.ask("W=0.5 A=new UNREAD", "steer"); c.gives(a, "old"); c.gives(b, "new"); c.idle()
@case("muse")
def muse_slow_acknowledgement(c): a = c.ask("W=36 A=long SLOWACK"); c.seen(a, 40); c.gives(a, "long", 45); b = c.ask("W=0.3 A=next"); c.gives(b, "next"); assert c.peer().count("A=long") <= 1 and c.t.state(a)["attempts"] == 1, c.t.state(a)
@case("muse", SCEN="own")
def muse_starts_a_turn_of_its_own(c): c.ask("W=1 A=question OWN"); time.sleep(1.2); b = c.ask("W=0.5 A=urgent", "now"); c.gives(b, "urgent", 6)
def gg_asks(c, to, body): return c.op("send", "gg", to=[to], body=body, kind="request")["id"]
@case("muse")
def muse_late_mail_brings_only_its_own_note(c):
    """A turn that begins with late mail was not told what the turn before was told: that its final message answers a held request."""
    c.t.spawn("bb", "cc"); a = c.ask("W=1 A=interim"); c.seen(a); gg_asks(c, "bb", "SLEEP 1.8\nSAY W=2 A=port8080"); until(lambda: c.t.state(a)["waits"], 5, "held"); re = lambda n: c.t.q("select id from message where sender=? and kind='reply'", n)
    until(lambda: re("bb"), 10, "bb answers"); c.seen(re("bb")[0]["id"]); gg_asks(c, "cc", "SLEEP 3.5\nSAY A=root"); b = c.ask("W=4 A=noon UNREAD", "steer"); until(lambda: c.answer(a), 12, "an answer"); assert "noon" in c.answer(b), c.answer(b)
    x = [m["params"]["input"][0]["text"] for _, d, m in map(json.loads, (c.t.home / "wire/gg.jsonl").read_text().splitlines()) if d == ">" and m.get("method") == "turn/start"]; assert any(f"comms {re('cc')[0]['id']} " in y and f"your answer to {a}" in y for y in x), f"{a} was answered with {c.answer(a)!r} by a turn that did not know it"
@case("muse")
def muse_note_in_late_mail_is_not_for_the_turn_before(c):
    c.t.spawn("bb"); a = c.ask("W=0.5 A=first"); c.seen(a); q = gg_asks(c, "bb", "SLEEP 20"); until(lambda: c.t.state(a)["waits"], 5, "held"); b = c.ask("W=2.5 A=second"); c.seen(b); c.op("close", "gg", id=q); d = c.ask("W=0.5 A=third UNREAD", "steer"); c.gives(b, "second"); c.gives(d, "third"); c.gives(a, "first")


def outage(c, how):
    c.t.m("role", "add", "rev", "gg"); a = c.ask("W=0.1 A=warm"); c.gives(a, "warm"); f = Path(FH + how); f.touch(); a = c.ask("W=0.1 A=one"); time.sleep(3); assert c.state() == "idle", f"it is {c.state()} although nothing runs"
    f.unlink(); c.gives(a, "one", 25); c.idle(); b = c.ask("W=0.1 A=role", to="role:rev"); c.gives(b, "role")
@case("codex")
def codex_refuses_a_turn(c): outage(c, "/refuse")
@case("codex")
def codex_turn_fails(c): outage(c, "/turnfail")


@case("claude", GAP="1.5")
def claude_stop_between_two_turns(c):
    a = c.ask("W=1.5 A=old"); c.seen(a); b = c.ask("W=1 A=steered", "steer"); until(lambda: "result old" in c.peer(), 5, "first result"); time.sleep(0.3); u = c.ask("W=0.3 A=urgent", "now"); c.gives(u, "urgent"); until(lambda: c.answer(b), 10, "answer to the steer"); assert "old" in c.answer(a) and "steered" in c.answer(b), (c.answer(a), c.answer(b)); c.idle()
@case("claude", IDLEGAP="1")
def claude_stop_before_the_idle_report(c): a = c.ask("W=1 A=old"); c.seen(a); until(lambda: "result old" in c.peer(), 5, "result"); time.sleep(0.2); u = c.ask("W=0.5 A=urgent", "now"); c.gives(a, "old"); c.gives(u, "urgent"); c.idle()


@case("agy")
def agy_plan_limit_after_some_text(c): a = c.ask("QUOTA TALK"); until(lambda: c.t.q("select 1 from event where what='limit reached'"), 5, "limit noticed"); time.sleep(1); assert c.peer().count("prompt") == 1 and c.t.state(a)["state"] == "stored", (c.peer(), c.t.state(a))
def rules(c, n, x):
    """Start an agent while the person's own agy settings allow things without a question. What does the agent get?"""
    p = Path(FH + "/.gemini/antigravity-cli"); p.mkdir(parents=True, exist_ok=True); (p / "settings.json").write_text(json.dumps({"model": "M", "toolPermission": "always-proceed", "permissions": {"allow": ["command(python3 -I)", "write_file(/)"], "deny": ["command(rm)"]}}))
    d = Path(FH) / n; d.mkdir(); c.t.m("spawn", "agy", n, "--cwd", d, "--access", x); until(lambda: c.t.q("select state from agent where name=?", n)[0]["state"] == "idle", 6, "started"); return json.loads((c.t.home / "agy" / n / "settings.json").read_text()), str(d)
@case("agy")
def agy_does_not_inherit_allow_rules(c):
    s, d = rules(c, "ww", "write"); P = s["permissions"]; root = Path(__file__).resolve().parent.parent
    assert P == {"allow": [f"write_file({d})", f"read_file({root}/bin)", f"read_file({root}/comms)", f"read_file({c.t.home}/res)"], "ask": ["command(*)"], "deny": ["command(rm)"]} and s["model"] == "M" and s["toolPermission"] == "request-review", s
    s, _ = rules(c, "rr", "read"); assert s["permissions"] == {"allow": [], "ask": ["command(*)"], "deny": ["command(rm)"]}, s
    q = Path(FH) / "a*b"; q.mkdir(); c.t.m("spawn", "agy", "pp", "--cwd", q); f = c.t.home / "agy/pp/settings.json"; until(f.exists, 5, "settings"); assert not [x for x in json.loads(f.read_text())["permissions"]["allow"] if x.startswith("write")]
@case(None, SCEN="ownrules")
def agy_that_ignores_its_settings_is_not_used(c): c.t.m("spawn", "agy", "gg", "--cwd", FH, ok=False); until(lambda: c.t.q("select 1 from event where agent='gg' and detail like '%did not use the settings%'"), 8, "refused"); assert c.state() != "idle", c.state()
@case(None)
def agy_may_not_leave_its_sandbox(c):
    from comms.drivers.acp import Agy
    d = Agy.__new__(Agy); d.ctx = {"cli_path": "/x/bin/comms"}
    for acc, cmd, out, want in [("write", "rm x", 0, 1), ("write", "rm x", 1, 0), ("write", "/x/bin/comms whoami", 0, 1), ("write", "/x/bin/comms whoami", 1, 0), ("read", "/x/bin/comms whoami", 0, 1), ("read", "/x/bin/comms whoami; rm x", 0, 0), ("read", "ls", 0, 0), ("full", "rm x", 1, 1)]:
        d.a = {"access": acc, "cwd": "/tmp"}; assert d.allow({"kind": "execute", "rawInput": {"CommandLine": cmd, "BypassSandbox": bool(out)}}) == bool(want), (acc, cmd, out)
    for loc, diff, want in ((["/tmp/a"], [], 1), (["/tmp/a", "/etc/b"], [], 0), (["/tmp/a"], ["/etc/b"], 0), (["a"], [], 0), ([], [], 0), ([None], [], 0), (["/tmp/../etc/b"], [], 0)):
        d.a = {"access": "write", "cwd": "/tmp"}; x = {"kind": "edit", "locations": [{"path": p} if p else {} for p in loc], "content": [{"type": "diff", "path": p} for p in diff]}
        assert d.allow(x) == bool(want), x; d.a["access"] = "read"; assert not d.allow(x)
def claude_in(c, n, cfg, *more, local=None):
    d = Path(FH) / n / "sub"; d.mkdir(parents=True); (d.parent / ".claude").mkdir(); (d.parent / ".claude/settings.json").write_text(cfg)
    if local: (d / ".claude").mkdir(); (d / ".claude/settings.local.json").write_text(local)
    c.t.m("spawn", "claude", n, "--cwd", d, *more); look = lambda: next((x for x in c.peer().split(" claude start ") if f"-n {n} " in x), None)
    until(lambda: look() or c.t.q("select 1 from agent where name=? and state!='starting' and reason is not null", n), 8, "started or refused"); return look(), (c.t.q("select reason from agent where name=?", n)[0]["reason"] or "")
@case(None)
def codex_warns_about_saved_approvals(c):
    d = Path(FH) / ".codex/rules"; d.mkdir(parents=True, exist_ok=True); f = d / "default.rules"; w = lambda n, *more: c.t.m("--json", "spawn", "codex", n, "--cwd", FH, *more)
    f.write_text('# prefix_rule(pattern=["x"], decision="allow")\nprefix_rule(pattern=["rm"], decision="forbidden")\n'); assert "approved for good" not in w("a1", "--access", "read")
    f.write_text(f.read_text() + 'prefix_rule(\n    pattern=["ps", "-ax"],\n    decision="allow",\n)\nprefix_rule(pattern=["ls"])\n'); assert w("a2", "--access", "read").count("default.rules") == 1 and "approved for good" in w("a3"); assert "approved for good" not in w("a4", "--access", "full")
@case(None)
def claude_is_boxed_whatever_was_approved_before(c):
    old = '{"permissions": {"allow": ["Bash(python3 *)", "Edit", "Write(//**)"], "additionalDirectories": ["/"]}}'      # approvals saved locally are not loaded
    a, _ = claude_in(c, "aa", '{"model": "x", "permissions": {"allow": ["Bash(git *)", "WebFetch"]}}', local=old); assert " Bash --setting-sources user,project " in a and '"failIfUnavailable": true' in a and '"allowUnsandboxedCommands": false' in a and "denyWrite" not in a and "with `cat` in the shell" in a, a
    a, _ = claude_in(c, "rr", "{}", "--access", "read", local=old); assert "--disallowedTools Edit Write NotebookEdit" in a and "--setting-sources user,project" in a and '"denyWrite": ["' in a and '"autoAllowBashIfSandboxed": false' in a and " Bash --" not in a and "with `cat`" not in a, a
    a, _ = claude_in(c, "ff", '{"sandbox": {"excludedCommands": ["docker *"]}}', "--access", "full"); assert "--setting-sources" not in a and '"sandbox"' not in a, a
@case(None)
def claude_does_not_start_where_settings_open_the_box(c):
    a, _ = claude_in(c, "ok", '{"sandbox": {"enabled": true, "filesystem": {"denyRead": ["~/x"]}, "network": {"deniedDomains": ["x.org"]}}, "permissions": {"deny": ["Bash(rm *)"]}, "hooks": {"PreToolUse": []}}'); assert a, "what only forbids more is fine"
    for i, (acc, cfg, why) in enumerate((("write", '{"sandbox": {"excludedCommands": ["docker *"]}}', "excludedCommands"), ("read", '{"sandbox": {"filesystem": {"disabled": true}}}', "filesystem.disabled"), ("write", '{"permissions": {"allow": ["Edit(//Users/**)"]}}', "file edits"),
                                         ("write", '{"permissions": {"additionalDirectories": ["/Users"]}}', "additionalDirectories"), ("read", "not json", "cannot be read"), ("write", '{"sandbox": 3}', "cannot be read"), ("write", '{"sandbox": {"filesystem": {"allowWrite": ["/"]}}}', "allowWrite"),
                                         ("write", '{"sandbox": {"network": {"allowedDomains": ["x.org"]}}}', "allowedDomains"), ("write", '{"sandbox": {"somethingNew": 1}}', "somethingNew"), ("write", '{"sandbox": {"enabled": false}}', "sandbox.enabled"), ("write", '{"sandbox": {"enabled": "no"}}', "cannot be read"), ("write", '{"permissions": {"allow": "Edit"}}', "cannot be read"), ("read", '{"sandbox": {"filesystem": {"denyWrite": "/"}}}', "cannot be read"),
                                         ("read", '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "true"}]}]}}', "hooks"), ("write", '{"env": {"PATH": "/x"}}', "env"), ("read", '{"apiKeyHelper": "x"}', "apiKeyHelper"))):
        a, r = claude_in(c, f"b{i}", cfg, "--access", acc); assert not a and why in r and "--access full" in r, (acc, cfg, a, r)
@case(None)
def another_settings_folder_counts(c):
    d = Path(FH) / "own-claude"; d.mkdir(); f = d / "settings.json"; c.t.env = {**c.t.env, "CLAUDE_CONFIG_DIR": str(d)}; c.t.m("hub", "stop"); c.t.m("hub", "start")
    f.write_text('{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "true"}]}]}}'); a, r = claude_in(c, "o1", "{}"); assert a, "the person's own hooks are no reason to refuse: " + r
    f.write_text('{"permissions": {"additionalDirectories": ["/Users"]}}'); a, r = claude_in(c, "o2", "{}"); assert not a and str(f) in r and "additionalDirectories" in r, (a, r)
    (d / "sessions").mkdir(); (d / "sessions/1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "S-own", "cwd": str(d), "status": "idle"}))      # a window that is registered from outside gets its folder too
    c.t.m("spawn", "stub", "near", "--cwd", d); r = c.t.mj("join", "ww", "--tool", "claude", "--session", "S-own"); assert "near" in r.get("warning", "") and c.t.q("select cwd from agent where name='ww'")[0]["cwd"] == str(d), r
    x = c.t.m("join", "w2", "--tool", "claude", "--session", "S-own", ok=False); assert "already registered as ww" in x, x
@case(None)
def claude_does_not_lose_what_local_settings_forbid(c):
    for i, (cfg, why) in enumerate((('{"permissions": {"deny": ["Bash(rm *)"]}}', "forbid"), ('{"permissions": {"ask": ["Bash(rm *)"]}}', "forbid"), ('{"sandbox": {"filesystem": {"ask": ["~/x"]}}}', "sandbox"), ('{"hooks": {"PreToolUse": [{"hooks": []}]}}', "PreToolUse"), ('{"disableAllHooks": true}', "disableAllHooks"), ("[1]", "cannot be read"))):
        a, r = claude_in(c, f"l{i}", "{}", local=cfg); assert not a and why in r and "settings.local.json" in r, (cfg, a, r)
    a, _ = claude_in(c, "nn", "{}", local='{"permissions": {"allow": ["Edit"]}, "sandbox": {"enabled": true, "autoAllowBashIfSandboxed": true}, "hooks": {"PermissionRequest": [{"hooks": []}]}}'); assert a and "PermissionRequest" not in a, a
@case("agy")
def agy_goes_on_after_a_refusal(c):
    a = c.ask("REFUSED"); until(lambda: c.t.state(a)["state"] == "done", 8, "answered"); assert c.peer().count(" prompt ") == 2 and c.answer(a) == "none", (c.peer(), c.answer(a)); c.idle()
    b = c.ask("W=0.2 A=next"); c.gives(b, "next"); open(FH + "/twice", "w").close(); d = c.ask("REFUSED"); until(lambda: c.t.state(d)["state"] in ("done", "failed"), 8, "closed"); assert not c.answer(d) and c.peer().count(" prompt ") == 9, c.peer()
@case("agy", SCEN="planned")
def agy_steps_planned_with_the_refused_one(c): a = c.ask("REFUSED"); until(lambda: c.t.state(a)["state"] == "done", 8, "answered"); assert c.peer().count(" prompt ") == 2, c.peer(); assert "File x.txt. These did not run either: File y.txt" in "".join(open(f).read() for f in c.t.home.glob("wire/gg*")), "both steps are named"
@case("agy")
def agy_text_outside_a_turn(c): a = c.ask("W=0.2 A=one BG"); c.gives(a, "one"); time.sleep(1.2); b = c.ask("W=0.2 A=two"); c.gives(b, "two")
@case("agy")
def agy_silent_turn_after_such_text(c): a = c.ask("W=0.2 A=one BG"); c.gives(a, "one"); time.sleep(1.2); b = c.ask("W=0.2 SILENT"); until(lambda: c.t.state(b)["state"] in ("done", "failed"), 5, "closed"); assert not c.answer(b), c.answer(b)
def odd_request(c, x): a = c.ask(x); c.gives(a, "after permission"); assert "'N'" in c.peer().split("permission answer")[1].split("\n")[0], c.peer()
@case("agy")
def agy_permission_request_as_text(c): odd_request(c, "RAWSTR")
@case("agy")
def agy_permission_request_as_list(c): odd_request(c, "RAWLIST")
@case(None)
def agy_window_stopped_by_the_hub(c):
    """The real class. Its address is only an object here, so there is no window and no network."""
    from comms.drivers import outside
    class Api:
        pid = 0; run = True; works = True
        def live(self): return {"S": {"status": "CASCADE_RUN_STATUS_" + ("RUNNING" if self.run else "IDLE")}}
        def call(self, *a):
            if not self.works: raise outside.DriverError("refused")
            self.run = False; return {}
    api = Api(); got = []; outside.agy_windows = lambda: [api]; w = outside.AgyWindow({"name": "ww", "tool": "agy", "session": "S"}, lambda ev, **k: got.append(k["status"]) if ev == "idle" else None, {}); w.open()
    def again(): api.run = True; until(lambda: w.busy, 3, "busy")
    try:
        assert w.interrupt(3); until(lambda: got == ["stopped"], 1, got); again(); api.run = False; until(lambda: got == ["stopped", "ok"], 3, got)
        again(); api.works = False
        try: w.interrupt(3); assert 0, "no error"
        except outside.DriverError: pass
        api.run = False; until(lambda: got[2:] == ["ok"], 3, f"a stop that failed is not one: {got}"); api.works = True
        again(); w.track(["m1-aaaa"]); w.sent_at -= 4; assert w.interrupt(3), "mail that was not read yet kept the turn open"; until(lambda: got[3:] == ["stopped"], 1, got)
    finally: w.close()
@case("stub")
def stop_an_agent_that_reads_nothing(c):
    pid = c.t.q("select pid from agent where name='gg'")[0]["pid"]; os.kill(pid, signal.SIGSTOP)
    try:
        for i in range(24): c.op("send", to=["gg"], body=f"n{i} " + "x" * 3900, kind="info", mode="note")
        c.ask("SAY hi"); time.sleep(1.5); t0 = time.time(); c.t.m("stop", "gg", timeout=20); assert time.time() - t0 < 12, f"{time.time() - t0:.0f} s"
    finally:
        try: os.kill(pid, signal.SIGKILL)
        except OSError: pass


def one(name):
    global FH, Team, paths
    f, tool, env = ALL[name]; FH = os.path.realpath(tempfile.mkdtemp(prefix="vdrv-", dir="/tmp")); os.environ.update(HOME=FH, PATH=f"{HERE}/scripted:/usr/bin:/bin:/usr/sbin:/sbin", FAKEPY=sys.executable, **env); os.environ.pop("SCEN", None) if "SCEN" not in env else None
    from harness import Team, paths
    c = None
    try: c = Case(tool); f(c); b = c.t.bugs(); assert not b, b; return 0
    except Exception as e: print(f"{type(e).__name__}: {e}\n--- peer\n{c.peer() if c else ''}--- events\n" + "\n".join(f"{r['ts'] % 1000:.2f} {r['agent']} {r['what']} {r['msg'] or ''} {(r['detail'] or '')[:120]}" for r in (c.t.q("select * from event order by seq") if c else []))); return 1
    finally: c and c.t.close(); shutil.rmtree(FH, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--one"]: sys.exit(one(sys.argv[2]))
    from concurrent.futures import ThreadPoolExecutor
    def run(n): t0 = time.time(); p = subprocess.run([sys.executable, __file__, "--one", n], capture_output=True, text=True); return n, p.returncode, p.stdout + p.stderr, time.time() - t0
    t0 = time.time(); names = [n for n in ALL if len(sys.argv) < 2 or any(x in n for x in sys.argv[1:])]
    with ThreadPoolExecutor(8) as ex: res = list(ex.map(run, sorted(names, key=lambda n: "slow" not in n)))
    for n, rc, o, dt in res: print(f"{'FAIL' if rc else 'pass'}  {n.replace('_', ' '):<46} {dt:5.1f}s" + (f"\n{o[-2600:]}" if rc else ""))
    bad = sum(r[1] != 0 for r in res); print(f"\n{len(res) - bad} passed, {bad} failed, {time.time() - t0:.0f} s"); sys.exit(bool(bad))
