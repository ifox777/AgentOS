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


class ProcessCancelled(Exception):
    """The worker observed cancellation before spawn or confirmed its own child's exit."""
    def __init__(self, result, grant_sent):
        super().__init__("local process cancelled")
        self.result = result
        self.grant_sent = grant_sent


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


def run(request: ProcessRequest, on_spawn=None, on_grant=None, should_cancel=None) -> ProcessResult:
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
    grant_sent = False
    cancellation_cleanup = False
    next_cancel_check = 0.0

    def decoded():
        return tuple(bytes(buf).decode(errors='replace') for buf in buffers)

    def check_cancel(*, force=False):
        nonlocal cancellation_cleanup, next_cancel_check
        if should_cancel is None:
            return
        now = time.monotonic()
        if not force and now < next_cancel_check:
            return
        next_cancel_check = now + .1
        if should_cancel() is not True:
            return
        if p is None:
            raise ProcessCancelled(None, False)
        # A normal exit that is already observed wins the race. Never signal
        # a stored PID or a process that this worker has already reaped.
        code = p.poll()
        if code is not None and grant_sent:
            return
        if code is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            code = p.wait()
        cancellation_cleanup = True
        if grant_sent and code != -signal.SIGKILL:
            # The child exited on its own before our signal took effect.
            # Continue draining and return its actual normal/failure result.
            return
        raise ProcessCancelled(ProcessResult(code, *decoded()), grant_sent)

    try:
        check_cancel(force=True)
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
        grant_sent = on_spawn is None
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
            check_cancel(force=True)
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(request.argv, request.timeout)
            # Record authorization intent before writing the grant byte. A
            # committed PID alone is not proof that the wrapper could exec.
            if on_grant(p.pid) is not True:
                raise ValueError("launch authorization was not confirmed")
            check_cancel(force=True)
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(request.argv, request.timeout)
            os.write(write_fd, b"G")
            grant_sent = True
            os.close(write_fd)
            write_fd = None
        while selector.get_map() or p.poll() is None:
            check_cancel()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(request.argv, request.timeout)
            for key, _ in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                else:
                    key.data.extend(chunk[:max(0, 1048576-len(key.data))])
        return ProcessResult(p.returncode, *decoded())
    finally:
        for fd in (read_fd, write_fd):
            if fd is not None:
                os.close(fd)
        if p is not None:
            # Cancellation has already waited for the child; avoid signalling
            # its process group again after that wait.
            if not cancellation_cleanup:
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
