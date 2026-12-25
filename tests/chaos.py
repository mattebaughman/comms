"""Kill the hub at random moments while agents and commands send mail, and check that nothing is lost. Free (stub agents), about 50 s.
usage: chaos.py [SEED ...]     one team per seed, at the same time"""
import json, os, random, signal, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from harness import Team


def run(seed):
    t = Team(dup_window=0, wakes_per_hour=100000, sends_per_10min=100000, max_attempts=50); rnd = random.Random(seed); L = threading.Lock(); sent, lost_cmd, kills = [], 0, 0; T0 = time.time(); stop = T0 + 28
    try:
        names = ["aa", "bb", "cc"]; t.spawn(*names); t.until(lambda: all(a["state"] == "idle" for a in t.mj("agents") if a["name"] in names))
        def lane(k):
            nonlocal lost_cmd
            r = random.Random(seed * 100 + k); n = 0
            while time.time() < stop:
                n += 1; to = r.choice(names); w = f"w{seed}-{k}-{n}"; mode = r.choice(["--steer", None, None, "--now" if k == 0 else None])
                try: i = t.mj("ask", to, f"SLEEP {r.uniform(0, 0.5):.2f}\nSAY {w}", *([mode] if mode else []), timeout=30)["id"]
                except Exception as e:      # the hub died before it said yes: the sender knows that it must look or send again
                    with L: lost_cmd += 1
                    continue
                with L: sent.append((i, to, w))
                time.sleep(r.uniform(0, 0.5))
        ts = [threading.Thread(target=lane, args=(k,)) for k in range(4)]; [x.start() for x in ts]
        while time.time() < stop - 2:
            time.sleep(rnd.uniform(0.6, 3.0))
            try: os.kill(t.hub_pid(), signal.SIGKILL); kills += 1
            except (OSError, ValueError): pass
        [x.join() for x in ts]; t.m("agents")
        def settled(): return not t.q("select 1 from delivery d join message m on m.id=d.msg where m.kind='request' and d.state in('stored','sending','accepted','seen')")
        end = time.time() + 40
        while time.time() < end and not settled(): time.sleep(0.2)
        bad = []; twice = 0; silent = 0; again = 0
        for i, to, w in sent:
            d = t.state(i); ans = [r["body"] for r in t.q("select body from message where reply_to=? and kind='reply'", i)]
            seen = t.times_seen(to, i); outs = sum(w in x["text"].split() for x in t.inputs(to) if x["kind"] == "output")
            if d["state"] != "done" or len(ans) != 1 or w not in ans[0]: bad.append((i, to, w, d["state"], d["note"], d["error"], ans[:2], seen))
            twice += outs > 1; again += seen > 1
            if seen > 1 and not any(f"[comms {i} " in x["text"] and ("REMINDER" in x["text"].split(f"[comms {i} ")[1][:400] or "seen this before" in x["text"].split(f"[comms {i} ")[1][:400]) for x in t.inputs(to)): silent += 1
        alive = [p for p in subprocess.run(["/bin/ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout.splitlines() if str(t.home) in p]
        hubs = [p for p in alive if "comms.hub" in p]; ok = not bad and not silent and len(sent) > 60 and kills > 5 and len(hubs) == 1 and not t.bugs()
        s = f"{'pass' if ok else 'FAIL'} seed {seed}: {kills} hub kills, {len(sent)} questions accepted, {len(bad)} without their one right answer, {again} delivered again after a kill ({silent} of them without a warning), {twice} finished twice, {lost_cmd} commands told that the hub was gone, {len(hubs)} hub(s) at the end, {len(t.bugs())} internal errors, {time.time() - T0:.0f} s"
        if not ok:
            print(s, "".join(f"\n   {b}" for b in bad[:4]), "".join("\n" + b["detail"][-900:] for b in t.bugs()[:3]), "\n", t.m("agents", ok=False), t.m("log", "--limit", 45, ok=False)[:6000], flush=True)
            t.home.joinpath("hub.log").exists() and print("hub.log:", t.home.joinpath("hub.log").read_text()[-2500:])
        return ok, s
    finally: t.close()


if __name__ == "__main__":
    seeds = [int(x) for x in sys.argv[1:]] or [1, 2, 3]
    with ThreadPoolExecutor(3) as ex: res = list(ex.map(run, seeds))
    print("\n".join(s for _, s in res)); sys.exit(not all(o for o, _ in res))
