"""Held answers, circles, stops and role mail: faults that independent reviews found, and their neighbours. Free: stub agents only."""
import json, os, signal, sys, threading, time
from harness import CLI, check, main, paths, team
from test_core import window
from test_faults import answers
N = [0]; NL = threading.Lock()
def f(t, *lines):
    """A message body in a file, to be sent with `ask X - < file`."""
    with NL: N[0] += 1; p = t.home / f"body{N[0]}"
    p.write_text("\n".join(lines)); return p
def C(t): return paths.cli_command(t.home)
def ask(t, to, *lines, as_="matt", o=()): return t.run("ask", to, "\n".join(lines), *o, as_=as_, json_=True)["id"]
def sub(t, to, body, *o): return f"RUN {C(t)} ask {to} - {' '.join(o)} < {body} > /dev/null"
def row(t, m, a=None): return [r for r in t.q("select * from delivery where msg=?", m) if a in (None, r["agent"])][0]
def held(t, m, s=8): return t.until(lambda: row(t, m)["waits"], s, f"{m} held")
def st(t, n): return t.q("select state from agent where name=?", n)[0]["state"]
def pid(t, n): return t.q("select pid from agent where name=?", n)[0]["pid"]
def got(t, m, who="aa", s=12): return t.until(lambda: answers(t, m).get(who), s, f"answer of {who} to {m}; {row(t, m)}")
def fed(t, n): return [x["text"] for x in t.inputs(n) if x["kind"] == "input"]
def idle(t, *n): t.m("wait", "--idle", *n)
def notes(t, who): return [r["body"] for r in t.q("select body from message where sender='comms' and dest=? order by seq", who)]
def once(t, name, cmd): p = t.home / name; return f"RUN test -e {p} || {{ touch {p}; {cmd[4:]}; }}", p


# 1 --------------------------------------------------------------
def ring(t, names, o="--steer"):
    t.spawn(*names); idle(t, *names); ms = {}; k = len(names)
    for i, n in enumerate(names): ms[n] = ask(t, n, f"SLEEP {1 + 0.45 * (k - i)}", sub(t, names[(i + 1) % k], f(t, f"SAY part-{n}"), o), "SLEEP 3.5", f"SAY end-{n}")
    time.sleep(6 + 0.45 * k); t.until(lambda: not t.mj("open"), 12, "every request closed; open: " + str([(x["id"], x["sender"], x["dest"]) for x in t.mj("open")])); return {n: answers(t, m) for n, m in ms.items()}
@team()
def test_1_ring_of_three(t): return ring(t, ["aa", "bb", "cc"])
@team()
def test_1_ring_of_four(t): return ring(t, ["aa", "bb", "cc", "dd"])
@team()
def test_1_asks_itself(t): t.spawn("aa"); m = ask(t, "aa", sub(t, "aa", f(t, "SAY self"), "--steer"), "SLEEP 1", "SAY x"); return got(t, m, s=8)
@team()
def test_1_ordinary_chain_still_waits(t):
    """aa asks bb, bb asks cc: nothing is a circle, so every answer has the one of the next in it."""
    t.spawn("aa", "bb", "cc"); m = ask(t, "aa", sub(t, "bb", f(t, sub(t, "cc", f(t, "SLEEP 1", "SAY SAY SAY deep")), "SAY interim-bb")), "SAY interim-aa"); x = got(t, m); check(x == "deep", x)


# 2 --------------------------------------------------------------
def at_work_on_answer(t, *more):
    t.spawn("aa", "bb", "cc", "dd"); a = ask(t, "aa", sub(t, "bb", f(t, "SAY SLEEP 5~SAY result-of-bb")), *more, "SAY interim", o=("--subject", "old work")); held(t, a); t.until(lambda: any("result-of-bb" in x for x in fed(t, "aa"))); time.sleep(0.3); return a
@team()
def test_2_now_drop(t):
    a = at_work_on_answer(t); u = ask(t, "aa", "SAY only-for-cc", as_="cc", o=("--now", "--drop")); got(t, u); time.sleep(2.5); print("     ", row(t, a)["state"], answers(t, a), notes(t, "matt"))
    check("only-for-cc" not in str(answers(t, a)), "matt got the answer for cc"); check(row(t, a)["state"] == "dropped" and any("dropped this" in x and a in x for x in notes(t, "matt")), "matt not told")
@team()
def test_2_interrupt_drop(t):
    a = at_work_on_answer(t); r = t.m("interrupt", "aa", "--drop"); time.sleep(2); print("     ", r.strip(), "|", row(t, a)["state"], row(t, a)["note"], notes(t, "matt"), "aa", st(t, "aa")); check(row(t, a)["state"] == "dropped" and notes(t, "matt"), "open for ever, nobody told")
@team()
def test_2_drop_leaves_other_held_work(t):
    t.spawn("aa", "bb", "cc", "dd"); b = ask(t, "aa", sub(t, "dd", f(t, "SLEEP 6", "SAY SAY for-cc")), "SAY interim", as_="cc"); held(t, b); a = ask(t, "aa", sub(t, "bb", f(t, "SAY SLEEP 5~SAY result-of-bb")), "SAY interim"); held(t, a); t.until(lambda: any("result-of-bb" in x for x in fed(t, "aa"))); time.sleep(0.3)
    t.m("interrupt", "aa", "--drop"); check(got(t, b) == "for-cc"); check(row(t, a)["state"] == "dropped", row(t, a)); check(not answers(t, a), answers(t, a))


# 3 --------------------------------------------------------------
def second_helper(t, cut):
    t.spawn("aa", "bb", "cc", "dd"); q, p = once(t, "asked-cc", sub(t, "cc", f(t, "SLEEP 7", "SAY SAY final-with-cc")))
    a = ask(t, "aa", sub(t, "bb", f(t, "SAY " + "~".join([q, "SLEEP 1.5", "SAY interim-still-waiting"]))), "SAY interim"); held(t, a); t.until(p.exists); t.until(lambda: t.q("select 1 from message where dest='cc'")); time.sleep(0.3); cut(); x = got(t, a, s=22); check(x == "final-with-cc", x); return x
@team()
def test_3_cut_by_now(t): return second_helper(t, lambda: ask(t, "aa", "SAY urgent", as_="dd", o=("--now",)))
@team()
def test_3_cut_by_interrupt_and_start(t): return second_helper(t, lambda: (t.m("interrupt", "aa"), t.m("start", "aa")))
@team()
def test_3_cut_by_hub_crash(t): return second_helper(t, lambda: (os.kill(t.hub_pid(), signal.SIGKILL), time.sleep(0.3), t.m("agents")))
@team()
def test_3_same_question_for_two_requests_and_cut(t):
    t.spawn("aa", "bb", "cc", "dd"); body = f(t, "SLEEP 7", "SAY SAY shared-result"); a = ask(t, "aa", sub(t, "bb", body), "SAY i1"); held(t, a); q, p = once(t, "again", sub(t, "bb", body)); b = ask(t, "aa", q, "SLEEP 1.5", "SAY interim-b", as_="cc"); t.until(p.exists); time.sleep(0.6)
    check(len(t.q("select 1 from message where dest='bb'")) == 1, "not a duplicate"); ask(t, "aa", "SAY urgent", as_="dd", o=("--now",)); x = got(t, b, s=20); check(x == "shared-result", x); got(t, a)
@team()
def test_3_question_of_the_urgent_turn_is_not_waited_for(t):
    """The urgent request in between asks somebody else, who is slow. matt's answer must not wait for that."""
    t.spawn("aa", "bb", "cc", "dd"); a = ask(t, "aa", sub(t, "bb", f(t, "SAY SLEEP 5~SAY for-matt")), "SAY interim"); held(t, a); t.until(lambda: any("for-matt" in x for x in fed(t, "aa"))); time.sleep(0.3)
    u = ask(t, "aa", sub(t, "cc", f(t, "SLEEP 14", "SAY SAY for-dd")), "SAY interim-u", as_="dd", o=("--now",)); t0 = time.time(); x = got(t, a, s=22); dt = time.time() - t0; check(x == "for-matt", x); check(got(t, u, s=20) == "for-dd"); check(dt < 11, f"it waited {dt:.0f} s, for the question of the urgent turn"); return f"{dt:.1f} s"


# 4 --------------------------------------------------------------
@team()
def test_4_second_held_request_is_announced(t):
    t.spawn("aa", "bb", "cc", "dd"); a = ask(t, "aa", sub(t, "bb", f(t, "SLEEP 4", "SAY SLEEP 5~SAY A1")), "SAY i"); held(t, a); b = ask(t, "aa", sub(t, "cc", f(t, "SLEEP 4.5", "SAY SAY B1")), "SAY i", as_="dd"); held(t, b); got(t, a), got(t, b); x = [y for y in fed(t, "aa") if "was held until" in y]
    n = len(t.turns("aa")); print("     ", n, "turns;", [y.split("[comms note:")[1][:60] for y in x]); told = lambda i: sum(f"{i} from" in y.split("[comms note:")[1] for y in x); check(told(a) == 1 and told(b) == 1, (told(a), told(b)))
@team()
def test_4_urgent_turn_gets_no_such_note(t):
    a = at_work_on_answer(t); u = ask(t, "aa", "SAY urgent", as_="cc", o=("--now",)); x = got(t, a); y = [z for z in fed(t, "aa") if f"[comms {u} " in z][0]; check(x == "result-of-bb", x); check("is sent as that answer" not in y, "the urgent turn was told that its final message goes to matt"); check(sum("is sent as that answer" in z for z in fed(t, "aa")) == 2)


# 6 --------------------------------------------------------------
def back(t, who, body, out): return f"RUN ({C(t)} ask {who} - --wait 20 < {body} > {out} 2>&1 &) ; sleep 2"
@team()
def test_6_idle_when_the_command_takes_it(t):
    t.spawn("aa", "bb"); out = t.home / "out"; m = ask(t, "aa", f"RUN test -e {out} || {{ {back(t, 'bb', f(t, 'SLEEP 4', 'SAY SAY bb-result'), out)[4:]}; }}", f"RUN tail -4 {out}"); held(t, m); x = got(t, m, s=10); check(x == "bb-result", x); check(len(t.turns("aa")) == 2, len(t.turns("aa"))); check("bb-result" in out.read_text(), "the command got nothing")
@team()
def test_6_in_another_turn(t):
    t.spawn("aa", "bb", "cc"); out = t.home / "out"; m = ask(t, "aa", f"RUN test -e {out} || {{ {back(t, 'bb', f(t, 'SLEEP 4', 'SAY SAY for-matt'), out)[4:]}; }}", "SAY part-for-matt"); held(t, m); u = ask(t, "aa", "SLEEP 6", "SAY for-cc", as_="cc"); got(t, u); x = got(t, m); check("for-matt" in x, x)
    check([y for y in fed(t, "aa") if "your answer to " + m in y], "aa was not told that its final message goes to matt too"); return x
@team()
def test_6_question_withdrawn(t):
    t.spawn("aa", "bb"); m = ask(t, "aa", once(t, "q1", sub(t, "bb", f(t, "SLEEP 9", "SAY x")))[0], "SAY what-I-have"); held(t, m); q = t.q("select id from message where dest='bb'")[0]["id"]; t.run("close", q, as_="aa"); x = got(t, m, s=8); return x
@team()
def test_6_read_from_the_inbox_in_another_turn(t):
    t.spawn("aa", "bb", "cc"); m = ask(t, "aa", sub(t, "bb", f(t, "SLEEP 1", "SAY SAY for-matt")), "SAY interim"); held(t, m); x = got(t, m); check(x == "for-matt", x); return len(t.turns("aa"))
@team()
def test_6_nothing_left_with_other_mail(t):
    t.spawn("aa", "bb", "cc"); m = ask(t, "aa", sub(t, "bb", f(t, "SLEEP 3", "SAY SAY for-matt")), "SAY interim"); held(t, m); u = ask(t, "aa", "SAY for-cc", as_="cc"); got(t, u); check(not answers(t, m)); x = got(t, m); check(x == "for-matt", x); check(len(t.turns("aa")) == 3, len(t.turns("aa")))


# 7 --------------------------------------------------------------
def bell(t):
    t.spawn("aa", "bb", "cc"); log = t.home / "log"; t.m("topic", "new", "gram"); p = t.run("post", "gram", f"@aa please check\nSLEEP 2\nRUN echo x >> {log}", as_="bb", json_=True)["id"]; t.until(lambda: t.times_seen("aa", p)); time.sleep(0.4); return p, log
@team()
def test_7_now(t): p, log = bell(t); u = ask(t, "aa", "SAY urgent", as_="cc", o=("--now",)); got(t, u); time.sleep(4); print("     ", row(t, p, "aa")["state"], "seen", t.times_seen("aa", p)); check(log.exists(), "never given back"); check(log.read_text() == "x\n")
@team()
def test_7_hub_crash(t): p, log = bell(t); os.kill(t.hub_pid(), signal.SIGKILL); time.sleep(0.3); t.m("agents"); time.sleep(5); print("     ", row(t, p, "aa")["state"], "seen", t.times_seen("aa", p)); check(log.exists(), "not given out again")
@team()
def test_7_interrupt_then_start(t): p, log = bell(t); t.m("interrupt", "aa"); time.sleep(1.5); check(not log.exists()); r = t.m("start", "aa"); print("     ", r.strip()); time.sleep(4); check(log.exists(), "not given back")
@team()
def test_7_plain_note_is_not_given_back(t):
    t.spawn("aa", "bb", "cc"); n = t.run("send", "aa", "fyi", "--note", as_="bb", json_=True)["id"]; a = ask(t, "aa", "SLEEP 2", "SAY old"); t.until(lambda: t.times_seen("aa", n)); time.sleep(0.3); ask(t, "aa", "SAY urgent", as_="cc", o=("--now",)); got(t, a); check(t.times_seen("aa", n) == 1 and row(t, n)["state"] in ("done", "seen"), row(t, n))


# 8 --------------------------------------------------------------
def withdrawn(t, stop):
    t.spawn("aa", role=["rev"]); t.spawn("cc"); a = ask(t, "aa", "SLEEP 20"); t.until(lambda: t.times_seen("aa", a)); time.sleep(0.3); t.m("close", a); stop(); time.sleep(0.8); r = ask(t, "role:rev", "SAY reviewed"); time.sleep(5); print("     ", row(t, a)["state"], "|", t.m("status", r).strip().splitlines()[-1], "| aa", st(t, "aa")); check(answers(t, r), "role mail waits beside an idle holder")
@team()
def test_8_interrupt(t): withdrawn(t, lambda: t.m("interrupt", "aa"))
@team()
def test_8_now(t): withdrawn(t, lambda: got(t, ask(t, "aa", "SAY stop that", as_="cc", o=("--now",))))


# 9 --------------------------------------------------------------
def role_held(t):
    t.spawn("aa", role=["rev"]); t.spawn("bb", "cc"); idle(t, "aa", "bb", "cc"); r = ask(t, "role:rev", f"RUN case $COMMS_ID in aa:*) {C(t)} ask bb - < {f(t, 'SLEEP 3', 'SAY SAY via-bb')} > /dev/null;; esac", "SAY own-work"); held(t, r); return r
@team()
def test_9_stop_moves_role_mail_on(t): r = role_held(t); t.m("role", "add", "rev", "cc"); t.m("stop", "aa"); x = got(t, r, "cc", 8); check(x == "own-work", x); t.m("start", "aa"); time.sleep(3); check(list(answers(t, r)) == ["cc"], answers(t, r)); check(not t.mj("open"))
@team()
def test_9_stop_and_start_of_the_only_holder(t): r = role_held(t); t.m("stop", "aa"); time.sleep(4); t.m("start", "aa"); x = got(t, r); print("     ", x, "asked bb", len(t.q("select 1 from message where dest='bb'"))); check(not t.mj("open"))
def fails(t, to, as_):
    d = t.home / "proj"; d.mkdir(); t.spawn("bb", "cc"); t.m("spawn", "stub", "aa", "--cwd", d, "--role", "rev"); idle(t, "aa", "bb", "cc"); m = ask(t, to, f"RUN case $COMMS_ID in aa:*) {C(t)} ask bb - < {f(t, 'SLEEP 2', 'SAY SAY x')} > /dev/null;; esac", "SAY own-work", as_=as_); held(t, m); d.rename(t.home / "away"); os.kill(pid(t, "aa"), signal.SIGKILL); return m
@team()
def test_9_sender_hears_that_it_cannot_start(t):
    m = fails(t, "aa", "cc"); t.until(lambda: st(t, "aa") == "failed", 25); time.sleep(1); x = [n for n in notes(t, "cc") if m in n]; print("     ", x); check(len(x) == 1, "cc was not told"); (t.home / "away").rename(t.home / "proj"); t.m("start", "aa"); y = got(t, m, s=10); return y
@team()
def test_9_role_mail_leaves_a_failed_holder(t): m = fails(t, "role:rev", "matt"); t.until(lambda: st(t, "aa") == "failed", 25); t.m("role", "add", "rev", "cc"); check(got(t, m, "cc", 8) == "own-work")


# 10 -------------------------------------------------------------
@team()
def test_10_helper_cannot_start(t):
    d = t.home / "proj"; d.mkdir(); t.spawn("aa"); t.m("spawn", "stub", "bb", "--cwd", d); idle(t, "aa", "bb"); t.m("stop", "bb"); d.rmdir(); t.m("start", "bb"); m = ask(t, "aa", sub(t, "bb", f(t, "SAY x")), "SAY interim"); t.until(lambda: len(t.turns("aa")) >= 2 and t.turns("aa")[-1]["ended"], 25); time.sleep(1.5)
    x = [y for y in fed(t, "aa") if "cannot start" in y]; print("     ", x[0][-900:].replace("\n", " / ")); print("     ", row(t, m)["note"], answers(t, m), notes(t, "matt")); check(answers(t, m), "matt gets nothing"); check(answers(t, m)["aa"] != "interim", answers(t, m)); check("is sent as that answer" in x[0], "aa was not told")
@team()
def test_10_helper_fails_while_the_asker_works(t):
    """The notice comes only after the asker's turn. Its interim text must not go out as the answer."""
    d = t.home / "proj"; d.mkdir(); t.spawn("aa"); t.m("spawn", "stub", "bb", "--cwd", d); idle(t, "aa", "bb"); t.m("stop", "bb"); d.rmdir(); m = ask(t, "aa", sub(t, "bb", f(t, "SAY x")), "SLEEP 14", "SAY interim"); time.sleep(1.5); t.m("start", "bb"); t.until(lambda: st(t, "bb") == "failed", 25); time.sleep(0.2); check(not t.turns("aa")[0]["ended"], "bb failed too late for this test"); t.until(lambda: answers(t, m), 15); print("     ", answers(t, m), len(t.turns("aa"))); check(answers(t, m)["aa"] != "interim", "interim text sent")


def dead_helper(t):
    d = t.home / "proj"; d.mkdir(); t.spawn("aa"); t.m("spawn", "stub", "bb", "--cwd", d); idle(t, "aa", "bb"); t.m("stop", "bb"); d.rmdir(); t.m("start", "bb"); t.m("send", "bb", "SAY x"); t.until(lambda: st(t, "bb") == "failed", 25)
@team()
def test_10_helper_was_dead_before(t): dead_helper(t); m = ask(t, "aa", "TELL x", sub(t, "bb", f(t, "SAY x")), "SAY interim"); x = got(t, m); check(x != "interim", x); check(any("cannot start" in y and "sent as that answer" in y for y in fed(t, "aa"))); return x
@team()
def test_10_helper_was_dead_before_mail_in_final_text(t): dead_helper(t); m = ask(t, "aa", "SAY ^^ask bb~what is it?~^^end"); x = got(t, m); check("sent messages" not in x, x); check(any("cannot start" in y for y in fed(t, "aa"))); return x


# 11 -------------------------------------------------------------
def on_hold(t, by="matt"): z = t.home / "ran"; a = ask(t, "aa", "SLEEP 2", f"RUN touch {z}"); t.until(lambda: t.times_seen("aa", a)); time.sleep(0.4); r = t.run("interrupt", "aa", as_=by); return a, z, r
@team()
def test_11_mail_from_another_agent(t):
    t.spawn("aa", "bb"); a, z, r = on_hold(t); b = ask(t, "aa", "SAY for-bb", as_="bb"); check(got(t, b) == "for-bb"); time.sleep(3.5); check(not z.exists(), "the stopped command ran after a message of bb; matt was told: " + r.strip()); check(row(t, a)["reminder"] == 4); print("     ", t.m("status", a).strip().splitlines()[-1]); t.m("send", "aa", "SAY go on"); t.until(z.exists, 8, "a message of matt lets it go on")
@team()
def test_11_answer_of_a_helper(t):
    t.spawn("aa", "bb"); z = t.home / "ran"; a = ask(t, "aa", sub(t, "bb", f(t, "SLEEP 2", "SAY SAY x")), "SLEEP 1.5", f"RUN touch {z}"); t.until(lambda: t.q("select 1 from message where dest='bb'")); time.sleep(0.3); t.m("interrupt", "aa"); time.sleep(6); check(not z.exists(), "released by the answer of a helper"); t.m("start", "aa"); t.until(z.exists, 8)
@team()
def test_11_hold_of_a_lead(t):
    """A joined window that is not the parent interrupts and then writes."""
    t.spawn("aa", "bb"); t.m("join", "lead", "--tool", "stub", "--session", "s-lead"); a, z, r = on_hold(t, "lead"); t.run("send", "aa", "SAY fyi", as_="bb"); time.sleep(3.5); check(not z.exists(), "released by bb"); t.run("send", "aa", "SAY go on", as_="lead"); t.until(z.exists, 8, "a message of the one who stopped it lets it go on")
@team()
def test_11_scheduled_before_the_stop(t):
    t.spawn("aa"); t.m("send", "aa", "SAY tick", "--after", "3s"); a, z, r = on_hold(t); time.sleep(6); check(not z.exists(), "a message written before the stop released it")


# 12 -------------------------------------------------------------
@team(max_wait=6)
def test_12_after_and_busy(t):
    t.spawn("aa"); idle(t, "aa"); m = t.mj("send", "aa", "SAY later", "--after", "7s")["id"]; time.sleep(5.5); w = ask(t, "aa", "SLEEP 4", "SAY work"); d = t.done(m); print("     ", d["mode_used"], answers(t, w)); check(d["mode_used"] == "started a turn", "it joined the turn as soon as it was due")
@team(max_wait=3)
def test_12_after_still_joins_later(t):
    t.spawn("aa"); idle(t, "aa"); m = t.mj("send", "aa", "SAY later", "--after", "2s")["id"]; w = ask(t, "aa", "SLEEP 9", "SAY work"); d = t.done(m, t=14); check(d["mode_used"] == "steer", d); x = d["t_accepted"] - t.q("select not_before n from message where id=?", m)[0]["n"]; check(2.8 < x < 4.5, x); return f"{x:.1f} s after it was due"
@team(max_wait=6)
def test_12_after_and_role(t):
    t.spawn("aa", "bb", role=["rev"]); idle(t, "aa", "bb"); m = ask(t, "role:rev", "SAY later", o=("--after", "7s")); time.sleep(5.3); t.m("send", "aa", "SLEEP 9"); t.m("send", "bb", "SLEEP 3.5"); time.sleep(2.4); x = row(t, m); print("     ", x["agent"], x["state"]); check(not x["agent"], "given to a busy holder at once"); got(t, m, "bb")


@team()
def test_notes_for_an_urgent_turn_and_for_two_questions(t):
    """The text of a stopped turn stays in the memory of the agent. The urgent turn says that the old work is not wanted there, and a turn with two questions asks for one answer each."""
    t.spawn("aa"); idle(t, "aa"); a = ask(t, "aa", "SLEEP 5", "SAY one"); t.until(lambda: st(t, "aa") == "busy"); time.sleep(0.4); b = ask(t, "aa", "SAY two", o=("--steer",)); time.sleep(0.6); c = ask(t, "aa", "SAY urgent", o=("--now",))
    check(got(t, c) == "urgent"); x = next(y for y in fed(t, "aa") if f"[comms {c} " in y); check(a in x and b in x and "was stopped for something urgent. That work is kept" in x, x); t.until(lambda: answers(t, a) and answers(t, b), 15)
    y = next(y for y in reversed(fed(t, "aa")) if f"[comms {a} " in y); check("now holds 2 open requests" in y and "write each answer after its ID" in y and "was stopped" not in y, y)
    d = ask(t, "aa", "SLEEP 5", "SAY three"); t.until(lambda: st(t, "aa") == "busy"); time.sleep(0.4); e = ask(t, "aa", "SAY instead", o=("--now", "--drop")); check(got(t, e) == "instead"); z = next(y for y in fed(t, "aa") if f"[comms {e} " in y); check(d in z and "no longer wanted" in z and "is kept" not in z, z)


@team()
def test_notes_after_two_urgent_messages_and_for_closed_questions(t):
    """The second urgent turn names the work that the first one stopped too, and a question that was withdrawn or closed is no longer counted."""
    t.spawn("aa"); idle(t, "aa"); turn = lambda m: next((y for y in fed(t, "aa") if f"[comms {m} " in y), None); a = ask(t, "aa", "SLEEP 5", "SAY one"); t.until(lambda: st(t, "aa") == "busy"); time.sleep(0.4)
    b = ask(t, "aa", "SLEEP 4", "SAY two", o=("--now",)); t.until(lambda: turn(b)); time.sleep(0.4); c = ask(t, "aa", "SAY three", o=("--now",)); check(got(t, c) == "three"); x = turn(c); check(f"your turn on {a}, {b} was stopped" in x, x)
    check(got(t, a) == "one" or "one" in got(t, a)); check("two" in got(t, b)); idle(t, "aa"); d = ask(t, "aa", "SAY four"); check(got(t, d) == "four"); check("was stopped" not in turn(d), turn(d))
    e = ask(t, "aa", "SLEEP 4", "SAY five"); t.until(lambda: st(t, "aa") == "busy"); time.sleep(0.4); t.m("close", e); f = ask(t, "aa", "SAY six", o=("--steer",)); t.until(lambda: turn(f)); check("open requests" not in turn(f), turn(f)); check("six" in got(t, f))


# 13 -------------------------------------------------------------
def cut_while_waiting(t, cut, bb="SLEEP 1", before="exec ", after=""):
    """aa waits in a command for bb when its turn is cut off. `exec`: the command takes the place of its shell, as with `sh -c "one command"`, so the hub does not know
    it as a shell command and does not end it. `after`: the command has the answer already, but aa has not seen what it printed."""
    t.spawn("aa", "bb"); idle(t, "aa", "bb"); once_, sh = t.home / "asked", t.home / "a.sh"; sh.write_text(f"test -e {once_} && exit\ntouch {once_}\n{before}{C(t)} ask bb - --wait 30 < {f(t, bb, 'SAY SAY port-8080')}{after}\n")
    a = ask(t, "aa", f"RUN sh {sh}", "SAY interim"); r = lambda: t.q("select d.* from message m join delivery d on d.msg=m.id where m.sender='bb' and m.kind='reply'"); t.until(lambda: r() and r()[0]["mode_used"] if after else once_.exists() if "sleep" in before else t.q("select 1 from message where dest='bb'")); time.sleep(0.3)
    cut(); t.until(r, 12, "bb answers"); time.sleep(0.5); st(t, "aa") == "stopped" and t.m("start", "aa"); t.until(lambda: any("port-8080" in x for x in fed(t, "aa")), 10, f"aa reads the answer of bb; {r()}"); time.sleep(1.5); check(sum("port-8080" in x for x in fed(t, "aa")) == 1 and r()[0]["state"] == "done", r()); return got(t, a)
def kill(t): os.kill(pid(t, "aa"), signal.SIGKILL)
def urgent(t): ask(t, "aa", "SLEEP 2.5", "SAY urgent", o=("--now",))
@team()
def test_13_the_agent_dies(t): return cut_while_waiting(t, lambda: kill(t))
@team()
def test_13_the_agent_dies_before_the_question_is_out(t): return cut_while_waiting(t, lambda: kill(t), bb="SLEEP 0.2", before="sleep 0.7; ")
@team()
def test_13_the_question_goes_out_after_the_turn_was_cut_off(t):
    """The command was still starting when aa died, so its question is written down after the end of that turn and before the next one. The work waits for it all the same."""
    x = cut_while_waiting(t, lambda: kill(t), bb="SLEEP 4", before="sleep 0.7; "); q = t.q("select coalesce(typed, created) at from message where sender='aa' and dest='bb'")[0]["at"]; e = [r for r in t.q("select ended, status from turn where agent='aa' order by id") if r["status"] == "cut off"]
    check(e and q > e[0]["ended"], "the question was too early for this test"); check(x == "port-8080", x)
@team()
def test_13_now(t): return cut_while_waiting(t, lambda: urgent(t))
@team()
def test_13_stop(t): return cut_while_waiting(t, lambda: t.m("stop", "aa"))
@team()
def test_13_the_agent_dies_when_the_command_has_it(t): check(cut_while_waiting(t, lambda: kill(t), "SLEEP 0.2", "", "; sleep 6") != "interim")
@team()
def test_13_now_when_the_command_has_it(t): check(cut_while_waiting(t, lambda: urgent(t), "SLEEP 0.2", "", "; sleep 6") != "interim")
@team()
def test_13_stop_when_the_command_has_it(t): check(cut_while_waiting(t, lambda: t.m("stop", "aa"), "SLEEP 0.2", "", "; sleep 6") != "interim")


# 14 -------------------------------------------------------------
def let_go_during_a_turn(t, write, before=()):
    """matt writes while aa, whose work is on hold, is in a turn for somebody else."""
    t.spawn("aa", "cc"); idle(t, "aa", "cc"); a = ask(t, "aa", *before, "SLEEP 3", "SAY old-work"); t.until(lambda: t.times_seen("aa", a) and (not before or t.q("select 1 from message where dest='matt' and sender='aa'"))); time.sleep(0.3); t.m("interrupt", "aa"); check(row(t, a)["reminder"] == 4, row(t, a))
    c = ask(t, "aa", "SLEEP 2.5", "SAY for-cc", as_="cc"); t.until(lambda: t.times_seen("aa", c)); time.sleep(0.3); check(row(t, a)["reminder"] == 4, "released by cc"); write(); x = got(t, a); check("old-work" in x, x)
@team()
def test_14_steer(t): let_go_during_a_turn(t, lambda: t.m("send", "aa", "SAY go on", "--steer"))
@team()
def test_14_now(t): let_go_during_a_turn(t, lambda: t.m("send", "aa", "SAY go on", "--now"))
@team()
def test_14_reply(t): let_go_during_a_turn(t, lambda: t.m("reply", t.q("select id from message where dest='matt' and sender='aa'")[0]["id"], "SAY yes"), [once(t, "q", sub(t, "matt", f(t, "May I?")))[0]])


# 15 -------------------------------------------------------------
@team()
def test_15_same_question_again_to_a_dead_helper(t):
    dead_helper(t); t.spawn("cc"); a = ask(t, "aa", "SAY ^^ask bb~what is it?~^^end"); got(t, a); b = ask(t, "aa", "SAY ^^ask bb~what is it?~^^end~", as_="cc"); x = got(t, b); check(len(t.q("select 1 from message where dest='bb' and kind='request'")) == 1, "not a duplicate"); check("sent messages" not in x, x); check(sum("cannot start" in y for y in fed(t, "aa")) == 2); return x


# 16 -------------------------------------------------------------
@team()
def test_16_the_next_holder_has_fresh_tries(t):
    t.spawn("aa", role=["rev"]); idle(t, "aa"); m = ask(t, "role:rev", "RUN case $COMMS_ID in aa*) kill -9 $PPID; sleep 5;; esac", "SAY reviewed"); t.until(lambda: row(t, m)["agent"] == "aa"); t.spawn("cc", role=["rev"]); t.until(lambda: st(t, "aa") == "failed", 25); x = got(t, m, "cc", 8); check(x == "reviewed", x); check(t.times_seen("cc", m) == 1 and not any(m in n for n in notes(t, "matt")), notes(t, "matt"))


@team()
def test_16_nobody_is_left(t):
    """Mail that crashes every holder is kept, and its sender hears of it."""
    ok = t.home / "ok"; t.spawn("aa", "cc", role=["rev"]); idle(t, "aa", "cc"); m = ask(t, "role:rev", f"RUN test -e {ok} || (kill -9 $PPID; sleep 5)", "SAY reviewed"); t.until(lambda: st(t, "aa") == st(t, "cc") == "failed", 40); n = t.until(lambda: [x for x in notes(t, "matt") if m in x], 5, "matt is told"); check(len(n) == 1 and "Your message is kept" in n[0], n); ok.touch(); t.m("start", "cc"); check(got(t, m, "cc") == "reviewed")
@team()
def test_16_the_next_holder_did_not_do_the_work(t):
    """aa was to be asked for the answer it had held, but cannot start. cc is not told that it did the work already."""
    d = t.home / "proj"; d.mkdir(); t.spawn("bb", "cc"); t.m("spawn", "stub", "aa", "--cwd", d, "--role", "rev"); idle(t, "aa", "bb", "cc"); m = ask(t, "role:rev", f"RUN case $COMMS_ID in aa:*) {C(t)} ask bb - < {f(t, 'SLEEP 30')} > /dev/null;; esac", "SAY own-work"); held(t, m); d.rename(t.home / "away"); os.kill(pid(t, "aa"), signal.SIGKILL)
    t.until(lambda: st(t, "aa") == "asleep"); t.m("role", "add", "rev", "cc"); t.run("close", t.q("select id from message where dest='bb'")[0]["id"], as_="aa"); check(got(t, m, "cc", 25) == "own-work"); x = [y for y in fed(t, "cc") if f"[comms {m} " in y]; check(t.q("select 1 from event where what='asked for the held answer' and msg=?", m) and len(x) == 1 and "Do not do the work again" not in x[0], x)


# 17 ------------------------------------------------------------- an open window that can be stopped, such as agy
def window_at_work(t): d = window(t, "ww", "busy", interrupt=True); t.spawn("cc"); q = ask(t, "ww", "rename the module", as_="cc", o=("--steer",)); t.until(lambda: row(t, q)["state"] == "seen"); time.sleep(0.4); return d, q
@team()
def test_17_now_gives_the_work_back(t): d, q = window_at_work(t); t.m("send", "ww", "wrong branch", "--now"); t.until(lambda: t.times_seen("ww", q) == 2, 6, f"given back; {row(t, q)}"); x = [y["text"] for y in t.inputs("ww")]; check("wrong branch" in x[1] and "REMINDER" in x[2], x)
@team()
def test_17_drop_tells_the_sender(t): d, q = window_at_work(t); t.m("interrupt", "ww", "--drop"); t.until(lambda: any(q in n and "dropped" in n for n in notes(t, "cc")), 4, f"cc is told; {row(t, q)}"); check(row(t, q)["state"] == "dropped")
def window_on_hold(t, go): d, q = window_at_work(t); t.m("interrupt", "ww"); t.run("send", "ww", "fyi", as_="cc"); time.sleep(1.5); check(t.times_seen("ww", q) == 1 and row(t, q)["reminder"] == 4, row(t, q)); go(); t.until(lambda: t.times_seen("ww", q) == 2, 6, f"given back; {row(t, q)}")
@team()
def test_17_hold_until_the_person_writes(t): window_on_hold(t, lambda: t.m("send", "ww", "go on"))
@team()
def test_17_hold_until_start(t): window_on_hold(t, lambda: t.m("start", "ww")); check("in its own window" in t.m("start", "ww", ok=False))


if __name__ == "__main__": sys.exit(main(sys.modules[__name__]))
