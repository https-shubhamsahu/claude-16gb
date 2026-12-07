import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(**env):
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        spec = importlib.util.spec_from_file_location("ram_watch", os.path.join(ROOT, "ram-watch", "ram_watch.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def proc(pid, ppid, comm, cmd):
    return dict(pid=pid, ppid=ppid, comm=comm, cmd=cmd, rss=0, cpu=0, age=100, uid=0)


class RamWatchTest(unittest.TestCase):
    def test_peak_from_env_and_levels(self):
        rw = load(RAM_WATCH_PEAK_GB="7.5")
        self.assertEqual((rw.PEAK_GB, rw.FAST_GB, rw.TIDY_GB), (7.5, 6.5, 5.5))
        self.assertEqual([rw.level_for(x) for x in (5.0, 5.6, 6.6, 7.5)], [0, 1, 2, 3])

    def test_trailing_comment_in_setting_is_ignored(self):
        rw = load(RAM_WATCH_PEAK_GB="14   # default: 92% of RAM", RAM_WATCH_HEAVY="cargo build # rust")
        self.assertEqual(rw.PEAK_GB, 14.0)
        self.assertEqual(rw.HEAVY_WORDS, ("cargo build",))

    def test_default_peak_is_92_percent(self):
        rw = load(RAM_WATCH_PEAK_GB="")
        self.assertAlmostEqual(rw.PEAK_GB, round(rw._mem_total_gb() * 0.92, 1))

    def test_which_claude_processes_are_sessions(self):
        rw = load()
        procs = {
            1: proc(1, 0, "systemd", "/sbin/init"),
            10: proc(10, 1, "claude", "claude"),
            11: proc(11, 10, "claude", "claude -p summarize"),
            12: proc(12, 1, "claude", "claude --channels plugin:discord"),
            13: proc(13, 1, "claude", "/usr/bin/claude daemon run --origin transient"),
            14: proc(14, 1, "node", "node server.js"),
        }
        self.assertEqual([pid for pid in procs if rw.is_session(procs[pid], procs)], [10])

    def test_extra_heavy_words(self):
        rw = load(RAM_WATCH_HEAVY="blender, cargo build")
        self.assertTrue(rw.is_heavy_job(proc(5, 1, "cargo", "cargo build --release")))
        self.assertFalse(rw.is_heavy_job(proc(6, 1, "vim", "vim notes.md")))


if __name__ == "__main__":
    unittest.main()
