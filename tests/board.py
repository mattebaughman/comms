"""Is a plain BOARD.md safe when several agents write at once? Compares three ways to add a post. No comms, no model, about ten seconds.   usage: board.py [WRITERS POSTS]"""
import re, subprocess, sys, tempfile, threading
from pathlib import Path
W, P = (int(x) for x in sys.argv[1:3]) if len(sys.argv) > 2 else (10, 20); PAD = "x" * 240
WAYS = {      # each writer is a shell of its own, as with agents
    "one cat >> with a heredoc": 'cat >> "$F" <<EOF\n## agent$1 post$p\n$PAD\nend agent$1 post$p\n\nEOF',
    "several echo lines in one append": '{ echo "## agent$1 post$p"; echo "$PAD"; echo "end agent$1 post$p"; echo; } >> "$F"',
    "read the file, add, write it back": 'old=$(cat "$F"); printf "%s\\n\\n## agent%s post%s\\n%s\\nend agent%s post%s\\n" "$old" $1 $p $PAD $1 $p > "$F"'}


def run(way, writers, posts):
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "BOARD.md"; f.touch(); sh = f"for p in $(seq 1 {posts}); do\n{WAYS[way]}\ndone"
        ts = [threading.Thread(target=subprocess.run, args=(["/bin/bash", "-c", sh, "board", str(i)],), kwargs={"env": {"PATH": "/usr/bin:/bin", "F": str(f), "PAD": PAD}}) for i in range(writers)]
        [t.start() for t in ts]; [t.join() for t in ts]
        return len(set(re.findall(r"^## (agent\d+ post\d+)\nx{240}\nend \1$", f.read_text(errors="replace"), re.M)))


bad = 0
for way in WAYS:
    for n in (2, W): k = run(way, n, P); print(f"{way:<36}{n:>4} writers: {k} of {n * P} posts whole", flush=True); bad += way.startswith("one cat") and k != n * P
print("pass" if not bad else "FAIL: posts added with one cat were lost or mixed"); sys.exit(bool(bad))
