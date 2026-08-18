"""DockerExecutor: runs commands inside a live SWE-bench instance container.

Implements the same Executor interface as agent.executor.LocalExecutor (see
agent/executor.py), so agent/tools.py works unchanged against a real
container. Used for Phase 3+ real runs; Phase 2's tests use LocalExecutor
instead so they need no Docker daemon and cost nothing.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

import docker
from docker.errors import NotFound

from agent.executor import ExecResult

CONTAINER_USER = "root"

# SWE-bench containers put the instance's Python/test tooling in a conda env
# named "testbed", not on the default PATH. Every `docker exec` starts a
# fresh shell with no memory of a prior exec's `conda activate`, so a
# bash -c command needs this sourced every time it runs -- matching the
# eval_script convention verified in eval/sanity_check/RESULTS.md.
CONDA_PRELUDE = "source /opt/miniconda3/bin/activate && conda activate testbed && "


def _demux_stream(sock) -> bytes:
    """Parse Docker's multiplexed exec stream (8-byte frame header: 1 byte
    stream type, 3 reserved, 4 byte big-endian payload length) into raw bytes.
    """
    conn = sock._sock if hasattr(sock, "_sock") else sock
    chunks = []
    buf = b""
    while True:
        data = conn.recv(4096)
        if not data:
            break
        buf += data
        while len(buf) >= 8:
            _, length = struct.unpack(">BxxxI", buf[:8])
            if len(buf) < 8 + length:
                break
            chunks.append(buf[8:8 + length])
            buf = buf[8 + length:]
    conn.close()
    return b"".join(chunks)


@dataclass
class DockerExecutor:
    """Executor backed by a running container for `image`.

    On Apple Silicon, `image` must already be pulled locally with
    `docker pull --platform linux/amd64 <image>` -- see
    eval/sanity_check/RESULTS.md for why the plain client.images.pull()
    a container-create call would otherwise trigger fails on arm64.
    """

    image: str
    name: str
    client: docker.DockerClient | None = None
    timeout: int = 300  # seconds; bounds every docker API call, incl. exec_start
    _container=None

    def __post_init__(self):
        if self.client is None:
            self.client = docker.from_env(timeout=self.timeout)

    def start(self) -> None:
        try:
            existing = self.client.containers.get(self.name)
            existing.remove(force=True)
        except NotFound:
            pass
        self._container = self.client.containers.run(
            image=self.image,
            name=self.name,
            user=CONTAINER_USER,
            detach=True,
            command="tail -f /dev/null",
            platform="linux/amd64",
        )

    def stop(self) -> None:
        if self._container is not None:
            self._container.remove(force=True)
            self._container = None

    def __enter__(self) -> "DockerExecutor":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def run(self, cmd: list[str], cwd: str | None = None, input_text: str | None = None) -> ExecResult:
        if self._container is None:
            raise RuntimeError("container not started -- call start() or use as a context manager")

        # Only bash -c commands (run_tests) need the conda env -- cat/grep/git
        # (read_file/search_codebase/apply_patch) are system binaries and
        # work fine without it.
        if len(cmd) == 3 and cmd[0] == "bash" and cmd[1] == "-c":
            cmd = ["bash", "-c", CONDA_PRELUDE + cmd[2]]

        api = self.client.api
        exec_id = api.exec_create(
            self._container.id,
            cmd,
            workdir=cwd,
            stdin=input_text is not None,
        )["Id"]

        if input_text is not None:
            sock = api.exec_start(exec_id, socket=True, tty=False)
            conn = sock._sock if hasattr(sock, "_sock") else sock
            conn.sendall(input_text.encode())
            conn.shutdown(1)  # SHUT_WR: signal EOF on stdin, keep reading stdout
            output = _demux_stream(sock).decode(errors="replace")
        else:
            # api.exec_start(..., tty=False) without socket=True already
            # demuxes the frame headers for us; only the socket path needs
            # manual parsing.
            output = api.exec_start(exec_id, tty=False).decode(errors="replace")

        exit_code = api.exec_inspect(exec_id)["ExitCode"]
        return ExecResult(exit_code if exit_code is not None else -1, output)
