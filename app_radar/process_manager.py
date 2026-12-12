"""Run project-owned subprocesses in an auditable, cleanable process session."""

from __future__ import annotations

import ctypes
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

POLL_SECONDS = 0.5
DEFAULT_SHUTDOWN_SECONDS = 4.0


class ManagedProcessInterrupted(SystemExit):
    """Raised after the owned child has been shut down on a task signal."""

    def __init__(self, signum: int):
        self.signum = signum
        super().__init__(128 + signum)


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: int
    pgid: int
    started: str
    name: str


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_journal() -> Path:
    return Path(__file__).resolve().parents[1] / "logs" / "process-lifecycle.jsonl"


def _append_event(path: Path, event: Mapping[str, Any]) -> None:
    payload = {"at": _utc_now(), **event}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        # A full or unavailable log volume must not prevent process cleanup.
        print(
            "[process journal unavailable] path={} reason={}".format(path, type(exc).__name__),
            file=sys.stderr,
        )


def _process_path(pid: int, fallback: str) -> str:
    """Return the executable path where the OS exposes it without argv data."""
    proc_exe = Path("/proc") / str(pid) / "exe"
    if proc_exe.exists():
        try:
            return str(proc_exe.resolve())
        except OSError:
            pass
    if sys.platform == "darwin":
        try:
            libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
            proc_pidpath = libproc.proc_pidpath
            proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            proc_pidpath.restype = ctypes.c_int
            buffer = ctypes.create_string_buffer(4096)
            length = proc_pidpath(pid, buffer, len(buffer))
            if length > 0:
                return os.fsdecode(buffer.raw[:length].split(b"\0", 1)[0])
        except (OSError, AttributeError):
            pass
    return fallback


def _process_cwd(pid: int, fallback: str) -> Tuple[str, str]:
    """Read a child's actual current directory when lsof can inspect it."""
    if not shutil.which("lsof"):
        return fallback, "inherited launch directory; lsof unavailable"
    try:
        result = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return fallback, "inherited launch directory; cwd inspection failed"
    lines = result.stdout.splitlines()
    for index, line in enumerate(lines):
        if line == "fcwd" and index + 1 < len(lines):
            path_line = lines[index + 1]
            if path_line.startswith("n") and len(path_line) > 1:
                return path_line[1:], "lsof process snapshot"
    return fallback, "inherited launch directory; cwd not exposed by lsof"


def _process_table() -> Optional[Dict[int, ProcessInfo]]:
    """Read process identity without relying on names to select kill targets."""
    if sys.platform != "darwin" and not Path("/proc").is_dir():
        return None
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,pgid=,lstart=,comm="],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None

    table: Dict[int, ProcessInfo] = {}
    for line in result.stdout.splitlines():
        fields = line.split(None, 8)
        if len(fields) < 9:
            continue
        try:
            pid, ppid, pgid = (int(fields[index]) for index in range(3))
        except ValueError:
            continue
        table[pid] = ProcessInfo(
            pid=pid,
            ppid=ppid,
            pgid=pgid,
            started=" ".join(fields[3:8]),
            name=fields[8],
        )
    return table


def _lineage(
    table: Optional[Mapping[int, ProcessInfo]], root_pid: int
) -> Dict[int, Tuple[ProcessInfo, int]]:
    """Return current descendants and their depth, following recorded ancestry."""
    result: Dict[int, Tuple[ProcessInfo, int]] = {}
    if table is None:
        return result
    children: Dict[int, List[ProcessInfo]] = {}
    for info in table.values():
        children.setdefault(info.ppid, []).append(info)
    frontier = [(root_pid, 0)]
    seen = {root_pid}
    while frontier:
        parent_pid, parent_depth = frontier.pop(0)
        for info in children.get(parent_pid, []):
            if info.pid in seen:
                continue
            seen.add(info.pid)
            result[info.pid] = (info, parent_depth + 1)
            frontier.append((info.pid, parent_depth + 1))
    return result


def _port_listeners(port: Optional[int]) -> Optional[List[int]]:
    if port is None or not shutil.which("lsof"):
        return None
    try:
        result = subprocess.run(
            ["lsof", "-nP", "-iTCP:{}".format(port), "-sTCP:LISTEN", "-t"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode not in (0, 1):
        return None
    return sorted({int(value) for value in result.stdout.split() if value.isdigit()})


def _same_process(
    pid: int, expected_start: str, table: Optional[Mapping[int, ProcessInfo]]
) -> bool:
    if table is None:
        return False
    current = table.get(pid)
    return current is not None and current.started == expected_start


def _wait_for_exit(
    pid: int,
    expected_start: str,
    timeout_seconds: float,
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while True:
        table = _process_table()
        if table is None:
            if time.monotonic() >= deadline:
                return False
            time.sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))
            continue
        if not _same_process(pid, expected_start, table):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))


def _signal_owned(
    pid: int,
    expected_start: str,
    signum: int,
    *,
    journal: Path,
    session_id: str,
    purpose: str,
) -> bool:
    # Re-read identity immediately before signaling so a recycled PID is never
    # mistaken for a process created by this run.
    table = _process_table()
    if table is None or not _same_process(pid, expected_start, table):
        return False
    try:
        os.kill(pid, signum)
    except ProcessLookupError:
        return False
    except PermissionError as exc:
        _append_event(
            journal,
            {
                "event": "signal_failed",
                "session_id": session_id,
                "purpose": purpose,
                "pid": pid,
                "signal": signal.Signals(signum).name,
                "reason": type(exc).__name__,
            },
        )
        return False
    _append_event(
        journal,
        {
            "event": "signal_sent",
            "session_id": session_id,
            "purpose": purpose,
            "pid": pid,
            "process_name": table[pid].name,
            "signal": signal.Signals(signum).name,
        },
    )
    return True


def _discover_descendants(
    root_pid: int,
    root_pgid: Optional[int],
    known: Dict[int, Dict[str, Any]],
    *,
    cwd: str,
    journal: Path,
    session_id: str,
    purpose: str,
) -> Optional[Dict[int, Tuple[ProcessInfo, int]]]:
    table = _process_table()
    if table is None:
        return None
    descendants = _lineage(table, root_pid)
    if root_pgid is not None:
        for pid, info in table.items():
            if pid == root_pid or info.pgid != root_pgid or pid in descendants:
                continue
            # A child may be reparented after its parent exits. The inherited
            # process group remains a safe scope for this task's children.
            descendants[pid] = (info, 1)
    for pid, (info, depth) in descendants.items():
        if pid not in known:
            child_cwd, child_cwd_basis = _process_cwd(pid, cwd)
            record = {
                "pid": pid,
                "ppid": info.ppid,
                "pgid": info.pgid,
                "started": info.started,
                "process_name": info.name,
                "launch_path": _process_path(pid, info.name),
                "cwd": child_cwd,
                "cwd_basis": child_cwd_basis,
                "depth": depth,
            }
            known[pid] = record
            _append_event(
                journal,
                {
                    "event": "child_discovered",
                    "session_id": session_id,
                    "purpose": purpose,
                    **record,
                },
            )
    return descendants


def _cleanup_owned_processes(
    process: subprocess.Popen,
    known: Dict[int, Dict[str, Any]],
    *,
    root_pgid: Optional[int],
    root_path: str,
    cwd: str,
    journal: Path,
    session_id: str,
    purpose: str,
    first_signal: int,
    shutdown_seconds: float,
    port: Optional[int],
    initial_port_listeners: Optional[Sequence[int]],
    communicate,
) -> List[Dict[str, Any]]:
    """Ask the root to stop, then close confirmed descendants individually."""
    descendants = _discover_descendants(
        process.pid,
        root_pgid,
        known,
        cwd=cwd,
        journal=journal,
        session_id=session_id,
        purpose=purpose,
    )
    if descendants is None:
        descendants = {}

    root_alive = process.poll() is None
    if root_alive:
        try:
            process.send_signal(first_signal)
            _append_event(
                journal,
                {
                    "event": "signal_sent",
                    "session_id": session_id,
                    "purpose": purpose,
                    "pid": process.pid,
                    "process_name": Path(root_path).name,
                    "signal": signal.Signals(first_signal).name,
                },
            )
        except ProcessLookupError:
            pass
        try:
            communicate(timeout=shutdown_seconds)
        except subprocess.TimeoutExpired:
            pass
        except (OSError, ValueError):
            pass

    # Re-snapshot after the parent's normal shutdown window. Children are
    # stopped deepest-first, so browser processes precede their control driver.
    descendants = _discover_descendants(
        process.pid,
        root_pgid,
        known,
        cwd=cwd,
        journal=journal,
        session_id=session_id,
        purpose=purpose,
    )
    if descendants is None:
        descendants = {}
    pending: List[Tuple[int, int, str]] = []
    for pid, (info, depth) in descendants.items():
        pending.append((depth, pid, info.started))

    # Include already observed children which have since been reparented. Their
    # recorded start time is checked before any signal is sent.
    current_table = _process_table()
    for pid, record in known.items():
        if pid in descendants:
            continue
        if _same_process(pid, str(record["started"]), current_table):
            pending.append((int(record.get("depth", 1)), pid, str(record["started"])))

    pending.sort(reverse=True)
    for _depth, pid, started in pending:
        if pid == process.pid:
            continue
        sent = _signal_owned(
            pid,
            started,
            signal.SIGTERM,
            journal=journal,
            session_id=session_id,
            purpose=purpose,
        )
        if not sent:
            continue
        if not _wait_for_exit(pid, started, min(1.0, shutdown_seconds)):
            _signal_owned(
                pid,
                started,
                signal.SIGKILL,
                journal=journal,
                session_id=session_id,
                purpose=purpose,
            )
            _wait_for_exit(pid, started, 1.0)

    # The root already received a graceful signal above. Escalate only after
    # the wait and after verifying that this exact process is still present.
    if process.poll() is None:
        try:
            process.kill()
            _append_event(
                journal,
                {
                    "event": "signal_sent",
                    "session_id": session_id,
                    "purpose": purpose,
                    "pid": process.pid,
                    "process_name": Path(root_path).name,
                    "signal": "SIGKILL",
                },
            )
        except ProcessLookupError:
            pass
        try:
            communicate(timeout=1.0)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass

    # Drain any pipe that was kept open by a child, after that child has been
    # stopped. This preserves the parent's captured output on failure paths.
    try:
        communicate(timeout=1.0)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass

    final_table = _process_table()
    remaining: List[Dict[str, Any]] = []
    if process.poll() is None:
        root_info = final_table.get(process.pid) if final_table is not None else None
        remaining.append(
            {
                "pid": process.pid,
                "ppid": root_info.ppid if root_info else None,
                "process_name": root_info.name if root_info else Path(root_path).name,
                "cwd": cwd,
                "purpose": purpose,
                "launch_path": root_path,
                "reason": "still present after graceful shutdown and confirmed escalation",
            }
        )
    final_descendants = _lineage(final_table, process.pid)
    for pid, (info, _depth) in final_descendants.items():
        remaining.append(
            {
                "pid": pid,
                "ppid": info.ppid,
                "process_name": info.name,
                "cwd": cwd,
                "purpose": purpose,
                "launch_path": _process_path(pid, info.name),
                "reason": "owned descendant remained after graceful shutdown",
            }
        )
    for pid, record in known.items():
        if pid in {item["pid"] for item in remaining}:
            continue
        if final_table is None:
            remaining.append(
                {
                    "pid": pid,
                    "ppid": record["ppid"],
                    "process_name": record["process_name"],
                    "cwd": record["cwd"],
                    "purpose": purpose,
                    "launch_path": record.get("launch_path", record["process_name"]),
                    "reason": "process snapshot failed; current state cannot be verified safely",
                }
            )
        elif _same_process(pid, str(record["started"]), final_table):
            remaining.append(
                {
                    "pid": pid,
                    "ppid": record["ppid"],
                    "process_name": record["process_name"],
                    "cwd": record["cwd"],
                    "purpose": purpose,
                    "launch_path": record.get("launch_path", record["process_name"]),
                    "reason": "recorded process remained after shutdown",
                }
            )

    if final_table is None:
        remaining.append(
            {
                "pid": None,
                "ppid": None,
                "process_name": "process tree verification unavailable",
                "cwd": cwd,
                "purpose": purpose,
                "launch_path": "unknown",
                "reason": "the final process snapshot failed; descendant exit cannot be confirmed",
            }
        )

    listeners = _port_listeners(port)
    if port is not None and (listeners is None or initial_port_listeners is None):
        remaining.append(
            {
                "pid": None,
                "ppid": None,
                "process_name": "port check unavailable",
                "cwd": cwd,
                "purpose": purpose,
                "launch_path": "unknown",
                "reason": "lsof is unavailable or the port query failed",
                "port": port,
                "ownership_confirmed": False,
            }
        )
    elif listeners is not None:
        initial = set(initial_port_listeners or [])
        newly_listening = [pid for pid in listeners if pid not in initial]
        for pid in newly_listening:
            if any(item["pid"] == pid for item in remaining):
                continue
            info = final_table.get(pid) if final_table is not None else None
            remaining.append(
                {
                    "pid": pid,
                    "ppid": info.ppid if info else None,
                    "process_name": info.name if info else "unknown",
                    "cwd": cwd if pid in known else "unknown; not owned by this task",
                    "purpose": purpose
                    if pid in known
                    else "listener appeared during task; ownership unconfirmed",
                    "launch_path": _process_path(pid, info.name) if info else "unknown",
                    "reason": "port remained listening after managed task exit",
                    "port": port,
                    "ownership_confirmed": pid in known,
                }
            )

    _append_event(
        journal,
        {
            "event": "cleanup_complete" if not remaining else "cleanup_incomplete",
            "session_id": session_id,
            "purpose": purpose,
            "root_pid": process.pid,
            "cwd": cwd,
            "port": port,
            "remaining": remaining,
            "port_listeners_after": listeners,
        },
    )
    if remaining:
        for item in remaining:
            print(
                "[cleanup incomplete] pid={pid} name={process_name} path={launch_path} "
                "cwd={cwd} purpose={purpose}: {reason}".format(**item),
                file=sys.stderr,
            )
    return remaining


def run_managed(
    command: Sequence[str],
    *,
    purpose: str,
    cwd: Optional[os.PathLike[str] | str] = None,
    input: Optional[str | bytes] = None,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text: bool = True,
    timeout: Optional[float] = None,
    shutdown_seconds: float = DEFAULT_SHUTDOWN_SECONDS,
    journal: Optional[os.PathLike[str] | str] = None,
    port: Optional[int] = None,
    check: bool = False,
) -> subprocess.CompletedProcess:
    """Run one command and clean its recorded process tree on every exit path."""
    if not command:
        raise ValueError("command must not be empty")
    if not purpose.strip():
        raise ValueError("purpose must explain why the process is started")
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("run_managed must run on the main thread to handle task signals safely")

    command_args = [os.fspath(item) for item in command]
    launch_cwd = str(Path(cwd or os.getcwd()).expanduser().resolve())
    journal_path = Path(journal).expanduser().resolve() if journal else _default_journal()
    session_id = str(uuid.uuid4())
    popen_kwargs: Dict[str, Any] = {
        "args": command_args,
        "cwd": launch_cwd,
        "stdin": subprocess.PIPE if input is not None else None,
        "stdout": stdout,
        "stderr": stderr,
        "text": text,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    root_path = shutil.which(command_args[0]) or command_args[0]
    root_name = Path(root_path).name
    known: Dict[int, Dict[str, Any]] = {}
    deadline = time.monotonic() + timeout if timeout is not None else None
    prior_handlers: Dict[int, Any] = {}
    signal_handler_installed = False
    handled_signals = tuple(
        signum
        for signum in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None))
        if signum is not None
    )
    process: Optional[subprocess.Popen] = None
    process_group: Optional[int] = None
    root_started = "unknown"
    initial_port_listeners: Optional[List[int]] = None
    output = error_output = None
    primary_error: Optional[BaseException] = None
    first_communicate = True

    def communicate(**kwargs):
        nonlocal first_communicate, output, error_output
        if process is None:
            return None, None
        input_value = input if first_communicate else None
        first_communicate = False
        result = process.communicate(input=input_value, **kwargs)
        if result != (None, None):
            output, error_output = result
        return result

    try:
        if threading.current_thread() is threading.main_thread():

            def handle_signal(signum, _frame):
                raise ManagedProcessInterrupted(signum)

            for signum in handled_signals:
                prior_handlers[signum] = signal.getsignal(signum)
                signal.signal(signum, handle_signal)
            signal_handler_installed = True

        initial_port_listeners = _port_listeners(port)
        process = subprocess.Popen(**popen_kwargs)
        try:
            process_group = os.getpgid(process.pid) if os.name == "posix" else None
        except (OSError, ProcessLookupError):
            process_group = None
        table = _process_table()
        if table is not None and process.pid in table:
            root_started = table[process.pid].started
        _append_event(
            journal_path,
            {
                "event": "process_started",
                "session_id": session_id,
                "purpose": purpose,
                "pid": process.pid,
                "ppid": os.getpid(),
                "pgid": process_group,
                "cwd": launch_cwd,
                "process_name": root_name,
                "launch_path": root_path,
                "started": root_started,
                "port": port,
                "port_listeners_before": initial_port_listeners,
                "command": shlex.quote(root_name),
                "supervisor_pid": os.getpid(),
                "supervisor_ppid": os.getppid(),
            },
        )

        while True:
            _discover_descendants(
                process.pid,
                process_group,
                known,
                cwd=launch_cwd,
                journal=journal_path,
                session_id=session_id,
                purpose=purpose,
            )
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(command_args, timeout)
            wait_slice = POLL_SECONDS
            if deadline is not None:
                wait_slice = max(0.01, min(wait_slice, deadline - time.monotonic()))
            try:
                output, error_output = communicate(timeout=wait_slice)
                break
            except subprocess.TimeoutExpired:
                if process.poll() is not None:
                    # Children that inherited a pipe must not keep a completed
                    # task blocked forever; the cleanup below handles them.
                    _discover_descendants(
                        process.pid,
                        process_group,
                        known,
                        cwd=launch_cwd,
                        journal=journal_path,
                        session_id=session_id,
                        purpose=purpose,
                    )
                    if deadline is None:
                        break
    except BaseException as exc:
        primary_error = exc
    finally:
        if signal_handler_installed:
            # A second terminal signal must not interrupt the cleanup itself.
            for signum in handled_signals:
                signal.signal(signum, signal.SIG_IGN)
        try:
            if process is not None and (primary_error is not None or process.poll() is not None):
                first_signal = (
                    signal.SIGTERM
                    if not isinstance(primary_error, ManagedProcessInterrupted)
                    else (
                        signal.SIGINT if primary_error.signum == signal.SIGINT else signal.SIGTERM
                    )
                )
                _cleanup_owned_processes(
                    process,
                    known,
                    root_pgid=process_group,
                    root_path=root_path,
                    cwd=launch_cwd,
                    journal=journal_path,
                    session_id=session_id,
                    purpose=purpose,
                    first_signal=first_signal,
                    shutdown_seconds=shutdown_seconds,
                    port=port,
                    initial_port_listeners=initial_port_listeners,
                    communicate=communicate,
                )
        except Exception as cleanup_error:
            _append_event(
                journal_path,
                {
                    "event": "cleanup_error",
                    "session_id": session_id,
                    "purpose": purpose,
                    "root_pid": process.pid if process is not None else None,
                    "cwd": launch_cwd,
                    "reason": type(cleanup_error).__name__,
                    "message": str(cleanup_error)[:300],
                },
            )
            print(
                "[cleanup incomplete] pid={} name={} path={} cwd={} purpose={}: {}".format(
                    process.pid if process is not None else "unknown",
                    root_name,
                    root_path,
                    launch_cwd,
                    purpose,
                    type(cleanup_error).__name__,
                ),
                file=sys.stderr,
            )
        finally:
            if signal_handler_installed:
                for signum, handler in prior_handlers.items():
                    signal.signal(signum, handler)

    if primary_error is not None:
        if isinstance(primary_error, subprocess.TimeoutExpired):
            raise subprocess.TimeoutExpired(
                command_args,
                timeout,
                output=output,
                stderr=error_output,
            ) from None
        raise primary_error

    if process is None:
        raise RuntimeError("managed process did not start")
    completed = subprocess.CompletedProcess(command_args, process.returncode, output, error_output)
    if check and completed.returncode:
        raise subprocess.CalledProcessError(
            completed.returncode,
            command_args,
            output=completed.stdout,
            stderr=completed.stderr,
        )
    return completed
