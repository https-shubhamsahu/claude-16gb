import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAZY = os.path.join(ROOT, "bin", "mcp-lazy")
SERVER = [sys.executable, os.path.join(ROOT, "tests", "fake_server.py")]
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
INITED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
CALL = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "echo", "arguments": {"x": 1}}}


class McpLazyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.mark = os.path.join(self.tmp, "mark")
        self.env = dict(os.environ, MCP_LAZY_CACHE_DIR=os.path.join(self.tmp, "cache"), FAKE_MARK=self.mark)

    def session(self, msgs, expect):
        """Send msgs, read `expect` replies, then hang up. Returns the replies by id."""
        p = subprocess.Popen([sys.executable, "-I", LAZY, *SERVER], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env)
        for m in msgs:
            p.stdin.write((json.dumps(m) + "\n").encode())
        p.stdin.flush()
        got = {}
        while len(got) < expect:
            msg = json.loads(p.stdout.readline())
            got[msg["id"]] = msg
        p.stdin.close()
        p.wait(10)
        p.stdout.close()
        return got

    def starts(self):
        if not os.path.exists(self.mark):
            return 0
        with open(self.mark) as f:
            return f.read().count("started")

    def test_first_run_starts_server_and_fills_cache(self):
        got = self.session([INIT, INITED, LIST], 2)
        self.assertEqual(got[2]["result"]["tools"][0]["name"], "echo")
        self.assertEqual(self.starts(), 1)
        self.assertEqual(len(os.listdir(os.path.join(self.tmp, "cache"))), 1)

    def test_cached_lists_do_not_start_server(self):
        self.session([INIT, INITED, LIST], 2)
        got = self.session([INIT, INITED, LIST], 2)
        self.assertEqual(got[2]["result"]["tools"][0]["name"], "echo")
        self.assertEqual(self.starts(), 1, "second session answered from cache without a server")

    def test_tool_call_wakes_server(self):
        self.session([INIT, INITED, LIST], 2)
        got = self.session([INIT, INITED, LIST, CALL], 3)
        self.assertEqual(got[3]["result"]["content"][0]["text"], 'echo:{"x": 1}')
        self.assertEqual(self.starts(), 2)


if __name__ == "__main__":
    unittest.main()
