"""Five real agents work together with nobody steering: a lead passes work on by role, waits, gets a review, uses the board and reports.
Uses about ten short turns on the cheapest models.   usage: team_live.py [LEAD TOOL]"""
import json, subprocess, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent; CLI = [sys.executable, f"{ROOT}/bin/comms", "--home", f"{ROOT}/state-live", "--as", "tester", "--json"]; u = int(time.time()) % 10000; T0 = time.time()
MODEL = {"claude": ("haiku", "low"), "codex": ("gpt-6-luna", "low"), "muse": ("muse-spark-1.3", "low"), "agy": ("gemini-4-hydrogen-low", None), "grok": ("grok-4.7-build-fast", "low")}
lead = sys.argv[1] if len(sys.argv) > 1 else "claude"; rest = [t for t in MODEL if t != lead]; D = ROOT / "scratch" / f"team-{u}"; D.mkdir(parents=True)
def c(*a, t=150):
    p = subprocess.run([*CLI, *a], capture_output=True, text=True, timeout=t)
    if p.returncode not in (0, 3, 4): raise SystemExit(p.stderr)
    try: return json.loads(p.stdout)
    except ValueError: return p.stdout
(D / "calc.py").write_text("def add(a, b):\n    return a - b\n"); (D / "test_calc.py").write_text("from calc import add\nassert add(2, 3) == 5\nassert add(-1, 1) == 0\nprint('tests pass')\n")
c("topic", "new", f"team{u}"); roles = dict(zip((f"coder{u}", f"critic{u}", f"second{u}", f"clerk{u}"), [t for t in ("codex", "muse", "grok", "agy", "claude") if t in rest])); names = {}
for t, r in [(lead, f"lead{u}"), *[(t, r) for r, t in roles.items()]]:
    n = names[t] = f"{t}-t{u}"; m, e = MODEL[t]; c("spawn", t, n, "--model", m, *(["--effort", e] if e else []), "--cwd", str(D), "--role", r, "--topic", f"team{u}")
R = list(roles)
job = f"""You lead a small team. {D}/calc.py has a bug; {D}/test_calc.py is its test.
Step 1: ask role:{R[0]} to fix calc.py and to run the test. Do not fix it yourself.
Step 2: when that answer is there, ask role:{R[1]} and role:{R[2]} (two separate requests) to read calc.py and answer APPROVE or REJECT with one reason.
Step 3: when both have answered, send role:{R[3]} a request to post one line on the topic team{u} that says what was fixed and who approved it.
Step 4: when that is done, your final message is a report of two or three lines that names who did what.
End your turn whenever you wait for somebody."""
r = c("ask", names[lead], job, "--wait", "140"); body = (r["reply"] or {}).get("body", str(r["reply"])); dt = time.time() - T0
fixed = subprocess.run([sys.executable, "test_calc.py"], cwd=D, capture_output=True, text=True); posts = [p for p in c("board", f"team{u}", "--limit", "20")["posts"]]
ms = [m for n in names.values() for m in c("log", n, "--limit", "200") if m["what"] == "sent"]
print(f"[{dt:.0f} s] lead {lead}: {body}\n"); ok = [("the code was fixed and its test passes", "tests pass" in fixed.stdout), ("a team member posted on the board", any(p["sender"] == names[roles[R[3]]] for p in posts)), ("the lead answered once, at the end", "body" in (r["reply"] or {}) and bool(posts)), ("every agent took part", all(any(x["agent"] == n for x in ms) for n in names.values()))]
for w, k in ok: print("pass" if k else "FAIL", w)
for p in posts: print("board:", p["sender"], "|", p["body"][:200])
for x in sorted(ms, key=lambda x: x["ts"]): print(f"  {x['ts'] - T0:5.1f}s {x['agent']:<14} {x['detail']}")
for n in names.values(): c("retire", n)
sys.exit(not all(k for _, k in ok))
