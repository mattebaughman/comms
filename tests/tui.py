"""Run a terminal UI under a pty, as if a person had opened it, and answer basic terminal queries."""
import fcntl, os, pty, re, select, signal, struct, termios, threading, time
class Tui:
    def __init__(self, argv, cwd, env=None, rows=45, cols=150):
        self.buf = b""; self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(cwd); e = dict(env or os.environ); e.update(TERM="xterm-256color"); e.pop("NO_COLOR", None)
            os.execvpe(argv[0], argv, e)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.alive = True; threading.Thread(target=self._drain, daemon=True).start()
    def _drain(self):
        while self.alive:
            try: d = os.read(self.fd, 65536)
            except OSError: break
            if not d: break
            self.buf += d
            if b"\x1b[6n" in d: self.write("\x1b[1;1R")
            if b"\x1b[c" in d or b"\x1b[0c" in d: self.write("\x1b[?62;22c")
            if b"\x1b]11;?" in d: self.write("\x1b]11;rgb:0000/0000/0000\x1b\\")
            if b"\x1b]10;?" in d: self.write("\x1b]10;rgb:ffff/ffff/ffff\x1b\\")
        self.alive = False
    def write(self, s):
        try: os.write(self.fd, s.encode())
        except OSError: pass
    def type(self, s): self.write(s); time.sleep(0.4); self.write("\r")
    def text(self, last=2500):
        t = self.buf.decode("utf-8", "replace")
        t = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)", "", t); t = re.sub(r"\x1b\[(\d*)C", " ", t)
        t = re.sub(r"\x1b[\[\(][0-9;?<>=]*[A-Za-z]", " ", t); t = re.sub(r"\x1b.", "", t)
        t = re.sub(r"[ \t]+", " ", t); t = re.sub(r"(\s*\n\s*)+", "\n", t); return t[-last:]
    def close(self):
        self.alive = False
        for s in (signal.SIGTERM, signal.SIGKILL):
            try: os.kill(self.pid, s)
            except OSError: break
            time.sleep(0.5)
        try: os.waitpid(self.pid, os.WNOHANG)
        except OSError: pass
