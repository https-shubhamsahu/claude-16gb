# claude-16gb

Run several Claude Code sessions, an Android emulator and a Flutter build on a 16 GB Linux laptop without the desktop freezing.

Three small tools in Python and shell, with no dependencies:

| Tool | What it does |
|---|---|
| `ram-watch` | A systemd user service that holds RAM under a peak (92% of your RAM by default). At the peak it stops the Claude Code session that has been idle longest, then the emulator, then the heaviest build. A stopped session resumes on your next message. |
| `mcp-lazy` | Wraps an MCP server so it starts only when a tool is actually called. Until then it answers `initialize` and `tools/list` from a cache. |
| `capped` | Runs a build in its own memory-capped systemd scope, so a runaway Gradle or ffmpeg job slows down instead of taking your sessions with it. |

## Why

Every Claude Code session starts every MCP server you have configured, only to read its tool list. Measured on 8 Dec 2026:

| MCP server | Memory per session | Behind `mcp-lazy` |
|---|---|---|
| `dart mcp-server` | 98 MB | 18 MB |
| `very_good mcp` | 147 MB | 18 MB |

Five sessions with those two servers hold 1.2 GB before you've asked anything. Sessions you forgot about stay open for hours, Gradle daemons linger after the build finishes, and when RAM runs out the kernel's OOM killer picks a process for you. It can be the session you're typing into.

I've been running `ram-watch` on my laptop (16 GB, CachyOS) since 22 Oct 2026. By 7 Dec it had logged:

- 46 idle Claude Code sessions stopped
- 100 idle Gradle and Kotlin daemons cleared
- 32 builds or renders stopped at the peak, and the emulator 9 times
- 8 sessions left behind by a crashed desktop app, plus orphaned headless browsers and MCP servers

One evening from its log (4 Dec, folder names changed): RAM reached the peak, and it stopped the idlest sessions one at a time until RAM was back under the peak.

```
22:20:04 KILLED [idle Claude session, desktop app, api, idle 592 min] claude pid 447065 (+2 children, ~221 MB)
22:20:14 KILLED [idle Claude session, desktop app, notes, idle 423 min] claude pid 522927 (+4 children, ~221 MB)
22:20:24 KILLED [idle Claude session, desktop app, site, idle 418 min] claude pid 383179 (+2 children, ~166 MB)
22:20:44 KILLED [idle Claude session, desktop app, firmware, idle 264 min] claude pid 341459 (+4 children, ~221 MB)
```

## Install

```bash
git clone https://github.com/https-shubhamsahu/claude-16gb
cd claude-16gb
./install.sh
```

You'll need Linux with a systemd user session and Python 3.8 or newer. `capped` also needs cgroup v2, which current Ubuntu, Fedora, Debian and Arch use by default. The tools go to `~/.local/bin`.

`./install.sh --uninstall` stops the service and removes the files. `./install.sh --no-start` installs without starting anything.

## ram-watch

```
$ ram-watch status
RAM 8.5 GB in use, peak 15.1 GB (of 16.4)   swap 21%   psi some/full 0.00/0.00   level 0
```

| RAM in use | What it does |
|---|---|
| any | Reaps orphans: headless Chrome left by Puppeteer or Playwright, Dart analysis servers, MCP servers, and Claude Code sessions whose desktop app died |
| peak minus 2 GB | Also clears Gradle and Kotlin daemons idle for 30 s, and stale `/tmp` build folders |
| peak minus 1 GB | Checks every 2 s instead of every 10 s |
| peak | Stops one thing at a time until RAM is back under: the session idle longest, then the emulator, then the heaviest build |

A session counts as idle after 10 minutes with its whole process tree under 3% of one core and no tool, background job or dev server running. It's never stopped while it's working.

How a stopped session comes back:
- **Desktop app:** the session shows as stopped. Send it a message and it resumes with its history.
- **Terminal:** `claude` exits. Run `claude --continue` in the same folder.

Never touched: the Claude desktop app itself, a working session, sessions started with `--channels`, Claude Code's background daemon, systemd services you set up, other users' processes, your terminal, browser, desktop and audio.

Every action goes to `~/.local/state/ram-watch/alerts.log`, and a list of the biggest memory users goes to `snapshots.log` when RAM is near the peak. To see what it'd do without stopping anything, run `ram-watch run --dry`.

Settings go in `~/.config/ram-watch.conf`:

```bash
# peak in GB (default: 92% of RAM)
RAM_WATCH_PEAK_GB=14
# minutes idle before a session may be stopped (default: 10)
RAM_WATCH_IDLE_MIN=20
# extra command-line words that mark a heavy job
RAM_WATCH_HEAVY=cargo build,blender
```

Then run `systemctl --user restart ram-watch`.

## mcp-lazy

Put `mcp-lazy` in front of the server's command:

```bash
claude mcp add dart -- mcp-lazy dart mcp-server
```

or in `.mcp.json`:

```json
{ "mcpServers": { "dart": { "command": "mcp-lazy", "args": ["dart", "mcp-server"] } } }
```

The first time, it starts the server and saves its answers to `initialize` and the list requests in `~/.cache/mcp-lazy/`. After that, a new session gets the tool list from the cache, and the server starts on the first request that is not a list, usually a `tools/call`. Every time the server runs, the cache is refreshed. After 7 days the cache is ignored (`MCP_LAZY_MAX_AGE_DAYS`).

Limits:
- The first tool call in a session waits while the server starts.
- The cache is keyed by the command line. If a server lists different tools depending on the folder it starts in, you'll see the list from its last run.

## capped

```bash
capped flutter build apk
CAP_HIGH=3G CAP_MAX=4G capped ffmpeg -i in.mp4 out.webm
```

`MemoryHigh` (default 5G) makes the kernel reclaim the job's memory, which slows it down. `MemoryMax` (default 7G) is the hard limit. CPU and IO weight drop to 50, so your sessions stay responsive. A test job that allocated 600 MB under `CAP_HIGH=200M CAP_MAX=300M` kept 202 MB in RAM and moved the rest to swap.

On mains power it also holds the `performance` power profile while the job runs. Set `CAP_PERF=0` to skip that.

## Tests

```bash
python3 -m unittest discover -s tests
```

## Credits

`mcp-lazy` follows the design of [tkukushkin/lazy-mcp](https://github.com/tkukushkin/lazy-mcp) and [developit/mcp-later](https://github.com/developit/mcp-later).

Made by [Shubham Sahu](https://github.com/https-shubhamsahu), founder of [NO SUS](https://nosus.foo).

## License

MIT
