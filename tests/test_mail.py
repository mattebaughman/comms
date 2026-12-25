"""Mail that must not get lost, done twice or answered wrongly: faults that independent reviews found, and their neighbours. Free: stub agents only."""
import json, os, shutil, signal, sqlite3, subprocess, sys, threading, time
from harness import CLI, check, main, paths, team
from test_core import window
C = lambda t: paths.cli_command(t.home)
def ans(t, m): return [(r["sender"], r["body"]) for r in t.q("select sender, body from message where reply_to=? and kind='reply' and closed is null order by seq", m)]
def ask(t, who, to, body, *a): return t.run("ask", to, body, *a, as_=who, json_=True)["id"]
def ids(t, sender, kind="request"): return [r["id"] for r in t.q("select id from message where sender=? and kind=? order by seq", sender, kind)]
def running(t, m, agent=None): return t.until(lambda: t.state(m, agent)["state"] in ("accepted", "seen") and t.state(m, agent), 15, f"{m} is being worked on")
def acts(t, who, text): return sum(e["detail"] == "execute " + text for e in t.q("select detail from event where what='act' and agent=?", who))
def shown(t, who, m): return [x["text"] for x in t.inputs(who) if x.get("kind", "input") == "input" and f"[comms {m} " in x["text"]]
def hold_lock(t, s):
    d = sqlite3.connect(t.home / "comms.db", isolation_level=None, timeout=5); d.execute("begin immediate"); time.sleep(s); d.execute("rollback"); d.close()
def nobugs(t): d = sqlite3.connect(t.home / "comms.db", timeout=8); d.execute("delete from event where what='bug'"); d.commit(); d.close()

# 1 ------------------------------------------------------------ the end of a turn cannot be written down
@team()
def test_01_lock_while_a_turn_ends(t):
    t.spawn("aa"); t.m("wait", "--idle", "aa"); m = ask(t, "matt", "aa", "SLEEP 2\nSAY result-one"); t.until(lambda: acts(t, "aa", "SLEEP 2")); hold_lock(t, 14); t.until(lambda: ans(t, m), 25, "the answer")
    n = ask(t, "matt", "aa", "SAY result-two"); t.until(lambda: ans(t, n), 15, "the next answer"); r = (ans(t, m), len(shown(t, "aa", m)), t.mj("agents")[0]["state"], [x["status"] for x in t.turns("aa")]); nobugs(t); check(r == ([("aa", "result-one")], 1, "idle", ["ok", "ok"]), r)

@team()
def test_01_half_emoji(t):
    t.spawn("aa"); f = t.home / "x"; m = ask(t, "matt", "aa", "JSAY left \\ud83d right"); t.until(lambda: ans(t, m), 10, f"answer; {t.state(m)}"); n = ask(t, "matt", "aa", "JSAY whole \\ud83d\\ude00 one"); t.until(lambda: ans(t, n), 10); check(ans(t, n)[0][1] == "whole \U0001f600 one", ascii(ans(t, n))); check(ans(t, m)[0][1].startswith("left") and ans(t, m)[0][1].endswith("right"))

@team()
def test_01_lock_while_somebody_sends(t):
    """The same lock, but a command writes to the store at that time. Afterwards the hub must work again."""
    t.spawn("aa"); t.m("wait", "--idle", "aa"); x = threading.Thread(target=hold_lock, args=(t, 13)); x.start(); time.sleep(0.5); r = t.m("send", "aa", "SAY one", ok=False); x.join(); time.sleep(1)
    p = subprocess.Popen([sys.executable, CLI, "--home", str(t.home), "--as", "matt", "agents"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=t.env)
    try: p.communicate(timeout=12)
    except subprocess.TimeoutExpired:
        p.kill(); p.wait(); os.kill(t.hub_pid(), signal.SIGKILL); time.sleep(0.5); raise AssertionError(f"the hub answers nobody any more, 12 s after the lock was gone; the send said: {r[:200]}")
    m = ask(t, "matt", "aa", "SAY two"); t.until(lambda: ans(t, m), 12); nobugs(t)


@team()
def test_01_other_error_at_the_end_of_a_turn(t):
    """Not a locked store but any other error, here made with a trigger: the work must come back, also when nobody writes to the agent."""
    t.spawn("aa"); t.m("wait", "--idle", "aa"); d = sqlite3.connect(t.home / "comms.db", timeout=8, isolation_level=None); d.execute("create trigger bad before update of ended on turn begin select raise(abort,'made up'); end"); m = ask(t, "matt", "aa", "SLEEP 0.5\nSAY result"); time.sleep(3); d.execute("drop trigger bad"); d.close()
    t.until(lambda: ans(t, m), 25, f"the answer; {t.state(m)}"); r = [x["status"] for x in t.turns("aa")], t.mj("agents")[0]["state"]; nobugs(t); check(r == (["cut off", "ok"], "idle"), r)


# 2 ------------------------------------------------------------ requests sent as notes, and doorbells
def cut_note(t, cut, times=1):
    t.spawn("aa"); t.m("wait", "--idle", "aa"); m = ask(t, "matt", "aa", "SLEEP 2\nSAY my-answer", "--note"); t.m("send", "aa", "SAY wake")
    for i in range(times): t.until(lambda: acts(t, "aa", "SLEEP 2") == i + 1, 15); time.sleep(0.4); cut()
    t.until(lambda: ans(t, m), 15, f"an answer to {m}")
@team()
def test_02_note_request_now(t): cut_note(t, lambda: t.m("send", "aa", "SAY urgent", "--now"))
@team()
def test_02_note_request_stop_start(t): cut_note(t, lambda: (t.m("stop", "aa"), t.m("start", "aa")))
@team()
def test_02_doorbell(t, times=1):
    t.spawn("bob"); t.m("topic", "new", "p"); t.m("wait", "--idle", "bob"); m = t.mj("post", "p", "@bob please\nSLEEP 2\nSAY checked")["id"]
    for i in range(times): t.until(lambda: acts(t, "bob", "SLEEP 2") == i + 1, 15); time.sleep(0.4); t.m("send", "bob", f"SAY urgent {i}", "--now")
    t.until(lambda: any("checked" in (x["text"] or "") for x in t.turns("bob")), 12, "the work of the post")
@team()
def test_02_doorbell_cut_off_twice(t):
    t.spawn("bob"); t.m("topic", "new", "p"); t.m("wait", "--idle", "bob"); t.mj("post", "p", "@bob please\nSLEEP 2\nSAY checked")
    for i in range(2): t.until(lambda: acts(t, "bob", "SLEEP 2") == i + 1, 15); time.sleep(0.4); t.m("send", "bob", f"SAY urgent {i}", "--now")
    t.until(lambda: any("checked" in (x["text"] or "") for x in t.turns("bob")), 12, "the work of the post after two stops")
@team()
def test_02_plain_note_is_not_repeated(t):
    t.spawn("aa"); t.m("wait", "--idle", "aa"); m = t.mj("send", "aa", "fyi", "--note")["id"]; t.m("send", "aa", "SLEEP 2\nSAY x"); t.until(lambda: acts(t, "aa", "SLEEP 2")); time.sleep(0.4); t.m("send", "aa", "SAY urgent", "--now"); t.until(lambda: acts(t, "aa", "SLEEP 2") == 2, 12); time.sleep(0.5); check(len(shown(t, "aa", m)) == 1, "a note for information came twice")


@team()
def test_02_doorbell_cut_off_before_it_was_seen(t):
    """The tool has taken the post, but its record does not show it yet when the turn is stopped."""
    t.spawn("bob"); t.m("topic", "new", "p"); t.m("wait", "--idle", "bob"); m = t.mj("post", "p", "@bob please\nSLEEP 2\nSAY checked")["id"]; t.until(lambda: acts(t, "bob", "SLEEP 2") == 1); f = f"/tmp/comms-stub/{t.q('select session from agent where name=?', 'bob')[0]['session']}.jsonl"; open(f, "w").write("{}\n".replace("{}", '{"kind": "new", "text": ""}'))
    t.m("send", "bob", "SAY urgent", "--now"); t.until(lambda: any("checked" in (x["text"] or "") for x in t.turns("bob")), 10, f"the work of the post; {t.state(m, 'bob')}")


# 3 ------------------------------------------------------------ the turn that reads a helper's answer is dropped
def dropped(t, drop):
    t.spawn("aa", "bb", "cc"); a = ask(t, "cc", "aa", f"RUN {C(t)} ask bb 'SAY SLEEP 5~SAY port-8080'\nSAY wait"); t.until(lambda: acts(t, "aa", "SLEEP 5"), 20); time.sleep(0.3); drop(); time.sleep(4)
    s = t.state(a); n = [x["body"] for x in t.q("select body from message where dest='cc' and sender='comms'")]; check(not ans(t, a), f"cc got as its answer: {ans(t, a)}"); check(s["state"] in ("failed", "dropped") and len(n) == 1, f"state {s['state']}, note {s['note']}, notices to cc: {n}"); check(not t.mj("open"), t.mj("open")); return n[0][-110:]
@team()
def test_03_now_drop(t): return dropped(t, lambda: t.m("send", "aa", "SAY words-for-matt", "--now", "--drop"))
@team()
def test_03_interrupt_drop(t): return dropped(t, lambda: t.m("interrupt", "aa", "--drop"))
@team()
def test_03_now_without_drop(t):
    t.spawn("aa", "bb", "cc"); a = ask(t, "cc", "aa", f"RUN {C(t)} ask bb 'SAY SLEEP 2~SAY port-8080'\nSAY wait"); t.until(lambda: acts(t, "aa", "SLEEP 2"), 20); time.sleep(0.3); t.m("send", "aa", "SAY words-for-matt", "--now"); t.until(lambda: ans(t, a), 15); check("port-8080" in ans(t, a)[0][1] and "matt" not in ans(t, a)[0][1], ans(t, a))


# 4 ------------------------------------------------------------ answered or closed, and handed out again
@team()
def test_04_answered_in_the_urgent_turn(t):
    t.spawn("aa", "cc"); m = ask(t, "matt", "aa", "SLEEP 3\nSAY deployed"); t.until(lambda: acts(t, "aa", "SLEEP 3")); time.sleep(0.3); t.run("send", "aa", f"RUN {C(t)} reply {m} 'done already'", "--now", as_="cc"); t.until(lambda: ans(t, m), 12); time.sleep(5); x = shown(t, "aa", m); check(len(x) == 1 and acts(t, "aa", "SLEEP 3") == 1, f"handed out {len(x)} times: {x[-1][:700]}")
@team()
def test_04_answered_while_on_hold(t):
    t.spawn("aa"); m = ask(t, "matt", "aa", "SLEEP 3\nSAY deployed"); t.until(lambda: acts(t, "aa", "SLEEP 3")); t.m("interrupt", "aa"); t.run("reply", m, "by hand", as_="aa"); t.m("start", "aa"); time.sleep(4); check(len(shown(t, "aa", m)) == 1, "handed out again")
@team()
def test_04_window_peeks_and_replies(t):
    d = window(t, "ww", "busy"); m = ask(t, "matt", "ww", "add a row"); time.sleep(0.8); check(m in t.run("inbox", "--peek", as_="ww")); t.run("reply", m, "row added", as_="ww"); (d / "state").write_text("idle"); time.sleep(3); check(t.times_seen("ww", m) == 0, "pushed after it was answered")
@team()
def test_04_person_answers_from_open(t):
    t.spawn("aa"); q = ask(t, "aa", "matt", "May I push?"); t.m("reply", q, "yes"); check("May I push" not in t.m("inbox"), "still new in the inbox")
@team()
def test_04_closed_by_the_recipient_then_now(t):
    t.spawn("bb"); m = ask(t, "matt", "bb", "SLEEP 3\nSAY did-it"); t.until(lambda: acts(t, "bb", "SLEEP 3")); time.sleep(0.4); t.run("close", m, "--why", "not my job", as_="bb"); t.m("send", "bb", "SAY urgent", "--now"); time.sleep(6); check(len(shown(t, "bb", m)) == 1 and not ans(t, m), (len(shown(t, "bb", m)), ans(t, m), t.m("inbox")[:300]))
@team()
def test_04_role_mail_answered_then_passed_round(t):
    """After a give-back the new holder works on it as usual."""
    t.spawn("aa", "bb", role=["r"]); m = ask(t, "matt", "role:r", "SLEEP 1.5\nSAY fine"); t.until(lambda: t.state(m)["state"] == "seen" or t.state(m)["state"] == "accepted"); w = t.state(m)["agent"]; time.sleep(0.4); t.run("pass", m, as_=w); t.until(lambda: any(s != w for s, _ in ans(t, m)), 12)


def bookkeeping(t): f = t.home / "c.sh"; f.write_text(f"id=$(sqlite3 {t.home}/comms.db \"select id from message where kind='request' order by seq limit 1\")\n{C(t)} close $id --why handled\n"); return f"RUN sh {f}"
@team()
def test_04_final_message_after_close_still_arrives(t):
    """An agent marks the request as handled and then writes its result as the final message, which GUIDE.md calls the answer."""
    t.spawn("bb"); m = ask(t, "matt", "bb", bookkeeping(t) + "\nSAY the result is 7"); t.done(m); time.sleep(1); check(ans(t, m) and "result is 7" in ans(t, m)[0][1], (ans(t, m), t.m("inbox")))
@team()
def test_04_closed_role_mail_can_be_passed_on(t):
    t.spawn("aa", "bb", role=["r"]); m = ask(t, "matt", "role:r", "MUTE\nSLEEP 1"); w = t.until(lambda: t.state(m)["agent"]); t.run("close", m, as_=w); t.run("pass", m, as_=w, ok=False); o = {"aa": "bb", "bb": "aa"}[w]
    if t.state(m)["agent"] == w: return "pass was refused"
    t.until(lambda: t.state(m)["agent"] == o and t.state(m)["state"] == "failed", 10, "the new holder is asked and its silence reported")


# 5 ------------------------------------------------------------ a helper that cannot start
def failing(t, *extra):
    f = t.home / "ask.sh"; f.write_text(f"printf 'CRASH\\nSAY without bb: 42' | {C(t)} ask bb -\n"); return ask(t, "matt", "aa", f"RUN sh {f}\nSAY wait")
@team()
def test_05_helper_cannot_start(t):
    t.spawn("aa", "bb"); a = failing(t); t.until(lambda: any("without bb: 42" in (x["text"] or "") for x in t.turns("aa")), 40); t.until(lambda: ans(t, a), 6, "matt gets the answer that aa gave after the notice; inbox: " + t.m("inbox")); check("42" in ans(t, a)[0][1], ans(t, a)); x = t.inputs("aa")[-2]["text"]; check("sent as that answer" in x, "aa was not told where its text goes: " + x)
@team()
def test_05_not_released_before_the_notice_is_read(t):
    t.spawn("aa", "bb", "cc"); a = failing(t); t.until(lambda: t.state(a)["waits"], 15); u = ask(t, "cc", "aa", "SLEEP 14\nSAY for-cc"); t.until(lambda: ans(t, a), 45); check("for-cc" not in ans(t, a)[0][1] and "42" in ans(t, a)[0][1], ans(t, a))


@team()
def test_05_started_again_by_the_person(t):
    """The helper is started again before the asker has read the notice: then its answer is waited for."""
    t.spawn("aa", "bb"); t.m("send", "bb", "SLEEP 0.1"); f = t.home / "ask.sh"; f.write_text(f"printf 'RUN test -e {t.home}/ok || (kill -9 $PPID; sleep 5)\\nSAY from-bb' | {C(t)} ask bb -\n"); a = ask(t, "matt", "aa", f"RUN sh {f}\nSAY wait"); t.until(lambda: t.state(a)["waits"], 15); t.m("send", "aa", "SLEEP 9"); t.until(lambda: t.q("select 1 from agent where name='bb' and state='failed'"), 30); (t.home / "ok").touch(); t.m("start", "bb"); t.until(lambda: ans(t, a), 25); return str(ans(t, a))


# 6 ------------------------------------------------------------ a waiting command that was killed
def killed(t, who, by_file=False):
    t.spawn("aa", "bb", "cc"); t.m("send", "bb", "SLEEP 40"); t.until(lambda: acts(t, "bb", "SLEEP 40")); pre = ["sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"] if by_file else []
    p = subprocess.Popen([*pre, sys.executable, CLI, "--home", str(t.home), "--as", who, "ask", "aa,bb", "SLEEP 1\nSAY hello", "--wait", "3600"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=t.env); t.until(lambda: ids(t, who)); time.sleep(0.4); p.kill(); p.wait(); m = ids(t, who)[-1]; t.until(lambda: ans(t, m), 10)
    r = t.q("select id from message where reply_to=? and sender='aa'", m)[0]["id"]; t.until(lambda: t.state(r)["state"] != "held", 9, f"held although nobody waits: {t.state(r)['state']}")
@team()
def test_06_killed_command_of_the_person(t): killed(t, "matt"); time.sleep(0.3); check("hello" in t.m("inbox"))
@team()
def test_06_killed_command_of_an_agent(t): killed(t, "cc"); t.until(lambda: any("hello" in x["text"] and "reply to" in x["text"] for x in t.inputs("cc")), 10)
@team()
def test_06_killed_command_in_a_sandbox(t):
    if subprocess.run(["sandbox-exec", "-p", "(version 1)(allow default)", "true"], capture_output=True).returncode: return "skipped: no nested sandbox here"
    d = sqlite3.connect(t.home / "comms.db"); d.close(); killed(t, "cc", True)
@team()
def test_06_living_command_still_waits(t):
    t.spawn("aa", "bb"); r = t.mj("ask", "aa,bb", "SLEEP 7\nSAY x", "--wait", 25)["reply"]; check(len(r["replies"]) == 2 and not r["missing"], r)
@team()
def test_06_living_command_in_a_sandbox_still_waits(t):
    t.spawn("aa", "bb"); r = t.mj("ask", "aa,bb", "SLEEP 7\nSAY x", "--wait", 25, pre=["sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"], timeout=60)["reply"]; check(len(r["replies"]) == 2 and not r["missing"], r)


# 7 ------------------------------------------------------------ a withdrawn answer
def withdraw(t, then=""):
    f = t.home / "w.sh"; f.write_text(f"id=$(sqlite3 {t.home}/comms.db \"select id from message where kind='request' order by seq limit 1\")\nr=$({C(t)} reply $id 'the answer is 4' | head -1)\n{C(t)} close $r --why wrong\n{then}\n"); return f"RUN sh {f}"
@team()
def test_07_corrected_answer(t):
    t.spawn("bb"); m = ask(t, "matt", "bb", withdraw(t) + "\nSAY the answer is 5"); t.done(m); time.sleep(0.5); b = t.m("inbox"); check("answer is 5" in b and "answer is 4" not in b, (b, t.m("status", m), t.m("open"))); check(t.q("select r.body from message m join message r on r.id=m.answered_by where m.id=?", m)[0]["body"].endswith("5"), "status names the wrong one")
@team()
def test_07_cut_off_after_the_withdrawal(t):
    t.spawn("bb"); m = ask(t, "matt", "bb", withdraw(t) + "\nSLEEP 2\nSAY the answer is 5"); t.until(lambda: acts(t, "bb", "SLEEP 2"), 15); time.sleep(0.3); os.kill(t.q("select pid from agent where name='bb'")[0]["pid"], signal.SIGKILL); t.until(lambda: any(x["reply_to"] for x in t.q("select reply_to from message where sender='bb' and closed is null")), 20, "an answer after the crash")
@team()
def test_07_waiting_command_does_not_get_the_withdrawn_one(t):
    t.spawn("aa", "bb"); t.m("send", "bb", "SLEEP 6"); t.until(lambda: acts(t, "bb", "SLEEP 6")); f = withdraw(t); p = subprocess.Popen([sys.executable, CLI, "--home", str(t.home), "--as", "matt", "--json", "ask", "aa,bb", f"SAY five\n{f}" if False else "SLEEP 0.5\nSAY four", "--wait", "25"], stdout=subprocess.PIPE, text=True, env=t.env)
    m = t.until(lambda: ids(t, "matt"))[0]; r = t.until(lambda: t.q("select id from message where reply_to=? and sender='aa'", m))[0]["id"]; t.run("close", r, "--why", "wrong", as_="aa"); t.run("reply", m, "five", as_="aa"); o = json.loads(p.communicate(timeout=40)[0]); b = sorted(x["body"] for x in o["reply"]["replies"]); check(b == ["five", "four"] and [x["sender"] for x in o["reply"]["replies"] if x["body"] == "four"] == ["bb"], b)
@team()
def test_07_withdrawn_after_the_turn(t):
    """No turn works on the request any more, so no final message will come. The asker must not wait for ever."""
    t.spawn("aa", "bb"); a = ask(t, "matt", "aa", f"RUN {C(t)} ask bb 'SLEEP 1.5¦SAY SAY four'\nSAY wait"); t.until(lambda: t.state(a)["waits"], 15); t.m("stop", "aa"); q = ids(t, "aa")[0]; r = t.until(lambda: ids(t, "bb", "reply"))[0]; time.sleep(0.5); o = t.run("close", r, "--why", "wrong", as_="bb"); t.m("start", "aa"); t.until(lambda: ans(t, a), 8, f"an answer for matt; {t.state(a)['note']}; {o}"); check("withdrew its answer: wrong" in ans(t, a)[0][1], ans(t, a)); check(not t.mj("open"), t.mj("open")); t.run("reply", q, "five", as_="bb"); t.until(lambda: any("five" in x["text"] for x in t.inputs("aa"))); return ans(t, a)[0][1][-60:].replace("\n", " ")
@team()
def test_07_one_of_two_answers_withdrawn(t):
    t.spawn("aa", "bb"); m = ask(t, "matt", "aa,bb", "SAY four"); t.until(lambda: len(ans(t, m)) == 2); r = t.q("select r.id, r.sender from message m join message r on r.id=m.answered_by where m.id=?", m)[0]; time.sleep(0.5); t.run("close", r["id"], as_=r["sender"]); s = t.q("select r.sender from message m join message r on r.id=m.answered_by where m.id=?", m); check(s and s[0]["sender"] != r["sender"], s); b = t.m("inbox"); check("withdrew its answer" in b and "four" in b, b); t.run("reply", m, "five", as_=r["sender"]); check("five" in t.m("inbox") and not t.mj("open"))
@team()
def test_07_person_corrects_an_answer(t):
    t.spawn("aa"); t.m("send", "aa", "SLEEP 1.5"); t.until(lambda: acts(t, "aa", "SLEEP 1.5")); t.m("stop", "aa"); q = ask(t, "aa", "matt", "May I push?"); r = t.mj("reply", q, "yes")["id"]; t.m("close", r); b = t.m("inbox"); check("May I push" in b, b); t.m("reply", q, "SAY no"); t.m("start", "aa"); t.until(lambda: any("SAY no" in x["text"] for x in t.inputs("aa"))); check(not any("yes" in x["text"] for x in t.inputs("aa")))
@team()
def test_07_person_tidies_an_answer_away(t):
    """The person closes an answer in the inbox. The question stays answered."""
    t.spawn("bb"); m = ask(t, "matt", "bb", "SAY fine"); t.until(lambda: ans(t, m)); r = t.q("select id from message where reply_to=?", m)[0]["id"]; t.m("close", r); check(not t.mj("open"), "the question is open again: " + str(t.mj("open"))); check("fine" not in t.m("inbox")); time.sleep(1); check(t.times_seen("bb", m) == 1)
@team()
def test_07_read_answer_stays(t):
    """An answer that was read cannot be taken back without a word."""
    t.spawn("bb"); m = ask(t, "matt", "bb", "SAY four"); t.until(lambda: ans(t, m)); t.m("inbox"); r = t.q("select id from message where reply_to=?", m)[0]["id"]; o = t.run("close", r, as_="bb", ok=False); return o.strip()[:110]


# 8 ------------------------------------------------------------ the note about a held answer
NOTE = "The final message of this turn is sent as that answer"
@team()
def test_08_urgent_turn(t):
    t.spawn("aa", "bb", "cc"); a = ask(t, "matt", "aa", f"RUN {C(t)} ask bb 'SLEEP 1¦SAY from-bb'\nSAY wait"); t.until(lambda: t.state(a)["waits"], 15); b = t.mj("send", "aa", "SLEEP 5", "--steer")["id"]; t.until(lambda: acts(t, "aa", "SLEEP 5")); r = t.until(lambda: ids(t, "bb", "reply"), 15)
    u = t.run("send", "aa", "SAY for-cc", "--now", as_="cc", json_=True)["id"]; t.until(lambda: ans(t, a), 15); x = shown(t, "aa", u)[0]; k = [NOTE in y["text"] for y in t.inputs("aa") if y["kind"] == "input"]; return f"urgent turn told: {NOTE in x}; joined: {k}"
@team()
def test_08_told_only_where_it_is_true(t):
    t.spawn("aa", "bb", "cc"); a = ask(t, "matt", "aa", f"RUN {C(t)} ask bb 'SLEEP 1¦SAY SLEEP 3~SAY from-bb'\nSAY wait"); t.until(lambda: acts(t, "aa", "SLEEP 3"), 20); time.sleep(0.3); u = t.run("send", "aa", "SAY for-cc", "--now", as_="cc", json_=True)["id"]; t.until(lambda: ans(t, a), 15); x = shown(t, "aa", u)[0]
    check(NOTE not in x, "the urgent turn was told that its text goes to matt; matt got: " + str(ans(t, a))); r = ids(t, "bb", "reply")[0]; check(NOTE in shown(t, "aa", r)[-1], "the turn that did give the answer was not told")
@team()
def test_08_second_answer_joins_the_turn(t):
    """Both helpers answer; the second answer joins the turn that reads the first. The final message of that turn is the answer, so aa has to be told."""
    t.spawn("aa", "bb", "cc"); f = t.home / "two.sh"; f.write_text(f"printf 'SLEEP 1.5\\nSAY SLEEP 4~SAY from-bb' | {C(t)} ask bb -\nprintf 'SLEEP 3.5\\nSAY from-cc' | {C(t)} ask cc -\n"); a = ask(t, "matt", "aa", f"RUN sh {f}\nSAY wait"); t.until(lambda: ans(t, a), 25); r = ids(t, "cc", "reply")[0]
    if len(t.turns("aa")) != 2: return f"not the case wanted: {[(x['status'], x['text'], x['msgs']) for x in t.turns('aa')]} {[x['text'][-700:] for x in t.inputs('aa')]}"
    check(NOTE in shown(t, "aa", r)[0], "aa was not told that its final message goes to matt: " + shown(t, "aa", r)[0][-300:])


# 9 ------------------------------------------------------------ a window that is the only holder
@team(role_lease=1.5)
def test_09_only_window(t):
    window(t, "ww"); t.m("role", "add", "rev", "ww"); m = ask(t, "matt", "role:rev", "please review"); time.sleep(12); n = t.times_seen("ww", m); s = t.state(m); check(n == 1 and "other holders" not in str(t.inputs("ww")), f"pushed {n} times; {s['state']}: {s['error']}; {t.m('inbox')}"); t.run("reply", m, "reviewed late", as_="ww"); check(("ww", "reviewed late") in ans(t, m) and t.state(m)["state"] == "done" and not t.mj("open"), t.state(m)); return f"{s['state']}: {s['error']}"
@team(role_lease=1.5)
def test_09_two_windows(t):
    window(t, "w1"); window(t, "w2"); t.m("role", "add", "rev", "w1"); t.m("role", "add", "rev", "w2"); m = ask(t, "matt", "role:rev", "please review"); time.sleep(14); n = t.times_seen("w1", m), t.times_seen("w2", m); check(n == (1, 1), (n, t.state(m)["state"], t.state(m)["error"], t.m("inbox")))


# 10 ----------------------------------------------------------- role mail that waits for a helper
def held_role(t, *holders):
    t.spawn(*holders, role=["rev"]); t.spawn("cc"); t.m("send", "cc", "SLEEP 5"); f = t.home / "one.sh"; f.write_text(f"test -e {t.home}/asked || {{ touch {t.home}/asked; {C(t)} ask cc 'SAY SAY from-cc'; }}\n"); m = ask(t, "matt", "role:rev", f"RUN sh {f}\nSAY reviewed"); t.until(lambda: t.state(m)["waits"], 15); return m, t.state(m)["agent"]
@team()
def test_10_moves_when_the_holder_stops(t):
    m, w = held_role(t, "aa", "bb"); t.m("stop", w); t.until(lambda: any(s != w for s, _ in ans(t, m)), 10, "the other holder answers")
@team()
def test_10_only_holder_goes_on_after_a_restart(t):
    m, w = held_role(t, "aa"); t.m("stop", w); time.sleep(1.5); t.m("start", w); t.until(lambda: ans(t, m), 15); time.sleep(1); check(ans(t, m) == [("aa", "from-cc")] and len(shown(t, "aa", m)) == 1, (ans(t, m), len(shown(t, "aa", m))))


# 11 ----------------------------------------------------------- work on hold
def on_hold(t, then, wait=4):
    t.spawn("bob", role=["rev"]); t.spawn("cc"); m = ask(t, "matt", "bob", "SLEEP 3\nSAY dangerous-work-done"); t.until(lambda: acts(t, "bob", "SLEEP 3")); o = t.m("interrupt", "bob"); time.sleep(0.4); then(); time.sleep(wait); return m, o
@team()
def test_11_mail_of_another_agent(t):
    m, o = on_hold(t, lambda: t.run("send", "bob", "SAY fyi", as_="cc")); check(t.state(m)["state"] == "stored", (t.state(m)["state"], ans(t, m), o)); t.m("start", "bob"); t.until(lambda: ans(t, m))
@team()
def test_11_doorbell_of_another_agent(t): m, o = on_hold(t, lambda: (t.m("topic", "new", "p"), t.run("post", "p", "@bob hello", as_="cc"))); check(t.state(m)["state"] == "stored", (t.state(m)["state"], ans(t, m)))
@team()
def test_11_person_writes(t): m, o = on_hold(t, lambda: t.m("send", "bob", "SAY go on"), 1); t.until(lambda: ans(t, m), 12); return o.strip()
@team()
def test_11_lead_that_interrupted_writes(t):
    """A lead session interrupts and then writes to the agent: `you` is the one who gave the command."""
    t.m("join", "lead", "--tool", "stub", "--session", "s-lead"); t.spawn("bob"); m = ask(t, "matt", "bob", "SLEEP 3\nSAY work-done"); t.until(lambda: acts(t, "bob", "SLEEP 3")); t.run("interrupt", "bob", as_="lead"); time.sleep(0.4); t.run("send", "bob", "SAY go on now", as_="lead"); t.until(lambda: ans(t, m), 10)


# 12 ----------------------------------------------------------- two topics
@team()
def test_12_two_topics(t):
    t.m("topic", "new", "one"); t.m("topic", "new", "two"); r = t.m("send", "topic:one,topic:two", "news", ok=False); a, b = "news" in t.m("board", "one"), "news" in t.m("board", "two"); check(a == b, (a, b, r)); t.m("send", "topic:one,topic:one", "again"); check("again" in t.m("board", "one")); return r.strip()[:120]


# 14 to 23 ------------------------------------------------------ orphans, role mail, circles, closed requests, inbox in a job, refused blocks
def stray(t, wait, cut):
    """`comms ask bb --wait` of aa: it does what is in `wait` first, and meanwhile `cut` ends the turn of aa."""
    t.spawn("aa", "bb"); f = t.home / "once"; p = t.home / "stray.py"; p.write_text(f"""import os, runpy, socket, sys, time
sys.argv = [{CLI!r}, "--home", {str(t.home)!r}, "ask", "bb", "SLEEP 1\\nSAY port-8080", "--wait", "40"]; tool = {t.q("select pid from agent where name='aa'")[0]["pid"]}
def alive():
    try: os.kill(tool, 0); return True
    except OSError: return False
def ready(): open({str(f)!r}, "w").close()
{wait}
runpy.run_path({CLI!r}, run_name="__main__")"""); ask(t, "matt", "aa", f"RUN test -e {f} && exit; exec {sys.executable} {p}\nSLEEP 1\nSAY no answer of bb yet"); t.until(f.exists); cut()
    r = t.until(lambda: ids(t, "bb", "reply"), 15)[0]; q = ids(t, "aa", "request")[0]; e = [x["what"] for x in t.q("select what from event where agent='aa' and (msg=? or what in('died','started','turn stopped')) order by rowid", q)]; check(e[1] in ("died", "turn stopped") and e[2] == "sent", f"the question came too early or too late for this test: {e}")
    t.until(lambda: any(f"[comms {r} " in x["text"] for x in t.inputs("aa")), 10, f"aa reads the answer of bb; it is {t.state(r)['state']}, {t.state(r)['mode_used']}")
@team()
def test_14_command_that_asks_after_the_crash(t): stray(t, "ready()\nwhile alive(): time.sleep(0.02)", lambda: os.kill(t.q("select pid from agent where name='aa'")[0]["pid"], signal.SIGKILL))
@team()
def test_14_command_that_comes_in_the_next_turn(t): stray(t, "real = socket.socket.connect\ndef slow(*a): ready(); time.sleep(1.5); return real(*a)\nsocket.socket.connect = slow", lambda: t.m("send", "aa", "SLEEP 5\nSAY urgent", "--now"))


@team()
def test_17_next_holder_gets_all_its_tries_after_a_closed_window(t):
    d = window(t, "ww"); t.m("role", "add", "rev", "ww"); t.spawn("cc"); f = d.parent / (d.name + ".jsonl"); f.mkdir(); m = ask(t, "matt", "role:rev", "SAY reviewed"); t.until(lambda: t.state(m)["agent"] == "ww"); t.m("role", "add", "rev", "cc")      # nothing can be written to this window
    t.until(lambda: t.state(m)["attempts"] == 3 and t.state(m)["state"] == "stored", 25); shutil.rmtree(d); f.rmdir(); t.until(lambda: ans(t, m), 12, f"an answer: {t.state(m)}"); check(ans(t, m) == [("cc", "reviewed")], ans(t, m))


def again(t, *cut):
    """Role mail whose holder is stopped and started while the other holder is busy."""
    t.spawn("bb", role=["rev"]); t.spawn("cc", "dd"); t.m("send", "dd", "SLEEP 30"); t.m("send", "cc", "SLEEP 7"); f = t.home / "rows"; m = ask(t, "matt", "role:rev", "\n".join([f"RUN echo row >> {f}", *(cut or [f"RUN {C(t)} ask cc 'SAY SAY from-cc' > /dev/null"]), "SAY reviewed"])); t.m("role", "add", "rev", "dd")
    t.until(lambda: acts(t, "bb", cut[0]) if cut else t.state(m)["waits"], 15); time.sleep(0.3); t.m("stop", "bb"); time.sleep(2.5); t.m("start", "bb"); t.until(lambda: ans(t, m), 20); x = shown(t, "bb", m); check(all("REMINDER" in y for y in x[1:]), f"handed out {len(x)} times without a word: {x[-1][:500]}")
@team()
def test_19_role_mail_that_waits_is_not_new_after_a_restart(t): again(t)
@team()
def test_19_role_mail_that_was_cut_off_comes_with_a_reminder(t): again(t, "SLEEP 3")


def circle(t, w):
    """aa asks dd and matt for its work. Both ask back during the same turn. The answers of aa must not wait for each other."""
    t.spawn("aa", "dd"); f = t.home / "dd.txt"; f.write_text(f"RUN {C(t)} ask aa 'dd: which box?' --steer > /dev/null\nSAY dd is done"); a = ask(t, "matt", "aa", f"RUN {C(t)} ask dd - < {f} > /dev/null\nRUN {C(t)} ask {w} 'Which port?' > /dev/null\nSLEEP 4\nSAY the first box")
    q = t.until(lambda: t.q("select id from message where sender='aa' and dest=?", w))[0]["id"]; b = ask(t, w, "aa", "me: which box?", "--steer"); t.until(lambda: ans(t, b), 14, f"an answer to the question back; {t.state(b)['note']}; open: {[(x['id'], x['sender'], x['dest']) for x in t.mj('open')]}")
    t.run("reply", q, "8080", as_=w); t.until(lambda: ans(t, a), 12); t.until(lambda: not t.mj("open"), 5, "nothing is open")
@team()
def test_20_circle_through_the_person(t): circle(t, "matt")
@team()
def test_20_circle_through_a_window(t): window(t, "ww", "busy"); circle(t, "ww")


@team()
def test_21_closed_request_gets_no_answer_meant_for_others(t):
    t.spawn("aa", "bb", "cc"); b = ask(t, "bb", "aa", "SLEEP 2"); t.until(lambda: acts(t, "aa", "SLEEP 2")); c = ask(t, "cc", "aa", "SAY for-cc", "--steer"); t.until(lambda: t.times_seen("aa", c) or t.state(c)["state"] == "accepted"); t.run("close", b, "--why", "not my area", as_="aa"); t.until(lambda: ans(t, c)); time.sleep(0.5); check(not ans(t, b), ans(t, b)); check(any("not my area" in x["text"] for x in t.inputs("bb")), "bb was not told")
@team()
def test_21_closed_request_beside_a_held_one(t):
    t.spawn("aa", "bb", "cc"); a = ask(t, "matt", "aa", f"RUN {C(t)} ask bb 'SLEEP 1.5¦SAY SLEEP 2~SAY for-matt' > /dev/null\nSAY wait"); t.until(lambda: acts(t, "aa", "SLEEP 2"), 15); c = ask(t, "cc", "aa", "please check", "--steer"); t.until(lambda: t.state(c)["state"] in ("accepted", "seen")); t.run("close", c, "--why", "no time", as_="aa"); t.until(lambda: ans(t, a)); time.sleep(0.5); check(not ans(t, c), ans(t, c))


@team()
def test_22_inbox_read_by_a_job_during_a_later_turn(t):
    t.spawn("aa", "cc"); f = t.home / "i.txt"; t.m("send", "aa", f"RUN (sleep 3; {C(t)} inbox > {f} 2>&1) >/dev/null 2>&1 &"); t.until(lambda: t.turns("aa") and t.turns("aa")[0]["ended"]); m = ask(t, "matt", "aa", "SLEEP 5\nSAY for-matt"); t.until(lambda: acts(t, "aa", "SLEEP 5")); c = ask(t, "cc", "aa", "SAY for-cc"); t.until(lambda: f.exists() and c in f.read_text(), 10, "the job reads it")
    t.until(lambda: ans(t, c), 12); check(ans(t, c) == [("aa", "for-cc")] and ans(t, m) == [("aa", "for-matt")], (ans(t, c), ans(t, m))); x = shown(t, "aa", c); check(len(x) == 1, len(x))
@team()
def test_22_inbox_read_in_the_turn_counts(t):
    t.spawn("aa", "cc"); m = ask(t, "matt", "aa", f"SLEEP 1.5\nRUN {C(t)} inbox"); t.until(lambda: acts(t, "aa", "SLEEP 1.5")); c = ask(t, "cc", "aa", "the question of cc"); t.until(lambda: ans(t, m) and ans(t, c)); time.sleep(1); check(not shown(t, "aa", c) and t.state(c)["mode_used"] == "read from the inbox", "it came a second time")


@team()
def test_23_refused_question_beside_an_answer(t):
    """The text beside a refused block goes out as the answer. The agent has to know that, or it keeps the real answer for a turn whose text goes nowhere."""
    t.spawn("aa", "bob"); m = ask(t, "matt", "aa", "SAY I asked bob. More when he answers.~^^ask bobb~Is the port free?~^^end"); t.until(lambda: ans(t, m)); n = t.until(lambda: t.q("select body from message where sender='comms' and dest='aa'"))[0]["body"]; check(m in n and "sent as your answer" in n and "comms" in n and f"reply {m}" in n, n)

@team()
def test_23_refused_question_in_the_turn_that_answers_held_work(t):
    t.spawn("aa", "bob"); f = t.home / "f"; f.write_text("SAY I ask carl too.~^^ask carll~Is it so?~^^end"); m = ask(t, "matt", "aa", f"RUN {C(t)} ask bob 'RUN cat {f}' > /dev/null\nSAY wait"); t.until(lambda: ans(t, m)); check("ask carl too" in ans(t, m)[0][1], ans(t, m)); n = t.until(lambda: t.q("select body from message where sender='comms' and dest='aa'"))[0]["body"]; check("sent as your answer" in n and f"reply {m}" in n, n)
@team()
def test_23_no_such_word_while_the_answer_is_held(t):
    t.spawn("aa", "bob"); m = ask(t, "matt", "aa", "SAY I asked bob.~^^ask bob~SLEEP 1.5~^^end~^^ask bobb~x~^^end"); n = t.until(lambda: t.q("select body from message where sender='comms' and dest='aa'"))[0]["body"]; check(not ans(t, m) and "sent as your answer" not in n, n); t.until(lambda: ans(t, m)); check("I asked" not in ans(t, m)[0][1], ans(t, m))


@team()
def test_24_withdrawn_request_is_not_asked_for(t):
    """matt takes a held request back, then the question it waited for is closed from outside a turn. Nothing may be left over."""
    t.spawn("aa", "bb"); m = ask(t, "matt", "aa", f"RUN {C(t)} ask bb 'SLEEP 20' > /dev/null\nSAY wait"); t.until(lambda: t.state(m)["waits"]); q = ids(t, "aa", "request")[0]; t.m("close", m); t.run("close", q, as_="aa"); time.sleep(1.5)
    d = t.state(m); check(d["state"] != "stored" and not d["waits"], d); t.m("interrupt", "bb", "--drop"); t.m("wait", "--idle", "aa", "bb", "--timeout", "8")


# 25 to 33 ------------------------------------------------------ the last check: commands that come late, role mail that moves, closed requests, notices
BOX = ("/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)")


@team()
def test_25_inbox_typed_before_a_stop(t):
    """`comms inbox` starts in a turn that is stopped, and reads only in the next one. By socket for aa, by file for bb."""
    for n, pre in (("aa", ""), ("bb", "/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' ")):
        t.spawn(n); f = t.home / f"once-{n}"; p = t.home / f"late-{n}.py"; p.write_text(f"import runpy, sys, time\nopen({str(f)!r}, 'w').close(); time.sleep(1.5); sys.argv = [{CLI!r}, '--home', {str(t.home)!r}, 'inbox']; runpy.run_path({CLI!r}, run_name='__main__')")
        m = ask(t, "matt", n, f"RUN test -e {f} && exit; exec {pre}{sys.executable} {p} > /dev/null\nSAY old work"); t.until(f.exists); u = t.mj("ask", n, "SLEEP 4\nSAY urgent", "--now")["id"]; t.until(lambda: ans(t, m) and ans(t, u), 20); check(ans(t, m) == [(n, "old work")] and ans(t, u) == [(n, "urgent")], (n, ans(t, m), ans(t, u)))
@team()
def test_25_inbox_read_by_a_job_in_a_sandbox(t):
    t.spawn("aa", "cc"); f = t.home / "i.txt"; t.m("send", "aa", f"RUN (sleep 3; /usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' {C(t)} inbox > {f} 2>&1) >/dev/null 2>&1 &"); t.until(lambda: t.turns("aa") and t.turns("aa")[0]["ended"]); m = ask(t, "matt", "aa", "SLEEP 5\nSAY for-matt"); t.until(lambda: acts(t, "aa", "SLEEP 5"))
    c = ask(t, "cc", "aa", "SAY for-cc"); t.until(lambda: f.exists() and c in f.read_text(), 10); check("will also come to you the usual way" in f.read_text(), f.read_text()); t.until(lambda: ans(t, c), 12); check(ans(t, c) == [("aa", "for-cc")] and ans(t, m) == [("aa", "for-matt")], (ans(t, c), ans(t, m)))


@team()
def test_26_question_typed_before_a_stop(t):
    """It belongs to the turn in which it was typed: matt's request waits for it, the urgent one does not."""
    t.spawn("aa", "bb"); f = t.home / "once"; p = t.home / "late.py"; p.write_text(f"import runpy, sys, time\nopen({str(f)!r}, 'w').close(); time.sleep(1.5); sys.argv = [{CLI!r}, '--home', {str(t.home)!r}, 'ask', 'bb', 'SLEEP 6\\nSAY SAY port-8080']; runpy.run_path({CLI!r}, run_name='__main__')")
    m = ask(t, "matt", "aa", f"RUN test -e {f} && exit; exec {sys.executable} {p} > /dev/null\nSAY interim"); t.until(f.exists); u = t.mj("ask", "aa", "SLEEP 3\nSAY urgent", "--now")["id"]; t0 = time.time(); t.until(lambda: ans(t, u), 15); dt = time.time() - t0; t.until(lambda: ans(t, m), 20); check(ans(t, m)[0][1] != "interim" and "port-8080" in ans(t, m)[0][1], ans(t, m)); check(dt < 5.5, f"the urgent answer took {dt:.1f} s")


@team()
def test_27_begun_role_mail_moves_with_a_warning(t):
    t.spawn("aa", role=["rev"]); t.spawn("bb"); m = ask(t, "matt", "role:rev", "SLEEP 3\nSAY mine"); t.until(lambda: acts(t, "aa", "SLEEP 3")); t.m("role", "add", "rev", "bb"); t.m("stop", "aa"); t.until(lambda: ans(t, m), 15); x = shown(t, "bb", m); check(ans(t, m) == [("bb", "mine")] and "another holder of this role had this before you" in x[0], x)
@team()
def test_27_role_mail_on_hold_stays(t):
    t.spawn("aa", role=["rev"]); t.spawn("bb"); m = ask(t, "matt", "role:rev", "SLEEP 3\nSAY mine"); t.until(lambda: acts(t, "aa", "SLEEP 3")); t.m("role", "add", "rev", "bb"); t.m("interrupt", "aa"); time.sleep(1); t.m("stop", "aa"); time.sleep(3); check(t.state(m)["agent"] == "aa" and not ans(t, m), t.state(m)); t.m("start", "aa"); t.until(lambda: ans(t, m), 15); check(ans(t, m) == [("aa", "mine")], ans(t, m))
@team(wakes_per_hour=1)
def test_27_work_that_was_cut_off_stays_in_spite_of_the_wake_limit(t):
    t.spawn("aa", role=["rev"]); t.spawn("bb", "cc"); m = ask(t, "cc", "role:rev", "SLEEP 2.5\nSAY mine"); t.until(lambda: acts(t, "aa", "SLEEP 2.5")); t.m("role", "add", "rev", "bb"); t.m("send", "aa", "SLEEP 1.5\nSAY urgent", "--now"); t.until(lambda: ans(t, m), 15); check(ans(t, m) == [("aa", "mine")], ans(t, m))


@team()
def test_28_a_request_that_the_agent_closed_stays_done(t):
    t.spawn("aa", "bb", "cc"); notes = lambda n: [r["body"] for r in t.q("select body from message where sender='comms' and dest=?", n)]
    b = ask(t, "bb", "aa", "SLEEP 2\nMUTE"); t.until(lambda: acts(t, "aa", "SLEEP 2")); t.run("close", b, "--why", "done already", as_="aa"); t.until(lambda: t.turns("aa")[-1]["ended"]); time.sleep(1); check(t.state(b)["state"] == "done" and len(notes("bb")) == 1, (t.state(b), notes("bb")))
    w = window(t, "ww", "busy", True); x = ask(t, "cc", "ww", "please", "--steer"); t.until(lambda: t.state(x)["state"] == "seen"); t.run("close", x, "--why", "no", as_="ww"); (w / "state").write_text("idle"); time.sleep(2); check(t.state(x)["state"] == "done" and not t.state(x)["note"], t.state(x))


@team()
def test_29_notice_names_only_who_got_the_text(t):
    t.spawn("aa", "bb"); b = ask(t, "bb", "aa", "SLEEP 2"); t.until(lambda: acts(t, "aa", "SLEEP 2")); m = ask(t, "matt", "aa", "SAY for-matt~^^ask carll~x~^^end", "--steer"); t.until(lambda: t.state(m)["state"] in ("accepted", "seen")); t.run("close", b, "--why", "not mine", as_="aa"); t.until(lambda: ans(t, m))
    n = t.until(lambda: t.q("select body from message where sender='comms' and dest='aa'"))[0]["body"]; check(m in n and b not in n and not ans(t, b), n)
@team()
def test_29_closed_and_only_mail_in_the_final_text(t):
    """The one who asked hears that the request was closed, and does not get an empty answer after that."""
    t.spawn("aa", "bb"); m = ask(t, "matt", "aa", "SLEEP 1.5\nSAY ^^send bb~please look~^^end"); t.until(lambda: acts(t, "aa", "SLEEP 1.5")); t.run("close", m, "--why", "bb does it", as_="aa"); t.until(lambda: t.turns("aa")[-1]["ended"]); time.sleep(0.5)
    check(not ans(t, m) and t.state(m)["state"] == "done" and t.q("select 1 from message where sender='aa' and dest='bb'"), ans(t, m))


@team()
def test_30_inbox_text_of_a_held_request(t):
    t.spawn("aa", "bb", "cc"); m = ask(t, "matt", "aa", f"RUN {C(t)} ask bb 'SLEEP 6' > /dev/null\nSAY interim"); t.until(lambda: t.state(m)["waits"]); o = t.home / "i"; c = ask(t, "cc", "aa", f"RUN {C(t)} inbox > {o}\nSAY for-cc"); t.until(lambda: ans(t, c), 15); x = o.read_text(); check(f"does not go to matt. To answer now:" in x and "is sent back to matt" not in x, x)


@team(interrupt_wait=3)
def test_31_urgent_mail_read_while_the_turn_is_stopped(t):
    t.spawn("aa"); o = t.home / "i"; ask(t, "matt", "aa", f"HANG\nSLEEP 1\nRUN test -e {o} || {C(t)} inbox > {o}\nSLEEP 5\nSAY old"); t.until(lambda: acts(t, "aa", "SLEEP 1")); u = t.mj("send", "aa", "SAY urgent", "--now")["id"]; x = t.until(lambda: shown(t, "aa", u), 15); check(u in o.read_text() and "REMINDER" in x[0], x)


@team()
def test_32_command_by_file_ends_with_its_hub(t):
    window(t, "ww", "busy"); t.spawn("aa"); t.m("wait", "--idle", "aa"); t0 = time.time(); p = subprocess.Popen([*BOX, sys.executable, CLI, "--home", str(t.home), "--as", "ww", "ask", "aa", "SLEEP 3\nSAY result", "--wait", "8"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=t.env)
    t.until(lambda: t.q("select 1 from message where sender='ww'")); time.sleep(.5); os.kill(t.hub_pid(), signal.SIGKILL); time.sleep(.3); t.m("agents"); o = p.communicate(timeout=30)[0]; check(p.returncode == 1 and "the hub ended before the answer came" in o and time.time() - t0 < 12, (o, time.time() - t0))


@team()
def test_33_addresses_that_reach_nobody_else(t):
    """The only holder of a role asks the role, a window asks itself in a list, and posts that call nobody."""
    t.spawn("aa", role=["rev"]); m = ask(t, "matt", "aa", "SAY my part~^^ask role:rev~please review~^^end"); t.until(lambda: ans(t, m), 10); n = t.until(lambda: t.q("select body from message where sender='comms' and dest='aa'"))[0]["body"]; check("only holder" in n, n)
    window(t, "ww"); x = t.run("ask", "ww,aa", "SAY x", as_="ww", json_=True)["id"]; t.until(lambda: t.times_seen("ww", x)); t.run("reply", x, "done", as_="ww"); t.until(lambda: not t.mj("open"), 10)
    t.m("topic", "new", "tt"); a, b = t.m("post", "tt", "Stop.", "--wake"), t.m("post", "tt", "@bbo please check"); check("nobody was woken" in a and "no agent is called bbo" in b, (a, b))
@team()
def test_33_role_whose_holders_cannot_start(t):
    """aa asks a role that nobody can take up. It hears that, and its own answer goes out."""
    d = t.home / "proj"; d.mkdir(); t.spawn("aa"); t.m("spawn", "stub", "bb", "--cwd", d, "--role", "rev"); t.m("wait", "--idle", "aa", "bb"); t.m("stop", "bb"); d.rmdir(); t.m("send", "bb", "hello"); t.m("start", "bb"); t.until(lambda: t.q("select 1 from agent where name='bb' and state='failed'"), 30)
    m = ask(t, "matt", "aa", "SAY ^^ask role:rev~Which port?~^^end"); t.until(lambda: ans(t, m), 12, "matt gets an answer"); check(any("no holder of role:rev can start" in x["text"] for x in t.inputs("aa")))


@team(expire=2, sends_per_10min=2)
def test_34_mail_to_the_person(t):
    """It waits in the inbox as long as needed, also when others got it too, and does not use up what an agent may send to the others."""
    t.spawn("aa", "bb"); m = t.run("ask", "matt,bb", "SAY which one?", as_="aa", json_=True)["id"]; t.run("send", "matt", "first", as_="aa"); t.run("send", "matt", "second", as_="aa"); t.run("send", "bb", "still allowed", as_="aa"); time.sleep(5); check([r["state"] for r in t.q("select state from delivery where msg=? and rcpt='matt'", m)] == ["waiting"]); check("which one?" in t.m("inbox"))
@team()
def test_34_small_refusals(t):
    t.spawn("aa"); o = t.run("leave", as_="aa", ok=False); check("only a window that joined can leave" in o, o); p = lambda *a: subprocess.run([sys.executable, CLI, "--home", str(t.home), "--as", "matt", *a], capture_output=True, text=True, env=t.env).returncode; check([p("send", "aa", "x", "--drop"), p("wait"), p("config", "nosuch"), p("config", "max_hops")] == [2, 2, 1, 0])
    x = t.home / "other"; (x / "sub").mkdir(parents=True); (x / "comms.db").touch(); check("WARNING" in t.m("spawn", "stub", "zz", "--cwd", x / "sub"))


if __name__ == "__main__": raise SystemExit(main(sys.modules[__name__]))
