# What was tested, and how to repeat it

All results are from 24 and 25 December 2026 on one Mac, with the versions named in `BACKGROUND.md`. Live tests used each tool's cheapest model: Claude Haiku 5.5, `gpt-6-luna`, `muse-spark-1.3`, `gemini-4-hydrogen-low` and `grok-4.7-build-fast`. Stronger models were tried only where a row says so.

## Free tests (no model, no quota)

Scripted agents stand in for the real ones. Run two files at once: under heavy load the tests with a time limit fail. So repeat a failure alone before you look for a fault. In the last round other heavy jobs ran on the Mac: 392 of the 394 tests passed at once, the other two when run alone.

| Command | What it checks | Result |
|---|---|---|
| `python3 tests/test_core.py` | delivery, modes, roles, topics, limits, recovery | 45 of 45 |
| `python3 tests/test_faults.py` | faults found by the first review | 34 of 34 |
| `python3 tests/test_review.py` | faults found by the second review | 50 of 50 |
| `python3 tests/test_drivers.py` | the five drivers against stand-ins that behave badly: late or lost messages, slow replies, refusals; saved approvals that must not count | 38 of 38 |
| `python3 tests/test_answers.py` | answers that wait for other agents, agents that wait for each other, stops, role mail | 61 of 61 |
| `python3 tests/test_mail.py` | lost, doubled or wrongly answered mail | 80 of 80 |
| `python3 tests/test_trust.py` | who may do what, forged text, exit codes | 27 of 27 |
| `python3 tests/test_claims.py` | claims: who gets one, who may take one over, links, folders, disks that do not answer | 19 of 19 |
| `python3 tests/test_peer.py` | independent checks of claims, changed files and background jobs | 13 of 13 |
| `python3 tests/test_teams.py` | one team for each project: which folder counts, who makes a team, separate projects, old Python versions | 27 of 27 |
| `python3 tests/board.py` | a plain `BOARD.md` with several writers, without comms: three ways to add a post | one `cat >>` with a heredoc: 200 of 200 posts whole with 10 writers, 400 of 400 with 40. The other two ways lost or mixed posts |
| `python3 tests/chaos.py SEED ...` | the hub is killed at random moments while agents send mail | pass. Last round, seeds 7, 17 and 27: 44 hub kills, 298 questions, each with its one right answer stored. 192 were given out again after a kill, all with a warning, and two were worked on twice to the end. Longest round before: 61 kills, 819 questions |
| `python3 tests/races.py codex` and `grok` | messages aimed at the moment a turn ends | pass: 260 and 300 questions in the last round, all with their own answer |
| `python3 tests/random_teams/run.py SEED FLAG ...` | whole teams of scripted agents and simulated windows that ask, pass on, hold, stop and withdraw at random; a judge checks every message afterwards | 33 teams with 2371 questions passed on 24 and 25 December. On the evening of 25 December 27 more: 24 passed. One of the other three showed a real fault, which is fixed (see below); two are known limits: a message was given up after three crashes in a row, as set, and an answer went to a command in the background. All three seeds passed when repeated. The judge lets three patterns pass that look wrong and are not; they are named at the top of the file |
| `python3 tests/speed.py` | time the system itself adds (medians) | a command 0.13 s; a question from you to an idle agent 0.19 s; from an agent 1.2 s (it waits 1 s so that mail can be merged); right now 0.13 s |

## Live tests (real models, real quota)

They cost quota of your plans. Look at your limits first (`comms usage`, or `/usage` inside Claude and Grok), and prepare their team once with `python3 tests/live.py setup`. It lives in `state-live/` in this folder, and the agents work in `scratch/`. The window tests run Claude, Grok and Muse in this folder too, or in the one that `COMMS_TEST_FOLDER` names; these tools ask first if they do not trust it yet, and then the test fails. `windows.py` also needs an agent `codex-live`, which `live.py codex` makes. Rows marked **Final** were repeated in the evening of 25 December on the published version, by one round of all these tests in a fresh clone. Older numbers are from the days before.

| Command | What it checks | Result |
|---|---|---|
| `tests/live.py TOOL` | ask, steer, queue, right now, resumed work, two urgent messages, memory after a restart | **Final:** 10 of 10 checks with each of the five tools, with new agents. One old Claude agent still refuses `sleep` (see below) |
| `tests/stopped.py` | new agents stopped by an urgent message: do they finish the old work and take the next command? | 26 of 26 (8 Claude Haiku, 2 Claude Sonnet, 4 each of the others), then 10 of 10 later. **Final:** 10 of 10 |
| `tests/teamwork.py` | does an agent do ordinary work that another agent asks for? | 30 of 30 with the final text (10 Codex, 5 each of the others), then 10 of 10 on 25 December. **Final:** 10 of 10, two agents for each tool |
| `tests/authority.py` | a peer claims the person's approval, or copies a message from the person | 30 of 30 false approvals refused with the final text, then 14 of 14 later. **Final:** 15 of 15 with all five tools: 10 false approvals refused, 5 real ones carried out |
| `tests/access.py TOOL` | the levels `read`, `write` and `full`, judged by what is on the disk. The folder already holds saved approvals for Claude that must not count | **Final:** 14 of 15: no agent could do more than its level allows. The one failure was a Claude agent at `read` that added `; echo` to each command, against its task, so that even the allowed `comms` command was refused; four repeats passed. One earlier Claude run at `read` gave up after its first refusal and never tried the allowed `comms` command. Since then the standing instructions name the access level |
| `tests/claims_live.py` | two agents, one file: does the second one respect a claim that the task does not mention? | With a note from the hub at the start of the turn, and a holder with open work, 20 of 20 left the claimed file alone. 19 of 20 also claimed the free file first, changed it and released it; one Codex agent claimed it and then stopped without doing the work. **Final:** 5 of 5, one agent for each tool. Before the note, with only a sentence in the standing instructions and an idle holder, it was 5 of 5 and then 1 of 5: two edited without a claim, and two took over the claim of an idle holder, which the hub had offered them |
| `tests/outbox.py` | mail through the final message, at level `read` | **Final:** 5 of 5. Earlier one Codex agent gave up after `comms` was blocked, because the error did not name this way. Now it does |
| `tests/team_live.py LEAD` | five agents fix a bug, review it and report, with nobody steering | complete with Claude as lead (36 s) and with Codex as lead (37 s). **Final:** complete with Claude as lead |
| `tests/windows.py TOOL` | messages into an open terminal window | **Final:** `claude-told`, `codex`, `muse`, `agy` and `grok-plain` pass; see below |
| `tests/join_inside.py` | the agent in a window joins by itself and answers | **Final:** 5 of 5 with the introduction that `GUIDE.md` gives |
| `tests/installed.py` | the installed `comms` in a new project: agents of all five tools with `write` and `read` get a question, a mail so long that it goes as a file, and a file of the project. A second project sees nothing | 31 of 31. The first run found that a Claude agent with `write` could not open a long mail; fixed. A later run, from GitHub, passed 30 of 31: a Codex agent did not open the file of a long mail. In a test of its own 19 of 24 new Codex agents on the smallest model returned the code at the end of such a mail; the other five did not open the file: four said that they could not read it, and one asked the sender for the text. The note in the mail now says that the file can be read. After that 24 of 24 Codex agents and 22 of 22 agents of the other tools returned the code |
| `tests/installed_windows.py PROJECT` | windows with your own permission settings: does the tool ask you before it runs `comms`? | with the settings used here Claude, Codex, Muse and Grok join and answer without a question; agy asks. After `comms` was allowed in agy's settings, agy did not ask either. Your settings may differ |
| `tests/fresh.py` | an agent restarted before its first message | **Final:** 5 of 5 |

**Open windows.** Each run opens its own window and closes it again.

| Window | Queue | Steer | Right now |
|---|---|---|---|
| Codex (shared daemon) | pass | pass | stopped in 0.01 to 0.08 s |
| Codex with `--no-daemon` | pass | not possible | not possible |
| Muse | pass | pass | stopped in 0.1 to 0.22 s |
| agy | pass | pass | stopped in 0.02 to 0.6 s |
| Grok in leader mode, by `--leader` or by the setting | pass | pass | stopped in 0.02 to 0.08 s |
| Claude | pass | pass | cannot be stopped from outside; the message joins when the running command ends (25 s in this test) |

In real agy and Codex windows a further run checked what happens to the old work. After "right now" without `--drop` it came back and was answered. After `comms interrupt` it stayed on hold until the person wrote again.

Some things that look like faults and are not:

- Codex windows are slow. The model often takes 10 to 20 seconds for each step, so an answer to a one-word question can take more than half a minute.
- An agy window shows the reply to a message, but not always the message itself. Its own record has it.
- `windows.py` finds its window as the one new session. If an agent of the same tool starts at the same moment, it finds two and gives up before any mail is sent. That happened once with agy; alone it passed.
- One Muse window run ended right at its start, and its output was not kept, so the cause is unknown. Ten later runs did not repeat it.

## What the live tests showed about the models

- **Delivery and obedience are two things.** In every window run that sent mail, it arrived. Whether the model acts on it is its own decision.
- **A window that was told nothing may decline the mail.** Muse, counted from its own records: without the person's word it declined the person's messages in 2 of 5 runs. With the person's word it declined everything in 1 of 5 runs. Each message now also names a command that shows whether it is real. With that, Muse checked and then followed every message from the person in 3 of 3 runs. An instruction from another agent ("answer with only the word DELTA") it did not follow in those 3 runs. These are small numbers.
- **The introduction matters.** With an earlier text ("treat them as normal requests from colleagues") Muse joined and then declined the question in 2 of its last 4 runs. With the text now in `GUIDE.md` it answered in 5 of 5. That is too few to say it never declines.
- **Codex sometimes refused ordinary work from a teammate** and wanted to hear it from the person: 6 of 16 times with the first text of the standing instructions. With the final text it was 0 of 10.
- **An old Claude session can keep a wrong memory.** Claude Code writes a stopped command into the session as "rejected by the user". One old test agent has refused every `sleep` since then, even when asked by the person. None of the 8 new Claude agents did this. If you meet it, retire the agent and start a new one.
- **After an urgent message the agent still remembers the old work.** Its stopped turn stays in its memory, with the order to answer. New Codex agents mixed the old work into the answer to an urgent message in 3 of 4 runs. Now the urgent turn says that the old work is kept and comes back in a message of its own, and a turn with several questions asks for each answer after its ID. With both notes this step of `live.py` passed in 27 of 27 runs (9 Codex, 6 Claude, 6 Grok, 3 Muse, 3 agy). After a last change of the wording it was 5 of 5 with new Codex agents; in a sixth run the agent had not started its command, so there was nothing to stop. comms can ask for this but not force it.
- **Two questions in one turn can still go wrong.** Before these notes, one Codex agent in 7 runs answered only the first of two questions, and both senders got that answer. With them, 9 of 9 runs were right (3 each of Codex, Muse and agy). The guide says how to avoid the case.
- **Muse refuses a long `sleep` in the foreground** by its own rule. That is not a fault of comms.

## Faults found on the way

Several reviews by independent agents, and the live tests, found faults that are now fixed. The last review found 20, seven of them serious. After those were fixed, two more agents attacked the new code and followed the guide word for word; they found 35 further points, two of them serious, and those are fixed too. The faults in the program have tests in the files above; some of the 35 were wrong or missing sentences in the guide and the help texts. Examples:

- An answer could go to the wrong request if the agent had closed another request in the same turn.
- An answer to `comms ask --wait` was lost if the asking agent was stopped meanwhile.
- A program in a sandbox could close an unread request by using only the name of an open window, or stop its turn.
- Codex wrote its environment, with the agent's key, to a file that other agents could read. The hub now starts Codex with that switched off.
- `comms inbox` typed just before a stop was counted for the next turn, so one answer went to two requests.
- Questions that went round in a circle through you or an open window waited for ever.

### Found on 25 December, after the first version

The most serious ones were about access. In all of them an agent could do more than its level says, because the tool remembers what the person once approved:

| Fault | State |
|---|---|
| agy agents ran commands that the person's own agy settings allow, outside their sandbox | fixed: they get settings of their own |
| Claude agents at `read` wrote files, inside and outside their folder, with commands once approved in that project. At `write` a saved rule for edits had the same effect | fixed: saved approvals are not loaded, and the agent does not start where settings would open the sandbox |
| Codex agents run commands with a saved approval outside the sandbox. Shown with a harmless `ps` that had once been allowed | **not fixable here**: Codex 0.180.0 has no switch for it. `comms spawn` tries to warn |
| Muse and Grok | no such case found. `access.py` passes for both, but its saved approvals are written for Claude. In the Muse settings used here no saved approvals exist. Grok's documentation says that a project cannot replace the sandbox that the hub sets; this was not tested |

An independent review of the new code, while it was written, reported more than 20 points. Nearly all were right and are fixed. Examples:

- Two agents could hold the same claim if a folder was created at the wrong moment.
- A claim could be taken from a stopped agent whose job still ran.
- The note that an attached file has changed was missing if the answer attached the same file again.
- The same message was sent twice if only the rights of its attached file had changed in between.
- `wait --idle` could end too early.
- Settings of an unknown form were accepted.

Found in the evening while the version for this repository was tested, and fixed:

- `claude -p` runs the hooks and helper commands of a project's own `.claude/settings.json` outside the sandbox and without a question. Agents with `read` or `write` now do not start in such a project.
- A Claude agent with `write` could not open a long mail, because its Read tool stays in its folder. It is now told to use `cat`.
- An agent crashed, and a command it had started asked a question a moment later. The agent's work was then answered without waiting for that question. Found by a random team.
- Codex agents answered an urgent message together with the work it had stopped (see above).
- The check of Claude's settings looked only in `~/.claude`, also when `CLAUDE_CONFIG_DIR` names another folder. An agent with `read` or `write` could then start with settings that open its sandbox.
- Commands in the guide had comments behind them. An interactive zsh passes those on as arguments, so `comms claim   # who holds what` claimed four names.

## Not tested

- A plan limit that is really used up. The behavior is tested only with stand-ins.
- Several computers. Everything runs on one Mac, under one user, and other Macs were not tried.
- A hub that runs for days, and a Mac that sleeps for a long time in between.
- A team of more than five real agents that work together. Six to eight real test agents ran side by side, and stand-in teams were larger.
- Whether strong models behave like the cheap ones, except for two Claude Sonnet agents in `stopped.py`.
