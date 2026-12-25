"""One driver per tool. `make(agent, emit, paths)` picks the right one for an agent record."""


def make(agent, emit, ctx):
    from . import acp, claude, codex, muse, outside
    tool, kind = agent["tool"], agent["kind"]
    if kind == "owned":
        return {"claude": claude.Claude, "codex": codex.Codex, "muse": muse.Muse, "agy": acp.Agy,
                "grok": acp.Grok, "stub": acp.Stub}[tool](agent, emit, ctx)
    return {"claude": outside.ClaudeInbox, "codex": codex.CodexOutside, "muse": muse.MuseOutside,
            "agy": outside.AgyWindow, "grok": acp.GrokOutside, "stub": outside.StubWindow}[tool](agent, emit, ctx)
