"""Explicit bounded local subprocess adapter; no shell or inherited credentials."""
from dataclasses import dataclass
from pathlib import Path
import os, signal, subprocess, selectors, time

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

def run(request: ProcessRequest) -> ProcessResult:
    if not request.argv: raise ValueError('empty command')
    if not 0 < request.timeout <= 300: raise ValueError('timeout outside allowed bounds')
    # Drain pipes while keeping at most one MiB per stream in memory.
    p = subprocess.Popen(request.argv, cwd=request.cwd, env=request.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    buffers = [bytearray(), bytearray()]
    selector = selectors.DefaultSelector()
    for stream, buf in zip((p.stdout, p.stderr), buffers):
        os.set_blocking(stream.fileno(), False)
        selector.register(stream, selectors.EVENT_READ, buf)
    deadline = time.monotonic() + request.timeout
    timed_out = False
    try:
        while selector.get_map() or p.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            for key, _ in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                else:
                    key.data.extend(chunk[:max(0, 1048576-len(key.data))])
        if timed_out: raise subprocess.TimeoutExpired(request.argv, request.timeout)
    finally:
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        p.wait()
        selector.close()
        p.stdout.close(); p.stderr.close()
    return ProcessResult(p.returncode, *(bytes(buf).decode(errors='replace') for buf in buffers))

def codex(binary: str, args: tuple[str, ...], cwd: str, env: dict[str, str], *, trusted: bool = False, hooks: bool = False) -> ProcessResult:
    if not trusted: raise ValueError('Codex execution requires explicit trust')
    if hooks: raise ValueError('Codex hooks are unsupported and cannot be enabled safely')
    if not Path(binary).is_absolute(): raise ValueError('Codex binary must be an absolute path')
    return run(ProcessRequest((binary, *args), cwd, env))
