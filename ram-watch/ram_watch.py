#!/usr/bin/env python3
"""ram-watch: holds a Linux laptop under a RAM peak while Claude Code sessions pile up.

Levels follow RAM in use (MemTotal - MemAvailable, decimal GB). Swap holding
cold pages is not a reason to stop work, so it does not raise the level.
  always     reaps orphans (headless Chrome, dart tools, MCP servers, sessions
             whose desktop app died)
  peak - 2   also clears idle Gradle/Kotlin daemons and stale /tmp build dirs
  peak - 1   polls every 2 s so the peak holds
  peak       stops one thing at a time until RAM is back under it:
             1. the Claude Code session idle longest (10+ min near-zero CPU).
                The desktop app shows it as stopped and the next message
                resumes it; a CLI session exits and `claude --continue` brings it back.
             2. the Android emulator
             3. the single heaviest build/render job
The peak defaults to 92% of RAM (15.1 GB on a 16 GB laptop). Never touches the
Claude app itself, a working session, the desktop, terminals, your browser or audio.

  ram-watch run [--dry]   daemon loop (what the systemd unit runs); --dry only logs
  ram-watch once [--dry]  a single pass
  ram-watch status        one-shot report

Settings (environment, or ~/.config/ram-watch.conf for the systemd unit):
  RAM_WATCH_PEAK_GB    peak in decimal GB (default 92% of MemTotal)
  RAM_WATCH_IDLE_MIN   minutes of near-zero CPU before a session may be stopped (10)
  RAM_WATCH_HEAVY      extra comma-separated command-line words that mark a heavy job
  RAM_WATCH_MCP        extra comma-separated words that mark an MCP server
"""
import glob
import os
import signal
import subprocess
import sys
import time


def _env(name):
    """A setting without any trailing '# comment' (systemd's EnvironmentFile keeps those)."""
    return os.environ.get(name, "").split("#", 1)[0].strip()


def _env_float(name, default):
    try:
        return float(_env(name) or default)
    except ValueError:
        print(f"ram-watch: ignoring {name}={_env(name)!r}, using {default:g}", file=sys.stderr)
        return default


def _env_words(name):
    return tuple(w.strip() for w in _env(name).split(",") if w.strip())


def _mem_total_gb():
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024 / 1e9
    return 16.0


HOME = os.path.expanduser("~")
UID = os.getuid()
STATE = f"{HOME}/.local/state/ram-watch"
LOG = f"{STATE}/ram-watch.log"
ALERTS = f"{STATE}/alerts.log"
SNAP = f"{STATE}/snapshots.log"
APP_SLICE = f"/sys/fs/cgroup/user.slice/user-{UID}.slice/user@{UID}.service/app.slice"
INTERVAL = 10
PAGE_KB = os.sysconf("SC_PAGE_SIZE") // 1024
CLK = os.sysconf("SC_CLK_TCK")
ME = os.getpid()
GIB = 1024 * 1024  # kB per GiB
DRY = "--dry" in sys.argv
PEAK_GB = round(_env_float("RAM_WATCH_PEAK_GB", _mem_total_gb() * 0.92), 1)
FAST_GB = PEAK_GB - 1.0   # from here poll every 2 s
TIDY_GB = PEAK_GB - 2.0   # from here clear idle daemons and stale /tmp
IDLE_SESSION = int(_env_float("RAM_WATCH_IDLE_MIN", 10) * 60)  # s before a session may be stopped
BUSY_CPU = 0.03      # session tree above 3% of one core over a minute = working
KILL_GAP = 5         # s between stops, so freed memory shows up before the next check


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def append(path, line, cap=3 * 1024 * 1024):
    try:
        if os.path.exists(path) and os.path.getsize(path) > cap:
            with open(path) as f:
                tail = f.readlines()[-800:]
            with open(path, "w") as f:
                f.writelines(tail)
        with open(path, "a") as f:
            f.write(line.rstrip("\n") + "\n")
    except OSError:
        pass


def alert(msg):
    line = f"{now()} {msg}"
    append(ALERTS, line)
    append(LOG, line)
    if "--quiet" not in sys.argv and sys.stdout.isatty():
        print(line)


def notify(title, body):
    if DRY:
        return
    env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{UID}/bus")
    try:
        subprocess.run(["notify-send", "-u", "critical", "-a", "ram-watch", title, body],
                       env=env, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def meminfo():
    d = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":")
            d[k] = int(v.split()[0])
    swap_total = d.get("SwapTotal", 0)
    swap_pct = 100.0 * (swap_total - d.get("SwapFree", 0)) / swap_total if swap_total else 0.0
    return d["MemAvailable"], swap_pct, d


def psi():
    try:
        with open("/proc/pressure/memory") as f:
            some, full = f.read().splitlines()[:2]
        pick = lambda s: s.split("avg10=")[1].split()[0]
        return pick(some), pick(full)
    except (OSError, IndexError):
        return "?", "?"


def used_gb(d):
    """RAM in use, decimal GB (meminfo kB are KiB)."""
    return (d["MemTotal"] - d["MemAvailable"]) * 1024 / 1e9


def level_for(used):
    if used >= PEAK_GB:
        return 3
    if used >= FAST_GB:
        return 2
    if used >= TIDY_GB:
        return 1
    return 0


def uptime():
    with open("/proc/uptime") as f:
        return float(f.read().split()[0])


def scan():
    up = uptime()
    procs = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            with open(f"/proc/{pid}/stat") as f:
                s = f.read()
            rp = s.rindex(")")
            comm = s[s.index("(") + 1:rp]
            rest = s[rp + 2:].split()
            ppid, utime, stime, start = int(rest[1]), int(rest[11]), int(rest[12]), int(rest[19])
            with open(f"/proc/{pid}/statm") as f:
                rss = int(f.read().split()[1]) * PAGE_KB
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode("utf8", "replace").strip()
            uid = os.stat(f"/proc/{pid}").st_uid
        except (OSError, ValueError, IndexError):
            continue
        procs[pid] = dict(pid=pid, ppid=ppid, comm=comm, rss=rss, cpu=utime + stime,
                          age=up - start / CLK, cmd=cmd or f"[{comm}]", uid=uid)
    return procs


def children_map(procs):
    kids = {}
    for p in procs.values():
        kids.setdefault(p["ppid"], []).append(p["pid"])
    return kids


def tree(procs, root):
    kids = children_map(procs)
    out, stack = [], [root]
    while stack:
        x = stack.pop()
        out.append(x)
        stack.extend(kids.get(x, []))
    return out


def tree_rss(procs, root):
    return sum(procs[x]["rss"] for x in tree(procs, root) if x in procs)


def kill_tree(procs, root, why):
    pids = [x for x in tree(procs, root) if x != ME and procs.get(x, {}).get("uid") == UID]
    if not pids:
        return 0
    mb = sum(procs[x]["rss"] for x in pids) // 1024
    p = procs[root]
    alert(f"{'WOULD KILL' if DRY else 'KILLED'} [{why}] {p['comm']} pid {root} "
          f"(+{len(pids) - 1} children, ~{mb} MB): {p['cmd'][:110]}")
    if DRY:
        return mb
    for x in pids:
        try:
            os.kill(x, signal.SIGTERM)
        except OSError:
            pass
    time.sleep(4)
    for x in pids:
        if os.path.exists(f"/proc/{x}"):
            try:
                os.kill(x, signal.SIGKILL)
            except OSError:
                pass
    return mb


def init_like(procs, pid):
    """True when the parent is init or the user's systemd, i.e. the real parent died."""
    par = procs.get(pid)
    return pid == 1 or (par is not None and par["comm"] == "systemd")


def in_user_service(pid):
    """True for a process that a systemd unit you set up runs on purpose (foo.service).
    Its parent is systemd too, so without this check it would look orphaned. Apps launched
    by a desktop session (app-*.service, *.scope) are not counted."""
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            unit = f.read().strip().rsplit("/", 1)[-1]
    except OSError:
        return False
    return unit.endswith(".service") and not unit.startswith("app-")


# ---- allowlisted categories -------------------------------------------------

def is_headless(p):
    c = p["cmd"]
    return ("chrome-headless-shell" in c or "chrome-headless-shell" in p["comm"]
            or ("--headless" in c and any(k in c for k in ("puppeteer", "playwright"))))


MCP_WORDS = ("mcp-server", "modelcontextprotocol", "mcp-remote", "playwright-mcp",
             "devtools-mcp", "mcp-lazy") + _env_words("RAM_WATCH_MCP")


def is_mcp_server(p):
    return any(k in p["cmd"] for k in MCP_WORDS)


def is_orphan_session(p):
    """Claude Code session started by the desktop app whose wrapper/app died."""
    return "/claude-code/" in p["cmd"] and "--output-format stream-json" in p["cmd"]


def is_session(p, procs):
    """A live Claude Code session: desktop app (either account) or a CLI in a terminal.
    A claude started by another session's tool (claude -p in a shell) belongs to that session."""
    if p["comm"] != "claude":
        return False
    if "--channels" in p["cmd"]:  # waits for chat-channel messages: idle by design
        return False
    if " daemon " in f" {p['cmd']} ":  # Claude Code's background daemon, not a session
        return False
    par = procs.get(p["ppid"])
    while par:
        if par["comm"] == "claude":
            return False
        par = procs.get(par["ppid"])
    return True


def session_label(p):
    who = "desktop app" if "/claude-code/" in p["cmd"] else "CLI"
    try:
        where = os.path.basename(os.readlink(f"/proc/{p['pid']}/cwd"))
    except OSError:
        where = "?"
    return who, where


def is_runaway_search(p):
    """Embedded ugrep can balloon on bounded-repeat regexes (anthropics/claude-code issues)."""
    return "ugrep" in p["cmd"] and p["rss"] > 2 * GIB


def is_gradle_daemon(p):
    return p["comm"] == "java" and ("GradleDaemon" in p["cmd"] or "KotlinCompileDaemon" in p["cmd"])


def is_dart_tool(p):
    return p["comm"] in ("dart", "dartaotruntime") and any(
        k in p["cmd"] for k in ("analysis_server", "language-server", "flutter_tools"))


def is_emulator(p):
    return p["comm"].startswith("qemu-system") or p["comm"] == "emulator"


HEAVY_WORDS = _env_words("RAM_WATCH_HEAVY")


def is_heavy_job(p):
    c = p["cmd"]
    return ("flutter_tools.snapshot" in c or "/flutter/bin/" in c
            or "gradle-launcher" in c or "GradleWrapperMain" in c or is_gradle_daemon(p)
            or p["comm"] in ("ffmpeg", "ffprobe")
            or (p["comm"].startswith("python") and "whisper" in c)
            or any(k in c for k in HEAVY_WORDS))


class Watch:
    def __init__(self):
        self.prev_cpu = {}
        self.prev_step = 0.0
        self.idle_secs = {}
        self.daemon_tree_cpu = {}
        self.sessions = {}  # pid -> [checkpoint time, tree cpu then, last time it worked]
        self.last_kill = 0.0
        self.last_notify = 0.0
        self.last_snap = 0.0
        self.last_tmp_clean = 0.0

    def reap_orphans(self, procs):
        freed = 0
        done = set()
        for pid, p in sorted(procs.items()):
            if pid in done or p["uid"] != UID or pid == ME or p["age"] < 30:
                continue
            if is_runaway_search(p):
                done.update(tree(procs, pid))
                freed += kill_tree(procs, pid, "runaway search (>2 GiB)")
                continue
            if not init_like(procs, p["ppid"]) or in_user_service(pid):
                continue
            if is_headless(p):
                why = "orphan headless browser"
            elif is_dart_tool(p) and p["age"] > 60:
                why = "orphan dart tool"
            elif is_mcp_server(p) and p["age"] > 60:
                why = "orphan MCP server"
            elif is_orphan_session(p) and p["age"] > 180:
                why = "orphan Claude session (app/wrapper died)"
            else:
                continue
            done.update(tree(procs, pid))
            freed += kill_tree(procs, pid, why)
        return freed

    def idle_daemons(self, procs, dt):
        freed = 0
        for pid, p in procs.items():
            if p["uid"] != UID or not is_gradle_daemon(p):
                self.idle_secs.pop(pid, None)
                self.daemon_tree_cpu.pop(pid, None)
                continue
            # A daemon waiting on its test or compiler workers is busy: count their CPU too.
            cpu = sum(procs[x]["cpu"] for x in tree(procs, pid) if x in procs)
            prev = self.daemon_tree_cpu.get(pid)
            self.daemon_tree_cpu[pid] = cpu
            if prev is None:
                continue
            delta = cpu - prev
            self.idle_secs[pid] = self.idle_secs.get(pid, 0) + dt if delta <= dt * CLK * 0.02 else 0
            if self.idle_secs[pid] >= 30:
                freed += kill_tree(procs, pid, "idle build daemon")
        return freed

    def track_sessions(self, procs):
        """Remember when each Claude session last did real work: CPU of its whole tree, or any
        process started after its MCP servers (a tool run, background job, dev server).
        A session first seen counts as working, so nothing is stopped for 10 min after start."""
        t = time.monotonic()
        seen = {}
        for pid, p in procs.items():
            if p["uid"] != UID or not is_session(p, procs) or in_user_service(pid):
                continue
            kids = [x for x in tree(procs, pid) if x in procs]
            cpu = sum(procs[x]["cpu"] for x in kids)
            s = self.sessions.get(pid) or [t, cpu, t]
            if any(p["age"] - procs[x]["age"] > 60 for x in kids):
                s[2] = t
            if t - s[0] >= 60:
                if (cpu - s[1]) / CLK / (t - s[0]) > BUSY_CPU:
                    s[2] = t
                s[0], s[1] = t, cpu
            seen[pid] = s
        self.sessions = seen

    def stop_idle_session(self, procs, used):
        """SIGTERM the session idle longest. The app settles it as stopped (exit 143) and
        resumes it with --resume on its next message, so nothing is lost."""
        t = time.monotonic()
        idle = [(int((t - s[2]) // 60), tree_rss(procs, pid), pid) for pid, s in self.sessions.items()
                if pid in procs and t - s[2] >= IDLE_SESSION]
        if not idle:
            return 0
        mins, _, pid = max(idle)  # idle longest, then biggest
        secs = t - self.sessions[pid][2]
        who, where = session_label(procs[pid])
        got = kill_tree(procs, pid, f"idle Claude session, {who}, {where}, idle {secs / 60:.0f} min")
        self.sessions.pop(pid, None)
        if time.time() - self.last_notify > 60:
            notify("Stopped an idle Claude session",
                   f"{who}, {where}, idle {secs / 60:.0f} min. RAM hit {used:.1f} GB "
                   f"(peak {PEAK_GB:g}). Send it a message to resume.")
            self.last_notify = time.time()
        return max(got, 1)

    def clean_tmp(self, procs):
        if time.time() - self.last_tmp_clean < 120:
            return
        self.last_tmp_clean = time.time()
        blob = "\n".join(p["cmd"] for p in procs.values())
        removed = 0
        for pat, min_age in (("/tmp/flutter_tools.*", 1800), ("/tmp/puppeteer_dev_chrome_profile-*", 120)):
            for d in glob.glob(pat):
                try:
                    if time.time() - os.path.getmtime(d) < min_age or d in blob:
                        continue
                    if not DRY:
                        subprocess.run(["rm", "-rf", d], timeout=30, check=False)
                    removed += 1
                except OSError:
                    pass
        if removed:
            alert(f"{'WOULD CLEAN' if DRY else 'CLEANED'} {removed} stale /tmp dir(s)")

    def stop_emulator(self, procs):
        for pid, p in procs.items():
            if p["uid"] == UID and p["comm"].startswith("qemu-system") and not in_user_service(pid):
                root = pid
                par = procs.get(p["ppid"])
                if par and par["comm"] == "emulator":
                    root = par["pid"]
                return kill_tree(procs, root, "emulator (restartable)")
        return 0

    def kill_heaviest_job(self, procs):
        cands = []
        for pid, p in procs.items():
            if p["uid"] != UID or pid == ME or not is_heavy_job(p) or in_user_service(pid):
                continue
            par = procs.get(p["ppid"])
            if par and is_heavy_job(par):
                continue  # only the top of each job
            cands.append((tree_rss(procs, pid), pid))
        cands.sort(reverse=True)
        if cands and cands[0][0] >= 300 * 1024:
            return kill_tree(procs, cands[0][1], "heaviest job (critical memory)")
        return 0

    def snapshot(self, procs, used, swap_pct, lvl, force=False):
        if time.time() - self.last_snap < (10 if force else 120):
            return
        self.last_snap = time.time()
        groups = {}
        for p in procs.values():
            g = groups.setdefault(p["comm"], [0, 0])
            g[0] += p["rss"]
            g[1] += 1
        lines = [f"=== {now()} level {lvl} RAM {used:.1f}/{PEAK_GB:g} GB swap {swap_pct:.0f}% ==="]
        for comm, (rss, n) in sorted(groups.items(), key=lambda kv: -kv[1][0])[:10]:
            lines.append(f"  {rss // 1024:6d} MB {n:4d}x {comm}")
        lines.append("  -- biggest single processes")
        for p in sorted(procs.values(), key=lambda p: -p["rss"])[:6]:
            lines.append(f"  {p['rss'] // 1024:6d} MB pid {p['pid']} {p['cmd'][:110]}")
        lines.append("  -- app scopes (mem MB / swap MB)")
        for path in glob.glob(APP_SLICE + "/*.scope") + glob.glob(APP_SLICE + "/*.service"):
            try:
                with open(path + "/memory.current") as f:
                    cur = int(f.read()) // 1048576
                with open(path + "/memory.swap.current") as f:
                    sw = int(f.read()) // 1048576
                if cur + sw > 150:
                    lines.append(f"  {cur:6d} / {sw:6d}  {os.path.basename(path)}")
            except (OSError, ValueError):
                pass
        append(SNAP, "\n".join(lines))

    def step(self, lvl, procs, used):
        """lvl (with hysteresis) sets how much tidying runs; stopping real things
        happens only while RAM is at or over the peak right now."""
        dt = time.monotonic() - self.prev_step if self.prev_step else 0
        self.prev_step = time.monotonic()
        self.track_sessions(procs)
        freed = self.reap_orphans(procs)
        if lvl >= 1:
            freed += self.idle_daemons(procs, dt)
            self.clean_tmp(procs)
        if used >= PEAK_GB and time.time() - self.last_kill > KILL_GAP and not freed:
            got = (self.stop_idle_session(procs, used) or self.stop_emulator(procs)
                   or self.kill_heaviest_job(procs))
            if got:
                self.last_kill = time.time()
                freed += got
            elif time.time() - self.last_notify > 300:
                alert(f"CRITICAL: RAM {used:.1f} GB and nothing safe left to stop. "
                      "Close a working Claude session or a browser tab.")
                notify(f"RAM over {PEAK_GB:g} GB",
                       "Nothing idle left to stop. Close a Claude session or a heavy tab.")
                self.last_notify = time.time()
        self.prev_cpu = {pid: p["cpu"] for pid, p in procs.items()}
        return freed


def run():
    os.makedirs(STATE, exist_ok=True)
    w = Watch()
    lvl, calm_since, last_scan, last_log = 0, 0.0, 0.0, 0.0
    alert(f"ram-watch started (pid {ME}, peak {PEAK_GB:g} GB{', DRY RUN' if DRY else ''})")
    while True:
        _, swap_pct, d = meminfo()
        used = used_gb(d)
        want = level_for(used)
        if want >= lvl:
            if want > lvl:
                alert(f"level {lvl} -> {want}  RAM {used:.1f}/{PEAK_GB:g} GB, swap {swap_pct:.0f}%")
                if want >= 2 and time.time() - w.last_notify > 300:
                    notify(f"RAM near the {PEAK_GB:g} GB peak", f"{used:.1f} GB in use. At {PEAK_GB:g} GB idle "
                           "Claude sessions, then builds, get stopped.")
                    w.last_notify = time.time()
            lvl, calm_since = want, 0.0
        else:
            calm_since = calm_since or time.time()
            if time.time() - calm_since >= 30:  # 30 s of relief before stepping down
                alert(f"level {lvl} -> {want}  RAM {used:.1f}/{PEAK_GB:g} GB, swap {swap_pct:.0f}%")
                lvl, calm_since = want, 0.0
        if lvl >= 1 or time.time() - last_scan >= 30:
            procs = scan()
            w.step(lvl, procs, used)
            last_scan = time.time()
            if lvl >= 1:
                w.snapshot(procs, used, swap_pct, lvl, force=(lvl >= 3))
        if time.time() - last_log >= 60:
            some, full = psi()
            append(LOG, f"{now()} L{lvl} RAM {used:.1f}/{PEAK_GB:g}GB swap {swap_pct:.0f}% "
                        f"psi some/full {some}/{full}")
            last_log = time.time()
        time.sleep(2 if lvl >= 2 else INTERVAL)


def status():
    _, swap_pct, d = meminfo()
    used = used_gb(d)
    some, full = psi()
    print(f"RAM {used:.1f} GB in use, peak {PEAK_GB:g} GB (of {d['MemTotal'] * 1024 / 1e9:.1f})   "
          f"swap {swap_pct:.0f}%   psi some/full {some}/{full}   level {level_for(used)}")
    procs = scan()
    w = Watch()
    w.snapshot(procs, used, swap_pct, level_for(used), force=True)
    try:
        with open(SNAP) as f:
            blob = f.read().split("=== ")[-1]
        print("=== " + blob.rstrip())
    except OSError:
        pass
    try:
        with open(ALERTS) as f:
            print("--- last alerts")
            print("".join(f.readlines()[-8:]).rstrip())
    except OSError:
        pass


if __name__ == "__main__":
    os.makedirs(STATE, exist_ok=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "run":
        run()
    elif cmd == "once":  # single pass, for testing
        _, _, d = meminfo()
        Watch().step(level_for(used_gb(d)), scan(), used_gb(d))
    else:
        status()
