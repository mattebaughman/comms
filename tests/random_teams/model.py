"""A scripted 'model' that follows the notes in the text it gets and remembers everything. Used by the smart stub agent and by the simulated windows.
A request body is `TOKEN do the plan` and the plan lies in HOME/plans/TOKEN.json: a list of steps."""
import json, os, re, shlex, subprocess, threading, time
CLI = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), "bin", "comms")
BLOCK = re.compile(r"(?ms)^\[comms (m\d+-\w+) \| (.*?)\]\n(.*?)^\[end comms \1\]")
NOTE = re.compile(r"\[comms note: your answer to (.*?) was held")


class Model:
    def __init__(self, name, home, mem, pre=(), act=lambda t: None, cancelled=lambda: False, window=False):
        self.n, self.home, self.f, self.pre, self.act, self.cancelled, self.window = name, home, mem, list(pre), act, cancelled, window
        self.d = {"req": {}, "tok": {}, "got": {}, "dead": {}, "seen": {}, "bg": {}, "log": []}
        if os.path.exists(mem): self.d = json.load(open(mem))
        self.turn = []; self.wrap = []

    def save(self):
        t = self.f + ".t"
        with open(t, "w") as f: json.dump(self.d, f)
        os.replace(t, self.f)

    def log(self, *a): self.d["log"].append([round(time.time(), 2), *a]); self.save()

    # ---- reading
    def read(self, text, via):
        for mid, head, body in BLOCK.findall(text):
            old = "R" if re.search(r"(?m)^(REMINDER from|You may have seen this before)", body) else ""
            self.d["seen"].setdefault(mid, []).append(via + old); parts = head.split(" | ")
            lines = [l[2:] for l in body.split("\n") if l.startswith("  ")]; txt = "\n".join(lines)
            kind = next((k for k in ("request, needs an answer", "message, no reply needed", "board post") if k in parts), None); rep = next((p[9:] for p in parts if p.startswith("reply to ")), None)
            if via == "bg" and not self.window and mid not in self.d["req"] and "will also come to you the usual way" in text: self.d["seen"][mid].pop(); continue      # told that it comes again: not now
            if kind == "request, needs an answer":
                w = txt.split()[0]; self.d["req"].setdefault(mid, {"tok": w, "step": 0, "by": None, **({"bg": 1} if via == "bg" else {})}); mid in self.turn or self.turn.append(mid)
                if self.d["req"][mid]["by"] == "passed" or old and self.d["req"][mid]["by"]: self.d["req"][mid]["by"] = None      # it came back
                if re.search(r"(?m)^REMINDER from the comms system: you worked", body): self.d["req"][mid]["told"] = 1
                elif old: q = self.d["req"][mid]; q["sent"] = [x for x in q.get("sent", []) if x in self.d["got"] or x in self.d["dead"]]      # it cannot know whether the mail in its last message went out
            elif parts[0].startswith("from comms "):
                for w in re.findall(r"About m\d+-\w+ \(\"(w\w+) ", txt): self.d["dead"][w] = txt[:200]
                if "was not sent:" in txt:
                    for w in re.findall(r"(?m)^(?:Its text: )?(w\w+) do", txt): self.d["dead"][w] = txt[:200]
            elif rep:
                for w in re.findall(r"final:(w\w+)", txt): self.d["got"][w] = mid
                k = self.d["tok"].get(rep)
                if k and k not in self.d["got"]: self.d["got"][k] = mid + "?" + txt[:80]       # an answer without the right token: a model would take it as it is
            else:      # a message or a post: it may hold work too
                w = txt.split()[0] if txt.split() else ""
                if re.fullmatch(r"w\w+", w) and os.path.exists(f"{self.home}/plans/{w}.json") and mid not in self.d["req"]: self.d["req"][mid] = {"tok": w, "step": 0, "by": "info"}
                if mid in self.d["req"] and mid not in self.turn: self.turn.append(mid)
        for x in NOTE.findall(text):
            for i in re.findall(r"(m\d+-\w+) from", x):
                if i in self.d["req"]: self.d["req"][i]["told"] = 1; i in self.turn or self.turn.append(i)
                else: self.log("note about unknown", i)
        self.save()

    def bgs(self):
        for w, p in list(self.d["bg"].items()):
            if os.path.exists(p + ".end"):
                if w[0] != "i" and "[comms " not in open(p).read() and "no answer yet" not in open(p).read(): self.d["dead"].setdefault(w, "the command in the background failed")
                self.read(open(p).read(), "bg"); del self.d["bg"][w]; self.save()

    # ---- doing
    def sh(self, cmd, inp=None):
        self.act(cmd)
        p = subprocess.Popen(cmd, shell=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True); got = []
        r = threading.Thread(target=lambda: got.append(p.communicate(inp)[0]), daemon=True); r.start()
        while r.is_alive() and not self.cancelled(): r.join(0.02)
        if not got: return None, ""       # cut off
        return p.returncode, got[0]

    def c(self, *a): return " ".join([*self.wrap, shlex.quote(CLI), "--home", shlex.quote(str(self.home)), *self.pre, *a])

    def ask(self, s):
        w = s["tok"]
        if s["to"] == self.n: self.d["dead"][w] = "myself"; self.save(); return True
        if w in self.d["got"]: return True      # asked before it was cut off, and answered meanwhile
        body = f"{w} do the plan" + s.get("pad", ""); o = " ".join(s.get("opt", []))
        if s["via"] == "box": self.d["tok"].setdefault("?" + w, w); return True      # goes out with the final message
        for k in range(6):
            if s["via"] == "bg":
                p = f"{self.home}/bg-{self.n}-{w}"
                if not os.path.exists(p): self.sh(f"({self.c('ask', s['to'], repr(body), o, '--wait', '15')} > {p} 2>&1; touch {p}.end) > /dev/null 2>&1 &")
                self.d["bg"][w] = p; self.save(); time.sleep(1); return True
            code, out = self.sh(self.c(s["kind"], f"'{s['to']}'", "-", o, *(["--wait", str(s["wait"])] if s["via"] == "wait" else [])), body)
            if code is None: return False
            if s["via"] == "wait" and code in (0, 3, 4):
                self.read(out, "wait"); m = re.search(r"no answer yet; .*--reply (m\d+-\w+)\)", out) or re.search(r"still open: .*--reply (m\d+-\w+)\)", out)
                if m: self.d["tok"][m[1]] = w
                if code == 4 and w not in self.d["got"]: self.d["dead"][w] = out[:200]
                self.save(); return True
            m = re.match(r"(m\d+-\w+)", out)
            if m and code in (0, 4):
                self.d["tok"][m[1]] = w; self.save()
                if code == 4 and s["kind"] == "ask": self.log("ask exit 4", w, out[:300])
                return True
            self.log("ask failed", w, code, out[-300:])
            if code == 1 and re.search(r"no agent is called|reaches nobody|nobody holds|nobody follows|no agent has ever|limit reached|chain of agents", out): break
            time.sleep(0.5)
        self.d["dead"][w] = "could not ask"; self.save(); return True

    def step(self, mid, r, s):
        """False: cut off, do it again later."""
        o = s["op"]
        if o == "sleep":
            self.act("sleep"); end = time.time() + s["t"]
            while time.time() < end:
                if self.cancelled(): return False
                time.sleep(0.02)
        elif o == "ask": return self.ask(s)
        elif o == "inbox":
            code, out = self.sh(self.c("inbox"))
            if code is None: return False
            self.read(out, "inbox")
        elif o == "bginbox":
            p = f"{self.home}/bginbox-{self.n}-{mid}-{r['step']}"
            self.sh(f"(sleep {s['t']}; {self.c('inbox')} > {p} 2>&1; touch {p}.end) > /dev/null 2>&1 &"); self.d["bg"]["i" + p[-30:]] = p; self.save()
        elif o in ("reply", "takeback") and r["by"] is None and not self.missing(r):
            code, out = self.sh(self.c("reply", mid, repr(self.answer(mid))))
            if code is None: return False
            if code: self.log("reply failed", mid, out[-200:]); return True
            r["by"] = "reply"; self.save()
            if o == "takeback":
                i = re.match(r"(m\d+-\w+)", out)[1]; code, out = self.sh(self.c("close", i))
                if code == 0: r["by"] = None; self.log("took back", mid, i, out.strip())
                elif code is None: self.log("take back cut", mid, i)
                self.save()
        elif o == "pass" and r["by"] is None:
            code, out = self.sh(self.c("pass", mid))
            if code == 0: r["by"] = "passed"; self.save()
        elif o == "handled" and r["by"] is None:
            code, out = self.sh(self.c("close", mid, "--why", "'no answer needed'"))
            if code == 0: r["by"] = "closed"; self.save()
        elif o == "withdraw":      # its own last question
            i = next((i for i, w in self.d["tok"].items() if w == s["tok"] and i[0] == "m"), None)
            if i:
                code, out = self.sh(self.c("close", i))
                if code == 0: self.d["dead"].setdefault(s["tok"], "withdrawn by me"); self.save()
        elif o in ("role", "topic"): self.sh(self.c(*s["args"]))
        return True

    def plan(self, w):
        try: return json.load(open(f"{self.home}/plans/{w}.json"))
        except (OSError, ValueError): return []

    def kids(self, r): return [s["tok"] for s in self.plan(r["tok"])[:r["step"]] if s["op"] == "ask" and s["kind"] == "ask"]
    def missing(self, r): return [k for k in self.kids(r) if k not in self.d["got"] and k not in self.d["dead"]]

    def answer(self, mid):
        r = self.d["req"][mid]; miss = self.missing(r)
        if miss and not r.get("told"): return f"interim:{r['tok']};waits={'+'.join(miss)}"
        k = self.kids(r); return f"final:{r['tok']};ok={'+'.join(x for x in k if x in self.d['got'])};dead={'+'.join(x for x in k if x in self.d['dead'])};miss={'+'.join(miss)}"

    def work(self):
        """All steps of everything in this turn, in order. False when it was cut off."""
        self.bgs(); i = 0
        while i < len(self.turn) or self.bgs() or i < len(self.turn):
            mid = self.turn[i]; r = self.d["req"][mid]; p = self.plan(r["tok"]); i += 1
            while r["step"] < len(p):
                if self.cancelled() or not self.step(mid, r, p[r["step"]]): return False
                r["step"] += 1; self.save()
        return not self.cancelled()

    def final(self):
        out = []
        for mid in self.turn:
            r = self.d["req"][mid]
            if r["by"] is None: out.append(self.answer(mid))
            r.pop("told", None)
        self.save(); return "\n".join([*out, *self.boxes()]) or "noted"

    def boxes(self):
        out = []
        for mid in self.turn:
            r = self.d["req"][mid]
            for s in self.plan(r["tok"])[:r["step"]]:
                if s.get("via") == "box" and s["to"] != self.n and s["tok"] not in r.setdefault("sent", []) and s["tok"] not in self.d["got"] and s["tok"] not in self.d["dead"]:
                    r["sent"].append(s["tok"]); out.append(f"@@{s['kind']} {s['to']}{' ' + s['mode'] if s.get('mode') else ''}\n{s['tok']} do the plan{s.get('pad', '')}\n@@end")
        self.save(); return out
