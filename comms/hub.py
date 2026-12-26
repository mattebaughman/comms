"""The hub: one process that owns the store, starts agents and decides when each message is handed over."""
import collections, fcntl, hashlib, hmac, json, os, re, secrets, shlex, signal, socket, sqlite3, stat, subprocess, sys, threading, time, traceback, unicodedata
from pathlib import Path

from . import drivers, paths, text, who
from .drivers import codex
from .drivers.base import DriverError, seen_in, transcripts
from .store import Store, now

LEVELS = ["read", "write", "full"]
TOOLS = ["claude", "codex", "muse", "agy", "grok", "stub"]
WAKES = ("queue", "steer", "now")     # `note` never wakes anybody
RANK = {"note": 0, "queue": 1, "steer": 2, "now": 3}
BAD = "('failed','expired','dropped','withdrawn')"
OWN = "(coalesce(m.weak,0)=0 or exists(select 1 from agent where name=m.sender and shared=1))"      # asked by the agent itself. An agent on Codex's shared daemon has no key to prove it
EMPTY = "(sent messages, no other answer)", "(no answer: the messages it wrote could not be sent)"      # stands for a final message that held only mail to others
NO_REPLY = "the window read it and ended its turn without the reply command; it can still answer"
LIMIT = re.compile(r"(?i)usage.?limit|rate.?limit|hit your .{0,20}limit|limit (reached|exceeded|will reset)|quota|resource.?exhausted|too many requests|\b429\b|out of (credits|usage)")


class Refuse(Exception):
    """A clear no, with the reason, for whoever called."""


def num(x):
    if x is None: return None
    try: v = float(x)
    except (TypeError, ValueError): v = -1.0
    if not 0 <= v < 1e10: raise Refuse(f"{x} is not a time")
    return v


def soon(f, other, wait=10):
    """f(), or `other` if that takes too long. For everything that touches files of others: a network drive that is gone can block for minutes."""
    out = []; t = threading.Thread(target=lambda: out.append(f()), daemon=True); t.start(); t.join(wait); return out[0] if out else other


def mark(st): return [st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns]      # the same as before: nobody wrote to the file, and the path still leads to it


def spots(p): return soon(lambda: paths.spots(p), None, 3) or paths.spots(p, disk=False)


class Runner(threading.Thread):
    """Looks after one agent. All decisions about its mail are made here, one at a time."""
    def __init__(self, hub, name):
        super().__init__(daemon=True, name="run-" + name)
        self.h, self.name_ = hub, name
        self.cv = threading.Condition(); self.poked = False
        self.driver = None; self.turn = self.last = self.noted = None; self.closing = False
        self.last_active = now(); self.fails = []; self.exited = None; self.start_wanted = False; self.gen = 0
        self.joining = []       # mail that is being added to the running turn at this moment
        self.odd = None; self.rest_until = 0.0; self.errs = []; self.untold = False
        self.ending = False     # its process is being closed right now
        self.cmds = {}          # shell commands of the running turn, looked at every few seconds
        self.halted = []        # the mail of turns that urgent messages stopped, until one of these messages is through

    @property
    def a(self): return self.h.s.agent(self.name_)

    def poke(self):
        with self.cv: self.poked = True; self.cv.notify()

    def run(self):
        delay = 0.0
        while not self.closing:
            with self.cv:
                if not self.poked: self.cv.wait(delay)
                self.poked = False
            if self.closing: break
            try: delay = self.step()
            except Exception: self.h.bug(self.name_); delay = 2.0

    # ---------------------------------------------------------------- what the driver reports
    def on(self, ev, **d):
        """A report must not get lost when the store cannot take it at once (another program holds it, or the disk is full), and an error here must
        not reach the driver, which still has to notice the end of the turn. All of a report is written, or nothing and it is tried again."""
        d = {k: text.whole(v) if isinstance(v, str) else v for k, v in d.items()}; g = self.gen; end = now() + 600
        while True:
            with self.h.lock:
                t = self.turn
                try:
                    with self.h.s.tx(): self.take(ev, **d)
                    self.untold = False; break
                except Exception as e:
                    self.turn = t; self.untold = isinstance(e, sqlite3.OperationalError) and now() < end
                    if not self.untold: self.h.bug(self.name_); break
            time.sleep(0.5)
            if self.closing or g != self.gen: self.untold = False; return
        self.h.changed(); self.poke()

    def take(self, ev, **d):
        s = self.h.s; n = self.name_; self.last_active = now()
        with self.h.lock:
            if ev == "busy":
                s.set_agent(n, state="busy", seen=now())
                own = self.a["kind"] == "owned"
                if not self.turn: self.begin(d.get("ids") or list(self.joining) or
                                             ([] if own else [x["msg"] for x in s.q("select msg from delivery where agent=? and state='accepted'", n)]), late=True)    # started by the person, by the tool, or by mail that came too late for the turn before
            elif ev == "seen":
                for i in d["ids"]:
                    if s.x("update delivery set state='seen', t_seen=? where msg=? and agent=? and state in('sending','accepted')", now(), i, n):
                        s.event("seen", n, i)
                        if not self.turn and self.a["kind"] != "owned": s.x("update delivery set state='done', note=null, t_done=? where msg=? and agent=?", now(), i, n)
                        if self.turn and i in self.turn["joined"]: self.turn["cuts"].add(len(self.turn["text"]))
            elif ev == "say":
                s.event("say", n, detail=d["text"])
                if self.turn: self.turn["text"].append(d["text"])
            elif ev == "part":      # one of several prompts in this turn is answered: keep what was said last for its sender
                if self.turn: self.turn["cuts"].add(len(self.turn["text"]))
            elif ev in ("act", "denied", "ended commands"):
                s.event(ev, n, detail=d["text"])
                if ev == "denied" and self.turn: self.turn["denied"] = " ".join(d["text"].split())[:200]
            elif ev == "session": s.set_agent(n, session=d["id"])
            elif ev == "idle":
                s.set_agent(n, state="idle", seen=now()); self.finish(d.get("status", "ok"), d.get("text") or "", late=d.get("late") or ())
            elif ev == "exit": self.exited = d

    def begin(self, ids, late=False):
        s = self.h.s
        with s.lock:
            cur = s.db.execute("insert into turn(agent,started,status,msgs) values(?,?,?,?)", (self.name_, now(), "running", json.dumps(ids)))
        self.keep({}); self.turn = {"id": cur.lastrowid, "ids": list(ids), "text": [], "t0": now(), "joined": set(), "cuts": set(),
                                   "told": dict(self.last["told"]) if late and self.last else {}}      # message -> the held requests that its text named; late mail brings its own note with it, not those of the others
        for i in ids: s.x("update delivery set turn=? where msg=? and agent=?", cur.lastrowid, i, self.name_)

    def add_to_turn(self, ids):
        if not self.turn: self.begin([])
        self.turn["ids"] += ids; self.turn["joined"] |= set(ids); self.turn["cuts"].add(len(self.turn["text"]))
        self.h.s.x("update turn set msgs=? where id=?", json.dumps(self.turn["ids"]), self.turn["id"])

    def finish(self, status, final, late=()):
        """A turn is over: close its messages, send answers back, or keep work that was cut off.
        `late` and `joining`: mail that was handed over but did not make it into this turn. It stays open for the next one."""
        s = self.h.s; t = self.turn
        if not t: return
        late = set(late) | {i for i in self.joining if (s.one("select state from delivery where msg=? and agent=?", i, self.name_) or {}).get("state") != "seen"}
        t["ids"] = [i for i in t["ids"] if i not in late]
        final = final or (t["text"][-1] if t["text"] else "")
        if t["joined"] - late and status == "ok":      # mail joined this turn: what was said before it came in may be the answer to the older request
            parts = [t["text"][c - 1] for c in sorted(t["cuts"]) if 0 < c <= len(t["text"])] + [final]
            final = "\n\n".join(p for i, p in enumerate(parts) if p.strip() and p not in parts[:i])
        t["refused"] = []
        if status == "ok" and self.driver and self.driver.owned:
            try: final = self.h.outbox(self.name_, final, t)
            except Exception: s.event("bug", self.name_, detail=traceback.format_exc()[-1800:])
        self.last, self.turn = t, None; t["end"] = now()
        if status == "ok": self.errs = []; self.fails = []; self.halted = []
        s.x("update turn set ended=?, status=?, text=?, msgs=? where id=?", now(), status, final, json.dumps(t["ids"]), t["id"])
        s.event("turn " + status, self.name_, detail=f"{now() - t['t0']:.1f} s, {len(t['ids'])} messages")
        limit = status == "error" and bool(LIMIT.search(final))
        if limit: self.at_limit(final)
        ds = [s.one("select * from delivery where msg=? and agent=?", i, self.name_) for i in t["ids"]]
        ds = [d for d in ds if d]
        unseen = [d["msg"] for d in ds if d["state"] in ("sending", "accepted")]
        if unseen:
            for i in self.driver.seen(unseen) if self.driver else seen_in(self.a["tool"], transcripts(self.a["tool"], self.a["session"]), unseen):
                s.x("update delivery set state='seen', t_seen=coalesce(t_seen,?) where msg=? and agent=?", now(), i, self.name_)
        for d in ds:      # one message that cannot be closed must not keep the others open
            try: self.close_one(d["msg"], t, status, final, limit)
            except Refuse as e: s.event("no answer sent", self.name_, d["msg"], str(e))
            except Exception: s.event("bug", self.name_, d["msg"], traceback.format_exc()[-1800:])
        if status == "ok" and self.driver and self.driver.owned: self.answer_held(t, final)

    def at_limit(self, why):
        """The plan limit of this tool is used up. Mail is kept, and the agent rests instead of failing again and again."""
        s = self.h.s; self.rest_until = now() + s.conf("limit_rest")
        s.event("limit reached", self.name_, detail=why); s.set_agent(self.name_, reason=f"rests until {time.strftime('%H:%M', time.localtime(self.rest_until))}: {why[:200]}")

    def close_one(self, mid, t, status, final, limit):
        s = self.h.s; n = self.name_; owned = bool(self.driver and self.driver.owned)
        d = s.one("select * from delivery where msg=? and agent=?", mid, n); m = s.message(mid)
        answered = m["closed"] or self.h.answered(mid, n) or bool(d["t_ack"]) and self.for_others(mid, t)
        if status != "ok" and d["t_ack"]: return      # it was answered or marked as handled before the turn was cut off
        if status == "stopped":
            if answered or (self.h.only_note(m, d) and d["state"] == "seen"):
                s.x("update delivery set state='done', t_done=? where msg=? and agent=? and state in('sending','accepted','seen')", now(), mid, n); return
            drop, meant = t.get("drop"), t.get("meant")
            # A stop on purpose is not a failed try. `assigned` restarts the clock, so old work does not count as overdue at once.
            s.x("update delivery set state=?, reminder=?, mode_used=?, error=?, attempts=max(0, attempts-?), assigned=? where msg=? and agent=?",
                "dropped" if drop else "stored", 4 if meant == "hold" else 1 if d["state"] == "seen" else self.h.mark_of(d), "now" if m["mode"] == "now" else None, "its turn was replaced" if drop else None,
                1 if meant else 0, now(), d["msg"], self.name_)
            if drop:
                self.h.tell_sender(m, f"{n} dropped this: a later message replaced it")
                for x in self.h.held_for(n, m["reply_to"]):      # the turn worked on these too: they waited for what it was reading
                    s.x("update delivery set state='dropped', waits=null, note=null, error='its turn was replaced' where msg=? and agent=?", x, n); self.h.tell_sender(s.message(x), f"{n} dropped this: a later message replaced it")
            return
        if status == "error" and not answered and (owned or d["state"] != "seen"):      # the tool failed, so nothing was handled: try again, a limited number of times
            if limit or d["attempts"] < s.conf("max_attempts"):
                s.x("update delivery set state='stored', reminder=2, error=?, attempts=max(0, attempts-?) where msg=? and agent=?", final[:400], int(limit), mid, n)
                if limit and m["kind"] == "request" and not d["error"]:
                    self.h.tell_sender(m, f"{n} cannot work now: {final[:200]}. The message is kept and tried again later")
                elif not limit and t not in self.errs: self.errs.append(t)
            else: self.h.fail(mid, n, f"given up after {d['attempts']} tries: {final[:300] or 'the tool reported an error'}")
            return
        if d["state"] in ("sending", "accepted") and not owned and self.driver:
            s.x("update delivery set note='not seen in the window yet' where msg=? and agent=?", mid, n); return       # watch_windows looks again
        if d["state"] != "seen" and owned and status == "ok":
            s.x("update delivery set note='not confirmed by the transcript' where msg=? and agent=?", mid, n)
        acked = bool(d["t_ack"])      # it closed the request itself: whatever it says at the end still goes out, but nothing is missing
        if m["kind"] == "request" and not answered and status == "ok" and owned and not acked:
            asked = self.h.waits_for(n, m, t) + t["refused"]
            if asked:       # it passed work on and waits: this message is not the answer yet
                s.x("update delivery set waits=?, note=? where msg=? and agent=?", json.dumps(asked), "working on it; waits for " + ", ".join(asked), mid, n)
                s.event("answer held", n, mid, "waits for " + ", ".join(asked)); return
        try:      # the answer is stored first: a crash between the two leaves an answered request, never a finished one without its answer
            if m["kind"] == "request" and not answered and owned and final.strip() and not (acked and final in EMPTY): self.h.post_reply(n, m, final, auto=1); answered = True
        finally: s.x("update delivery set state='done', t_done=? where msg=? and agent=? and state in('sending','accepted','seen')", now(), mid, n)
        if m["kind"] == "request" and not answered and not owned and not acked:      # what a window says on its screen is not sent anywhere; only its reply command counts
            s.x("update delivery set note=? where msg=? and agent=?", NO_REPLY, mid, n); s.event("no reply yet", n, mid, NO_REPLY)
        if m["kind"] == "request" and not answered and owned and not acked:
            why = "its turn ended without any answer" + (f"; its access level did not allow: {t['denied']}" if t.get("denied") else "")
            s.x("update delivery set state='failed', error=? where msg=? and agent=?", why, mid, n)      # a waiting command sees this at once
            self.h.tell_sender(m, f"{n} did not answer: {why}")

    def for_others(self, mid, t):
        """The agent closed request `mid` without an answer. Its final message is still one, unless the turn had something else to answer."""
        s, n = self.h.s, self.name_
        return bool(self.h.told(t)) or any(s.message(i)["kind"] == "request" and (self.h.answered(i, n) or not s.one("select 1 x from delivery where msg=? and agent=? and t_ack is not null", i, n)) for i in t["ids"] if i != mid)

    def answer_held(self, t, final):
        """Requests whose answer waited for other agents: the first turn that ends with nothing left open gives the answer."""
        s, n = self.h.s, self.name_
        read = set(t["ids"]) | {(s.message(i) or {}).get("reply_to") for i in t["ids"]} | {x["r"] for x in s.q("select m.reply_to r from delivery d join message m on m.id=d.msg where d.agent=? and m.reply_to is not null and d.t_done>=?", n, t["t0"])}
        for d in s.q("select * from delivery where agent=? and state in('accepted','seen') and waits is not null", n):
            if d["msg"] in t["ids"]: continue
            m = s.message(d["msg"])
            if self.h.answered(m["id"], n) or m["closed"] or not self.h.reachable(m["sender"]):
                s.x("update delivery set state='done', waits=null, note=null, t_done=? where msg=? and agent=?", now(), m["id"], n); continue
            w = set(json.loads(d["waits"])); left = {i for i in w if self.h.pending(i, n)}
            if w & read or not left:      # what this turn asked, or an earlier one that was cut off while it worked on the same answers
                new = set(self.h.unanswered(n, t["t0"])) | {q for i in t["ids"] if (s.message(i) or {}).get("reply_to") in w for q in self.h.asked_for(n, i, t)}
                left |= {i for i in new - self.h.causes(m) if not self.h.circle(i, m["id"])} | set(t["refused"])
            left = sorted(left)
            if left: s.x("update delivery set waits=?, note=? where msg=? and agent=?", json.dumps(left), "working on it; waits for " + ", ".join(left), m["id"], n)
            elif m["id"] not in self.h.told(t): self.ask_again(m["id"])      # the agent did not know that this turn was to answer it
            elif final.strip():
                old = s.one("select text, msgs from turn where id=?", d["turn"] or 0)
                if old and sum((s.message(i) or {}).get("kind") == "request" for i in json.loads(old["msgs"])) > 1: final_ = f"{old['text']}\n\n{final}"
                else: final_ = final
                try: self.h.post_reply(n, m, final_, auto=1)
                except Refuse as e: s.event("no answer sent", n, m["id"], str(e))
                s.x("update delivery set state='done', waits=null, note=null, t_done=? where msg=? and agent=?", now(), m["id"], n)
            else: self.h.fail(m["id"], n, "its turn ended without any answer")

    def ask_again(self, mid):
        """Nothing is open any more for this held request, but no turn was asked for its answer, for example because a command in the background took the last reply."""
        if self.h.s.message(mid)["closed"]: self.h.s.x("update delivery set state='done', waits=null, note=null, t_done=? where msg=? and agent=?", now(), mid, self.name_); return
        self.h.s.x("update delivery set state='stored', waits=null, note=null, reminder=5, assigned=?, attempts=max(0, attempts-1) where msg=? and agent=?", now(), mid, self.name_)
        self.h.s.event("asked for the held answer", self.name_, mid)

    # ---------------------------------------------------------------- decisions
    def step(self) -> float:
        s, n = self.h.s, self.name_
        if self.untold: return 0.5      # what the tool did last is not written down yet
        if self.exited: self.after_exit()
        a = self.a
        if not a or a["state"] == "retired": return 60
        if a["state"] in ("stopped", "failed"): return 60
        t = now()
        with self.h.lock:
            self.h.expire(n)
            mail = s.q("""select d.*, m.seq, m.mode, m.created, m.not_before due, m.max_wait, m.on_drop, m.strict, m.sender, m.kind, m.weak from delivery d join message m on m.id=d.msg
                          where d.agent=? and d.state='stored' and m.not_before<=? and m.closed is null order by m.seq""", n, t)
            later = s.one("select min(m.not_before) t from delivery d join message m on m.id=d.msg where d.agent=? and d.state='stored' and m.not_before>?", n, t)["t"]
        wake = [d for d in mail if d["reminder"] != 4 and (d["mode"] in WAKES or d["reminder"])]      # 4: stopped on purpose, on hold
        mail = [d for d in mail if d["reminder"] != 4 or any(w["created"] > (d["assigned"] or 0) and not w["weak"] and w["sender"] in self.h.stopped_by(d) for w in wake)]      # stopped work stays on hold until whoever stopped it, or the person, writes something newer
        for d in mail:      # let go for good: the message that does it may join or stop a running turn, and then it is no longer in `wake` when this work comes up
            if d["reminder"] == 4: s.x("update delivery set reminder=1, assigned=? where msg=? and agent=? and state='stored' and reminder=4", t, d["msg"], n)
        nap = min(30.0, max(0.05, later - t) if later else 30.0)
        dr = self.driver; out = []
        if dr and not dr.owned and not dr.reports_seen and not dr.watches:      # a window without any report: look in its own record
            out = [d["msg"] for d in s.q("select msg from delivery where agent=? and state='accepted'", n)]
            for i in dr.seen(out) if out else (): self.on("seen", ids=[i])
            if out: nap = min(nap, 3.0)
        if self.start_wanted and not self.driver:
            self.start_wanted = False; self.wake_driver()
        if self.driver and self.turn and not self.driver.busy:      # the tool is done, but the end of the turn is still being written down
            self.odd = self.odd or t
            if t - self.odd < 15: return 0.05
            s.event("bug", n, detail="a turn was never closed; its mail is settled again")
            with self.h.lock: self.turn = None; self.h.settle(n); s.x("update turn set ended=?, status='cut off' where agent=? and ended is null", now(), n); self.mark("idle")
            return 0.0
        self.odd = None
        if not wake and a["kind"] == "owned" and not (self.driver and self.driver.busy):
            with self.h.lock:
                for d in s.q("select msg, waits from delivery where agent=? and state in('accepted','seen') and waits is not null", n) if not self.turn else ():
                    if not any(self.h.pending(i, n) for i in json.loads(d["waits"])): self.ask_again(d["msg"]); nap = 0.0
        if not wake:
            idle = self.h.s.conf("idle_close")
            if self.driver and not out and not self.driver.busy and (t - self.last_active > (idle if self.driver.owned else 45)):
                if self.driver.owned and self.driver.pid and who.commands(self.driver.pid, tool=a["tool"]): self.last_active = t    # a background job still runs
                else: self.shut("asleep" if self.driver.owned else "listed")
            return nap
        if t < self.rest_until and not any(d["sender"] == self.h.human and d["reminder"] != 2 and not d["error"] for d in wake): return min(nap, self.rest_until - t)
        if not self.driver:
            if not self.ready(): return self.backoff()
            if not self.wake_driver(): return self.backoff()
        dr = self.driver
        if not dr: return 0.05
        if dr.busy:
            # "Right now" works once. A message that comes back after its own turn was stopped is ordinary work, or two of them would stop each other for ever.
            hard = [d for d in wake if d["mode"] == "now" and not d["mode_used"] and not d["reminder"]]
            hard = [d for d in hard if not d["weak"]] or hard      # an unproven one must not add its --drop to a proven one
            soft = [d for d in wake if d["mode"] == "steer" or d["mode"] == "now" or t - max(d["due"], d["assigned"] or 0) > d["max_wait"]]
            if hard and self.may_interrupt(hard, dr):
                return self.do_now(hard)
            t0 = self.turn["t0"] if self.turn and self.turn.get("alone") else 0      # an urgent message has its turn to itself: older mail waits until it is done
            soft = [d for d in soft if d["created"] > t0 or (d["mode"] == "now" and not d["mode_used"] and not d["reminder"])]
            if t0 and not soft: return min(nap, 1.0)
            if soft:
                if dr.can_steer: return self.hand_over([d for d in mail if d in soft or (d["mode"] == "note" and d["created"] > t0)], join=True)
                for d in soft:
                    if d["strict"]: self.h.fail(d["msg"], n, "this session cannot take a message during a turn")
            waits = [max(d["due"], d["assigned"] or 0) + d["max_wait"] - t for d in wake]
            return min([nap, *[max(0.05, w) for w in waits]])
        # idle: gather mail that arrives together, so five messages make one turn
        urgent = any(d["mode"] in ("now", "steer") for d in wake) or any(d["sender"] == self.h.human for d in wake)
        quiet = t - max(d["created"] for d in wake); oldest = t - min(d["created"] for d in wake)
        q, mx = s.conf("merge_quiet"), s.conf("merge_max")
        if not urgent and quiet < q and oldest < mx: return max(0.02, min(q - quiet, mx - oldest))
        if self.errs and not any(d["sender"] == self.h.human and d["reminder"] != 2 for d in wake):
            left = self.errs[-1]["end"] + min(60, 4 ** len(self.errs)) - t
            if left > 0: return left
        if self.capped(wake): return 30.0
        if not self.ready(): return self.backoff()
        return self.hand_over(mail, join=False)

    def ready(self):
        """False while a session that keeps failing is given a rest."""
        self.fails = [f for f in self.fails if now() - f < 600]
        return not self.fails or now() - self.fails[-1] >= min(60, 2 ** len(self.fails))

    def backoff(self): return max(0.5, (min(60, 2 ** len(self.fails)) - (now() - self.fails[-1])) if self.fails else 1.0)

    def capped(self, wake):
        s = self.h.s
        if self.free(wake): return False
        n = self.over_limit()
        if not n: return False
        if not s.one("select 1 x from event where agent=? and what='wake limit' and ts>?", self.name_, now() - 3600):
            s.event("wake limit", self.name_, detail=f"{n} turns started by other agents in the last hour; mail is held")
        return True

    def free(self, ds): return any(d["sender"] == self.h.human or d["reminder"] in (1, 2, 5) or (d["kind"] == "reply" and self.h.is_answer(d["msg"])) for d in ds)

    def over_limit(self):
        n = self.h.s.one("select count(*) n from event where agent=? and what='wake' and ts>?", self.name_, now() - 3600)["n"]
        return n if n >= self.h.s.conf("wakes_per_hour") else 0

    def closed(self, wait=3.0):
        """Wait until the end of the turn is written down. The tool reports it on another thread."""
        end = now() + wait
        while self.turn and self.driver and not self.driver.busy and now() < end: time.sleep(0.01)
        with self.h.lock: pass      # the messages of the turn are closed under this lock

    def may_interrupt(self, hard, dr):
        """Can this message stop the turn? If not, it joins the turn instead, and the record says why."""
        s = self.h.s; by_human = any(d["sender"] == self.h.human for d in hard); why = None
        if not dr.can_interrupt: why = "this session cannot be stopped from outside"
        elif not dr.owned and not by_human: why = f"only {self.h.human} may stop a session that {self.h.human} opened"
        elif hard[0]["weak"]: why = "nothing proves who sent it"
        elif not by_human:
            n = s.one("select count(*) n from event where agent=? and what='interrupt' and detail=? and ts>?", self.name_, hard[0]["sender"], now() - 3600)["n"]
            if n >= s.conf("nows_per_hour"): why = f"{hard[0]['sender']} already used {n} interrupts this hour"
        if not why: return True
        for d in hard:
            if d["strict"]: self.h.fail(d["msg"], self.name_, why)
            else: s.x("update delivery set note=? where msg=? and agent=?", why + "; it joined the running turn", d["msg"], self.name_)
        return False

    def do_now(self, hard):
        s, dr = self.h.s, self.driver
        with self.h.lock:
            s.event("interrupt", self.name_, hard[0]["msg"], hard[0]["sender"])
            dr.stop_by = None if hard[0]["sender"] == self.h.human and any(d["on_drop"] for d in hard) else "system"
            if self.turn: self.turn["drop"] = any(d["on_drop"] for d in hard); self.turn["meant"] = "now"
            self.halted = [*dict.fromkeys([*self.halted, *(self.turn["ids"] if self.turn else ())])]
        cmds = self.commands(); t0 = now()
        try: ok = dr.interrupt(s.conf("interrupt_wait"))
        except DriverError as e: ok = False; s.event("interrupt failed", self.name_, detail=str(e))
        if not ok and dr.owned:
            s.event("restart", self.name_, detail="the turn did not stop in time")
            self.shut("asleep", cmds=cmds); how = "stopped by restart"
            with self.h.lock: self.finish("stopped", "")
        elif not ok:
            for d in hard: s.x("update delivery set note='the turn did not stop; it joined the running turn', mode_used='steer' where msg=? and agent=?", d["msg"], self.name_)
            return 0.0
        else: how = f"stopped in {now() - t0:.2f} s"
        self.closed()
        if self.exited: self.after_exit()       # it died while it was being stopped: settle the old turn first
        if self.a["state"] in ("stopped", "retired"): return 60
        for d in hard: s.x("update delivery set note=? where msg=? and agent=?", how, d["msg"], self.name_)
        self.end_commands(cmds)
        # The urgent mail goes first and alone. Work that was cut off comes back as a reminder in the turn after it.
        if not self.driver and not self.wake_driver(): return self.backoff()
        return self.hand_over(hard, join=False, used="now")

    def commands(self):
        """Shell commands that the running turn started. Jobs from earlier turns are not touched by a stop."""
        dr, t = self.driver, self.turn
        return who.commands(dr.pid, t.get("procs") or (), self.a["tool"]) if dr and dr.owned and dr.pid and t else {}

    def look(self):
        """Remember the commands of the running turn. After a crash nobody could tell any more whose they were."""
        dr = self.driver
        if dr and dr.owned and dr.busy and self.turn: self.keep({**{p: s for p, s in self.cmds.items() if who.start_time(p) == s}, **self.commands()})
        elif self.cmds: self.keep({})

    def keep(self, cmds):
        if cmds != self.cmds: self.cmds = cmds; self.h.s.set_agent(self.name_, cmds=json.dumps(cmds))

    def end_commands(self, cmds):
        """Some tools leave the command running when a turn is stopped."""
        gone = who.end(cmds) if cmds else []
        if gone: self.h.s.event("ended commands", self.name_, detail=f"they outlived the stopped turn: {gone}")

    def hand_over(self, ds, join, used=None):
        """Give the messages to the tool. Recorded as `sending` first, so a crash here is noticed later."""
        s, n = self.h.s, self.name_
        blocks, ids = [], []
        by_human = False; looks = self.h.all_looks([s.message(d["msg"]) for d in ds])      # before the lock: reading a large file takes a while
        with self.h.lock:
            for d in ds:
                m = s.message(d["msg"]); cur = s.one("select state, reminder from delivery where msg=? and agent=?", d["msg"], n)
                if not cur: continue      # role mail that went to somebody else meanwhile
                d = {**d, "reminder": cur["reminder"]}
                if m["closed"] or cur["state"] != "stored": continue
                if d["attempts"] >= s.conf("max_attempts"): self.h.fail(m["id"], n, f"given up after {d['attempts']} tries: {d['error'] or 'no confirmation'}"); continue
                blocks.append(self.h.render(m, d, n, looks=looks[m["id"]])); ids.append(m["id"])
                mode = used or ("steer" if join else "started a turn")
                if m["mode"] == "now" and not used and not join and not self.halted: s.x("update delivery set note='nothing was running, so nothing was stopped' where msg=? and agent=?", m["id"], n)
                s.x("update delivery set state='sending', attempts=attempts+1, turn=?, mode_used=? where msg=? and agent=?",
                    self.turn["id"] if self.turn else None, mode, m["id"], n)
            by_human = bool(ids) and all(s.message(i)["sender"] == self.h.human for i in ids)
            if not ids: return 1.0
            if join: self.add_to_turn(ids); self.joining = list(ids)
            else:
                self.begin(ids); s.event("wake" if not self.free(ds) else "turn", n, ids[0], f"{len(ids)} messages")
            if used == "now": self.turn["alone"] = True
            asks = [i for i in self.turn["ids"] if not self.h.answered(i, n) and s.one("select 1 x from delivery d join message m on m.id=d.msg where d.msg=? and d.agent=? and d.t_ack is null and m.closed is null and m.kind='request'", i, n)]
            if not join and (x := self.h.shared(n)) != self.noted:      # told again only when it changed
                self.noted = x
                if x: blocks.append(text.shared(*x, self.h.cli))
            if len(asks) > 1 and set(asks) & set(ids):
                blocks.append(f"[comms note: this turn now holds {len(asks)} open requests: {', '.join(asks)}. Your final message goes to every sender, so it must answer all of them: write each answer after its ID, as in `{asks[0]}: ...`. Do that also where a message asks for nothing but its own answer.]")
            # The text of a stopped turn is still in the agent's memory and asks for an answer. Small models then did the old work here, in the turn of the urgent message.
            left = {k: [] if join else [i for i in self.halted if s.one("select 1 x from delivery where msg=? and agent=? and state=?", i, n, k)] for k in ("stored", "dropped")}
            if left["stored"]: blocks.append(f"[comms note: your turn on {', '.join(left['stored'])} was stopped for something urgent. That work is kept, and comms will give it to you again in a message of its own. Until then do not go on with it and do not answer it, unless this message asks you to.]")
            if left["dropped"]: blocks.append(f"[comms note: your turn on {', '.join(left['dropped'])} was stopped for something urgent, and that work is no longer wanted. Do not go on with it, unless this message asks you to.]")
            told = {x for i in self.turn["ids"] if i not in ids for x in self.turn["told"].get(i, ())}
            free = [d["msg"] for d in s.q("select msg, waits from delivery where agent=? and state in('accepted','seen') and waits is not null", n)
                    if d["msg"] not in told and not any(self.h.pending(i, n, self.turn["ids"]) for i in json.loads(d["waits"]))]
            self.turn["told"].update({i: free for i in ids})
            if free:
                blocks.append("[comms note: your answer to " + ", ".join(f"{i} from {s.message(i)['sender']}" for i in free) + " was held until the others had answered you. "
                    "The final message of this turn is sent as that answer, so give it there in full, also if you wrote it before.]")
        dr = self.driver
        try:
            if not dr: raise DriverError("it was stopped at this moment")
            if not join and dr.owned and dr.pid:
                kids = set(who.children(dr.pid)); t = self.turn
                if t: t["procs"] = kids      # a stop may have taken the turn away meanwhile
                if dr.helpers is None: dr.helpers = kids      # what runs before the first turn belongs to the tool itself
            (dr.steer if join else dr.turn)("\n\n".join(blocks), ids, by_human)
        except (DriverError, OSError, subprocess.TimeoutExpired) as e:
            maybe = 2 if isinstance(e, subprocess.TimeoutExpired) else None       # it may have arrived all the same
            with self.h.lock:
                self.joining = []
                for i in ids: s.x("update delivery set state='stored', error=?, reminder=coalesce(?,reminder) where msg=? and agent=? and state='sending'", str(e)[:400], maybe, i, n)
                if join and self.turn: self.turn["ids"] = [i for i in self.turn["ids"] if i not in ids]
                elif not join:
                    if self.turn: s.x("update turn set status='not started', ended=? where id=?", now(), self.turn["id"])
                    self.turn = None
                    if dr and not dr.busy: self.mark("idle")
                s.event("hand-over failed", n, ids[0], str(e))
            if getattr(e, "gone", False):
                self.shut("asleep" if dr and dr.owned else "gone")
                with self.h.lock: self.h.settle(n); self.turn = None
            self.fails.append(now()); self.h.changed(); return self.backoff()
        self.joining = []
        for i in ids:
            s.x("update delivery set state='accepted' where msg=? and agent=? and state='sending'", i, n)
            s.x("update delivery set t_accepted=? where msg=? and agent=?", now(), i, n)
        if getattr(dr, "on_daemon", True) is False:   # only a native queue: the window takes it by itself
            with self.h.lock:
                for i in ids: s.x("update delivery set mode_used='queued in codex' where msg=? and agent=?", i, n)
                self.turn = None
        self.h.changed()
        return 0.0

    # ---------------------------------------------------------------- the process behind the agent
    def mark(self, state, **k):
        """Write down the state, unless somebody stopped or retired the agent meanwhile: only `start` ends that."""
        with self.h.lock:
            if self.a["state"] in ("stopped", "retired"): k.pop("reason", None)
            else: k["state"] = state
            if k: self.h.s.set_agent(self.name_, **k)

    def wake_driver(self):
        s = self.h.s; d = None
        with self.h.lock:
            a = self.a; owned = a["kind"] == "owned"
            if a["state"] in ("stopped", "retired") or self.closing: return False
            s.set_agent(self.name_, state="starting")
            # A session that never finished a turn may have no record yet, and then no tool can resume it. Start a new one.
            if owned and a["session"] and not s.one("select 1 x from turn where agent=? and status in('ok','stopped','error')", self.name_) \
                    and not transcripts(a["tool"], a["session"]): a["session"] = None
            elif owned and a["session"] and not transcripts(a["tool"], a["session"]):
                s.event("memory lost", self.name_, detail=f"the record of session {a['session']} is gone; a new one starts"); a["session"] = None
        self.h.changed()
        try:
            if owned and os.path.realpath(a["cwd"]) != a["cwd"]: raise DriverError(f"{a['cwd']} now leads to {os.path.realpath(a['cwd'])}")
            ctx = {"home": self.h.home, "project": paths.PROJECT, "cli_path": shlex.quote(str(paths.CLI)), "log": self.h.wire(self.name_),
                   "protocol": text.protocol(a["name"], a["tool"], s.roles_of(a["name"]), [r["topic"] for r in s.q("select topic from sub where agent=?", a["name"])],
                                             self.h.cli, self.h.human, a["about"], a["shared"], a["access"])}
            if owned: a["nonce"] = self.h.keys.setdefault(self.name_, secrets.token_hex(16))
            self.exited = None; self.noted = None; self.gen += 1; g = self.gen
            # A process that was replaced may still report things. Only the current one is listened to.
            d = drivers.make(a, lambda ev, **k: self.on(ev, **k) if g == self.gen else None, ctx); d.open()
        except Exception as e:
            self.gen += 1
            if d:
                try: d.close()
                except Exception: pass
            self.exited = None
            self.fails.append(now()); gone = getattr(e, "gone", False)
            s.event("not reachable" if gone else "start failed", self.name_, detail=str(e) or repr(e))
            if self.a["state"] in ("stopped", "retired"): return False
            self.mark("asleep" if owned else "gone", reason=str(e)[:400])
            if owned and len(self.fails) >= 3: self.give_up(str(e))
            self.h.changed(); return False
        born = who.start_time(d.pid) if d.pid else None      # takes a moment, so not under the lock
        with self.h.lock:       # one step: a stop that comes now must not be overwritten
            late = self.a["state"] in ("stopped", "retired") or self.closing or g != self.gen
            if not late:
                self.driver = d; self.exited = None; self.last_active = now()
                s.set_agent(self.name_, state="busy" if d.busy else "idle", reason=None, pid=d.pid, pstart=born, session=d.session, seen=now())
        if late:        # it was stopped while it was starting
            d.close(); s.event("ended", self.name_, detail="stopped while it was starting"); return False
        s.event("started" if owned else "connected", self.name_, detail=f"{a['tool']} session {d.session} pid {d.pid}")
        self.h.changed(); return True

    def give_up(self, why):
        s, n = self.h.s, self.name_
        with self.h.lock:      # in one step: a turn that ends now must see the state and the notice together
            self.mark("failed", reason=why[:400])
            if self.a["state"] != "failed": return
            s.event("failed", n, detail=why)
            for d in s.q("select msg, rcpt from delivery where agent=? and state in('stored','sending')", n):
                if d["rcpt"].startswith("role:"):
                    left = self.h.others(d["msg"], n); self.h.give_back(d["msg"], n, "cannot start", broke=True)
                    if left: continue      # another holder takes it
                self.h.tell_sender(s.message(d["msg"]), f"{n} cannot start ({why[:200]}). Your message is kept; `comms start {n}` tries again")
            self.h.assign()
            for d in s.q("select msg from delivery where agent=? and state in('accepted','seen') and waits is not null", n):
                self.h.tell_sender(s.message(d["msg"]), f"{n} cannot start ({why[:200]}). It has begun with your message; `comms start {n}` lets it go on")

    def after_exit(self):
        d, self.exited = self.exited, None
        dr = self.driver
        if not dr: return
        s, n = self.h.s, self.name_; owned = dr.owned
        s.event("ended" if d["expected"] else "died", n, detail=d["detail"])
        self.end_commands(self.cmds); self.keep({})       # they would go on while the same work is handed out again
        self.driver = None; self.gen += 1
        dr.close()
        self.mark("asleep" if owned else "gone", pid=None, reason=None if d["expected"] else d["detail"][:400])
        if not d["expected"]: self.fails.append(now())
        with self.h.lock: self.h.settle(n); self.turn = None; s.x("update turn set ended=?, status='cut off' where agent=? and ended is null", now(), n)
        if owned and len([f for f in self.fails if now() - f < 300]) >= 3: self.give_up(d["detail"])
        self.h.changed()

    def shut(self, state, cmds=None):
        if cmds is None: cmds = self.commands()
        self.ending = True; dr, self.driver = self.driver, None; self.gen += 1
        try:
            if dr:
                try: dr.close()
                except Exception as e: self.h.s.event("close failed", self.name_, detail=repr(e))
            self.end_commands(cmds)
        finally: self.ending = False
        self.exited = None
        self.mark(state, pid=None)
        self.h.changed()


class Hub:
    def __init__(self, home: Path):
        self.home = home; self.lockf = open(home / "hub.lock", "w")      # first of all: a second hub must not touch the store
        try: fcntl.flock(self.lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: raise SystemExit("comms: a hub is already running for this home")
        self.s = Store(home); self.lock = self.s.lock
        if not self.s.one("select 1 x from config where key='human'"):      # it never changes later, or old mail would have no owner
            old = self.s.one("select name from agent where kind='human'"); self.s.set_conf("human", old["name"] if old else person())
        self.human = self.s.conf("human"); self.cli = paths.cli_command(home)
        self.rdir = paths.make_private(paths.run_dir(home), clear=True); paths.make_private(self.rdir / "req", clear=True); paths.make_private(home / "res")
        self.keys = {}; self.used = {}      # the key of each agent, kept in memory only because sandboxes may read the store; and the signed requests of the last minutes
        self.born = now(); self.busy = collections.Counter()      # commands that run now, for each caller
        self.calls = {}; self.silent = {}   # open connections and who holds them, and those that have not sent their request yet
        self.runners = {}; self.expecting = {}; self.bell = threading.Condition(); self.version = 0; self.stopping = False
        self.dirty = threading.Event(); self.dirty.set()
        (home / "wire").mkdir(exist_ok=True)

    # ---------------------------------------------------------------- start and stop
    def serve(self):
        sock = self.rdir / "hub.sock"; self.recover()
        (self.home / "hub.pid").write_text(str(os.getpid())); (self.home / "stopped").unlink(missing_ok=True)      # before the socket: a client compares the two
        srv, ino = self.listen(sock); looked = now(); lost = 0
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stopping", True))
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "stopping", True))
        for f in (self.files, self.board_writer, self.watch_roles): threading.Thread(target=f, daemon=True).start()
        for a in self.s.q("select name from agent where kind!='human' and state!='retired'"): self.runner(a["name"]).poke()
        self.s.event("hub started", detail=f"pid {os.getpid()}, Python {sys.version.split()[0]}, SQLite {sqlite3.sqlite_version}")
        while not self.stopping:
            if now() - looked > 1:      # /tmp is cleaned now and then, and an agent can write there: make the socket again when it is not ours any more
                looked = now(); lost = 0 if self.at_home() else lost + 1
                if lost > 1: break      # the team folder was deleted, moved or replaced: nobody can reach this hub any more, so it must not go on with the agents
                try: mine = os.lstat(sock).st_ino == ino
                except OSError: mine = False
                if not mine:
                    srv.close()
                    try: srv, ino = self.listen(sock); self.s.event("socket made again")
                    except (OSError, SystemExit): self.bug(what="socket"); time.sleep(0.5); ino = None; continue
            try: c, _ = srv.accept()
            except OSError: continue
            who_ = who.peer_pid(c)
            # Each connection needs a thread, and those are limited. When there are too many, the oldest that has not asked anything yet makes room.
            old = next(iter(list(self.silent)), None) if len(self.calls) >= 1000 else c
            if not old or list(self.calls.values()).count(who_) >= 50: c.close(); continue
            if old is not c:
                self.silent.pop(old, None); self.calls.pop(old, None)
                try: old.shutdown(socket.SHUT_RDWR)
                except OSError: pass
            self.calls[c] = who_; self.silent[c] = 1
            try: threading.Thread(target=self.conn, args=(c,), daemon=True).start()
            except RuntimeError: self.calls.pop(c, None); self.silent.pop(c, None); c.close()
        self.stopping = True; srv.close(); sock.unlink(missing_ok=True)
        with self.bell: self.bell.notify_all()
        ts = [threading.Thread(target=self._halt, args=(r,)) for r in self.runners.values()]
        [t.start() for t in ts]; [t.join(12) for t in ts]
        if lost < 2: self.s.event("hub stopped"); self.write_board(); (self.home / "hub.pid").unlink(missing_ok=True)

    def at_home(self):
        try: return os.stat(self.home / "hub.lock").st_ino == os.fstat(self.lockf.fileno()).st_ino
        except FileNotFoundError: return False
        except OSError: return True

    def listen(self, sock):
        paths.make_private(self.rdir, clear=True)
        if os.path.isdir(sock) and not os.path.islink(sock): os.rename(sock, self.rdir / f"old-{secrets.token_hex(4)}")      # a folder with something in it cannot be deleted
        elif os.path.lexists(sock): os.unlink(sock)
        srv = socket.socket(socket.AF_UNIX); old = os.umask(0o177)
        try: srv.bind(str(sock))
        finally: os.umask(old)
        srv.listen(1024); srv.settimeout(0.5); return srv, os.lstat(sock).st_ino

    def _halt(self, r):
        r.closing = True; r.poke(); r.join(3)
        if r.driver: r.shut("asleep" if r.driver.owned else "listed")
        with self.lock: self.settle(r.name_, meant=1)

    def recover(self):
        """After a crash: end processes the old hub left behind, then settle mail that was on its way."""
        was = self.s.one("select value from config where key='path'"); self.s.x("insert or replace into config values('path',?)", str(self.home))
        if was and was["value"] != str(self.home):      # a copy or a moved folder: the processes may belong to the hub of the first one
            self.s.x("update agent set pid=null, cmds=null"); self.s.x("update agent set state='stopped', reason=? where kind!='human' and state not in('retired','failed')", f"this is a copy of {was['value']}; start it only if that team is closed")
        for a in self.s.q("select * from agent where kind='owned' and cmds is not null and cmds!='{}'"):
            gone = who.end({int(p): t for p, t in json.loads(a["cmds"]).items()})
            if gone: self.s.event("ended commands", a["name"], detail=f"left over from the turn that was cut off: {gone}")
        self.s.x("update agent set cmds=null")
        for a in self.s.q("select * from agent where pid is not null and kind='owned' and shared=0"):
            if a["pstart"] and who.start_time(a["pid"]) == a["pstart"]:
                self.s.event("leftover ended", a["name"], detail=f"pid {a['pid']}")
                try: os.killpg(a["pid"], signal.SIGTERM); time.sleep(0.5); os.killpg(a["pid"], signal.SIGKILL)
                except (ProcessLookupError, PermissionError): pass
        self.s.x("update agent set pid=null, state=case when kind='owned' then 'asleep' else 'listed' end where kind!='human' and state not in('stopped','retired','failed')")
        for a in self.s.q("select name from agent where kind!='human'"): self.settle(a["name"])
        self.s.x("update turn set ended=?, status='cut off' where ended is null", now())
        self.s.x("update delivery set state=case when agent=? then 'waiting' else 'stored' end where state='held'", self.human)
        try: self.freed()
        except Exception: self.bug()

    def settle(self, name, meant=0):
        """No process now holds this agent's turn. `meant`: it was ended on purpose, which is not a failed try. Messages the model never saw are sent again. Ones it saw come back as a reminder."""
        s = self.s; a = s.agent(name)
        ds = s.q("select d.*, m.mode, m.kind, m.closed from delivery d join message m on m.id=d.msg where d.agent=? and d.state in('sending','accepted','seen')", name)
        if not ds: return
        hit = seen_in(a["tool"], transcripts(a["tool"], a["session"]), [d["msg"] for d in ds if d["state"] != "seen"])
        for d in ds:
            seen = d["state"] == "seen" or d["msg"] in hit
            if a["kind"] != "owned":      # a window lives on without the hub
                if seen: s.x("update delivery set state='seen', t_seen=coalesce(t_seen,?) where msg=? and agent=?", now(), d["msg"], name)
                elif d["mode_used"] == "queued in codex": pass
                else: s.x("update delivery set state='stored', reminder=2 where msg=? and agent=?", d["msg"], name)
            elif d["waits"]: pass        # it passed the work on and waits for others; nothing was cut off
            elif self.answered(d["msg"], name) or d["closed"] or (seen and self.only_note(d, d)):
                s.x("update delivery set state='done', t_done=? where msg=? and agent=?", now(), d["msg"], name)
            else:
                s.x("update delivery set state='stored', reminder=?, attempts=max(0, attempts-?) where msg=? and agent=?", 1 if seen else (2 if d["state"] == "accepted" else self.mark_of(d)), meant, d["msg"], name)

    def only_note(self, m, d):
        """For information, so nothing is left to do once it was seen. A request, or a post that called this agent by name, is work, also when it was sent as a note."""
        return m["mode"] == "note" and m["kind"] != "request" and not d["reminder"]

    def mark_of(self, d):
        """Mail that was not seen yet keeps its mark (a doorbell stays one), but the hold is over."""
        return 0 if d["reminder"] == 4 else d["reminder"]

    def bug(self, name=None, what="bug"):
        t = traceback.format_exc()[-1800:]
        try: self.s.event(what, name, detail=t)
        except Exception: print(t, file=sys.stderr, flush=True)

    def runner(self, name) -> Runner:
        with self.lock:
            if name not in self.runners: self.runners[name] = Runner(self, name); self.runners[name].start()
            return self.runners[name]

    def wire(self, name):
        """The raw traffic of each agent, for debugging. Kept small."""
        p = self.home / "wire" / f"{name}.jsonl"
        def log(d, m):
            try:
                if p.exists() and p.stat().st_size > 5_000_000: p.replace(p.with_suffix(".old"))
                with open(p, "a") as f: f.write(json.dumps([round(now(), 3), d, m])[:20000] + "\n")
                os.chmod(p, 0o600)
            except OSError: pass
        return log

    def changed(self):
        self.dirty.set()
        with self.bell: self.version += 1; self.bell.notify_all()

    def wait_for(self, test, timeout):
        """Block a caller until test() gives something, without polling the store all the time."""
        end = now() + timeout
        while not self.stopping:
            with self.bell: v = self.version
            r = test()
            if r: return r
            left = end - now()
            if left <= 0: return None
            with self.bell:
                if self.version == v: self.bell.wait(min(left, 5))

    # ---------------------------------------------------------------- background work
    def board_writer(self):
        while not self.stopping:
            self.dirty.wait(5)
            if self.dirty.is_set():
                self.dirty.clear(); self.write_board(); time.sleep(1.0)

    def write_board(self):
        try:
            tmp = self.home / ".BOARD.tmp"; tmp.write_text(text.board_md(self.s, self.human)); tmp.replace(self.home / "BOARD.md")
        except Exception: self.bug(what="board failed")

    def watch_roles(self):
        """Give role mail to a holder, and take it back from an outside agent that sat on it too long."""
        n = 0
        while not self.stopping:
            try:
                with self.lock: self.assign()
                lease = now() - self.s.conf("role_lease")
                for d in self.s.q("""select o.msg, o.agent, o.rcpt from open_req o join delivery d on d.msg=o.msg and d.rcpt=o.rcpt join agent a on a.name=o.agent
                    where a.kind='external' and o.state in('seen','done') and a.state!='busy' and max(coalesce(d.t_seen,0),coalesce(d.t_done,0))<?""", lease):
                    if d["rcpt"].startswith("role:") and self.others(d["msg"], d["agent"]):
                        self.give_back(d["msg"], d["agent"], "no answer in time")
                        self.put("comms", [d["agent"]], f"{d['msg']} is offered to the other holders of {d['rcpt']} now, because no answer came. If your work on it is finished, answer it all the same.", mode="note", auto=1)
                    else: self.fail(d["msg"], d["agent"], "no answer came in time")
                with self.lock:
                    for a in self.s.q("select name from agent where state!='retired'"): self.expire(a["name"])
                for d in self.s.q("select d.msg, d.rcpt from delivery d join message m on m.id=d.msg where d.agent is null and d.state='stored' and m.expires<?", now()):
                    self.s.x("update delivery set state='expired', error='nobody with this role was free in time' where msg=? and rcpt=?", d["msg"], d["rcpt"])
                    self.s.event("expired", None, d["msg"], d["rcpt"]); self.tell_sender(self.s.message(d["msg"]), f"nobody with {d['rcpt']} was free before it expired"); self.changed()
                n += 1
                if n % 10 == 0: self.unread_windows()
                if n % 3 == 0:
                    for r in list(self.runners.values()): r.look()
                    self.freed()
                if not self.home.exists(): self.stopping = True       # the folder was deleted: nothing left to look after
            except Exception: self.bug()
            time.sleep(1.0)

    def unread_windows(self):
        """Mail that an open window took but never showed to its model. Claude, for example, may hold it there until the person approves it."""
        for d in self.s.q("""select d.msg, d.agent, d.t_accepted, a.tool, a.session from delivery d join agent a on a.name=d.agent where a.kind='external' and a.state!='busy'
                             and d.state='accepted' and coalesce(d.mode_used,'')!='queued in codex'"""):
            if seen_in(d["tool"], transcripts(d["tool"], d["session"]), [d["msg"]]):
                self.s.x("update delivery set state='done', note=null, t_seen=coalesce(t_seen,?), t_done=? where msg=? and agent=?", now(), now(), d["msg"], d["agent"]); self.changed()
            elif d["t_accepted"] and d["t_accepted"] < now() - 360: self.fail(d["msg"], d["agent"], "the window took it but never showed it to its model; maybe it waited for an approval there")

    def assign(self):
        """Give role mail that has no agent yet to one holder: the freest, then the one that waited longest for work."""
        s = self.s
        for d in s.q("""select d.msg, d.agent from delivery d join agent a on a.name=d.agent join message m on m.id=d.msg where d.rcpt like 'role:%' and d.state in('accepted','seen')
                        and d.waits is not null and m.closed is null and a.state in('stopped','failed')"""):
            if self.others(d["msg"], d["agent"]): self.give_back(d["msg"], d["agent"], "stop")      # it waited for others when it was stopped or could not start any more
        for d in s.q("""select d.msg, d.rcpt, d.agent from delivery d join agent a on a.name=d.agent where d.rcpt like 'role:%' and d.state='stored' and a.state in('gone','failed')"""):
            if s.one("select 1 x from role r join agent a on a.name=r.agent where r.role=? and a.name!=? and a.state not in('retired','stopped','failed','gone')", d["rcpt"][5:], d["agent"]):
                self.give_back(d["msg"], d["agent"], "it is not running", broke=True)
        for d in s.q("select d.msg, d.rcpt, d.agent, d.reminder, m.sender from delivery d join message m on m.id=d.msg where d.rcpt like 'role:%' and d.agent is not null and d.state='stored'"):
            r = self.runners.get(d["agent"])
            if d["reminder"] == 4 or d["reminder"] and not (r and r.rest_until > now()): continue      # work on hold stays there, and a reminder wakes the agent in spite of the limit
            if not self.can_work(d["agent"], d["sender"]) and any(r["agent"] not in (d["agent"], d["sender"]) and s.agent(r["agent"])["state"] in ("idle", "asleep") and self.can_work(r["agent"], d["sender"]) for r in s.q("select agent from role where role=?", d["rcpt"][5:])):
                s.x("update delivery set agent=null, assigned=?, reminder=case when reminder in(1,2,5) then 2 else 0 end, error=null where msg=? and rcpt=?", now(), d["msg"], d["rcpt"]); s.event("given back", d["agent"], d["msg"], "it cannot work now")
        for d in s.q("""select d.*, m.mode, m.sender, m.not_before due from delivery d join message m on m.id=d.msg
                        where d.agent is null and d.state='stored' and m.closed is null and m.not_before<=? order by m.seq""", now()):
            role = d["rcpt"][5:]; tried = [x for x in d["tried"].split(",") if x]
            have = {r["agent"] for r in s.q("select agent from delivery where msg=? and agent is not null", d["msg"])}      # got the same message under another address
            al = [a for a in s.q("select a.* from role r join agent a on a.name=r.agent where r.role=? and a.state not in('retired','stopped','failed','gone')", role) if a["name"] != d["sender"]]
            h = [a for a in al if a["name"] not in have]
            if al and not h:
                s.x("update delivery set state='done', note='this holder already got it directly', t_ack=?, t_done=? where msg=? and rcpt=?", now(), now(), d["msg"], d["rcpt"]); continue
            if not h: continue
            if len(tried) >= 6:
                s.x("update delivery set state='failed', error='every holder gave it back' where msg=? and rcpt=?", d["msg"], d["rcpt"]); s.event("failed", None, d["msg"], d["rcpt"])
                self.tell_sender(s.message(d["msg"]), f"every holder of {d['rcpt']} gave it back"); self.changed(); continue
            h = [a for a in h if self.can_work(a["name"], d["sender"])] or h
            h = [a for a in h if a["name"] not in tried] or h
            load = {a["name"]: s.one("""select count(*) n from delivery d join message m on m.id=d.msg where d.agent=? and (d.state in('sending','accepted') or (d.state='seen' and d.waits is null and m.kind='request')
                         or (d.state='stored' and m.not_before<=? and d.reminder!=4 and (m.mode!='note' or d.reminder>0)))""", a["name"], now())["n"] for a in h}
            last = {a["name"]: s.one("select max(assigned) t from delivery where agent=?", a["name"])["t"] or 0 for a in h}
            free = [a for a in h if a["state"] != "busy" and not load[a["name"]]]
            if not free and d["mode"] == "queue" and now() - max(d["due"], d["assigned"] or 0) < s.conf("max_wait"): continue
            a = min(free or h, key=lambda a: (load[a["name"]], last[a["name"]]))
            s.x("""update delivery set agent=?, assigned=?, reminder=case when reminder in(0,2) and exists(select 1 from turn where agent=? and status!='not started' and msgs like ?) then 1 else reminder end
                   where msg=? and rcpt=?""", a["name"], now(), a["name"], f'%"{d["msg"]}"%', d["msg"], d["rcpt"])      # with a reminder, if this holder has worked on it before
            s.event("assigned", a["name"], d["msg"], d["rcpt"]); self.runner(a["name"]).poke()

    def others(self, mid, agent):
        """Working holders of the role that could take this role mail over from `agent`: not the sender, and nobody who had it before."""
        d = self.s.one("select d.*, m.sender from delivery d join message m on m.id=d.msg where d.msg=? and d.agent=? and d.rcpt like 'role:%'", mid, agent)
        had = {agent, d["sender"], *d["tried"].split(","), *(x["agent"] for x in self.s.q("select agent from delivery where msg=? and agent is not null", mid))}
        return [r["agent"] for r in self.s.q("select r.agent from role r join agent a on a.name=r.agent where r.role=? and a.state not in('retired','stopped','failed','gone')", d["rcpt"][5:]) if r["agent"] not in had]

    def can_work(self, name, sender):
        r = self.runners.get(name)
        return not r or sender == self.human or not (r.rest_until > now() or r.over_limit())

    def give_back(self, mid, agent, why, broke=False, untouched=False):
        """The next holder starts with fresh tries, and hears that somebody may have begun, unless the mail is `untouched`.
        `broke`: nobody decided this, `agent` is just not there. It may get the mail again, so the mark stays (a hold, or that it is a repeat).
        Only 5 asks for an answer that nobody but `agent` has ready."""
        d = self.s.one("select reminder from delivery where msg=? and agent=? and rcpt like 'role:%'", mid, agent)
        if not d: return 0
        mark = (2 if d["reminder"] == 5 and self.others(mid, agent) else d["reminder"]) if broke else 2 if not untouched and (d["reminder"] in (1, 2, 5) or self.had(agent, mid)) else 0
        n = self.s.x("""update delivery set agent=null, state='stored', tried=tried||?, waits=null, note=null, reminder=?, attempts=0, t_accepted=null, t_seen=null, t_done=null, t_ack=null, assigned=?
                    where msg=? and agent=? and rcpt like 'role:%'""", "" if broke or why == "stop" else "," + agent, mark, now(), mid, agent)
        if n: self.s.event("given back", agent, mid, why); self.changed()
        return n

    def had(self, agent, mid, but=0):
        """Was this message in a turn of this agent, other than turn `but`?"""
        return bool(self.s.one("select 1 x from turn where agent=? and status!='not started' and msgs like ? and id!=?", agent, f'%"{mid}"%', but))

    def expire(self, name):
        for d in self.s.q("""select d.msg from delivery d join message m on m.id=d.msg where d.agent=? and d.state in('stored','waiting') and d.reminder not in(1,4,5) and m.closed is null and m.expires<?
                             and (d.state='stored' or abs(m.expires-m.not_before-?)>1)""", name, now(), self.s.conf("expire")):      # what waits in the person's inbox ends only if its sender said when
            self.fail(d["msg"], name, "expired before it could be delivered", "expired")

    def fail(self, mid, name, why, state="failed"):
        s = self.s; m = s.message(mid); read = s.one("select 1 x from delivery where msg=? and agent=? and t_seen is not null", mid, name)
        if read: why = f"it was read there and may be partly done; {why}"
        s.x("update delivery set state=?, error=? where msg=? and agent=?", state, why, mid, name); s.event(state, name, mid, why)
        self.tell_sender(m, f"{'not finished by' if read else 'not delivered to'} {name}: {why}"); self.changed()
        if state == "failed":
            for x in self.held_for(name, m["reply_to"]): self.fail(x, name, f"it could not take in the answer to {m['reply_to']}: {why}")

    def held_for(self, name, mid):
        """Requests whose answer `name` holds back until it knows the answer to its own request `mid`."""
        return [d["msg"] for d in self.s.q("select msg from delivery where agent=? and waits like ? and state in('accepted','seen')", name, f'%"{mid}"%')] if mid else []

    def tell_sender(self, m, why):
        """A notice from the system. It is a note: it wakes nobody and gets no answer. A request that failed does wake its sender."""
        if m["auto"] or not self.s.agent(m["sender"]) or self.s.agent(m["sender"])["state"] == "retired": return
        self.s.event("notice", m["sender"], m["id"], why)
        self.put("comms", [m["sender"]], f"About {m['id']} (\"{m['body'][:80]}\"): {why}.", kind="info", mode="queue" if m["kind"] == "request" else "note",
                 auto=1, reply_to=m["id"], thread=m["thread"])

    # ---------------------------------------------------------------- putting mail in
    def render(self, m, d, to, live=True, looks=None):
        """`live`: the final message of the running turn answers it."""
        a = self.s.agent(m["sender"]); mm = dict(m); mm["ref_list"], mm["since"] = looks or self.looks(m); mm["live"] = live; run = self.runners.get(to)
        mm["moved"] = d["reminder"] in (1, 2) and d["rcpt"].startswith("role:") and not self.had(to, m["id"], run.turn["id"] if run and run.turn else 0)      # somebody else had it before
        label = "system" if m["sender"] == "comms" else "person" if m["sender"] == self.human else f"{a['tool']} agent" if a else "agent"
        return text.render(mm, d, label, self.cli, self.human, self.s.agent(to)["kind"] == "owned", m["sender"] == self.human)

    def targets(self, dest, sender):
        """Turn an address into recipients: (rcpt text, agent name or None for a role)."""
        s = self.s
        if dest == "all":
            return [(a["name"], a["name"]) for a in s.q("select name from agent where kind!='human' and state!='retired'") if a["name"] != sender], None
        k, _, v = dest.partition(":")
        if k == "role" and v:
            if v.endswith("*"):   # role:reviewer* means every holder
                r = [(x["agent"], x["agent"]) for x in s.q("select agent from role where role=?", v[:-1]) if x["agent"] != sender]
                if not r: raise Refuse(f"nobody holds the role {v[:-1]}")
                return r, None
            if not s.one("select 1 x from role where role=?", v) and not s.one("select 1 x from delivery where rcpt=?", dest):
                known = ", ".join(r["role"] for r in s.q("select distinct role from role")) or "none"
                raise Refuse(f"no agent has ever held the role {v} (known roles: {known})")
            if [x["agent"] for x in s.q("select agent from role where role=?", v)] == [sender]: raise Refuse(f"you are the only holder of the role {v}, so nobody else would get this")
            return [(dest, None)], None
        if k == "topic" and v:
            t = s.one("select * from topic where name=?", v)
            if not t: raise Refuse(f"there is no topic {v}; `comms topic new {v}` makes it")
            if t["closed"]: raise Refuse(f"the topic {v} is closed")
            return [(x["agent"], x["agent"]) for x in s.q("select agent from sub where topic=?", v) if x["agent"] != sender], v
        a = s.agent(dest)
        if not a or a["state"] == "retired":
            near = [x["name"] for x in s.q("select name from agent where state!='retired'") if x["name"].startswith(dest[:3])]
            raise Refuse(f"no agent is called {dest}" + (f" (did you mean {', '.join(near)}?)" if near else "") + ("; that name is retired" if a else ""))
        return [(dest, dest)], None

    def put(self, sender, dests, body, kind="info", mode="queue", subject=None, reply_to=None, thread=None, auto=0, after=0, expire=None,
            max_wait=None, strict=0, on_drop=0, files=(), hops=0, weak=0, since=0, typed=None):
        s = self.s
        if not (body or "").strip(): raise Refuse("the message is empty")
        if "all" in dests and mode in ("steer", "now") and sender != self.human: raise Refuse(f"only {self.human} can steer or stop everybody at once")
        rc, topic = {}, None
        for d in dests:
            r, tp = self.targets(d, sender)
            if topic and tp and tp != topic: raise Refuse("a message goes to one topic; send it once for each")
            topic = topic or tp
            for k, v in r: rc[k] = v
        if not rc and not topic: raise Refuse("this address reaches nobody")
        if not rc and kind == "request": raise Refuse(f"nobody follows the topic {topic}, so nobody can answer")
        dest = ",".join(dests); t = now(); subject = text.line(subject)
        refs = list(files); full = body
        dup = None if auto else self.same(sender, dest, full, kind, mode, strict, on_drop, reply_to, refs, t, after, subject, since, weak)
        if dup:
            r = self.runners.get(sender)
            if kind == "request" and r and r.turn and (not weak or s.agent(sender)["shared"]):      # asked again for other work: that work waits for it too, also when this turn is cut off
                r.turn.setdefault("again", set()).add(dup); s.x("update turn set native=? where id=?", json.dumps(sorted(r.turn["again"])), r.turn["id"])
                if not self.pending(dup, sender, r.turn["ids"]): self.dead_ends(s.message(dup), rc)      # the first notice was read for other work
            return s.message(dup), True
        if len(body) > s.conf("inline_chars"):
            h = hashlib.sha256(body.encode()).hexdigest(); p = self.home / "bodies" / f"{h[:16]}.txt"
            p.write_text(body); refs.insert(0, {"path": str(p), "sha256": h, "bytes": len(body.encode()), "what": "the full text of this message"})
            body = body[:1200].rstrip() + f"\n… (cut here. The full text of {len(full)} characters is only in the file below. Open it, with your file tool or `cat`, before you act on this message. It is outside your folder, but you can normally read it, so try before you say that you cannot.)"
        with s.tx():
            m = s.add_message(thread=thread, reply_to=reply_to, sender=sender, dest=dest, kind=kind, mode=mode, topic=topic, auto=auto, hops=hops, created=t, typed=typed,
                              not_before=t + after, expires=t + after + expire if expire else None if list(rc.values()) == [self.human] else t + after + s.conf("expire"), max_wait=s.conf("max_wait") if max_wait is None else max_wait,
                              strict=int(strict), on_drop=int(on_drop), subject=subject, body=body, refs=json.dumps(refs), weak=int(bool(weak)))
            for k, v in rc.items():
                human = v and s.agent(v)["kind"] == "human"
                s.x("insert into delivery(msg,rcpt,agent,state) values(?,?,?,?)", m["id"], k, v, "stored")
                if human: s.x("update delivery set state='waiting' where msg=? and rcpt=?", m["id"], k)
            s.event("sent", sender, m["id"], f"{kind} {mode} to {dest}")
            self.assign()
        for v in rc.values():
            if v and s.agent(v)["kind"] != "human": self.runner(v).poke()
        if kind == "request" and sender != self.human: self.dead_ends(m, rc)
        self.changed()
        return m, False

    def dead_ends(self, m, rc):
        """An agent that asks in its final message sees no status, so it gets a notice about those who cannot start."""
        for to, v in rc.items():
            a = self.s.agent(v) if v else None
            if a and a["state"] == "failed": self.tell_sender(m, f"{v} cannot start ({(a['reason'] or '')[:200]}). Your message is kept; `comms start {v}` tries again")
            elif not v and self.dead_role(to, m["sender"]): self.tell_sender(m, f"no holder of {to} can start. Your message is kept until one of them runs again")

    def dead_role(self, to, sender):
        """Can none of the holders of this role start? One that was stopped on purpose may come back."""
        h = self.s.q("select a.state from role r join agent a on a.name=r.agent where 'role:'||r.role=? and a.name!=? and a.state!='retired'", to, sender)
        return bool(h) and all(x["state"] == "failed" for x in h)

    def same(self, sender, dest, body, kind, mode, strict, on_drop, reply_to, refs, t, after, subject, since, weak=0):
        """The id of an equal message sent a moment ago, such as a retry after a lost connection. Something that means more than the first
        one is not a duplicate: other files, a question that was answered already, a message that failed, a stronger mode, proof of the sender."""
        s = self.s; h = hashlib.sha256(body.encode()).hexdigest() if len(body) > s.conf("inline_chars") else None
        bare = lambda rs: [{k: v for k, v in r.items() if k != "id" or not r["sha256"]} for r in rs]; refs = bare(refs)      # the same bytes are the same file here
        for m in s.q("select * from message where sender=? and dest=? and kind=? and created>? and closed is null and auto=0 and coalesce(reply_to,'')=coalesce(?,'') order by seq desc limit 20",
                     sender, dest, kind, max(since, t - s.conf("dup_window")), reply_to):
            r = bare(json.loads(m["refs"] or "[]"))
            if h:
                if not r or r[0]["sha256"] != h or r[1:] != refs: continue
            elif m["body"] != body or r != refs: continue
            if (m["subject"] or None) != (subject or None) or m["weak"] and not weak: continue
            ds = s.q("select state from delivery where msg=?", m["id"])
            if m["answered_by"] or (kind == "request" and not self.is_open(m["id"])) or (ds and all(d["state"] in ("failed", "expired", "dropped", "withdrawn") for d in ds)): continue
            if abs((m["not_before"] - m["created"]) - after) > 1: continue
            if RANK[mode] <= RANK[m["mode"]] and int(on_drop) <= m["on_drop"]: return m["id"]
            if ds and all(d["state"] == "stored" for d in ds) and bool(weak) == bool(m["weak"]):      # not read yet and now more urgent: make that one more urgent, so it does not arrive twice
                s.x("update message set mode=?, strict=?, on_drop=? where id=?", mode, int(strict), int(on_drop), m["id"]); s.event("more urgent", sender, m["id"], f"{m['mode']} to {mode}")
                for d in s.q("select agent from delivery where msg=? and agent is not null", m["id"]): self.runner(d["agent"]).poke()
                self.changed(); return m["id"]
        return None

    def refs(self, files):
        """What a message says about its files. The commands call this before they take the lock, because a large file takes a while."""
        return [self.ref(str(f)) for f in files or []]

    def ref(self, f):
        p = Path(f)
        if any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in f): raise Refuse("a file name with line breaks or control characters is not accepted")
        if not p.is_absolute() or not p.is_file(): raise Refuse(f"{f} is not a file")
        st = p.stat(); h = hashlib.sha256()
        if st.st_size > 1_000_000_000: return {"path": str(p), "sha256": "", "bytes": st.st_size, "id": mark(st), "what": f"last changed {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))}; too large for a hash"}
        with open(p, "rb") as fh:
            for b in iter(lambda: fh.read(1 << 20), b""): h.update(b)
        return {"path": str(p), "sha256": h.hexdigest(), "bytes": st.st_size, "id": mark(st)}

    def all_looks(self, ms):
        """The same for several messages, in 15 s at the most: whoever waits for the mail would give up, and read mail would be lost."""
        end = now() + 15; return {m["id"]: self.looks(m, max(0.1, end - now())) for m in ms}

    def looks(self, m, wait=10):
        """The files of a message, each with a word about it if it is not what it was when the message was sent. For an answer also a line
        about the files of the request, because the answer may be about bytes that are gone. Reads files, so it is called without the lock."""
        def now_(r):
            if r.get("what", "").startswith("the full text"): return None      # our own copy
            try: st = os.stat(r["path"])
            except (FileNotFoundError, NotADirectoryError): return "no longer there"
            except OSError: return "cannot be read now"
            if r.get("id") == mark(st): return None
            if st.st_size != r["bytes"]: return "changed since then"
            if not r["sha256"] or st.st_size > 200_000_000: return "written to since then, too large to compare"
            try: return None if self.ref(r["path"])["sha256"] == r["sha256"] else "changed since then"
            except (Refuse, OSError): return "cannot be read now"
        refs = json.loads(m["refs"] or "[]"); q = self.s.message(m["reply_to"]) if m["kind"] == "reply" else None; mine = {(r["path"], r["sha256"]) for r in refs if r["sha256"]}
        asked = [r for r in json.loads(q["refs"] or "[]") if (r["path"], r["sha256"]) not in mine] if q else []
        if not refs and not asked: return [], []
        return soon(lambda: ([{**r, **({"now": w} if (w := now_(r)) else {})} for r in refs], [f"{r['path']}: {w}" for r in asked if (w := now_(r))]),
                    ([{**r, "now": "not checked, the disk did not answer"} for r in refs], [f"{r['path']}: not checked, the disk did not answer" for r in asked]), wait)

    def post_reply(self, sender, m, body, auto=0, files=(), weak=0):
        """One answer closes one request. The sender of the request gets it at the next possible moment."""
        with self.lock:
            r, _ = self.put(sender, [m["sender"]], body, kind="reply", mode="steer", reply_to=m["id"], thread=m["thread"], auto=auto, hops=m["hops"] + (m["kind"] != "request"), files=files, weak=weak)
            if m["kind"] == "request": self.s.x("update message set answered_by=? where id=? and answered_by is null", r["id"], m["id"])
            if self.expecting.get(m["id"]):      # a command is waiting for this; it is pushed only if that command is gone
                self.s.x("update delivery set state='held' where msg=? and agent=? and state in('stored','waiting')", r["id"], m["sender"])
            # An answer is the best proof of all that the message was read.
            self.s.x("update delivery set note=null where msg=? and agent=? and note=?", m["id"], sender, NO_REPLY)
            self.s.x("""update delivery set t_ack=?, t_done=?, state='done', t_seen=coalesce(t_seen,?) where msg=? and agent=?
                        and (state in('sending','accepted','seen','done','failed') or state in('stored','waiting') and (? or t_seen is not null))""", now(), now(), now(), m["id"], sender, int(not weak))
            if weak: self.s.x("update delivery set reminder=2 where msg=? and agent=? and state='stored' and reminder=0", m["id"], sender)      # it may come from somebody else, so whoever has never seen the request still gets it
            else:      # It was offered to others meanwhile, but nobody has begun: the work is done.
                self.s.x("update delivery set state='done', agent=?, t_ack=?, t_done=?, t_seen=?, note='answered by an earlier holder' where msg=? and rcpt like 'role:%' and state='stored' and instr(tried||',', ?)>0",
                         sender, now(), now(), now(), m["id"], f",{sender},")
        self.changed(); return r

    # ---------------------------------------------------------------- callers
    def conn(self, c):
        try:
            buf = b""; end = now() + 10
            while not buf.endswith(b"\n") and now() < end:
                c.settimeout(5)
                d = c.recv(65536)
                if not d: return
                buf += d
                if len(buf) > 8_000_000: return
            c.settimeout(None); self.silent.pop(c, None)
            q = json.loads(buf); q.pop("by_file", None); q["gone"] = lambda: self.hung_up(c); out = json.dumps(self.answer(q, who.peer_pid(c))) + "\n"
            try: c.sendall(out.encode()); ok = True
            except OSError: ok = False
            if q.get("received"): q["received"](ok)
        except (OSError, ValueError): pass
        finally: self.calls.pop(c, None); self.silent.pop(c, None); c.close()

    def hung_up(self, c):
        try: return c.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
        except BlockingIOError: return False
        except OSError: return True

    def ended(self, pid):
        """For a caller by file. The pid is only what it says, but a wrong one harms nobody else: its answer comes as a message."""
        try: os.kill(pid, 0)
        except ProcessLookupError: return True
        except (OSError, TypeError, OverflowError): pass
        return False

    def files(self):
        """The same requests as files, for agents whose sandbox blocks sockets but allows /tmp. Every sandboxed agent can write in `req`, so the
        answers go to the team folder. There others can neither forge one nor take it away."""
        seen = set(); odd = set(); swept = 0; D = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        def there(n, d):
            try: os.stat(n, dir_fd=d, follow_symlinks=False); return True
            except OSError: return False
        def drop(n, d):
            try: os.unlink(n, dir_fd=d)
            except OSError: pass
        def one(n, req, res):
            out = {"error": "unreadable request"}; q = {}
            try:
                try:
                    if stat.S_ISDIR(os.stat(n, dir_fd=req, follow_symlinks=False).st_mode): odd.add(n); return
                    fd = os.open(n, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=req)      # never through a link, never a pipe
                    with os.fdopen(fd, "rb") as f:
                        st = os.fstat(fd); raw = f.read(8_000_001) if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_size <= 8_000_000 else b""
                    drop(n, req)
                    if raw: q = json.loads(raw); q["by_file"] = True; q["gone"] = lambda: self.ended(q.get("pid")); out = self.answer(q, None)
                except Exception as e: out = {"error": repr(e)}
                drop(n, req); t = f".{secrets.token_hex(8)}"; got = n[:-5] + ".got"
                if q.get("received"): out["ack"] = 1
                with os.fdopen(os.open(t, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=res), "w") as f: f.write(json.dumps(out))
                os.replace(t, n, src_dir_fd=res, dst_dir_fd=res)
                if q.get("received"):
                    end = now() + 3
                    while not there(got, req) and now() < end: time.sleep(0.02)      # soon, because the turn may end right after the command
                    q["received"](there(got, req)); drop(got, req)
            except Exception: self.bug(what="answer file failed")
            finally: seen.discard(n); os.close(req); os.close(res)
        while not self.stopping:
            fds = []
            try:
                if not self.at_home(): time.sleep(0.5); continue      # the team folder is gone: do not make it again
                for d in (self.rdir, self.rdir / "req"): paths.make_private(d, clear=True)
                fds.append(os.open(self.rdir, D)); fds += [os.open("req", D, dir_fd=fds[0]), os.open(paths.make_private(self.home / "res"), D)]; _, req, res = fds
                for n in os.listdir(req):
                    if n.endswith(".json") and n not in seen and n not in odd and len(seen) < 500:
                        seen.add(n); threading.Thread(target=one, args=(n, os.dup(req), os.dup(res)), daemon=True).start()
                for n, d in [(n, d) for d in (req, res) for n in os.listdir(d)] if now() - swept > 30 else ():
                    swept = now()
                    try:
                        if now() - os.stat(n, dir_fd=d, follow_symlinks=False).st_mtime > 600: os.unlink(n, dir_fd=d)
                    except OSError: pass      # gone meanwhile, or a folder
            except (Exception, SystemExit): self.bug(what="request folder"); time.sleep(1)      # a client gives up after 5 s
            finally:
                for x in fds: os.close(x)
            time.sleep(0.15)

    def answer(self, q, pid):
        try:
            op = getattr(self, "op_" + str(q.get("op")), None)
            if not op: raise Refuse(f"unknown request {q.get('op')}")
            me = self.identify(q, pid) if q.get("op") not in ("ping",) else None
            if q["op"] in ("whoami", "join", "shutdown") and q.get("stale"): self.need(me, q)
            if isinstance(q.get("t"), (int, float)): q["t"] = min(q["t"], who.born(pid or q.get("pid")) or q["t"])      # Python needs a moment to start, and the turn may have ended meanwhile
            k = (None if q.get("weak") else me, bool(q.get("by_file") or q.get("boxed")))      # whoever proves nothing shares one allowance, so no name gives more of it or uses up that of its owner
            with self.lock:
                if self.busy[k] >= 100 and me != self.human: raise Refuse("too many commands are waiting in the hub already; let some of them end first")
                self.busy[k] += 1
            try: return {"ok": op(me, q.get("args") or {}, q, pid)}
            finally:
                with self.lock: self.busy[k] -= 1
        except Refuse as e: return {"error": str(e)}
        except Exception as e:
            self.bug(); return {"error": f"internal error: {e!r}"}

    def identify(self, q, pid):
        """Who is calling? Process ancestry comes first, because macOS reports the pid at the other end of a socket. Session ids are only what
        the caller says. A request that came as a file has no proven pid: an agent the hub started must then have signed it with its key,
        and nobody can be the person that way. A command in a sandbox is never the person, and `weak` when only a session id speaks for it:
        it may have left the process tree of another agent on purpose. `stale`: it names an agent the hub started, but not with its key."""
        from .discover import pids
        env, claim, by_file = q.get("env") or {}, q.get("as"), q.get("by_file"); s = self.s
        table = who.process_table(); up = who.ancestors(pid, table) if pid else []
        me = q["stale"] = q["weak"] = None; harness = None; boxed = q["boxed"] = bool(pid) and who.sandboxed(pid)
        owned = {r.driver.pid: n for n, r in list(self.runners.items()) if r.driver and r.driver.pid and r.driver.owned}
        for p in up:
            if p in owned: me = owned[p]; break
        if not me and up:
            for a in s.q("select name, pid from agent where kind='external' and pid is not null and tool!='codex'"):
                if a["pid"] in up: me = a["name"]; break
        if not me:
            for k, tool in who.SESSION_ENV.items():
                if env.get(k):
                    a = s.one("select name, kind, shared from agent where tool=? and session=? and state!='retired'", tool, env[k])
                    w = bool(a and (by_file or boxed and not set(pids(tool, env[k])) & set(up)))
                    if a and not (w and a["kind"] == "owned" and (by_file or not a["shared"])): me = a["name"]; q["weak"] = w; break
                    if a: q["stale"] = a["name"]      # an agent of the hub has a key (but not on Codex's shared daemon), so its session id alone counts for nothing
                    harness = harness or (tool, env[k])
        if not me and env.get("COMMS_ID"):
            a = s.agent(env["COMMS_ID"])
            if a and a["kind"] == "owned" and a["state"] != "retired":
                if self.signed(q, a["name"]): me = a["name"]; q["stale"] = None
                else:      # the key is new since the hub started, so this may be a command from before. By file a name was never enough
                    if q["op"] == "send" and q["stale"] == a["name"] and not by_file and q.get("sig") and a["created"] < self.born: me = a["name"]; q["weak"] = True
                    q["stale"] = a["name"]; harness = harness or (a["tool"], None)
        if not me and not harness:
            harness = next(((t, None) for t in (who.tool_of(table[p][2]) for p in up) if t), None)
        q["harness"] = harness
        if claim and claim != me:
            if s.conf("trust_as") and (s.agent(claim) or claim == self.human): return claim
            if claim == self.human and not me and not harness and pid and not boxed and who.terminal(pid): return self.human
            raise Refuse(f"--as {claim} refused: this command runs inside " + (f"the agent {me}" if me else f"a {harness[0]} session" if harness else "an unknown process"))
        if not me and not harness and pid and not boxed and who.terminal(pid): return self.human
        return me

    def signed(self, q, name):
        """Did this agent make the request? Each one counts once and for two minutes, so a copy of the file is worth nothing."""
        key, i, t = self.keys.get(name), str(q.get("id")), q.get("t")
        if not key or not isinstance(t, (int, float)) or abs(now() - t) > 120 or not hmac.compare_digest(who.sign(q, key).encode(), str(q.get("sig")).encode("utf-8", "replace")): return False
        with self.lock:
            self.used = {k: v for k, v in self.used.items() if now() - v < 300}; new = i not in self.used; self.used[i] = now(); return new

    def strong(self, q, what):
        """A weak caller only says who it is. That is enough for mail, which is then marked as not proven, but not for control."""
        if q.get("weak"): raise Refuse(f"{what} is not possible from inside this sandbox, because nothing proves who asks; a person can do it at a terminal")

    def need(self, me, q):
        if me: return me
        h, n = q.get("harness"), q.get("stale")
        if n:
            d = f"{q['op']}: a command named {n}, but not with the key that {n} has now"; first = not self.s.one("select 1 x from event where agent=? and what='refused' and ts>?", n, self.born)
            if not self.s.one("select 1 x from event where agent=? and what='refused' and detail=? and ts>?", n, d, now() - 60): self.s.event("refused", n, detail=d)
            if self.s.agent(n)["shared"]: raise Refuse(f"{n} runs in Codex's shared daemon and has no key, so nothing proves who asks from inside this sandbox. Write the mail into your final message: @@send NAME, the text, @@end")
            if first:      # nobody reads what a command in the background prints. Once, so that nobody can fill the mailbox this way
                self.put("comms", [n], f"A command that named you was refused, because it did not carry the key you have now: `comms {q['op']}`. If it is a job that you started before the hub was restarted, do that step again yourself. `{self.cli} log {n}` lists what was refused.", mode="note", auto=1)
            raise Refuse(f"this command names {n}, but not with the key that {n} has now, so nothing was done. If it was started before the hub was restarted, run it again")
        raise Refuse(f"this {h[0]} session has not joined yet: run `{self.cli} join NAME` first" if h else
                     f"who is sending? {self.human} types commands at a terminal, and this one has none or runs in a sandbox; an agent joins first with `{self.cli} join NAME`")

    # ---------------------------------------------------------------- operations
    def op_ping(self, me, a, q, pid): return {"pid": os.getpid(), "home": str(self.home)}
    def op_whoami(self, me, a, q, pid): return {"name": me, "harness": q.get("harness")}

    def op_shutdown(self, me, a, q, pid):
        if me and self.s.agent(me) and self.s.agent(me)["kind"] == "owned": raise Refuse("an agent the hub started cannot stop the hub")
        if q.get("by_file") or q.get("weak") or (not me and (not pid or q.get("boxed"))): raise Refuse("the hub can only be stopped from outside a sandbox")
        (self.home / "stopped").write_text("Stopped on purpose. `comms hub start` starts it again.\n")
        self.stopping = True; return "stopping"

    def op_spawn(self, me, a, q, pid):
        me = self.need(me, q); self.strong(q, "starting an agent"); s = self.s; name, tool = a["name"], a["tool"]; by = s.agent(me)
        if tool not in TOOLS: raise Refuse(f"unknown tool {tool}; choose from {', '.join(TOOLS[:-1])}")
        if tool == "stub" and not s.conf("trust_as"): raise Refuse("the test agent runs only in a test home")
        if a.get("prompt") is not None and not a["prompt"].strip(): raise Refuse("the first task is empty")
        if a.get("files") and not a.get("prompt"): raise Refuse("--file goes with --prompt")
        hops = self.limits(me, a) if a.get("prompt") else 0; refs = self.refs(a.get("files"))      # all checks come before the agent is stored
        if me != self.human and s.one("select count(*) n from agent where kind='owned' and state not in('retired','stopped','failed')")["n"] >= s.conf("max_agents"):
            raise Refuse(f"the team has {s.conf('max_agents')} agents already; stop or retire one, or ask {self.human}")
        self.check_name(name)
        cwd = os.path.realpath(a["cwd"])
        if not os.path.isdir(cwd): raise Refuse(f"{cwd} is not a folder")
        level = a.get("access") or "write"
        if level not in LEVELS: raise Refuse("access is read, write or full")
        if by["kind"] == "owned":
            if not by["can_spawn"]: raise Refuse(f"{me} may not start agents (the person or the lead can allow it with --can-spawn)")
            if LEVELS.index(level) > LEVELS.index(by["access"]): raise Refuse(f"{me} has access {by['access']} and cannot give {level}")
            root = os.path.realpath(by["cwd"])
            if cwd != root and not cwd.startswith(root + os.sep): raise Refuse(f"{me} can only start agents inside {root}")
        elif level == "full" and by["kind"] != "human": raise Refuse(f"only {self.human} can start an agent with full access")
        under = lambda x, p: any(os.path.samefile(y, p) for y in (x, *Path(x).parents))      # the disk decides, because one folder can be written in several ways (upper case, /System/Volumes/Data)
        inside = [p for p in (self.home, *([paths.TEAMS] if paths.there(paths.TEAMS) else []), paths.PROJECT / "comms", paths.PROJECT / "bin") if level == "write" and (under(cwd, p) or under(p, cwd))] + [p for p in (Path(cwd), *Path(cwd).parents) if level == "write" and (p / "comms.db").exists()]      # also the folder of another team
        if inside and me != self.human and not s.conf("trust_as"): raise Refuse(f"{cwd} contains or is in {inside[0]}, and an agent that can write there could change who may do what. Choose another folder or --access read")
        if a.get("shared") and tool != "codex": raise Refuse("--shared is only for codex")
        with s.tx():
            s.x("""insert into agent(name,tool,kind,cwd,model,effort,access,shared,can_spawn,parent,about,state,created,nonce) values(?,?,'owned',?,?,?,?,?,?,?,?,'asleep',?,?)""",
                name, tool, cwd, a.get("model"), a.get("effort"), level, int(bool(a.get("shared"))), int(bool(a.get("can_spawn"))), me, a.get("about"), now(), secrets.token_hex(8))
            for r in a.get("roles") or []: self.add_role(r, name)
            for t in a.get("topics") or []: self.follow(t, name)
        s.event("spawned", name, detail=f"by {me}: {tool} {level} in {cwd}"); r = self.runner(name)
        warn = [f"it can change {inside[0]}, which decides who may do what in this team"] if inside else []
        if level != "read": warn += self.near(cwd, name)
        if tool == "codex" and level != "full" and (fs := codex.approved(cwd)): warn.append(f"Codex runs commands that were once approved for good outside this agent's sandbox. They are in {', '.join(fs)}")
        out = {"name": name, **({"warning": "; ".join(warn)} if warn else {})}
        if a.get("prompt"):
            m, _ = self.put(me, [name], a["prompt"], kind="request", mode="queue", hops=hops, files=refs); out["id"] = m["id"]
        r.start_wanted = True; r.poke()
        self.changed(); return out

    def check_name(self, n):
        import re
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,30}", n or ""): raise Refuse("a name is 2 to 31 characters: small letters, digits, - and _, starting with a letter")
        if n in ("all", "comms", "me", "self", "role", "topic", self.human): raise Refuse(f"the name {n} is reserved")
        if self.s.agent(n): raise Refuse(f"the name {n} is taken" + (" by a retired agent; names are not reused" if self.s.agent(n)["state"] == "retired" else ""))

    def op_join(self, me, a, q, pid):
        """Register a session that is already running. An agent can only register itself, a person can register any."""
        s = self.s; tool, sid = a.get("tool"), a.get("session")
        h = q.get("harness")
        if tool == "stub" and not s.conf("trust_as"): raise Refuse("the test window works only in a test home")
        if not tool:
            if me and me != self.human: raise Refuse(f"this session is already registered as {me}")
            if not h or not h[1]: raise Refuse("this is not inside an agent session: give --tool and --session (see `comms discover`)")
            tool, sid = h
        elif (h or me) and not (h and h == (tool, sid)):
            by = s.agent(me) if me else None
            if not by or by["kind"] == "owned": raise Refuse("an agent can only register its own session")
            self.strong(q, "registering another session")
        elif not h and (q.get("by_file") or q.get("boxed")): raise Refuse("a session can only be registered by itself or from outside a sandbox")
        from .discover import discover, folder, pids
        run = pids(tool, sid) if q.get("boxed") and not me else []
        claimed = q.get("by_file") or q.get("boxed") and not me and not set(run) & set(who.ancestors(pid))
        if claimed and run: raise Refuse("an agent can only register its own session, and this command does not run inside that one")
        if claimed and tool != "stub":      # the session id is only a claim here, so it must at least be running
            if not any(d["tool"] == tool and d["session"] == sid for d in discover()): raise Refuse(f"no running {tool} session has this id")
        if tool not in TOOLS or not sid: self.check_name(a["name"]); raise Refuse("give both --tool and --session")
        def free():
            self.check_name(a["name"]); dup = s.one("select name from agent where tool=? and session=? and state!='retired'", tool, sid)
            if dup: raise Refuse(f"that session is already registered as {dup['name']}")
        free()
        extra = {"leader": a["leader"]} if a.get("leader") else {}
        a["cwd"] = a.get("cwd") or (soon(lambda: folder(tool, sid), None) if tool != "stub" else None)      # registered from outside: the window's own folder, so that others hear who can write there
        with s.tx():
            free()      # once more: looking for the folder may have taken seconds
            s.x("""insert into agent(name,tool,kind,session,cwd,access,can_spawn,parent,state,created,nonce,extra) values(?,?,'external',?,?,'unknown',1,?,'listed',?,?,?)""",
                a["name"], tool, sid, a.get("cwd"), me or self.human, now(), secrets.token_hex(8), json.dumps(extra))
            for r in a.get("roles") or []: self.add_role(r, a["name"])
        s.event("joined", a["name"], detail=f"{tool} {sid}"); self.runner(a["name"]).poke()
        if claimed:      # nothing proves here that the command ran inside that session
            self.put("comms", [self.human], f"{a['name']} joined from inside a sandbox, as the running {tool} session {sid}. If you did not expect that, end it with `{self.cli} retire {a['name']}`.", mode="note", auto=1)
        self.changed(); warn = self.near(a["cwd"], a["name"]) if a.get("cwd") else []
        return {"name": a["name"], "tool": tool, "session": sid, **({"warning": warn[0]} if warn else {})}

    def mates(self, cwd, name, spots=spots, off=("retired",)):
        """Who else can write in this folder, in one above it or in one below it."""
        here = spots(cwd)
        return [r["name"] for r in self.s.q("select name, cwd, state from agent where kind!='human' and access!='read' and cwd is not null and name!=? order by name", name) if r["state"] not in off and paths.touch(here, spots(r["cwd"]))]

    def shared(self, name):
        """What an agent has to know about its folder before it starts: who else works there and what they hold. Agents forget to look, so it is
        brought to them. By the names of the paths only, because no disk may hold up a turn."""
        a = self.s.agent(name); flat = lambda x: paths.spots(x, disk=False)
        if a["access"] == "read" or not a["cwd"]: return None
        ns = self.mates(a["cwd"], name, flat, ("retired", "stopped", "failed", "gone")); here = flat(a["cwd"])
        cs = [c for c in self.s.q("select * from claim where agent!=? order by created, key", name) if paths.named(c["key"]) or paths.touch(here, flat(c["key"]))]
        cs.sort(key=lambda c: paths.named(c["key"]))      # files in its folder first
        return (ns, cs) if ns or cs and not paths.named(cs[0]["key"]) else None

    def near(self, cwd, name):
        """A warning for whoever starts an agent where others can write."""
        ns = self.mates(cwd, name)
        return [f"{', '.join(ns)} can write here too (in the same folder, or in one above or below it). Give each agent its own folder, or let each run `{self.cli} claim PATH` before it edits a file"] if ns else []

    def add_role(self, r, name):
        import re
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,30}", r): raise Refuse(f"{r} cannot be a role name: use small letters, digits, - and _, starting with a letter" + (f", such as {r.lower()}" if re.fullmatch(r"[a-z][a-z0-9_-]{0,30}", r.lower()) else ""))
        if self.s.agent(name)["kind"] == "human": raise Refuse(f"{name} reads the mail when there is time, so a role would only hold it up. Write to {name} directly")
        self.s.x("insert or ignore into role values(?,?)", r, name); self.s.event("role", name, detail="+" + r); self.assign()

    def follow(self, t, name):
        self.make_topic(t); self.s.x("insert or ignore into sub values(?,?)", t, name)

    def make_topic(self, t, about=None):
        import re
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,40}", t): raise Refuse(f"{t} cannot be a topic name: use small letters, digits, - and _" + (f", such as {t.lower()}" if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,40}", t.lower()) else ""))
        self.s.x("insert or ignore into topic(name,created,about) values(?,?,?)", t, now(), text.line(about))
        if about: self.s.x("update topic set about=? where name=?", text.line(about), t)

    def op_role(self, me, a, q, pid):
        me = self.need(me, q); by = self.s.agent(me); n = a.get("agent") or me
        self.strong(q, "changing roles")
        if by and by["kind"] == "owned" and n != me: raise Refuse("an agent can only change its own roles")
        if not self.reachable(n): raise Refuse(f"no agent is called {n}")
        if a["do"] == "add": self.add_role(a["role"], n)
        else:
            self.s.x("delete from role where role=? and agent=?", a["role"], n)
            for d in self.s.q("select msg from delivery where agent=? and rcpt=? and state='stored'", n, "role:" + a["role"]): self.give_back(d["msg"], n, "gave up the role")
        self.changed(); return self.s.roles_of(n)

    def op_topic(self, me, a, q, pid):
        me = self.need(me, q); s = self.s; do, t = a["do"], a["topic"]
        if do in ("unfollow", "close"): self.strong(q, "ending mail from a topic")
        if do == "new": self.make_topic(t, a.get("about"))
        elif do in ("follow", "unfollow"):
            if not s.one("select 1 x from topic where name=?", t): raise Refuse(f"there is no topic {t}")
            self.follow(t, me) if do == "follow" else s.x("delete from sub where topic=? and agent=?", t, me)
        elif do in ("close", "open"):
            if not s.x("update topic set closed=? where name=?", int(do == "close"), t): raise Refuse(f"there is no topic {t}")
        self.changed(); return f"{t}: {do}"

    def limits(self, me, a, to_human=False, weak=0):
        """`weak`: what came without proof is counted apart, so it cannot use up the allowance of the agent it names."""
        s = self.s; by = s.agent(me)
        if me == self.human or not by: return 0
        n = s.one("select count(*) n from message where sender=? and auto=0 and coalesce(weak,0)=? and created>?" + " and dest" + ("=?" if to_human else "!=?"), me, int(bool(weak)), now() - 600, self.human)["n"]
        if n >= s.conf("sends_per_10min"): raise Refuse(f"limit reached: {n} messages in ten minutes. Put what is left into one message later")
        if to_human: return 0
        # The chain length: how many agents in a row were woken by agents, with no person in between.
        r = self.runners.get(me); hops = 0
        t = r and (r.turn or by["kind"] == "owned" and r.last)
        if t:
            ms = [s.message(i) for i in t["ids"]]
            hops = max([0 if m["sender"] in (self.human, "comms") else m["hops"] if self.is_answer(m["id"]) else m["hops"] + 1 for m in ms] or [0])
        if hops > s.conf("max_hops"): raise Refuse(f"this chain of agents is {hops} long without {self.human} taking part. Ask {self.human} instead: `{self.cli} ask {self.human} \"...\"`")
        return hops

    def op_send(self, me, a, q, pid):
        me = self.need(me, q); hops = self.limits(me, a, to_human=a["to"] == [self.human], weak=q.get("weak"))
        mode = a.get("mode") or "queue"
        if mode not in (*WAKES, "note"): raise Refuse("mode is note, queue, steer or now")
        if a.get("kind") not in (None, "info", "request"): raise Refuse("kind is info or request")
        t0 = now(); wait = num(a.get("wait")) or 0
        for k in ("after", "expire", "max_wait"): a[k] = num(a.get(k))
        refs = self.refs(a.get("files"))
        self.lock.acquire()
        try:
          m, dup = self.put(me, a["to"], a["body"], kind=a.get("kind") or "info", mode=mode, subject=a.get("subject"), after=float(a.get("after") or 0),
                          expire=a.get("expire"), max_wait=a.get("max_wait"), strict=a.get("strict") or 0, on_drop=a.get("drop") or 0, files=refs, hops=hops, weak=q.get("weak"), typed=q["t"] if isinstance(q.get("t"), (int, float)) and self.s.agent(me)["kind"] == "owned" else None)
          keep = dup and q.get("weak")      # the question may be that of the real agent
          if wait and not keep: self.expect(m["id"], 1)
        finally: self.lock.release()
        if wait:
            r = self.take_reply(m, me, wait, q, keep=keep)
            return {"id": m["id"], "duplicate": dup, "reply": r, "waited": round(now() - t0, 1), "status": self.status(m["id"])}
        if mode in ("steer", "now") and not a.get("after"):   # say what really happened, not what was asked for
            self.wait_for(lambda: not self.s.one("""select 1 x from delivery d left join agent a on a.name=d.agent where d.msg=? and d.state in('stored','sending')
                                                    and coalesce(a.state,'') not in('stopped','failed','gone')""", m["id"]), 20 if mode == "now" else 6)
        else: time.sleep(0.05)
        return {"id": m["id"], "duplicate": dup, "status": self.status(m["id"])}

    def answered(self, mid, agent): return bool(self.s.one("select 1 x from message where reply_to=? and sender=? and kind='reply'", mid, agent))
    def reachable(self, name): return bool(self.s.one("select 1 x from agent where name=? and state!='retired'", name))
    def is_open(self, mid):
        """Can an answer to this request still come from anybody it went to?"""
        return bool(self.s.one("select 1 x from open_req where msg=?", mid))

    def is_answer(self, mid):
        """Is this message the answer to a request? A reply to anything else counts like every other message for the limits."""
        r = self.s.message(mid); m = r and r["reply_to"] and self.s.message(r["reply_to"])
        return bool(m and r["kind"] == "reply" and m["kind"] == "request")

    def unanswered(self, me, since, turn=()):
        """Requests this agent sent to other agents since then that are still open. Questions to the person count too."""
        return [r["id"] for r in self.s.q(f"select id from message m where sender=? and kind='request' and coalesce(typed,created)>=? and {OWN} order by seq", me, since) if self.pending(r["id"], me, turn)]

    def asked_for(self, me, mid, t):
        """Questions still open that `me` asked in any turn that worked on request `mid`. A stop, a crash or a failed try starts another turn for the same request.
        A command that was still running when a turn was cut off can ask a moment later: until the next turn starts, that belongs to the turn that was cut off."""
        ids = {r["id"] for r in self.s.q(f"""select m.id from message m join turn t on t.agent=m.sender and coalesce(m.typed,m.created)>=t.started and (t.ended is null or coalesce(m.typed,m.created)<=t.ended
                                                or t.status!='ok' and coalesce(m.typed,m.created)<coalesce((select min(x.started) from turn x where x.agent=t.agent and x.id>t.id), 9e18))
                                            where m.sender=? and m.kind='request' and {OWN} and t.msgs like ?""", me, f'%"{mid}"%')}
        ids |= {i for x in self.s.q("select native from turn where agent=? and msgs like ? and native is not null", me, f'%"{mid}"%') for i in json.loads(x["native"])}
        return sorted(i for i in ids if self.pending(i, me, t["ids"]))

    def waits_for(self, me, m, t): return [i for i in self.asked_for(me, m["id"], t) if i not in self.causes(m) and not self.circle(i, m["id"])]

    def told(self, t):
        """Held requests that turn t was asked to answer with its final message: those that the text of its own mail named."""
        return {x for i in t["ids"] for x in t["told"].get(i, ())}

    def pending(self, mid, me, turn=()):
        """Is the answer to this request still to come, or here but not read yet by `me`? `turn`: mail of the turn that ends now, which was read.
        An agent that cannot start will not answer; `me` gets a notice about that, and that notice is waited for."""
        to_come = [o for o in self.s.q("select o.agent, o.rcpt, m.sender, a.state from open_req o join message m on m.id=o.msg left join agent a on a.name=o.agent where o.msg=?", mid) if o["state"] != "failed" and (o["agent"] or not self.dead_role(o["rcpt"], o["sender"]))]
        return bool(to_come) or any(x["msg"] not in turn for x in self.s.q("select d.msg from delivery d join message r on r.id=d.msg where (r.reply_to=? or r.id=?) and d.agent=? and d.state in('stored','sending','accepted','seen','held')", mid, mid, me))

    def causes(self, m):
        """Requests the sender of m still had to answer when it asked m, and what those were asked for in turn. Waiting for one of them would be a circle."""
        got, todo = set(), [m]
        while todo:
            c = todo.pop()
            for x in self.s.q("select o.msg from open_req o join message q on q.id=o.msg where o.agent=? and q.seq<?", c["sender"], c["seq"]):
                if x["msg"] not in got: got.add(x["msg"]); todo.append(self.s.message(x["msg"]))
        return got

    def circle(self, i, mid):
        """Is request i held, directly or through others, until request `mid` is answered? Then `mid` cannot wait for i."""
        got, todo = set(), [i]
        while todo:
            c = todo.pop(); got.add(c)
            for x in self.s.q("select waits from delivery where msg=? and waits is not null and state in('accepted','seen')", c): todo += [w for w in json.loads(x["waits"]) if w not in got]
            # The person and open windows do not say what they wait for. It may be whatever they asked since they got this request.
            todo += [x["id"] for x in self.s.q("""select q.id from open_req o join agent a on a.name=o.agent and a.kind!='owned' join message m on m.id=o.msg join message q on q.sender=o.agent and q.kind='request' and q.seq>m.seq
                                                  where o.msg=? and exists(select 1 from open_req y where y.msg=q.id)""", c) if x["id"] not in got]
        return mid in got

    def outbox(self, me, final, t):
        """Mail that an agent wrote into its final message, for agents whose sandbox blocks the command. It gets the same checks and limits
        as `comms send`. Returns the text without those blocks."""
        again = any((self.s.message(i) or {}).get("sender") == "comms" and "was not sent:" in self.s.message(i)["body"] for i in t["ids"])
        mail, rest, bad = text.outgoing(final); sent = 0
        for kind, to, mode, body in mail:
            try:      # a final message is never sent again by itself, so the same order in a later turn is a new one. The same question is not, while it is open
                self.put(me, to.split(","), body, kind="request" if kind == "ask" else "info", mode=mode or "queue", hops=self.limits(me, {}, to_human=to == self.human), since=0 if kind == "ask" else t["t0"]); sent += 1
            except Refuse as e: bad.append(f"Your message to {to} was not sent: {e}\nIts text: {body}")
        if bad:      # once per turn, and it wakes only once in a row, so a refusal cannot make a loop
            went = [*t["ids"], *(() if self.unanswered(me, t["t0"]) else self.told(t))] if rest else []      # what the rest of the text answers
            went = [m for m in map(self.s.message, went) if m and m["kind"] == "request" and not m["closed"] and not self.answered(m["id"], me) and not self.waits_for(me, m, t) and any(not d["t_ack"] or not self.runners[me].for_others(m["id"], t) for d in self.s.q("select t_ack from delivery where msg=? and agent=?", m["id"], me))]
            if went: bad.append(f"The rest of that final message was sent as your answer to {', '.join(m['id'] + ' from ' + m['sender'] for m in went)}. If it was not the answer yet, the later one does not go out by itself: "
                                f"send it with `{self.cli} reply {went[0]['id']} \"...\"`, or in a block `@@send {went[0]['sender']}` if your sandbox blocks the command.")
            x, _ = self.put("comms", [me], "\n\n".join(bad), kind="info", mode="note" if again else "queue", auto=1)
            if not again and not rest: t["refused"].append(x["id"])       # with an answer besides the mail, the request is answered
        return rest or (EMPTY[0] if sent else EMPTY[1] if final.strip() else "")

    def expect(self, mid, n):
        with self.lock:
            self.expecting[mid] = self.expecting.get(mid, 0) + n
            if self.expecting[mid] <= 0: del self.expecting[mid]

    def take_reply(self, m, me, timeout, q, keep=False):
        """Wait for the answer to request m. It counts as delivered only once the waiting command really received it, and never with `keep`."""
        s = self.s; run = self.runners.get(me); old = q.get("stale") == me; turn = run and not old and run.turn      # old: from before a restart of the hub, so no turn of now is waiting
        at = q["t"] if isinstance(q.get("t"), (int, float)) else now()
        if turn and run.a["kind"] == "owned" and turn["t0"] > at: turn = None      # it was typed in an earlier turn and came late
        t = turn["id"] if turn else run and not old and run.a["kind"] == "owned" and s.one("select max(id) i from turn where agent=? and started<=?", me, at)["i"]      # no turn: a job in the background, or the agent died just before
        here = lambda: s.q("select r.* from message r where r.reply_to=? and r.kind='reply' order by r.seq", m["id"])
        try: self.wait_for(lambda: not self.is_open(m["id"]) or q["gone"](), timeout); looks = self.all_looks(here())
        finally:
            with self.lock:      # everything at one moment, after the files were read: an answer may have been withdrawn meanwhile
                if not keep: self.expect(m["id"], -1)
                got = here(); bad = s.q(f"select coalesce(agent, rcpt) agent, state, coalesce(error, state) error from delivery where msg=? and state in{BAD}", m["id"])
                open_ = [x["agent"] or x["rcpt"] for x in s.q("select agent, rcpt from open_req where msg=?", m["id"])]
                gone = s.message(m["id"])["closed"]; there = {r["sender"] for r in got} | {b["agent"] for b in bad} | set(open_)
                bad += [{"agent": x["agent"] or x["rcpt"], "state": "closed", "error": gone or "marked as handled without an answer"} for x in s.q("select agent, rcpt from delivery where msg=?", m["id"]) if (x["agent"] or x["rcpt"]) not in there]
        for b in bad: b["error"] = text.line(b["error"])      # it can hold what the agent said last
        for r in got:
            look = looks.get(r["id"]) or (json.loads(r["refs"] or "[]"), []); r["refs"], r["since"] = json.dumps(look[0]), look[1]
            r["text"] = text.clean(r["body"]) if me == self.human else self.render(r, {"rcpt": me, "reminder": 0}, me, looks=look)
        def done(ok):       # what this command did not take with it is pushed like any other message
            # So is a reply to a command in the background whose turn is over, if an answer is held until the agent has read it.
            # And so is one to a command that outlived its turn: the turn was cut off, so nobody reads what the command prints. In a turn that still runs
            # the answer belongs to the turn, like all mail read in it, and comes back with the rest if that turn is cut off.
            with self.lock:
                live = turn and run.turn is turn
                late = run and not live and s.one("select 1 x from delivery where agent=? and state in('accepted','seen') and waits like ? union select 1 from turn where id=? and status in('stopped','cut off','error')", me, f'%"{m["id"]}"%', t)
                for r in got:
                    if not ok or late: self.unhold(r["id"], me)
                    elif s.x("update delivery set state=?, mode_used='returned to the waiting command', t_done=?, t_seen=? where msg=? and agent=? and state in('held','stored','waiting')", "seen" if live else "done", None if live else now(), now(), r["id"], me) and live:
                        turn["ids"].append(r["id"]); s.x("update turn set msgs=? where id=?", json.dumps(turn["ids"]), t)
            if me in self.runners: self.runners[me].poke()      # a held request may have waited for just this
        if not keep: q["received"] = done      # else it is only a copy, and the answer goes its usual way
        if not got and not bad: return None
        return {**(got[0] if got else {}), "replies": got, "missing": open_, **({"failed": bad} if bad else {})}

    def unhold(self, mid, me):
        human = self.s.agent(me)["kind"] == "human"
        if self.s.x("update delivery set state=? where msg=? and agent=? and state='held'", "waiting" if human else "stored", mid, me) and not human: self.runner(me).poke()
        self.changed()

    def stopped_by(self, d):
        """Who may let work on hold go on by writing to the agent: the person, and whoever stopped it."""
        e = self.s.one("select detail from event where agent=? and what='interrupt' and msg is null and ts<=? order by seq desc limit 1", d["agent"], d["assigned"] or 0)
        return list(dict.fromkeys([self.human, *([e["detail"]] if e else [])]))

    def status(self, mid):
        s = self.s; m = s.message(mid)
        if not m: raise Refuse(f"there is no message {mid}")
        for d in s.q("select agent from delivery where msg=? and state='accepted'", m["id"]):
            r = self.runners.get(d["agent"])
            if r and r.driver and not r.driver.reports_seen and r.driver.seen([m["id"]]): r.on("seen", ids=[m["id"]])
        out = {k: m[k] for k in ("id", "sender", "dest", "kind", "mode", "created", "answered_by", "closed", "not_before", "topic", "subject", "body", "thread", "reply_to")}
        out["deliveries"] = [{**{k: d[k] for k in ("rcpt", "agent", "state", "mode_used", "note", "attempts", "error", "reminder", "t_accepted", "t_seen", "t_done", "t_ack", "turn")},
                              "agent_state": (s.agent(d["agent"]) or {}).get("state") if d["agent"] else None, "why": self.why(m, d)} for d in s.q("select * from delivery where msg=?", m["id"])]
        return out

    def why(self, m, d):
        """Why a message is still waiting, in plain words."""
        if d["state"] != "stored": return None
        at = text.clock
        if m["not_before"] > now(): return f"not before {at(m['not_before'])}"
        if not d["agent"]:
            up = self.s.one("select count(*) n from role r join agent a on a.name=r.agent where r.role=? and a.state not in('retired','stopped','failed','gone') and a.name!=?", d["rcpt"][5:], m["sender"])["n"]
            return "every holder is busy; the first free one gets it" if up else "nobody with this role is running"
        a = self.s.agent(d["agent"]); r = self.runners.get(d["agent"])
        if a["state"] in ("stopped", "failed", "gone"): return f"{a['name']} is {a['state']}" + ("" if a["state"] == "gone" else f"; `comms start {a['name']}` lets it go on")
        if d["reminder"] == 4: return f"on hold after an interrupt; `comms start {a['name']}` or a new message from {' or '.join(self.stopped_by(d))} lets it go on"
        if m["mode"] == "note" and not d["reminder"]: return f"a note wakes nobody; it arrives with the next turn of {a['name']}"
        if r and r.rest_until > now(): return f"{a['name']} rests until {at(r.rest_until)}, because its plan limit is used up"
        if a["state"] == "busy": return f"{a['name']} is busy; " + ("it comes after this turn" if m["mode"] == "queue" else "it goes in at the next possible moment")
        if r and r.over_limit(): return f"{a['name']} was woken {self.s.conf('wakes_per_hour')} times by agents in the last hour; mail is held until that falls"
        return f"{a['name']} is {a['state']}; it is woken now"

    def op_status(self, me, a, q, pid):
        """Also what was sent and what came back, because this is how a careful agent checks that a message is real."""
        m = self.s.message(a["id"])
        if not m: raise Refuse(f"there is no message {a['id']}")
        refs, since = self.looks(m); out = self.status(m["id"])
        return {**out, "weak": m["weak"], "refs": refs, "since": since, "text": text.clean(m["body"]),
                "answers": self.s.q("select id, sender, weak, created from message where reply_to=? and kind='reply' and closed is null order by seq", m["id"])}

    def op_reply(self, me, a, q, pid):
        me = self.need(me, q); m = self.s.message(a["id"])
        if not m: raise Refuse(f"there is no message {a['id']}")
        if m["sender"] == me and not self.s.one("select 1 x from delivery where msg=? and agent=?", m["id"], me): raise Refuse("that is your own message")
        if me != self.human and not self.s.one("select 1 x from delivery where msg=? and (agent=? or instr(tried||',', ?)>0)", m["id"], me, f",{me},"): raise Refuse(f"{m['id']} was not sent to you")
        if m["sender"] == "comms": raise Refuse("that is a system notice; it needs no answer")
        if m["kind"] != "request" or self.answered(m["id"], me): self.limits(me, a, weak=q.get("weak"))       # the one real answer is always possible
        r = self.post_reply(me, m, a["body"], files=self.refs(a.get("files")), weak=q.get("weak")); return {"id": r["id"], "status": self.status(r["id"])}

    def op_close(self, me, a, q, pid):
        """Withdraw your own message, or as recipient mark one as handled without an answer."""
        me = self.need(me, q); self.strong(q, "closing a message"); m = self.s.message(a["id"]); a["why"] = text.line(a.get("why"))
        if not m: raise Refuse(f"there is no message {a['id']}")
        if me == m["sender"] or me == self.human and not self.s.one("select 1 x from delivery where msg=? and agent=?", m["id"], me):
            was = m["kind"] == "request" and not m["closed"] and self.is_open(m["id"])
            if m["kind"] == "reply": return self.take_back(m, a.get("why"), me)
            self.s.x("update message set closed=? where id=? and closed is null", a.get("why") or "withdrawn", m["id"])
            n = self.s.x("update delivery set state='withdrawn' where msg=? and state in('stored','waiting')", m["id"]); self.s.event("withdrawn", me, m["id"]); self.changed()
            if m["sender"] in self.runners: self.runners[m["sender"]].poke()
            if me != m["sender"] and was: self.tell_sender(m, f"{me} closed it without an answer" + (f": {a['why']}" if a.get("why") else ""))
            on = [d["agent"] for d in self.s.q("select agent from delivery where msg=? and state in('sending','accepted','seen')", m["id"])]
            return f"{m['id']} withdrawn" + (f"; {n} undelivered, which will not be delivered any more" if n else "") + (f"; {', '.join(on)} may already be working on it and was not told. To say so: {self.cli} send {','.join(on)} \"Stop work on {m['id']}.\" --steer" if on else "")
        if not self.s.x("update delivery set state='done', t_ack=?, t_done=coalesce(t_done,?), waits=null, note=null where msg=? and agent=?", now(), now(), m["id"], me): raise Refuse(f"{m['id']} was not sent to you")
        if m["kind"] == "request" and not self.answered(m["id"], me): self.tell_sender(m, f"{me} closed it without an answer" + (f": {a['why']}" if a.get("why") else ""))
        self.changed(); return f"{m['id']} marked as handled"

    def take_back(self, m, why, me):
        """An answer that its sender withdraws before it is read counts as never given. The turn that works on the request still answers it; otherwise the one who asked is told."""
        s = self.s; n = m["sender"]; r = self.runners.get(n); req = s.message(m["reply_to"]); more = ""
        with s.tx():
            if not s.x("update delivery set state='withdrawn' where msg=? and state in('stored','waiting','held')", m["id"]): raise Refuse(f"{m['id']} was read already" + (f"; send the right answer with `{self.cli} reply {req['id']} \"...\"`" if me == n else ""))
            s.x("update message set closed=?, kind='withdrawn reply' where id=?", why or "withdrawn", m["id"]); s.event("withdrawn", n, m["id"])
            if req["kind"] == "request" and not self.answered(req["id"], n):
                s.x("update message set answered_by=(select id from message where reply_to=? and kind='reply' order by seq limit 1) where id=?", req["id"], req["id"])
                live = r and r.turn and req["id"] in r.turn["ids"]; ok = live or n == self.human
                s.x("update delivery set t_ack=null, state=?, error=? where msg=? and agent=? and state='done'", "seen" if ok else "failed", None if ok else "it withdrew its answer" if me == n else f"{me} withdrew its answer", req["id"], n)
                if not ok: self.tell_sender(req, (f"{n} withdrew its answer" if me == n else f"{me} withdrew the answer of {n}") + (f": {why}" if why else ""))
                more = f"; {req['id']} needs an answer again" + (": the final message of this turn, or" if live and r.driver and r.driver.owned else ":") + f" `{self.cli} reply {req['id']} \"...\"`"
        self.changed(); return f"{m['id']} withdrawn before anybody read it{more}"

    def op_pass(self, me, a, q, pid):
        me = self.need(me, q); self.strong(q, "passing on mail"); m = self.s.message(a["id"])
        if not m or not self.s.one("select 1 x from delivery where msg=? and agent=? and rcpt like 'role:%'", m["id"], me): raise Refuse("that is not role mail of yours")
        with self.lock:
            d = self.s.one("select * from delivery where msg=? and agent=? and rcpt like 'role:%'", m["id"], me)
            if m["closed"] or self.answered(m["id"], me): raise Refuse(f"{m['id']} is finished already")
            if not self.others(m["id"], me): raise Refuse(f"no other holder of {d['rcpt']} is left for it; answer it, or say in your answer why you cannot do it")
            self.give_back(m["id"], me, a.get("why") or "passed on", untouched=True); self.assign()
        return f"{m['id']} goes to another holder of the role"

    def op_inbox(self, me, a, q, pid):
        """Reading your inbox counts as delivery: the same text is not pushed again afterwards. An agent the hub started reads during its turns;
        what a background job of it reads at another time still arrives the usual way, or no turn would ever answer it."""
        me = self.need(me, q); s = self.s
        if a.get("agent") and a["agent"] != me and me != self.human: raise Refuse("that is another agent's inbox")
        n = a.get("agent") or me
        if not self.s.agent(n): raise Refuse(f"no agent is called {n}")
        run = self.runners.get(n); top = run and run.driver and run.driver.pid; by = pid or q.get("pid"); job = bool(by and top and top not in who.ancestors(by)); at = q["t"] if isinstance(q.get("t"), (int, float)) else now()      # it left the processes of the agent, so its output may never be read
        with self.lock:
            own = n == me and not q.get("weak") and (s.agent(n)["kind"] != "owned" or bool(run and run.turn and run.turn["t0"] <= at) and not job)       # who only gives a name may look, but the mail still arrives the usual way
            # New mail first, then requests that still need an answer. Within each, the oldest first, so nothing is pushed out of sight.
            rows = s.q(f"""select m.*, d.state dstate, d.rcpt, d.reminder, d.waits, exists(select 1 from open_req o where o.msg=m.id and o.agent=d.agent) needs from delivery d join message m on m.id=d.msg
                       where d.agent=? and m.closed is null
                       {'order by m.seq desc' if a.get('all') else "and m.not_before<=? and (d.state in('stored','waiting') or needs) order by d.state not in('stored','waiting'), m.seq"}""", n, *([] if a.get("all") else [now()]))
            limit = int(a.get("limit") or 50); left = max(0, len(rows) - limit); rows = sorted(rows[:limit], key=lambda r: r["seq"])
            if own and not a.get("peek"):
                for r in rows:
                    if r["dstate"] in ("stored", "waiting"):
                        s.x("update delivery set state='seen', mode_used='read from the inbox', t_seen=? where msg=? and agent=? and state in('stored','waiting')", now(), r["id"], n)
                        if run and run.turn and run.driver and run.driver.owned: run.add_to_turn([r["id"]])
        self.changed(); turn = run and run.turn; live = {*turn["ids"], *self.told(turn)} if turn else set(); looks = self.all_looks(rows)
        return [{**{k: r[k] for k in ("id", "sender", "kind", "mode", "created", "dstate", "answered_by", "topic", "subject", "needs", "weak")}, "left": left, "new": r["dstate"] in ("stored", "waiting"), "again": job and n == me and r["dstate"] == "stored", "rendered": s.agent(n)["kind"] != "human",
                 "text": self.render(r, r, n, r["id"] in live, looks[r["id"]]) if s.agent(n)["kind"] != "human" else text.clean(r["body"]), "refs": looks[r["id"]][0], "since": looks[r["id"]][1]} for r in rows]

    def op_post(self, me, a, q, pid):
        """A board post. Followers get it as a note with their next turn. A name with @ in the text is a doorbell for that agent."""
        import re
        me = self.need(me, q); hops = self.limits(me, a, weak=q.get("weak")); t = a["topic"]
        if a.get("new"): self.make_topic(t)
        m, dup = self.put(me, ["topic:" + t], a["body"], kind="post", mode="queue" if a.get("wake") else "note", files=self.refs(a.get("files")), hops=hops, weak=q.get("weak"))
        rung, unknown = [], []; woken = len(self.s.q("select 1 from delivery where msg=?", m["id"]))
        if not dup:
            for n in sorted(set(re.findall(r"(?<![\w.])@([a-z][a-z0-9_-]{1,30})", a["body"]))):
                ag = self.s.agent(n)
                if ag and n != me and ag["state"] != "retired":
                    d = self.s.one("select * from delivery where msg=? and rcpt=?", m["id"], n); rung.append(n)
                    if not d: self.s.x("insert into delivery(msg,rcpt,agent,state) values(?,?,?,?)", m["id"], n, n, "waiting" if ag["kind"] == "human" else "stored")
                    self.s.x("update delivery set reminder=3 where msg=? and rcpt=?", m["id"], n)
                    if ag["kind"] != "human": self.runner(n).poke()
                elif not ag or ag["state"] == "retired": unknown.append(n)
        self.changed(); return {"id": m["id"], "seq": m["seq"], "rung": rung, "unknown": unknown, "followers": woken, "duplicate": dup}

    def op_board(self, me, a, q, pid):
        s = self.s; since = None if a.get("since") is None else int(a["since"]); n = min(int(a.get("limit") or 20), 100)
        w = "topic is not null" + (" and topic=?" if a.get("topic") else "")
        args = [a["topic"]] if a.get("topic") else []
        if a.get("topic") and not s.one("select 1 x from topic where name=?", a["topic"]): raise Refuse(f"there is no topic {a['topic']}")
        rows = s.q(f"select * from message where {w} and seq>? order by seq limit ?", *args, since, n) if since is not None else s.q(f"select * from message where {w} order by seq desc limit ?", *args, n)[::-1]
        more = s.one(f"select count(*) n from message where {w} and seq>?", *args, rows[-1]["seq"] if rows else since or 0)["n"]
        older = s.one(f"select count(*) n from message where {w} and seq<?", *args, rows[0]["seq"])["n"] if rows and since is None else 0
        return {"posts": [{**{k: r[k] for k in ("seq", "id", "topic", "sender", "created", "closed", "weak")}, "body": text.clean(r["body"]), "refs": json.loads(r["refs"] or "[]")} for r in rows], "more": more, "older": older,
                "topics": s.q("select t.name, t.closed, t.about, (select count(*) from message m where m.topic=t.name) posts, (select group_concat(agent) from sub where topic=t.name) followers from topic t order by name")}

    def op_agents(self, me, a, q, pid):
        s = self.s; out = []; ps = who.look(self.home)
        for r in s.q("select * from agent where kind!='human' and (state!='retired' or ?) order by created", int(bool(a.get("all")))):
            run = self.runners.get(r["name"]); t = run.turn if run else None
            out.append({**{k: r[k] for k in ("name", "tool", "kind", "state", "reason", "model", "effort", "access", "cwd", "session", "parent", "pid", "seen", "shared")}, "roles": s.roles_of(r["name"]),
                        "topics": [x["topic"] for x in s.q("select topic from sub where agent=?", r["name"])], "turn_s": round(now() - t["t0"], 1) if t else None,
                        "unread": s.one("select count(*) n from delivery where agent=? and state='stored'", r["name"])["n"],
                        "quiet_s": round(now() - run.last_active, 1) if t else None, "open": s.one("select count(*) n from open_req where agent=?", r["name"])["n"], "jobs": self.jobs(r["name"], ps)})
        return out

    def jobs(self, name, ps=0):
        """Programs that an agent left running in the background. None: nobody knows, because this is a window or the look at the processes failed."""
        a = self.s.agent(name); r = self.runners.get(name); dr = r and r.driver
        if a["kind"] != "owned" or a["shared"]: return None      # on Codex's shared daemon the commands of all agents run side by side
        if dr and dr.busy: return []
        ps = who.look(self.home) if ps == 0 else ps
        if not ps: return None
        t, marks = ps; pid = dr and dr.pid; kids = who.children(pid, t) if pid else []
        own = [p for p in kids if dr.helpers is not None and p not in dr.helpers]; away = [p for p in marks.get(name, ()) if p != pid and p not in kids]
        if any(p not in t for p in away): return None      # the two lists do not fit together: look again later
        ns = [n for p in own + away if not who.tool_of(n := t[p][2].lstrip("-")) and not n.startswith("node_repl")]
        return list(dict.fromkeys([n for n in ns if n not in who.SHELLS] or ns[:1]))

    def owes(self, name):
        """Requests this agent has read and not answered yet. For one that cannot go on by itself also those that wait for it."""
        off = self.s.agent(name)["state"] in ("stopped", "failed", "gone")
        return [r["msg"] for r in self.s.q("select o.msg from open_req o join message m on m.id=o.msg join delivery d on d.msg=o.msg and d.rcpt=o.rcpt where o.agent=? and (o.state in('accepted','seen','done') or ? and d.reminder!=4) order by m.seq", name, int(off))]

    def op_open(self, me, a, q, pid):
        return self.s.q("select m.id, m.sender, m.weak, m.dest, m.created, m.subject, m.body, group_concat(coalesce(o.agent, o.rcpt), ', ') waits_for from message m join open_req o on o.msg=m.id group by m.id order by m.seq")

    def may_control(self, me, name, q):
        self.strong(q, "controlling an agent")
        me_a, t = self.s.agent(me), self.s.agent(name)
        if not t or t["kind"] == "human" or t["state"] == "retired": raise Refuse(f"no agent is called {name}")
        if me == self.human: return t
        if t["kind"] == "external": raise Refuse(f"{name} is a session that {self.human} opened; only {self.human} controls it")
        if t["parent"] != me and not (me_a and me_a["kind"] == "external"): raise Refuse(f"{me} did not start {name}")
        return t

    def op_control(self, me, a, q, pid):
        me = self.need(me, q); n, do = a["name"], a["do"]; s = self.s
        if do == "leave" and n == self.human: raise Refuse("`comms leave` is typed inside the session that leaves; here use `comms retire NAME`")
        if do == "leave" and n == me and s.agent(n)["kind"] == "owned": raise Refuse(f"only a window that joined can leave; {self.human} ends an agent of the hub with `comms stop {n}` or `comms retire {n}`")
        if do == "leave" and n == me and s.agent(n)["kind"] == "external": self.strong(q, "leaving the team"); t = s.agent(n)
        else: t = self.may_control(me, n, q)
        r = self.runner(n)
        if do == "interrupt":
            if not r.driver or not r.driver.busy: return f"{n} is not in a turn"
            if r.turn: r.turn["drop"] = bool(a.get("drop")); r.turn["meant"] = "hold"
            s.event("interrupt", n, detail=me); cmds = r.commands(); t0 = now()
            r.driver.stop_by = None if me == self.human and a.get("drop") else "system"
            try: ok = r.driver.interrupt(s.conf("interrupt_wait"))
            except DriverError as e: raise Refuse(str(e))
            dt = now() - t0; r.end_commands(cmds); r.closed()
            return f"{n} stopped in {dt:.2f} s; " + ("the work is dropped" if a.get("drop") else f"the work is on hold until you write to it or run `comms start {n}`") if ok else f"{n} did not stop in time; `comms stop {n}` ends the process"
        if do == "start":
            held = s.x("update delivery set reminder=1 where agent=? and state='stored' and reminder=4", n); more = f" and continues {held} stopped message(s)" if held else ""
            if t["kind"] == "external":
                if t["state"] in ("stopped", "failed"): s.set_agent(n, state="listed", reason=None); r.fails = []; r.rest_until = 0
                elif not held: raise Refuse("a session you opened yourself is started in its own window")
                r.poke(); self.changed(); return f"{n} gets its mail again{more}"
            r.rest_until = 0
            s.set_agent(n, state="asleep" if t["state"] in ("stopped", "failed") else t["state"], reason=None); r.fails = []; r.poke()
            if t["state"] == "failed": s.x("update delivery set attempts=0 where agent=? and state='stored'", n)      # its tries were used up by the crashes
            r.start_wanted = True; r.poke(); self.changed(); return f"{n} is starting{more}"
        if do in ("stop", "retire", "leave"):
            s.set_agent(n, state="stopped" if do == "stop" else "retired", reason=f"by {me}")
            r.shut("stopped" if do == "stop" else "retired")
            with self.lock:
                self.settle(n, meant=1); r.turn = None
                s.x("update turn set ended=?, status='cut off' where agent=? and ended is null", now(), n)
                s.set_agent(n, state="stopped" if do == "stop" else "retired", pid=None)
                for d in s.q(f"select msg, rcpt, reminder from delivery where agent=? and state in('stored'{'' if do == 'stop' else ",'sending','accepted','seen'"})", n):
                    if do == "stop" and d["reminder"] == 4: continue      # on hold: it waits for `start`, as `interrupt` said
                    if d["rcpt"].startswith("role:"): self.give_back(d["msg"], n, do)
                    elif do != "stop": self.fail(d["msg"], n, f"{n} is retired")
                if do != "stop":
                    for x in ("role", "sub", "claim", "want"): s.x(f"delete from {x} where agent=?", n)
                    r.closing = True; r.poke(); self.runners.pop(n, None)
            s.event(do, n, detail=me); self.freed(); self.changed()
            note = "; its window goes on, but it gets no more mail until `comms start " + n + "`" if t["kind"] == "external" else ""
            return f"{n}: {'stopped; its mail is kept' + note if do == 'stop' else 'retired'}"
        raise Refuse(f"unknown action {do}")

    # ---------------------------------------------------------------- claims
    # A claim is an agreement between agents: it stops a second claim, not a write. It never ends by itself, because nobody could tell whether
    # the first agent is still at work. Another agent may take it over only when the hub sees that nothing of the holder is open any more.
    def things(self, what, sure=True):
        """What was typed, resolved, with its place. `sure`: refuse what cannot be looked up, because two names of one place would not be noticed."""
        out = {}; home = paths.spots(str(Path.home()))
        for k in what or []:
            if len(k) > 1000 or any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in k): raise Refuse("a claim is a path or a name without control characters")
            at = [k], [k]
            if not paths.named(k):
                if not k.startswith("/"): raise Refuse(f"{k} is neither a full path nor a name such as exp:abc")
                x = soon(lambda: (lambda p: (p, paths.spots(p)))(os.path.realpath(k)), None, 5)
                if not x and sure: raise Refuse(f"{k} cannot be looked up now, because the disk does not answer; nothing was done")
                k, at = x or (os.path.normpath(k), paths.spots(os.path.normpath(k), disk=False))
                if at[0][-1] in home[0] or at[1] and at[1][-1] in home[1]: raise Refuse(f"{k} is too large: a claim on a folder covers everything in it. Claim the files or the folder you work on")
            if not any(o[0][-1] == at[0][-1] for o in out.values()): out[k] = at
        if not out: raise Refuse("say what: a path, or a name such as exp:abc")
        return out

    def held(self):
        """All claims and where each one is on the disk. Without the lock, because a network drive that is gone may take long to say so."""
        rows = self.s.q("select * from claim order by created, key"); return rows, {r["key"]: spots(r["key"]) for r in rows}

    def finished(self, name, ps=0):
        """Is it certain that this agent works on nothing now? Never for a person or a window: a lost connection looks like a closed window."""
        a = self.s.agent(name); r = self.runners.get(name); off = a["state"] in ("stopped", "failed")
        if a["kind"] != "owned": return False
        if r and (r.ending or r.driver and (off or r.driver.busy)) or not off and a["state"] not in ("idle", "asleep"): return False
        if not off and self.s.one("select 1 x from delivery d join message m on m.id=d.msg where d.agent=? and d.state in('stored','sending','accepted','seen') and (m.mode!='note' or m.kind='request' or d.reminder)", name): return False
        return self.jobs(name, ps) == []

    def op_claim(self, me, a, q, pid):
        me = self.need(me, q); s = self.s; weak = int(bool(q.get("weak"))); why = text.line(a.get("why")); new = self.things(a.get("what")); want = json.dumps(sorted(new))
        if a.get("take"): self.strong(q, "taking over a claim")
        while True:
            rows, at = self.held(); new = {k: spots(k) for k in new}      # both looked at now, so a folder made meanwhile is seen in both
            if any(not x[1] for x in new.values()): raise Refuse("nothing was claimed: the disk does not answer now. Try again later")
            for r in rows:
                if r["agent"] != me and not paths.named(r["key"]) and not at[r["key"]][1] and any(not paths.named(k) for k in new) and me != self.human:
                    raise Refuse(f"nothing was claimed: the disk with {r['key']}, held by {r['agent']}, does not answer, so nobody can tell whether it is the same place. Try again later; {self.human} can release that claim")
            with self.lock:
                if rows != s.q("select * from claim order by created, key"): continue
                if not self.reachable(me): raise Refuse(f"{me} is retired")      # it may have happened while the disk was read
                hit = [r for r in rows if r["agent"] != me and any(paths.touch(at[r["key"]], x) for x in new.values())]
                ps = who.look(self.home) if hit else None; done = {n: self.finished(n, ps) for n in {r["agent"] for r in hit}}; idle = all(done.values())
                if hit and not (a.get("take") and (me == self.human or idle)):
                    if a.get("tell"): s.x("insert or replace into want values(?,?,?)", me, want, int(idle or weak))
                    names = sorted(done); busy = [n for n in names if not done[n]]
                    raise Refuse("\n".join(["nothing was claimed:", *[f"  {r['key']} is held by {text.by({'sender': r['agent'], 'weak': r['weak']})}, {s.agent(r['agent'])['state']}, since {text.clock(r['created'])}{': ' + r['why'] if r['why'] else ''}" for r in hit],
                        "With --take you get it all the same, and the holder is told." if me == self.human else
                        f"Do something else, or ask: {self.cli} ask {','.join(busy)} \"...\"" + (f". Only {self.human} can take over what may still be worked on." if a.get("take") else "") if busy else
                        f"{', '.join(names)} has nothing open any more. If that part is finished, " + (f"ask {self.human} to release it, because this sandbox cannot take it over" if weak else "take it over by adding --take"),
                        "You get a message when it is free." if a.get("tell") else "With --tell you get a message when it is free."]))
                own = {at[r["key"]][0][-1]: r for r in rows if r["agent"] == me}; fresh = [k for k, x in new.items() if x[0][-1] not in own]
                if len(own) + len(fresh) > 200: raise Refuse(f"{me} would hold more than 200 claims; claim the folder instead, or release some")
                with s.tx():
                    for r in hit: s.x("delete from claim where key=?", r["key"]); s.event("claim taken", r["agent"], detail=f"{r['key']} by {me}")
                    for k, x in new.items():
                        if k in fresh: s.x("insert into claim values(?,?,?,?,?)", k, me, weak, why, now()); s.event("claimed", me, detail=k)
                        else: s.x("update claim set why=coalesce(?,why), weak=? where key=? and weak>=?", why, weak, own[x[0][-1]]["key"], weak)      # an unproven caller changes nothing about a proven claim
                    s.x("delete from want where agent=? and keys=?", me, want)
                    for n in done:
                        self.put("comms", [n], f"{me} took over your claim on {', '.join(r['key'] for r in hit if r['agent'] == n)}. Do not go on with it unless you can claim it again.", mode="note" if done[n] else "steer", auto=1)
            if hit: self.freed()      # a folder that was taken over for one file in it may set others free
            self.changed(); return {"claimed": list(new), "taken": {r["key"]: r["agent"] for r in hit}}

    def op_release(self, me, a, q, pid):
        me = self.need(me, q); s = self.s; new = self.things(a.get("what"), sure=False) if not a.get("all") else {}
        while True:
            rows, at = self.held()
            with self.lock:
                if rows != s.q("select * from claim order by created, key"): continue
                if a.get("all"):
                    go = [r for r in rows if r["agent"] == me and (r["weak"] or not q.get("weak"))]
                    if not go and any(r["agent"] == me for r in rows): self.strong(q, "releasing these claims")
                else:
                    go = []
                    for k, x in new.items():
                        r = next((r for w in (0, 1) for r in rows if x[w] and at[r["key"]][w] and at[r["key"]][w][-1] == x[w][-1]), None)      # by its name first: two hard links are two claims
                        if not r: raise Refuse(f"nobody holds {k}" + (f"; it is part of {o['key']}, held by {o['agent']}" if (o := next((o for o in rows if at[o["key"]][0][-1] in x[0]), None)) else ""))
                        if r["agent"] != me and me != self.human: raise Refuse(f"{r['key']} is held by {r['agent']}, not by you")
                        if q.get("weak") and not r["weak"]: self.strong(q, "releasing this claim")
                        go.append(r)
                with s.tx():
                    for r in go: s.x("delete from claim where key=?", r["key"]); s.event("released", r["agent"], detail=r["key"] + (f" by {me}" if me != r["agent"] else ""))
            self.freed(); self.changed(); return [r["key"] for r in go]

    def op_claims(self, me, a, q, pid):
        rows = self.held()[0]; ps = who.look(self.home); done = {n: self.finished(n, ps) for n in {r["agent"] for r in rows}}
        return [{**r, "state": self.s.agent(r["agent"])["state"], "finished": done[r["agent"]]} for r in rows]

    def freed(self):
        """Tell those who asked for it that what they wanted is free now. Before that, once, that its holder has finished without giving it back."""
        s = self.s; told = lambda w, more, sql: s.x(sql, w["agent"], w["keys"]) and self.put("comms", [w["agent"]], ", ".join(json.loads(w["keys"])) + more, mode="queue", auto=1)
        while wants := s.q("select * from want"):
            rows, at = self.held(); xs = {w["keys"]: [spots(k) for k in json.loads(w["keys"])] for w in wants}
            with self.lock:
                if rows != s.q("select * from claim order by created, key"): continue
                ps = 0
                for w in wants:
                    if any(not x[1] for x in xs[w["keys"]]) or any(not at[r["key"]][1] and not all(paths.named(k) for k in json.loads(w["keys"])) for r in rows if r["agent"] != w["agent"]): continue      # a disk does not answer: look again later
                    by = [r for r in rows if any(paths.touch(at[r["key"]], x) for x in xs[w["keys"]])]; others = sorted({r["agent"] for r in by if r["agent"] != w["agent"]})
                    if others:
                        if w["told"]: continue
                        ps = ps or who.look(self.home)
                        if all(self.finished(n, ps) for n in others):
                            with s.tx(): told(w, f" is still held by {', '.join(others)}, who has nothing open any more. If that part is finished, take it over: `{self.cli} claim --take PATH`. If not, you hear from me when it is released.", "update want set told=1 where agent=? and keys=? and told=0")
                    elif all(any(at[r["key"]][0][-1] in x[0] for r in by) for x in xs[w["keys"]]): s.x("delete from want where agent=? and keys=?", w["agent"], w["keys"])      # it holds all of it by now
                    else:
                        with s.tx(): told(w, " is free now, as you wanted to know. Claim it before you use it, because others may want it too.", "delete from want where agent=? and keys=?")
            return

    def op_log(self, me, a, q, pid):
        w, v = ["1=1"], []
        if a.get("agent") and not self.s.agent(a["agent"]): raise Refuse(f"no agent is called {a['agent']}")
        if a.get("agent"): w.append("agent=?"); v.append(a["agent"])
        if a.get("msg"):
            m = self.s.message(a["msg"]); w.append("msg=?"); v.append(m["id"] if m else a["msg"])
        if a.get("since"): w.append("seq>?"); v.append(int(a["since"]))
        return self.s.q(f"select * from event where {' and '.join(w)} order by seq desc limit ?", *v, int(a.get("limit") or 40))[::-1]

    def op_turns(self, me, a, q, pid):
        if not self.s.agent(a["name"]): raise Refuse(f"no agent is called {a['name']}")
        return self.s.q("select * from turn where agent=? order by id desc limit ?", a["name"], int(a.get("limit") or 5))[::-1]

    def op_wait(self, me, a, q, pid):
        """Wait inside the hub until agents are idle, or a message reached a state. Costs no model tokens."""
        s = self.s
        if a.get("reply"):
            me = self.need(me, q); m = s.message(a["reply"])
            if not m or m["sender"] != me: raise Refuse("you can wait for the answer to your own request")
            if m["kind"] != "request": raise Refuse(f"{m['id']} was not a request, so no answer will come")
            if not q.get("weak"): self.expect(m["id"], 1)
            return {"reply": self.take_reply(m, me, num(a.get("timeout")) or 60, q, keep=q.get("weak"))}
        names = a.get("idle") or []
        for n in names:
            if not s.agent(n): raise Refuse(f"no agent is called {n}")
        def test():
            return all(s.agent(n)["state"] in ("idle", "asleep", "stopped", "failed", "listed", "gone", "retired") and not (s.agent(n)["state"] in ("idle", "asleep", "listed") and self.owes(n)) and not
                       s.one("select 1 x from delivery d join message m on m.id=d.msg where d.agent=? and d.state in('stored','sending') and d.reminder!=4 and m.mode!='note' and m.not_before<=? and ?", n, now(),
                             int(s.agent(n)["state"] in ("idle", "asleep", "listed"))) for n in names)
        end = now() + (num(a.get("timeout")) or 60)
        while True:
            ok = self.wait_for(lambda: test() or q["gone"](), end - now()); ps = who.look(self.home); jobs = {n: self.jobs(n, ps) for n in names}
            with self.lock: r = {"idle": test(), "states": {n: s.agent(n)["state"] for n in names}, "owes": {n: self.owes(n) for n in names}, "jobs": jobs}      # at one moment, because a turn may have begun while the processes were listed
            if r["idle"] or not ok or q["gone"]() or now() >= end: return {**r, "stuck": [n for n in names if r["owes"][n] and r["states"][n] in ("stopped", "failed", "gone")]}

    def op_config(self, me, a, q, pid):
        from .store import DEFAULTS
        if a.get("key"):
            me = self.need(me, q); self.strong(q, "changing a setting")
            if me != self.human and self.s.agent(me)["kind"] == "owned": raise Refuse("an agent the hub started cannot change settings")
            if a["key"] == "human": raise Refuse("the person's name is fixed when a home is made")
            if a["key"] == "trust_as": raise Refuse("trust_as can only be set when a test home is created")
            try: self.s.set_conf(a["key"], a["value"])
            except KeyError: raise Refuse(f"unknown setting {a['key']}")
            except ValueError: raise Refuse(f"{a['value']} does not fit: give a number from 0 up, for example 100000")
            self.human = self.s.conf("human"); self.s.event("config", me, detail=f"{a['key']}={a['value']}")
        return {k: self.s.conf(k) for k in DEFAULTS}

    def op_discover(self, me, a, q, pid):
        from .discover import discover
        reg = {(r["tool"], r["session"]): r["name"] for r in self.s.q("select tool, session, name from agent where state!='retired'")}
        return [{**d, "registered": reg.get((d["tool"], d["session"]))} for d in discover()]


def person():
    """What to call the person of a new team: the first name of the account, such as ada for Ada Lovelace."""
    import pwd, re
    try: u = pwd.getpwuid(os.getuid()); names = [*u.pw_gecos.split(",")[0].split()[:1], u.pw_name]
    except (KeyError, OSError): names = []
    ok = lambda n: re.fullmatch(r"[a-z][a-z0-9_-]{1,30}", n) and n not in ("all", "comms", "me", "self", "role", "topic", "root")
    return next((n.lower() for n in names if ok(n.lower())), "human")


def main(home):
    h = paths.make_private(home); hub = Hub(h)
    if not hub.s.agent(hub.human):
        hub.s.x("insert into agent(name,tool,kind,state,created,nonce) values(?,'person','human','here',?,'')", hub.human, now())
    hub.serve()


if __name__ == "__main__":
    main(paths.home(sys.argv[1] if len(sys.argv) > 1 else None))
