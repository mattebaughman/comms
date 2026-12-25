"""Claim and attachment regressions. Free, isolated teams. Run python3 tests/test_peer.py."""
import os
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from harness import check, main, team
from comms import hub, paths
from comms.hub import Hub, Refuse, Runner
from comms.store import Store


@team()
def test_parent_after_a_symlink_means_the_targets_parent(t):
    t.spawn("aa", "bb")
    src = t.home / "src"
    (src / "sub").mkdir(parents=True)
    (src / "f").touch()
    link = t.home / "link"
    link.symlink_to(src / "sub")
    indirect = link / ".." / "f"
    check(indirect.samefile(src / "f"))
    t.run("claim", indirect, as_="aa")
    held = t.run("claim", src / "f", as_="bb", ok=False)
    check("held by aa" in held, held)
    t.run("claim", t.home / "f", as_="bb")  # Different file despite the same basename.
    t.run("release", indirect, as_="aa")
    t.run("claim", src / "f", as_="bb")


@team()
def test_takeover_does_not_strand_a_waiter_on_a_sibling(t):
    t.spawn("aa", "bb", "cc")
    t.m("wait", "--idle", "aa", "bb", "cc")
    src = t.home / "src"
    src.mkdir()
    t.run("claim", src, as_="aa")
    waiting = t.run("claim", src / "b", "--tell", as_="cc", ok=False)
    check("held by aa" in waiting and t.q("select * from want where agent='cc'"), waiting)
    result = t.run("claim", src / "a", "--take", as_="bb", ok=False)
    # A refusal must keep the folder. If takeover is allowed, b is free immediately.
    if t.q("select 1 from claim where key=? and agent='aa'", str(src)):
        check(not t.q("select 1 from claim where agent='bb'"), result)
        t.run("release", src, as_="aa")
    else:
        check(t.q("select 1 from claim where key=? and agent='bb'", str(src / "a")), result)
    t.until(lambda: any(str(src / "b") in r["text"] and "is free now" in r["text"]
                        for r in t.inputs("cc")), what="cc learned that b was free")
    check(not t.q("select * from want where agent='cc'"))
    t.run("claim", src / "b", as_="cc")


@team()
def test_reply_reattaching_a_changed_file_keeps_the_original_warning(t):
    t.spawn("aa")
    path = t.home / "review.txt"
    path.write_text("one")
    req = t.run("ask", "matt", "Review", "--file", path, as_="aa", json_=True)["id"]
    path.write_text("two")
    reply = t.mj("reply", req, "Updated", "--file", path)["id"]
    r = t.mj("status", reply)
    check(not r["refs"][0].get("now"), r)
    check(any(str(path) in line and "changed since then" in line for line in r["since"]), r)
    t.until(lambda: any(reply in row["text"] and "changed since then" in row["text"]
                        for row in t.inputs("aa")), what="aa saw the changed request file")


@contextmanager
def local_hub():
    """Exercise interleavings at a specific lookup. No sockets, driver processes or pollers."""
    with tempfile.TemporaryDirectory() as tmp:
        h = Hub.__new__(Hub)
        h.home = Path(tmp).resolve()
        h.s = Store(h.home)
        h.lock, h.human, h.cli = h.s.lock, "matt", "comms"
        h.dirty, h.bell, h.version = threading.Event(), threading.Condition(), 0
        h.runners, h.expecting, h.stopping = {}, {}, False
        try:
            h.s.x("insert into agent(name,kind) values('matt','human')")
            for name in ("aa", "bb"):
                h.s.x("insert into agent(name,kind,tool,state) values(?,'owned','stub','busy')", name)
                h.runners[name] = Runner(h, name)  # Registered, never started.
            yield h
        finally:
            h.s.db.close()


def test_folder_created_between_the_two_path_lookups():
    with local_hub() as h:
        folder = h.home / "new"
        h.op_claim("aa", {"what": [str(folder)]}, {}, None)
        held = h.held

        def create_then_read():
            folder.mkdir(exist_ok=True)
            return held()

        h.held = create_then_read
        try:
            h.op_claim("bb", {"what": [str(folder / "child")]}, {}, None)
        except Refuse as e:
            check("held by aa" in str(e), str(e))
        check(folder.is_dir(), "did not exercise the change between lookups")
        rows = h.s.q("select key,agent from claim")
        check(rows == [{"key": str(folder), "agent": "aa"}], rows)


def test_stopped_agent_with_a_running_job_is_not_finished():
    with local_hub() as h:
        h.jobs = lambda *args: ["python3"]
        for state in ("stopped", "failed"):
            h.s.set_agent("aa", state=state)
            check(not h.finished("aa"), f"{state} while a command still runs")


def test_unproven_repeat_preserves_the_proven_reason():
    with local_hub() as h:
        h.op_claim("aa", {"what": ["exp:a"], "why": "first"}, {}, None)
        try:
            h.op_claim("aa", {"what": ["exp:a"], "why": "second"}, {"weak": True}, None)
        except Refuse:
            pass
        row = h.s.one("select weak,why from claim where key='exp:a'")
        check(row == {"weak": 0, "why": "first"}, row)


def test_hardlink_claim_survives_an_atomic_save_of_the_other_name():
    with local_hub() as h:
        x, y, replacement = (h.home / n for n in ("x", "y", "new"))
        x.write_text("original")
        os.link(x, y)
        for path in (x, y):
            h.op_claim("aa", {"what": [str(path)]}, {}, None)
        replacement.write_text("updated")
        replacement.replace(x)
        try:
            h.op_claim("bb", {"what": [str(y)]}, {}, None)
        except Refuse as e:
            check("held by aa" in str(e), str(e))
        rows = h.s.q("select key,agent from claim")
        check({r["key"]: r["agent"] for r in rows} == {str(x): "aa", str(y): "aa"}, rows)


def test_timeout_rechecking_a_new_hardlink_cannot_grant_it():
    with local_hub() as h:
        original, alias = h.home / "original", h.home / "alias"
        original.touch()
        os.link(original, alias)
        h.op_claim("aa", {"what": [str(original)]}, {}, None)
        spots = hub.spots

        def lookup(key):
            # Only this team's second lookup of alias loses the disk identity.
            return paths.spots(key, disk=False) if key == str(alias) else spots(key)

        with patch.object(hub, "spots", lookup):
            try:
                h.op_claim("bb", {"what": [str(alias)]}, {}, None)
            except Refuse as e:
                check("disk" in str(e), str(e))
            else:
                raise AssertionError("both names of the same file were granted")
        check(not h.s.q("select 1 from claim where agent='bb'"))


def test_retirement_during_claim_cannot_leave_an_orphan():
    with local_hub() as h:
        held = h.held

        def retire_then_read():
            h.held = held
            h.op_control("matt", {"name": "aa", "do": "retire"}, {}, None)
            return held()

        h.held = retire_then_read
        try:
            h.op_claim("aa", {"what": ["exp:run"]}, {}, None)
        except Refuse:
            pass
        check(h.s.agent("aa")["state"] == "retired")
        check(not h.s.q("select * from claim where agent='aa'"), "retired aa acquired a claim")
        h.op_claim("bb", {"what": ["exp:run"]}, {}, None)


def test_lost_connection_is_not_proof_the_window_stopped():
    with local_hub() as h:
        h.s.set_agent("aa", kind="external", state="gone", reason="connection timed out")
        check(not h.finished("aa"), "a disconnected window may still be working")


def test_waiter_already_holds_one_of_two_requested_names():
    with local_hub() as h:
        h.op_claim("aa", {"what": ["exp:mine"]}, {}, None)
        h.op_claim("bb", {"what": ["exp:other"]}, {}, None)
        try:
            h.op_claim("aa", {"what": ["exp:mine", "exp:other"], "tell": True}, {}, None)
        except Refuse as e:
            check("held by bb" in str(e), str(e))
        check(h.s.q("select 1 from want where agent='aa'"))
        h.op_release("bb", {"what": ["exp:other"]}, {}, None)
        h.freed()
        notices = h.s.q("select body from message where sender='comms' and dest='aa'")
        check(len(notices) == 1 and "exp:other" in notices[0]["body"], notices)
        check(not h.s.q("select 1 from want where agent='aa'"))


def test_returned_role_mail_during_file_check_is_skipped():
    with local_hub() as h:
        h.s.set_agent("aa", state="idle")
        h.s.x("insert into role values('dev','aa')")
        path = h.home / "draft"
        path.write_text("review this")
        msg, _ = h.put("matt", ["role:dev"], "review", files=[h.ref(str(path))])
        ds = h.s.q("select * from delivery where agent='aa'")
        looks = h.looks

        def move(m, *args, **kwargs):
            h.give_back(m["id"], "aa", "stop")
            return looks(m, *args, **kwargs)

        h.looks = move
        h.runners["aa"].hand_over(ds, join=False)
        row = h.s.one("select agent,state from delivery where msg=?", msg["id"])
        check(row == {"agent": None, "state": "stored"}, row)
        check(not h.s.q("select * from turn"))


def test_withdrawn_unread_answer_is_not_returned_after_file_check():
    with local_hub() as h:
        msg, _ = h.put("aa", ["bb"], "review", kind="request")
        h.expect(msg["id"], 1)
        path = h.home / "draft"
        path.write_text("obsolete")
        answer = h.post_reply("bb", msg, "obsolete", files=[h.ref(str(path))])
        looks = h.looks

        def withdraw(m, *args, **kwargs):
            h.looks = looks
            h.op_close("bb", {"id": answer["id"]}, {}, None)
            return looks(m, *args, **kwargs)

        h.looks = withdraw
        result = h.take_reply(msg, "aa", 0.1, {"gone": lambda: False})
        check(h.s.message(answer["id"])["closed"], "withdrawal did not run")
        check(not (result or {}).get("replies"), "returned a withdrawn answer")


if __name__ == "__main__":
    sys.exit(main(sys.modules[__name__]))
