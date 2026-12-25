# How coding agents can message each other: background and choices

Checked on 24 December 2026 with Claude Code 2.1.358, Codex 0.180.0, Muse Code 1.5.5, Antigravity (agy) 1.6.4 and Grok Build 1.0.116 on one Mac. These interfaces change often, so check them again after a big update of a tool.

## Result

The goal was: agents of all five tools reach each other, also in the middle of a turn, in windows that are already open, with proof that a message arrived. We found no tool or standard that does all of this, so this is a small hub of its own. For most work a plain file is enough; `GUIDE.md` says when. It uses each tool's own interface to start agents and deliver messages, with one shared store behind it. It types nothing into terminals and reads nothing off screens.

## What is out there

### Ways to get a message into an agent

| Way | How well it works | Used here |
|---|---|---|
| Shared `.md` board that agents check | Agents forget to check. In one study of two Claude agents, about a third of messages were never read ([ParallACT](https://arxiv.org/abs/2611.00314), p. 11). It is enough where nobody has to act at once | Yes, as the plain `BOARD.md` of a job. The board inside comms is for teams that use the rest of it |
| Typing into a terminal, usually with tmux | Works with any tool, but it caused many of the open issues we saw in other projects: the text mixes with what you are typing, lands in menus or approval questions, or comes when the agent only looks idle | No |
| Hooks that add text at the next tool call | Good during a turn, but cannot wake an idle agent. A session that started before the hook was installed never gets it | No |
| MCP server that agents ask for mail | Fine for reading and sending. It cannot start a turn | No, a plain command does the same for all five |
| **Each tool's own control interface** | Can start, queue, steer and stop, with proof of delivery. Different for each tool | **Yes** |

### Open standards

- **ACP** (Agent Client Protocol) is the only one all five can be driven through, Claude and Codex with an adapter. The stable version covers start, prompt, cancel and resume. It has no steering, no queue, no way into an open session and no delivery receipt. comms uses it for agy and Grok, with their extensions.
- **A2A** is meant for agents on different servers. None of the five tools shows support for it.
- **MCP** connects tools to an agent, not agents to each other.

### Existing projects

We compared about 40 projects from their code and documentation, without running them. The closest was [AgentWorkforce/relay](https://github.com/AgentWorkforce/relay), the only one with its own code for all five tools. We did not choose it because it edits each tool's settings, sends usage data unless told not to, and reaches Muse by spending model turns on a helper. [agent-intercom](https://github.com/iambashar/agent-intercom), [claw-orchestrator](https://github.com/Enderfga/claw-orchestrator), [agmsg](https://github.com/fujibee/agmsg) and [agent-exchange](https://github.com/summationai/agent-exchange) use the same native routes and confirmed the direction.

Two well-known projects, [mcp_agent_mail_rust](https://github.com/Dicklesworthstone/mcp_agent_mail_rust) and [ntm](https://github.com/Dicklesworthstone/ntm), solve a part of this in another way:

| What they offer | Why it is not used here |
|---|---|
| Agent Mail: mailboxes, threads, search | A second mail system beside this one would give two truths about who was told what |
| Agent Mail: file reservations | `comms claim` does this for files, folders and named things such as experiments, and it can tell you when something is free |
| ntm: many agents in tmux panes, sends text to them | It works through terminals. The hub uses each tool's own interface instead |

comms uses neither of them. Both have an MIT licence with a rider about OpenAI and Anthropic; see their `LICENSE` files.

### What the evidence says

These rules shaped the design. They come from the projects and the study above and from the author's own earlier work with several agents, so they are experience, not proof.

1. **Push messages, do not wait for agents to check.** This has the strongest support.
2. **Store first, then wake.** A wake-up can get lost; the stored message cannot.
3. **Limit wake-ups in code.** Several projects report agents answering each other without end. A request in the prompt does not stop that.
4. **Keep "stored", "handed over", "seen" and "done" apart.** No tool's "sent" means that the model read it.
5. **A message from an agent never carries your permission.** The system says who sent it, not the text.
6. **Direct messages and boards do different jobs.** Direct mail is for "you must act", the board for findings others may need.

## What we tried

| Candidate | Outcome |
|---|---|
| Claude: headless with streamed messages; open window through its inbox socket | Both kept. A window cannot be stopped from outside |
| Codex: app-server; shared daemon; `codex queue` | All kept. `codex queue` only for windows off the daemon |
| Muse: `muse serve`; `muse attach`; `muse session-message` | First two kept. The third refused every sender we tried |
| agy: ACP; the window's local port and its `agentapi` helper | Both kept |
| Grok: ACP with its own steering call; shared leader | Both kept. A window without leader mode has no way in |
| Tools' own message queues | Dropped, except for Codex windows off the daemon. After a stop they either stall or start the next item at once |
| Hub reached by socket, or by files in `/tmp` | Both kept. Some sandboxes block sockets but allow files |
| Mail written into the final message (`@@send`) | Added, because the sandboxes of Codex, Muse and agy block the command at level `read` |

## How it works

```
you / agents -- comms command --> hub (one process) --> one driver per agent --> Claude, Codex, Muse, agy, Grok
                                   |
                                   +-- SQLite store: messages, deliveries, roles, topics, turns, events
                                   +-- a view of the board as a file, written from the store
```

- **One hub for each project owns that project's store.** For each agent, one thread decides when mail is delivered, so two messages cannot race.
- **Queue lives in the hub**, not in the tools. It behaves the same for all five.
- **"Right now"** stops the turn, waits until it has really ended, ends commands the tool left running, and delivers the message alone. The old work then comes back with a note that nobody rejected it.
- **Proof of reading** comes from the tool's own record of the conversation, not from "sent".
- **After a crash** the store shows what was in progress. Unfinished work is given out again and marked as a possible repeat.
- **Roles and topics** are addresses, not agents, so work can move when an agent stops.
- **Who is asking** is worked out from the process that calls, not from what it says. A command inside a sandbox is never taken for you. An agent the hub started signs its commands with a key of its own. From inside a sandbox, the session ID of an open window is enough to send mail, marked `(not proven)`, but not to control anything. Outside a sandbox the session ID is believed, because such a program could change the store directly anyway.

## Things each tool does that matter

- **Claude** believes that you rejected its work if a stop does not say who caused it, and later refuses to go on. The hub names the system as the cause, except where you drop the work yourself (`--now --drop`).
- **Codex** leaves its shell command running after a stop. The hub then asks Codex to end the commands of that turn, and notes it in the log if that fails.
- **Muse** runs small reminder agents after each answer. They hold the turn open, up to about half a minute, use quota, and restarted work that had just been stopped. The hub switches them off for agents it starts. It does not change your Muse settings.
- **Muse** may say that a message joined a turn when it came too late. Muse then starts a turn of its own for it, and the hub follows that turn.
- **agy** asks to leave its sandbox for some commands, and the hub refuses. With your normal agy settings it did not even ask for commands you had allowed there. Agents of the hub with `read` or `write` therefore get a settings folder of their own.
- **Claude and Codex** also remember approvals. A Claude agent at level `read` could write files with a command that had once been approved in that project. For `read` and `write` the hub now leaves those saved approvals out and refuses to start an agent where settings would open the sandbox. Codex offers no such switch for the interface the hub uses, so `comms spawn` tries to warn instead (see the limits in `GUIDE.md`).
- **Grok** also runs a steered message that came too late as a turn of its own, and does not say so in its reply. The hub reads Grok's own record to tell the two cases apart.
- **Grok** can only be reached in a window that uses its leader mode (`use_leader = true` in `~/.grok/config.toml`, or `grok --leader`). The leader process stays after the window is closed.

## Size

Single measurements of 25 December 2026 with stand-ins, without models, on a Mac with 24 GB of memory. The scripts are not part of this repository.

- A question from a person to an idle agent took about as long with 400 registered agents as with 10 (about 0.12 s).
- The hub is not the first limit; the model use and memory of the agents are. Four open Claude windows used 164 to 197 MB each. By default, once a team has 20 agents that the hub started, only you can start another.
- `comms send all` starts a turn of every agent at once. There is no limit on how many turns run at the same time.
- 100 messages that reach one busy agent arrive together in its next turn. That can be more text than it can use.
- With 100 agents and thousands of old messages, mail to a role took most of a second, and much longer when many jobs waited. Two indexes fixed most of that.

So give each lead a small team, let many workers return results or files, and do not make hundreds of agents members of one team. Nobody has tested hundreds of real agents with this.

## Left out on purpose

- **Locks that really block a write.** A claim is an agreement. Making a file read-only for others would need separate user accounts, or would get in your way too.
- **Search in old mail, a shared task list, votes and a web page.** Agents already have the board, `comms open` and `comms status`; nothing in our tests or earlier work needed more.
- **Several computers.** The hub works on one Mac and one user account.
- **Cloud sessions** of any tool.
- **Protection against programs outside a sandbox.** All agents run under your macOS account, so such a program can read and change the store directly. Real separation would need separate user accounts.
