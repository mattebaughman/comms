"""The durable store. Only the hub writes to it. Everything here is plain SQLite."""
import json, os, secrets, sqlite3, threading, time
from pathlib import Path

SCHEMA = """
create table if not exists agent(
  name text primary key, tool text, kind text, session text, cwd text, model text, effort text,
  access text, shared int default 0, can_spawn int default 0, parent text, about text,
  state text default 'asleep', reason text, pid int, pstart text, created real, seen real, nonce text, extra text default '{}');
create table if not exists role(role text, agent text, primary key(role, agent));
create table if not exists sub(topic text, agent text, primary key(topic, agent));
create table if not exists topic(name text primary key, created real, closed int default 0, about text);
create table if not exists message(
  seq integer primary key autoincrement, id text unique, thread text, reply_to text, sender text, dest text,
  kind text, mode text, topic text, auto int default 0, hops int default 0, created real, not_before real,
  expires real, max_wait real, strict int default 0, on_drop int default 0, subject text, body text, refs text,
  answered_by text, closed text);
create table if not exists delivery(
  msg text, rcpt text, agent text, state text default 'stored', mode_used text, note text, attempts int default 0,
  turn int, reminder int default 0, tried text default '', assigned real,
  t_accepted real, t_seen real, t_done real, t_ack real, error text, primary key(msg, rcpt));
create index if not exists d_agent on delivery(agent, state);
create index if not exists m_reply on message(reply_to);
create index if not exists m_sender on message(sender, created);
begin immediate;
drop view if exists open_req;
create view open_req as select d.msg, d.rcpt, d.agent, d.state, d.t_done from delivery d join message m on m.id=d.msg
  where m.kind='request' and m.closed is null and d.state not in('failed','expired','dropped','withdrawn') and not (d.state='done' and d.t_ack is not null)
  and not exists(select 1 from message r where r.reply_to=m.id and r.kind='reply' and r.sender=d.agent)
  and not exists(select 1 from agent a where a.name=m.sender and a.state='retired');
commit;
create table if not exists turn(
  id integer primary key autoincrement, agent text, started real, ended real, status text, text text, msgs text, native text);
create table if not exists event(seq integer primary key autoincrement, ts real, agent text, msg text, what text, detail text);
create index if not exists e_agent on event(agent, what, ts);
create table if not exists config(key text primary key, value text);
create table if not exists claim(key text primary key, agent text, weak int, why text, created real);
create table if not exists want(agent text, keys text, told int default 0, primary key(agent, keys));
"""

# Starting limits. The reasons are in docs/BACKGROUND.md. Change with `comms config KEY VALUE`.
DEFAULTS = {
    "human": "human",           # the name of the person's own mailbox. Fixed when the team is made (hub.py, person)
    "merge_quiet": 1.0,         # s without new mail before an idle agent is woken
    "merge_max": 5.0,           # s an idle agent may be left waiting while mail keeps arriving
    "max_wait": 900.0,          # s a queued message may wait on a busy agent before it joins the running turn
    "expire": 7 * 86400.0,      # s until an undelivered message is given up
    "max_attempts": 3,          # tries before a message is a dead letter
    "wakes_per_hour": 40,       # turns other agents may start in one agent per hour
    "sends_per_10min": 40,      # messages one agent may send in ten minutes
    "max_agents": 20,           # agents in the team before only the person may start another
    "nows_per_hour": 6,         # interrupts one agent may cause in one other agent per hour
    "max_hops": 8,              # agent-to-agent chain length before a person has to take part
    "dup_window": 60.0,         # s in which the same text to the same address counts as one message
    "inline_chars": 4000,       # longer text goes to a file and the message carries the path and hash
    "idle_close": 1800.0,       # s an owned agent may sit idle before its process is closed (it resumes on new mail)
    "role_lease": 1800.0,       # s an outside agent may sit on role work without a reply before it is offered again
    "limit_rest": 900.0,        # s an agent rests after its tool reported that the plan limit is used up
    "interrupt_wait": 10.0,     # s to wait for a turn to stop before the process is restarted
    "trust_as": 0,              # 1 only in test homes: accept any --as name
}


def now() -> float:
    return time.time()


class Store:
    def __init__(self, home: Path):
        self.home = home
        home.mkdir(parents=True, exist_ok=True)
        (home / "bodies").mkdir(exist_ok=True)
        path = home / "comms.db"
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        os.chmod(path, 0o600)
        self.db.execute("pragma synchronous=full")
        for i in range(100):      # another process may create the same store right now, and SQLite does not always wait by itself
            try: self.setup(); break
            except sqlite3.OperationalError as e:
                if self.db.in_transaction: self.db.execute("rollback")
                if i == 99 or not any(x in str(e) for x in ("locked", "duplicate column")): raise
                time.sleep(0.1)

    def setup(self):
        self.db.execute("pragma journal_mode=wal")
        self.db.executescript(SCHEMA)
        has = lambda table: [r["name"] for r in self.db.execute(f"pragma table_info({table})")]
        if "waits" not in has("delivery"): self.db.execute("alter table delivery add column waits text")      # requests to others that must be answered first
        if "weak" not in has("message"): self.db.execute("alter table message add column weak int default 0")   # the sender only gave its name: the command came from a sandbox
        if "typed" not in has("message"): self.db.execute("alter table message add column typed real")       # when an agent began the command that sent it; it may reach the hub only in the next turn
        if "told" not in has("want"): self.db.execute("alter table want add column told int default 0")
        if "cmds" not in has("agent"): self.db.execute("alter table agent add column cmds text")          # shell commands of the running turn: {pid: start time}

    def q(self, sql, *a):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, a).fetchall()]

    def one(self, sql, *a):
        r = self.q(sql, *a)
        return r[0] if r else None

    def x(self, sql, *a) -> int:
        with self.lock:
            return self.db.execute(sql, a).rowcount

    def tx(self):
        return _Tx(self)

    # --- settings
    def conf(self, key):
        r = self.one("select value from config where key=?", key)
        d = DEFAULTS[key]
        if r is None:
            return d
        return type(d)(float(r["value"])) if isinstance(d, (int, float)) else r["value"]

    def set_conf(self, key, value):
        if key not in DEFAULTS:
            raise KeyError(key)
        if isinstance(DEFAULTS[key], (int, float)):
            value = float(value)
            if not 0 <= value < 1e10: raise ValueError(value)
        self.x("insert or replace into config values(?,?)", key, str(value))

    # --- log
    def event(self, what, agent=None, msg=None, detail=""):
        if not isinstance(detail, str):
            detail = json.dumps(detail)
        self.x("insert into event(ts,agent,msg,what,detail) values(?,?,?,?,?)", now(), agent, msg, what, detail[:2000])

    # --- messages
    def add_message(self, **m) -> dict:
        with self.tx():
            m.setdefault("created", now())
            cols = ",".join(m)
            cur = self.db.execute(f"insert into message({cols}) values({','.join('?' * len(m))})", tuple(m.values()))
            seq = cur.lastrowid
            mid = f"m{seq}-{secrets.token_hex(2)}"
            self.db.execute("update message set id=?, thread=coalesce(thread,?) where seq=?", (mid, mid, seq))
        return self.message(mid)

    def message(self, mid) -> dict | None:
        r = self.one("select * from message where id=?", mid)
        if not r and mid and mid.startswith("m") and mid[1:].isdigit():  # the short form m42 is accepted when typed
            r = self.one("select * from message where seq=?", int(mid[1:]))
        return r

    def agent(self, name) -> dict | None:
        return self.one("select * from agent where name=?", name)

    def set_agent(self, name, **kw):
        self.x(f"update agent set {','.join(k + '=?' for k in kw)} where name=?", *kw.values(), name)

    def roles_of(self, name):
        return [r["role"] for r in self.q("select role from role where agent=? order by role", name)]


class _Tx:
    """`with store.tx():` groups writes; a crash in between leaves nothing half done."""
    def __init__(self, s): self.s = s
    def __enter__(self):
        self.s.lock.acquire()
        try:
            self.nested = self.s.db.in_transaction
            if not self.nested:
                self.s.db.execute("begin immediate")
        except BaseException: self.s.lock.release(); raise      # the store is held by another program: __exit__ will not run
        return self.s
    def __exit__(self, et, ev, tb):
        try:
            if not self.nested:
                self.s.db.execute("rollback" if et else "commit")
        finally:
            self.s.lock.release()
