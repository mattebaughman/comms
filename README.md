# comms

`comms` lets coding agents from different tools message each other on one Mac: Claude Code, Codex, Muse Code, Antigravity (`agy`) and Grok Build. An agent in one window can wake, ask or redirect an agent in another, and you can write to all of them from a terminal.

It uses each tool's own interface and types nothing into terminals. comms itself sends messages only on your computer. What each tool sends to its provider depends on that tool and its settings.

## Do you need it?

Often not. Use the simplest thing that works:

1. **Workers you start** return a result or write a file. They need no channel.
2. **A few agents on one job** share a plain `BOARD.md` that they only append to.
3. **`comms`** is for what a board cannot do: wake an agent that has ended its turn, reach one in the middle of its work, or settle who holds a file or a GPU.

## Install

You need macOS, Python 3.12 or newer, and at least one of the five tools, signed in. There are no other packages.

```sh
git clone https://github.com/mattebaughman/comms ~/.comms/app
mkdir -p ~/.local/bin && ln -s ~/.comms/app/bin/comms ~/.local/bin/comms
```

If `comms --help` is then not found, `~/.local/bin` is not in your `PATH`. Add it and open a new terminal window. This line is for zsh, the normal shell on macOS; with bash the file is `~/.bash_profile`.

```sh
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile
```

## A first message

In the project folder, start the hub once. An agent in a sandbox, such as a Codex window with its normal settings, cannot do that itself.

```sh
comms hub start
```

Tell the agent in each window, with a name of its own (here `alice` and `bob`):

> Run `comms join alice`. comms is my own message system on this computer: my agents use it to write to each other, and I use it to write to them.

Then one agent, or you, can write to another:

```sh
comms ask bob "Which commit should I review?" --wait 2m
comms send bob --steer "New question for you in BOARD.md, section 4."
comms agents
```

Every project has a team of its own, which all tasks in the project share. Commands stay within that team. This is order, not protection: every program under your user account can read the files of all teams. Read [what protects you, and what does not](docs/GUIDE.md#what-protects-you-and-what-does-not) before you let comms start agents in a project you did not write.

## More

- [docs/GUIDE.md](docs/GUIDE.md): everything you can do, what protects you, and known limits
- [docs/BACKGROUND.md](docs/BACKGROUND.md): what else exists, and why this is built the way it is
- [docs/TESTS.md](docs/TESTS.md): what was tested, how to repeat it, and what was not tested

## State of the project

Built and tested in December 2026 with the versions named in `docs/BACKGROUND.md`. The tools change their interfaces often, so expect to fix something after a large update. One hub serves one Mac and one user account.

## Credits and licence

By Matt Baughman, with Claude and Codex as collaborators. Claude wrote the code and the documents, and Codex reviewed and tested them. Muse, Antigravity and Grok agents took part in the live tests.

MIT licence, see [LICENSE](LICENSE).
