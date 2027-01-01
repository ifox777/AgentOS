"""Explicit bounded local subprocess adapter; no shell or inherited credentials."""
from dataclasses import dataclass
from pathlib import Path
import os, signal, subprocess, selectors, sys, time

@dataclass(frozen=True)
class ProcessRequest:
    argv: tuple[str, ...]
    cwd: str
    env: dict[str, str]
    timeout: float = 30

@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stdout: str
    stderr: str


# Isolated interpreter receives only the read descriptor, not the grant writer.
# EOF (including a dead parent) exits before exec, so no user argv executes.
_GATE = """
import os, sys
fd = int(sys.argv[1])
try:
    granted = os.read(fd, 1)
finally:
    os.close(fd)
if granted != b'G':
    raise SystemExit(125)
argv = sys.argv[2:]
os.execve(argv[0], argv, os.environ)
"""


def run(request: ProcessRequest, on_spawn=None, on_grant=None) -> ProcessResult:
    if not request.argv:
        raise ValueError('empty command')
    if not 0 < request.timeout <= 300:
        raise ValueError('timeout outside allowed bounds')
    if (on_spawn is None) != (on_grant is None):
        raise ValueError('gated launch requires both durable callbacks')
    buffers = [bytearray(), bytearray()]
    selector = selectors.DefaultSelector()
    p = None
    read_fd = write_fd = None
    deadline = time.monotonic() + request.timeout
    try:
        # Legacy explicit subprocess calls still execute directly. The runtime
        # path requires a receipt callback to approve a gated spawn.
        argv = request.argv
        kwargs = {}
        if on_spawn is not None:
            read_fd, write_fd = os.pipe()
            argv = (sys.executable, "-I", "-S", "-c", _GATE, str(read_fd), *argv)
            kwargs["pass_fds"] = (read_fd,)
        p = subprocess.Popen(argv, cwd=request.cwd, env=request.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=True, **kwargs)
        if read_fd is not None:
            os.close(read_fd)
            read_fd = None
        for stream, buf in zip((p.stdout, p.stderr), buffers):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, buf)
        if on_spawn is not None:
            # Callback must return true only after the receipt transaction commits.
            if on_spawn(p.pid) is not True:
                raise ValueError("launch receipt was not confirmed")
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(request.argv, request.timeout)
            # Record authorization intent before writing the grant byte. A
            # committed PID alone is not proof that the wrapper could exec.
            if on_grant(p.pid) is not True:
                raise ValueError("launch authorization was not confirmed")
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(request.argv, request.timeout)
            os.write(write_fd, b"G")
            os.close(write_fd)
            write_fd = None
        while selector.get_map() or p.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(request.argv, request.timeout)
            for key, _ in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                else:
                    key.data.extend(chunk[:max(0, 1048576-len(key.data))])
        return ProcessResult(p.returncode, *(bytes(buf).decode(errors='replace') for buf in buffers))
    finally:
        for fd in (read_fd, write_fd):
            if fd is not None:
                os.close(fd)
        if p is not None:
            try: os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            p.wait()
            p.stdout.close(); p.stderr.close()
        selector.close()


def codex(binary: str, args: tuple[str, ...], cwd: str, env: dict[str, str], *, trusted: bool = False, hooks: bool = False) -> ProcessResult:
    if not trusted: raise ValueError('Codex execution requires explicit trust')
    if hooks: raise ValueError('Codex hooks are unsupported and cannot be enabled safely')
    if not Path(binary).is_absolute(): raise ValueError('Codex binary must be an absolute path')
    return run(ProcessRequest((binary, *args), cwd, env))
