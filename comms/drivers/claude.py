"""Claude Code as a child process: `claude -p` with JSON lines in both directions."""
import json, os, uuid
from .. import paths
from .base import Driver, DriverError, Proc, claude_dir

ACCESS = {
    "read": ["--permission-mode", "dontAsk"],
    "write": ["--permission-mode", "acceptEdits", "--permission-prompts", "none"],
    "full": ["--permission-mode", "bypassPermissions"]}


def typed(d, k, t):
    """The entry k of the settings d, which must have the type t if it is there."""
    v = d.get(k)
    if v is not None and not isinstance(v, t): raise TypeError(k)
    return t() if v is None else v


OWN = {"enabled", "autoAllowBashIfSandboxed"}      # `/sandbox` saves these two, and the hub sets both itself
TIGHTER = {"filesystem.denyRead", "filesystem.denyWrite", "filesystem.ask", "network.deniedDomains"}      # settings of the sandbox that only forbid more


# Entries that run a program or change its environment. Claude runs those of a project outside its sandbox, and `claude -p` does so without asking, also in a folder nobody has trusted.
RUNS = ("hooks", "env", "apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh", "otelHeadersHelper", "statusLine", "fileSuggestion", "enabledPlugins", "extraKnownMarketplaces")


def opened(cwd) -> str | None:
    """Why the settings that lie here do not fit an agent with limited access, or None. The person's and the project's settings are loaded, so nothing in
    them may open the sandbox. Local ones are not loaded, because of the approvals saved there, so they may not forbid anything that would be lost.
    Rules for shell commands do no harm: the sandbox holds for them too."""
    dirs = [os.path.expanduser("~")]; own = [os.path.join(dirs[0], ".claude", "settings.json"), os.path.join(cwd, claude_dir(), "settings.json")]      # the person's own, also when CLAUDE_CONFIG_DIR names another folder
    while cwd != os.path.dirname(cwd): dirs.append(cwd); cwd = os.path.dirname(cwd)
    files = [(os.path.join(d, ".claude", f"settings{x}.json"), bool(x)) for d in dict.fromkeys(dirs) for x in ("", ".local")]
    for f, local in [*files, *([(own[1], False)] if own[1] != own[0] else []), ("/Library/Application Support/ClaudeCode/managed-settings.json", False)]:
        try:
            s = json.load(open(f)); box, may, hooks = (typed(s, k, dict) for k in ("sandbox", "permissions", "hooks")); off = typed(s, "disableAllHooks", bool)
            flat = {f"{k}.{n}": typed(typed(box, k, dict), n, list) if f"{k}.{n}" in TIGHTER else v for k in ("filesystem", "network") for n, v in typed(box, k, dict).items()} | {k: v for k, v in box.items() if k not in ("filesystem", "network")}
            typed(box, "enabled", bool); rules = {k: typed(may, k, list) for k in ("allow", "deny", "ask")}; edits = [r for r in rules["allow"] if r.split("(")[0].strip() in ("Edit", "Write", "MultiEdit", "NotebookEdit", "*")]
            pre = hooks.get("PreToolUse")
        except FileNotFoundError: continue
        except (OSError, ValueError, AttributeError, TypeError): return f"{f} cannot be read"
        if local:
            for what, x in (("rules that forbid something", rules["deny"] or rules["ask"]), ("limits for the sandbox", flat.keys() - OWN), ("a PreToolUse hook", pre), ("disableAllHooks", off)):
                if x: return f"{f} has {what}, and local settings are not loaded for this agent"
        else:
            if f not in own and not f.startswith("/Library/") and (x := next((k for k in RUNS if (any(hooks.values()) if k == "hooks" else s.get(k))), None)): return f"{f} has {x}, which can run programs of this project outside the sandbox"
            for what, x in (*((f"sandbox.{k}", k not in TIGHTER | OWN or k == "enabled" and not v) for k, v in flat.items()), ("permissions.additionalDirectories", may.get("additionalDirectories")), ("a rule in permissions.allow for file edits", edits)):
                if x: return f"{f} has {what}, which could let this agent change more than its access says"
    return None


class Claude(Driver):
    reports_seen = True

    def open(self):
        a = self.a
        new = not self.session
        if new:
            self.session = str(uuid.uuid4())
        argv = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--replay-user-messages", *(["--session-id", self.session] if new else ["--resume", self.session]),
                "-n", a["name"], "--strict-mcp-config", "--append-system-prompt", self.ctx["protocol"], *ACCESS[a["access"]]]
        # The comms command itself is always allowed. The tool still blocks everything else its mode blocks.
        argv += ["--allowedTools", f"Bash({self.ctx['cli_path']} *)", *(["Read", "Grep", "Glob", "WebFetch", "WebSearch"] if a["access"] == "read" else ["Bash"] if a["access"] == "write" else [])]
        if a["access"] != "full":       # shell commands run in Claude's own sandbox: with `write` they may change this folder and /tmp's comms folder, with `read` nothing here. No network. If it cannot start, nothing runs
            if why := opened(a["cwd"]): raise DriverError(f"{why}. Change that, choose another folder, or give it --access full")
            run = str(paths.run_dir(self.ctx["home"])); read = a["access"] == "read"
            argv += ["--setting-sources", "user,project", *(["--disallowedTools", "Edit", "Write", "NotebookEdit"] if read else []),
                     "--settings", json.dumps({"sandbox": {"enabled": True, "failIfUnavailable": True, "autoAllowBashIfSandboxed": not read, "allowUnsandboxedCommands": False,
                                                           "filesystem": {"allowWrite": [run], **({"denyWrite": [a["cwd"]]} if read else {})}, "network": {"allowUnixSockets": [run + "/hub.sock"]}}})]
        if a["model"]: argv += ["--model", a["model"]]
        if a["effort"]: argv += ["--effort", a["effort"]]
        env = self.child_env(); env["CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS"] = "1"
        self.ids = {}       # our uuid -> message ids
        self.pending = set()
        self.controls = {}
        self.stopping = False
        try:
            self.io = Proc(argv, a["cwd"], env, self._line, self._exit, self.ctx["log"])
        except OSError as e:
            raise DriverError(f"cannot start claude: {e}")
        self.pid = self.io.pid
        self.emit("session", id=self.session)

    def _exit(self, code, expected, err):
        self.busy = False; self.idle_ev.set()
        self.emit("exit", expected=expected, detail=f"exit code {code}. {err}".strip())

    def _send(self, text, ids, priority):
        with self.tl:
            u = str(uuid.uuid4()); self.ids[u] = list(ids); self.pending.add(u)
            if not self.busy: self.set_busy()
        self.io.send({"type": "user", "uuid": u, "priority": priority, "parent_tool_use_id": None,
                      "message": {"role": "user", "content": text}})

    def turn(self, text, ids, by_human=False): self._send(text, ids, "next")
    def steer(self, text, ids, by_human=False): self._send(text, ids, "next")

    def interrupt(self, wait=10.0):
        self.stopping = True
        # Without `interrupted_by`, Claude is told that the user rejected its work, and it refuses to continue later.
        self.io.send({"type": "control_request", "request_id": "stop-" + uuid.uuid4().hex[:8], **({"interrupted_by": self.stop_by} if self.stop_by else {}),
                      "request": {"subtype": "interrupt", "cancel_queued": True}})
        ok = self.idle_ev.wait(wait)
        self.stopping = False
        return ok

    def close(self): self.io.close()

    def _line(self, m):
        t = m.get("type")
        if t == "user" and m.get("isReplay") and m.get("uuid") in self.ids:
            self.pending.discard(m["uuid"]); self.emit("seen", ids=self.ids[m["uuid"]])
        elif t == "assistant" and not m.get("parent_tool_use_id"):
            for c in m["message"].get("content") or []:
                if c.get("type") == "text": self.said(c["text"])
                elif c.get("type") == "tool_use": self.emit("act", text=f"{c['name']} {json.dumps(c.get('input'))[:300]}")
        elif t == "result":
            self.result = ("stopped" if self.stopping or m.get("terminal_reason") == "aborted_tools" else
                           "error" if m.get("is_error") else "ok", m.get("result"))
            for d in m.get("permission_denials") or []:
                self.emit("denied", text=f"{d.get('tool_name')} {json.dumps(d.get('tool_input'))[:300]}")
            if self.stopping: self.pending.clear()
            elif self.pending: self.emit("part")
            if self.result[0] == "error" and not self.last_text: self.last_text = str(m.get("result") or m.get("errors") or "")
        elif t == "system" and m.get("subtype") == "session_state_changed":
            if m.get("state") == "running" and not self.busy: self.set_busy()
            elif m.get("state") == "idle":
              with self.tl:
                if self.busy and self.stopping and self.pending: self.result = ("stopped", None); self.pending.clear()      # taken back before it was read; there is no result for it
                if self.busy and not self.pending: self.set_idle(getattr(self, "result", ("ok", None))[0])
