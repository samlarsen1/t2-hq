"""Run a repository's own code with nothing of the operator's in reach.

Tests, builds and hooks run code that a model wrote or that was just downloaded. ``bwrap`` gives
them one directory, a package cache and the network: no home directory, so no GitHub or Claude login
and no ``.env``, and no session bus, so no systemd.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .droids import ProcessResult, Runner, run_process

_LINKS = ("bin", "sbin", "lib", "lib64")


class SandboxError(Exception):
    """The sandbox can't be set up. Nothing was run."""


class Sandbox:
    def __init__(self, cache: Path, runner: Runner = run_process) -> None:
        self.cache = cache.resolve()
        self._run = runner

    def argv(self, work: Path, script: str) -> list[str]:
        bwrap, uv = shutil.which("bwrap"), shutil.which("uv")
        if bwrap is None or uv is None:
            raise SandboxError("bwrap and uv must be installed")
        argv = [bwrap, "--unshare-all", "--share-net", "--die-with-parent", "--new-session"]
        argv += ["--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc"]
        for name in _LINKS:
            argv += ["--symlink", f"usr/{name}", f"/{name}"]
        argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/run"]
        resolver = os.path.realpath("/etc/resolv.conf")
        if resolver.startswith("/run/"):
            argv += ["--ro-bind-try", resolver, resolver]
        argv += ["--bind", str(work.resolve()), "/work", "--bind", str(self.cache), "/cache"]
        argv += ["--ro-bind", os.path.realpath(uv), "/opt/uv", "--clearenv", "--chdir", "/work"]
        for name, value in {
            "PATH": "/opt:/usr/local/bin:/usr/bin:/bin",
            "HOME": "/tmp",
            "LANG": "C.UTF-8",
            "UV_CACHE_DIR": "/cache/uv",
            "UV_PYTHON_INSTALL_DIR": "/cache/python",
            "UV_LINK_MODE": "copy",
            # Without this, a repository with no .python-version gets the newest Python, which may
            # have no wheels yet. Compiling numpy and pandas on every core used up the memory.
            "UV_PYTHON": "3.12",
            "UV_CONCURRENT_BUILDS": "1",
            "CARGO_BUILD_JOBS": "4",
            "MAKEFLAGS": "-j4",
            "PRE_COMMIT_HOME": "/cache/pre-commit",
        }.items():
            argv += ["--setenv", name, value]
        return [*argv, "/usr/bin/bash", "-c", script]

    async def run(self, work: Path, script: str, timeout: float) -> ProcessResult:
        """Run a script written in this package, never one from a model, in ``work``."""
        self.cache.mkdir(parents=True, exist_ok=True)
        return await self._run(self.argv(work, script), work, dict(os.environ), timeout)
