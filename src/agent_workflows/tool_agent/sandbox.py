"""Run model-written Python in a disposable, locked-down container.

Isolation (all enforced by Docker, none by the Python code being run):
- no network (`--network none`), read-only root filesystem, small noexec /tmp
- non-root user 65534, all Linux capabilities dropped, no privilege escalation
- memory, CPU, process-count, open-file and file-size limits
- wall-clock timeout, after which the container is killed and removed
- the sales database is mounted read-only; nothing else from the host is visible
The code arrives on stdin, never through a shell.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from .tools import Tool, ToolError

DEFAULT_IMAGE = "python:3.12-slim"
MAX_CODE_CHARS = 8000
MAX_OUTPUT_CHARS = 4000

Runner = Callable[..., subprocess.CompletedProcess]


@dataclass
class DockerSandbox:
    image: str = DEFAULT_IMAGE
    timeout_s: float = 10.0
    memory: str = "256m"
    cpus: str = "0.5"
    pids: int = 64
    data_file: Path | None = None
    docker: str = "docker"
    runner: Runner = field(default=subprocess.run, repr=False)

    def command(self, name: str) -> list[str]:
        argv = [
            self.docker, "run", "--rm", "-i", "--name", name,
            "--network", "none", "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
            "--user", "65534:65534", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", self.memory, "--memory-swap", self.memory, "--cpus", self.cpus,
            "--pids-limit", str(self.pids), "--ulimit", "nofile=64:64", "--ulimit", "fsize=1048576:1048576",
            "--env", "PYTHONDONTWRITEBYTECODE=1", "--workdir", "/tmp",
        ]
        if self.data_file is not None:
            argv += ["--mount", f"type=bind,source={Path(self.data_file).resolve()},target=/data/sales.db,readonly"]
        return argv + [self.image, "python", "-I", "-"]

    def run(self, code: str) -> dict:
        if not isinstance(code, str) or not code.strip():
            raise ToolError("Code must be a non-empty string")
        if len(code) > MAX_CODE_CHARS:
            raise ToolError("Code is too long")
        name = f"agent-sandbox-{uuid4().hex[:12]}"
        try:
            done = self.runner(self.command(name), input=code, capture_output=True, text=True,
                               timeout=self.timeout_s, check=False)
        except subprocess.TimeoutExpired:
            self.runner([self.docker, "kill", name], capture_output=True, text=True, timeout=10, check=False)
            return {"exit_code": None, "timed_out": True, "stdout": "", "stderr": "Execution timed out"}
        except FileNotFoundError:
            raise ToolError("Sandbox runtime is not available") from None
        return {"exit_code": done.returncode, "timed_out": False,
                "oom_killed": done.returncode == 137,
                "stdout": done.stdout[-MAX_OUTPUT_CHARS:], "stderr": done.stderr[-MAX_OUTPUT_CHARS:]}

    @staticmethod
    def available(docker: str = "docker") -> bool:
        if shutil.which(docker) is None:
            return False
        probe = subprocess.run([docker, "info"], capture_output=True, text=True, check=False)
        return probe.returncode == 0


def python_tool(sandbox: DockerSandbox) -> Tool:
    return Tool(
        "run_python",
        "Run a short Python 3 script for calculations or analysis. No network, no packages beyond the "
        "standard library, 10 second limit. The sales database is at /data/sales.db; open it with "
        "sqlite3.connect('file:/data/sales.db?mode=ro', uri=True). Print the result.",
        {"type": "object", "properties": {"code": {"type": "string", "maxLength": MAX_CODE_CHARS}}, "required": ["code"]},
        lambda code: sandbox.run(code), "code:execute")
