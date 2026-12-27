"""Linux PTY smoke test. Requires pexpect and deep-coder on PATH, no model key."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pexpect


def block(data):
    ticks = chr(96) * 3
    return ticks + "json\n" + json.dumps(data) + "\n" + ticks


def tool(index, name, args):
    return {
        "tool_calls": [
            {
                "index": 0,
                "id": "call_" + str(index),
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ]
    }


parts = [
    {
        "content": block(
            {
                "plan": "Fix subtraction",
                "tasks": [
                    {
                        "id": "A",
                        "description": "Fix subtraction in sample.py and run the test.",
                    }
                ],
            }
        )
    },
    tool(1, "read_file", {"file_path": "sample.py"}),
    tool(
        2,
        "edit_file",
        {
            "file_path": "sample.py",
            "old_string": "return a + b",
            "new_string": "return a - b",
        },
    ),
    tool(3, "exec_shell", {"command": "python -m unittest -q"}),
    {"content": "Updated sample.py and ran unittest."},
    {"content": json.dumps({"status": "complete", "report": "SMOKE_FINISHED"})},
]
requests = []


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        index = len(requests)
        requests.append(data)
        part = parts[index]
        chunk = {
            "id": "chatcmpl-" + str(index),
            "object": "chat.completion.chunk",
            "created": 1,
            "model": data["model"],
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", **part},
                    "finish_reason": None,
                }
            ],
        }
        payload = "data: " + json.dumps(chunk) + "\n\n"
        chunk["choices"][0].update(
            delta={}, finish_reason="tool_calls" if "tool_calls" in part else "stop"
        )
        payload += "data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload.encode())))
        self.end_headers()
        self.wfile.write(payload.encode())


def run():
    with (
        tempfile.TemporaryDirectory() as folder,
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as srv,
    ):
        root = Path(folder)
        file = root / "sample.py"
        file.write_text("def sub(a, b):\n    return a + b\n")
        (root / "test_sample.py").write_text(
            "import unittest\nfrom sample import sub\n"
            "class T(unittest.TestCase):\n"
            "    def test_sub(self):\n"
            "        self.assertEqual(sub(3,2),1)\n"
        )
        env = dict(
            HOME=folder,
            PATH=os.environ["PATH"],
            TERM="dumb",
            LANG="C.UTF-8",
            NO_COLOR="1",
            DEEPSEEK_BASE_URL=f"http://127.0.0.1:{srv.server_port}/v1",
            DEEPSEEK_API_KEY="local-only",
            PYTHONPATH=os.environ.get("PYTHONPATH", ""),
            PYTHONDONTWRITEBYTECODE="1",
        )
        test = [sys.executable, "-m", "unittest", "-q"]
        before = subprocess.run(test, env=env, cwd=root, capture_output=True)
        assert before.returncode == 1 and b"FAIL: test_sub" in before.stderr
        Thread(target=srv.serve_forever, daemon=True).start()
        proc = pexpect.spawn(
            shutil.which("deep-coder"),
            cwd=folder,
            env=env,
            encoding="utf-8",
            timeout=25,
            dimensions=(45, 120),
        )
        proc.logfile_read = sys.stdout
        try:
            proc.expect_exact("you>")
            proc.sendline("/mode auto")
            proc.expect_exact("当前模式 auto")
            proc.expect_exact("you>")
            proc.sendline("Fix the sample subtraction bug and run its test.")
            proc.expect_exact("Approve this plan?")
            proc.sendline("y")
            for expected in ["edit_file", "exec_shell"]:
                proc.expect_exact("Approval required")
                proc.expect_exact(expected)
                proc.expect_exact("Allow?")
                proc.sendline("y")
            proc.expect_exact("SMOKE_FINISHED")
            proc.expect_exact("you>")
            proc.sendline("/model")
            proc.expect_exact("Flash 规划 → Flash 执行 → Flash 复核")
            proc.expect_exact("you>")
            proc.sendline("/exit")
            proc.expect(pexpect.EOF)
            assert "OK" in requests[4]["messages"][-1]["content"]
            assert requests[-1]["response_format"] == {"type": "json_object"}
            assert all("response_format" not in r for r in requests[:-1])
            # Repeat through the real non-interactive entry point. No model shell
            # grant is needed when the caller specifies the independent check.
            requests.clear()
            parts.pop(3)
            file.write_text("def sub(a, b):\n    return a + b\n")
            result = subprocess.run(
                [
                    "deep-coder",
                    "exec",
                    "--allow-write",
                    "--verify",
                    "python -m unittest -q",
                    "--output",
                    "json",
                    "Fix the sample subtraction bug.",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=env,
                cwd=root,
                timeout=30,
            )
            assert result.returncode == 0, (result.stdout, result.stderr)
            row = json.loads(result.stdout)
            assert row["verified"] and row["reported"] and row["usage"]["requests"] == 5
            assert row["changes"]["files"] == ["sample.py"]
            stats = subprocess.check_output(
                ["deep-coder", "stats", "--format", "json"],
                env=env,
                cwd=root,
                timeout=20,
            )
            total = json.loads(stats)["total"]
            assert total["runs"] == 2 and total["completed"] == 1
        finally:
            proc.close(force=True)
            srv.shutdown()
        assert proc.exitstatus == 0
        after = subprocess.run(test, env=env, cwd=root, capture_output=True)
        assert after.returncode == 0, after.stderr
        print("PASS. Unit test failed before, passed inside agent and independently afterwards.")
        print([call["model"] for call in requests])


if __name__ == "__main__":
    run()
