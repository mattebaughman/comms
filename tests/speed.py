"""How much time the system itself adds, with stub agents that answer at once. Free, about 30 s."""
import statistics as st, time
from harness import Team
t = Team(merge_quiet=1.0, merge_max=5.0, dup_window=0, wakes_per_hour=100000, sends_per_10min=100000)      # the real waiting times
def show(what, xs): xs = sorted(xs); print(f"{what:<62} median {st.median(xs):.2f} s, slowest {xs[-1]:.2f} s, n={len(xs)}")
try:
    t.spawn("aa", "bb"); t.mj("ask", "aa", "SAY x", "--wait", 10); t.mj("ask", "bb", "SAY x", "--wait", 10); a, b, d, e = [], [], [], []
    for i in range(12): t0 = time.time(); t.mj("ask", "aa", f"SAY {i}", "--wait", 10); a.append(time.time() - t0)
    for i in range(8): t0 = time.time(); t.run("ask", "aa", f"SAY {i}", "--wait", 10, as_="bb", json_=True); b.append(time.time() - t0)
    for i in range(8):
        t.m("send", "aa", "SLEEP 3"); time.sleep(0.3); m = t.mj("ask", "aa", f"SAY now{i}", "--now", "--drop", "--wait", 10)["id"]; x = t.state(m); r = t.q("select created from message where id=?", m)[0]["created"]; d.append(x["t_seen"] - r)
    for i in range(12): t0 = time.time(); t.m("agents"); e.append(time.time() - t0)
    show("one command (starting Python, asking the hub)", e); show("question from the person to an idle agent, until the answer", a)
    show("question from an agent (waits 1 s so that mail can be merged)", b); show("right now: from sending until seen, with the old turn stopped", d)
finally: t.close()
