"""Finite optional publication, isolated from native source queues and DBs.

No monitoring module is imported in the native parent. One nonblocking slot
owns at most one transient worker; there is no backlog and no retry of uncertain
publication. All filesystem/publication work happens outside the source thread.
"""
from __future__ import annotations

import atexit
import ctypes
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid

MAX_INPUT_BYTES = 32768
MAX_OUTPUT_BYTES = 8192
_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,119}\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")


def _bounded(value, depth=0, budget=None):
    budget = [256] if budget is None else budget
    budget[0] -= 1
    if budget[0] < 0 or depth > 8:
        raise ValueError("OPTIONAL_REPORT_INPUT_BOUND")
    if value is None or type(value) in (bool, int):
        return
    if type(value) is str:
        if len(value) > 4096:
            raise ValueError("OPTIONAL_REPORT_INPUT_BOUND")
        return
    if type(value) in (tuple, list) and len(value) <= 48:
        for item in value:
            _bounded(item, depth+1, budget)
        return
    if type(value) is dict and len(value) <= 48 and all(type(k) is str and len(k) <= 90 for k in value):
        for item in value.values():
            _bounded(item, depth+1, budget)
        return
    raise ValueError("OPTIONAL_REPORT_INPUT_BOUND")


def _code(exc):
    message = str(exc)
    return message if type(exc) is ValueError and _CODE.fullmatch(message) else "OPTIONAL_REPORT_CALLBACK_FAILURE"


def _safe_root(root, protected_roots=()):
    raw = Path(root).absolute()
    raw_protected = [Path(item).absolute() for item in protected_roots]
    # Inspect unnormalized aliases first: collapsing link/.. before checking the
    # link could otherwise conceal a traversal into an unrelated protected root.
    for path in (raw, *raw_protected):
        for member in (path, *path.parents):
            if member.exists() or member.is_symlink():
                info = member.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise ValueError("OPTIONAL_REPORT_CLEANUP_PATH_UNSAFE")
    p = Path(os.path.abspath(raw))
    for item in raw_protected:
        protected = Path(os.path.abspath(item))
        if p == protected or p.is_relative_to(protected) or protected.is_relative_to(p):
            raise ValueError("OPTIONAL_REPORT_CLEANUP_PATH_UNSAFE")
    return p


def _prepare_namespace(root, token, protected_roots):
    p = _safe_root(root, protected_roots)
    if not p.is_dir():
        raise ValueError("OPTIONAL_REPORT_ROOT_MISSING")
    namespace = p/(".optional-report-"+token+".d")
    namespace.mkdir(mode=0o700)  # exclusive; collision never authorizes cleanup
    info = namespace.lstat()
    return dict(path=str(namespace), device=info.st_dev, inode=info.st_ino)


def _owned_temp_cleanup(root, token, ownership, protected_roots=()):
    # Only an exclusively created namespace with the original object identity
    # grants cleanup authority. Random names alone never prove ownership.
    p = _safe_root(root, protected_roots)
    namespace = p/(".optional-report-"+token+".d")
    if type(ownership) is not dict or ownership.get("path") != str(namespace):
        raise ValueError("OPTIONAL_REPORT_CLEANUP_OWNERSHIP")
    try:
        info = namespace.lstat()
    except FileNotFoundError:
        return
    if (not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400 or
            info.st_dev != ownership.get("device") or info.st_ino != ownership.get("inode")):
        raise ValueError("OPTIONAL_REPORT_CLEANUP_OWNERSHIP")
    # A native publisher may be terminated between atomic link and unlink;
    # deleting its owned temporary link never deletes the published report.
    candidate = namespace/"pending"
    try:
        pending = candidate.lstat()
    except FileNotFoundError:
        pending = None
    if pending is not None:
        if not stat.S_ISREG(pending.st_mode):
            raise ValueError("OPTIONAL_REPORT_CLEANUP_PATH_UNSAFE")
        candidate.unlink()
    # Unexpected contents are preserved: rmdir fails rather than recursive delete.
    namespace.rmdir()


def _windows_job(process):
    """Parent-owned kill-on-close job; fail optional work if unavailable."""
    if os.name != "nt":
        return None
    from ctypes import wintypes
    class Basic(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                    ("flags", wintypes.DWORD), ("minimum", ctypes.c_size_t),
                    ("maximum", ctypes.c_size_t), ("active", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                    ("scheduling", wintypes.DWORD)]
    class IO(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in
                    ("reads", "writes", "other", "read_bytes", "write_bytes", "other_bytes")]
    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", IO), ("process_memory", ctypes.c_size_t),
                    ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t),
                    ("peak_job", ctypes.c_size_t)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise OSError("optional worker job unavailable")
    info = Extended(); info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    try:
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError("optional worker job limit unavailable")
        if not kernel.AssignProcessToJobObject(handle, wintypes.HANDLE(int(process._handle))):
            raise OSError("optional worker job assignment unavailable")
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    return (kernel, handle)


class OptionalReportIsolation:
    """No native waits: submit returns immediately or drops when already busy.

    A failed/uncertain publication permanently degrades this optional instance;
    it never changes source success, restarts a worker, or reuses a claim.
    """
    def __init__(self, *, timeout_seconds=1.0):
        if type(timeout_seconds) not in (int, float) or not 0.05 <= timeout_seconds <= 5:
            raise ValueError("OPTIONAL_REPORT_DEADLINE")
        self.timeout_seconds = float(timeout_seconds)
        self._lock = threading.Lock()
        self._thread = None
        self._process = None
        self._closed = False
        self._cancel = False
        self._failed = False
        # Lifecycle phase of the single worker: a cancel during the cleanup
        # phase must not downgrade an already published result (r273).
        self._phase = "idle"
        self._cancel_phase = "publish"
        # The completed publication verdict is recorded before janitorial
        # cleanup starts, so cleanup can never consume or corrupt it (r273).
        self._published_result = None
        self._started = None
        self._health = dict(status="IDLE", reason=None, dropped=0, worker_pid=None)
        atexit.register(self.close)

    @property
    def health(self):
        with self._lock:
            if (self._health["status"] == "IN_FLIGHT" and self._phase == "publish"
                    and self._started is not None and
                    time.monotonic()-self._started > self.timeout_seconds+1.25):
                self._failed = True; self._cancel = True
                self._health = dict(status="DEGRADED", reason="OPTIONAL_REPORT_DEADLINE_UNCONFIRMED",
                                    worker_pid=self._health.get("worker_pid"), dropped=self._health["dropped"])
            result = dict(self._health)
            if "result" in result:
                result["result"] = dict(result["result"])
            return result

    def poll(self):
        return self.health

    def submit(self, operation, kwargs):
        try:
            if operation not in ("warehouse", "realtime", "daily_status") or type(kwargs) is not dict:
                raise ValueError("OPTIONAL_REPORT_OPERATION")
            _bounded(kwargs)
            protected = kwargs.get("protected_roots", [])
            if type(protected) is not list or len(protected) > 16 or any(type(x) is not str for x in protected):
                raise ValueError("OPTIONAL_REPORT_INPUT_BOUND")
            protected = tuple(protected)
            if "protected_root" in kwargs:
                if type(kwargs["protected_root"]) is not str:
                    raise ValueError("OPTIONAL_REPORT_INPUT_BOUND")
                protected += (kwargs["protected_root"],)
            token = uuid.uuid4().hex
            body = dict(operation=operation, kwargs=kwargs, token=token)
            raw = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            if len(raw) > MAX_INPUT_BYTES:
                raise ValueError("OPTIONAL_REPORT_INPUT_BOUND")
        except Exception as exc:
            with self._lock:
                self._failed = True
                self._health.update(status="DEGRADED", reason=_code(exc))
            return False
        # Never queue or wait for a reporter's filesystem, subprocess or lock.
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._closed or self._failed:
                return False
            if self._thread is not None and self._thread.is_alive():
                self._health["dropped"] += 1
                self._health["reason"] = "OPTIONAL_REPORT_BUSY_DROPPED"
                return False
            self._started = time.monotonic()
            self._health = dict(status="IN_FLIGHT", reason=None, worker_pid=None, dropped=self._health["dropped"])
            thread = threading.Thread(target=self._run, args=(raw, kwargs.get("report_root", kwargs.get("output_root")), token, protected),
                                      name="atlas-optional-report", daemon=True)
            self._thread = thread
            try:
                thread.start()
            except Exception:
                self._failed = True
                self._health = dict(status="DEGRADED", reason="OPTIONAL_REPORT_WORKER_START", worker_pid=None, dropped=self._health["dropped"])
                return False
            return True
        finally:
            self._lock.release()

    def _worker_command(self):
        return [sys.executable, "-I", str(Path(__file__).resolve()), "--worker", str(os.getpid())]

    def _command(self):
        return self._worker_command()

    def _cleanup_namespace(self, root, token, ownership, protected_roots):
        process = None; job = None
        request = dict(operation="_cleanup", token=token, kwargs={}, namespace=ownership,
                       report_root=root, protected_roots=list(protected_roots))
        try:
            process = subprocess.Popen(self._worker_command(), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True)
            with self._lock:
                self._process = process
            job = _windows_job(process)
            raw = json.dumps(request, separators=(",", ":")).encode()+b"\n"
            output, _ = process.communicate(raw, timeout=1)
            response = json.loads(output)
            if (len(output) > MAX_OUTPUT_BYTES or process.returncode != 0 or
                    response.get("status") != "CLEANED"):
                raise ValueError("OPTIONAL_REPORT_TEMP_CLEANUP_UNCONFIRMED")
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=1)
                for stream in (process.stdin, process.stdout):
                    if stream is not None:
                        stream.close()
            if job is not None:
                job[0].CloseHandle(job[1])

    def _run(self, raw, report_root, token, protected_roots):
        process = None; timer = None; job = None; ownership = None
        expired = threading.Event()
        result = dict(status="DEGRADED", reason="OPTIONAL_REPORT_WORKER_FAILURE")
        cleanup_status = None
        started = time.monotonic()
        with self._lock:
            # Each run is one publication: never let a previous run's pinned
            # verdict leak into this one.
            self._published_result = None
            self._phase = "publish"
        def expire():
            expired.set()
            if process is not None and process.poll() is None:
                try: process.kill()
                except OSError: pass
        try:
            if report_root is None:
                raise ValueError("OPTIONAL_REPORT_ROOT_MISSING")
            ownership = _prepare_namespace(report_root, token, protected_roots)
            request = json.loads(raw)
            request["namespace"] = ownership
            raw = json.dumps(request, separators=(",", ":")).encode()
            if len(raw) > MAX_INPUT_BYTES:
                raise ValueError("OPTIONAL_REPORT_INPUT_BOUND")
            with self._lock:
                if self._cancel:
                    raise ValueError("OPTIONAL_REPORT_TIMEOUT")
            process = subprocess.Popen(self._command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, close_fds=True)
            with self._lock:
                self._process = process
                cancelled = self._cancel
                self._health["worker_pid"] = process.pid
            if cancelled or time.monotonic()-started >= self.timeout_seconds:
                expire()
                raise ValueError("OPTIONAL_REPORT_TIMEOUT")
            job = _windows_job(process)
            timer = threading.Timer(max(0.001, self.timeout_seconds-(time.monotonic()-started)), expire)
            timer.daemon = True; timer.start()
            process.stdin.write(raw+b"\n"); process.stdin.close()
            output = process.stdout.read(MAX_OUTPUT_BYTES+1)
            if len(output) > MAX_OUTPUT_BYTES:
                if process.poll() is None:
                    process.kill()
                raise ValueError("OPTIONAL_REPORT_OUTPUT_BOUND")
            process.wait(timeout=max(0.05, self.timeout_seconds))
            if expired.is_set():
                raise ValueError("OPTIONAL_REPORT_TIMEOUT")
            if process.returncode != 0:
                raise ValueError("OPTIONAL_REPORT_WORKER_EXIT")
            response = json.loads(output.decode("utf-8"))
            if (type(response) is not dict or response.get("schema") != "aql.optional-report.worker.v1" or
                    set(response) not in ({"schema", "status", "result"}, {"schema", "status", "reason"})):
                raise ValueError("OPTIONAL_REPORT_WORKER_SCHEMA")
            if response.get("status") == "PUBLISHED":
                published = response.get("result")
                if type(published) is not dict or set(published)-{"name", "sha256", "sequence", "replay", "original_observation_preserved"}:
                    raise ValueError("OPTIONAL_REPORT_WORKER_SCHEMA")
                if (type(published.get("name")) is not str or
                    not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", published["name"]) or
                    not _HEX.fullmatch(str(published.get("sha256")))):
                    raise ValueError("OPTIONAL_REPORT_WORKER_SCHEMA")
                if ("sequence" in published and (type(published["sequence"]) is not int or published["sequence"] < 0)):
                    raise ValueError("OPTIONAL_REPORT_WORKER_SCHEMA")
                if any(key in published and type(published[key]) is not bool for key in ("replay", "original_observation_preserved")):
                    raise ValueError("OPTIONAL_REPORT_WORKER_SCHEMA")
                result = dict(status="PUBLISHED", reason=None, result=published)
            elif response.get("status") == "DEGRADED" and _CODE.fullmatch(str(response.get("reason"))):
                result = dict(status="DEGRADED", reason=response["reason"])
            else:
                raise ValueError("OPTIONAL_REPORT_WORKER_SCHEMA")
            with self._lock:
                # Pin the publication verdict the moment the worker's response
                # is verified; everything after this point is janitorial and
                # can never downgrade it (r274 M01).
                self._published_result = dict(result)
                self._phase = "cleanup"
        except Exception as exc:
            result = dict(status="DEGRADED", reason="OPTIONAL_REPORT_TIMEOUT" if expired.is_set() else _code(exc))
        finally:
            if timer is not None:
                timer.cancel()
            if process is not None:
                if process.poll() is None:
                    try: process.kill()
                    except OSError: pass
                try: process.wait(timeout=1)
                except (subprocess.SubprocessError, OSError):
                    if self._published_result is None:
                        result = dict(status="DEGRADED", reason="OPTIONAL_REPORT_REAP_UNCONFIRMED")
                    else:
                        cleanup_status = "OPTIONAL_REPORT_REAP_UNCONFIRMED"
                for stream in (process.stdin, process.stdout):
                    if stream is not None:
                        try: stream.close()
                        except OSError: pass
            if job is not None:
                job[0].CloseHandle(job[1])
            with self._lock:
                if self._published_result is None:
                    self._published_result = dict(result)
                self._phase = "cleanup"
            if ownership is not None and (process is None or process.poll() is not None):
                try: self._cleanup_namespace(report_root, token, ownership, protected_roots)
                except Exception:
                    # Cleanup is janitorial and isolated from the publication
                    # verdict: a published report stays published, and the
                    # unconfirmed cleanup is surfaced as its own status (r273).
                    cleanup_status = "OPTIONAL_REPORT_TEMP_CLEANUP_UNCONFIRMED"
            with self._lock:
                self._process = None
                self._phase = "done"
                pinned = self._published_result
                if pinned is not None and pinned.get("status") == "PUBLISHED":
                    # The verified publication stands; cleanup/reap issues are
                    # surfaced only as cleanup_status (r273/r274 M01).
                    result = dict(pinned)
                elif (self._failed and result["status"] == "PUBLISHED"
                        and self._cancel_phase == "publish"):
                    result = dict(status="DEGRADED", reason=self._health.get("reason") or "OPTIONAL_REPORT_DEADLINE_UNCONFIRMED")
                if result["status"] == "DEGRADED":
                    self._failed = True
                self._health = dict(result, worker_pid=None, dropped=self._health["dropped"])
                if cleanup_status is not None:
                    self._health["cleanup_status"] = cleanup_status

    def close(self, timeout_seconds=1.5):
        with self._lock:
            self._closed = True
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0, min(float(timeout_seconds), 2)))
        with self._lock:
            if thread is not None and thread.is_alive():
                self._cancel = True
                self._cancel_phase = self._phase
            process = self._process
        if process is not None and process.poll() is None:
            try: process.kill()
            except OSError: pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.2)
        with self._lock:
            if thread is not None and thread.is_alive():
                pending = self._published_result
                # cleanup and done are both post-verdict phases: a pinned
                # publication is never downgraded there (r275 M01-B).
                if (self._cancel_phase in ("cleanup", "done") and pending is not None
                        and pending.get("status") == "PUBLISHED"):
                    # The publication verdict was already reached; only the
                    # janitorial cleanup is outstanding. Keep the publication
                    # status and surface the cleanup warning separately (r273).
                    self._health = dict(pending, worker_pid=None,
                                        dropped=self._health["dropped"],
                                        cleanup_status="OPTIONAL_REPORT_TEMP_CLEANUP_UNCONFIRMED")
                else:
                    self._failed = True
                    self._health.update(status="DEGRADED", reason="OPTIONAL_REPORT_CLEANUP_UNCONFIRMED")
        try: atexit.unregister(self.close)
        except Exception: pass


def _worker_main(parent_pid):
    # A direct Linux child cannot outlive a dead source process. On Windows the
    # supervisor assigns its worker to a parent-owned kill-on-close job.
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent_pid:
            return 3
    source = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(source), str(source.parent), str(source.parent/"tools")]
    try:
        raw = sys.stdin.buffer.readline(MAX_INPUT_BYTES+2)
        if len(raw) > MAX_INPUT_BYTES+1:
            raise ValueError("OPTIONAL_REPORT_INPUT_BOUND")
        request = json.loads(raw.decode("utf-8"))
        _bounded(request)
        token = request.get("token")
        if not re.fullmatch(r"[0-9a-f]{32}", str(token)):
            raise ValueError("OPTIONAL_REPORT_TOKEN")
        kwargs = request["kwargs"]
        ownership = request.get("namespace")
        if request.get("operation") == "_cleanup":
            _owned_temp_cleanup(request["report_root"], token, ownership, request.get("protected_roots", ()))
            sys.stdout.buffer.write(b'{"schema":"aql.optional-report.worker.v1","status":"CLEANED"}\n')
            sys.stdout.buffer.flush()
            return 0
        if type(ownership) is not dict or type(ownership.get("path")) is not str:
            raise ValueError("OPTIONAL_REPORT_CLEANUP_OWNERSHIP")
        if request.get("operation") == "warehouse":
            from aql.warehouse.producer_report import publish_bounded
            if kwargs.get("code_sha256") is None:
                import hashlib
                import importlib
                module_name = {"DAILY":"aql.warehouse.daily", "HISTORY":"aql.warehouse.full_history"}.get(kwargs.get("lane"))
                if module_name is None:
                    raise ValueError("OPTIONAL_REPORT_OPERATION")
                module = importlib.import_module(module_name)
                with open(module.__file__, "rb") as code_file:
                    code = code_file.read(65537)
                if len(code) > 65536:
                    raise ValueError("OPTIONAL_REPORT_INPUT_BOUND")
                kwargs["code_sha256"] = hashlib.sha256(code).hexdigest()
            result = publish_bounded(**kwargs, _isolation_token=token, _isolation_directory=ownership["path"])
        elif request.get("operation") == "realtime":
            from tools.realtime_market_feed.producer_report import publish_isolated
            result = publish_isolated(**kwargs, _isolation_token=token, _isolation_directory=ownership["path"])
        elif request.get("operation") == "daily_status":
            from tools.atlas_daily_status import publish_observation
            result = publish_observation(**kwargs, _isolation_token=token, _isolation_directory=ownership["path"])
        else:
            raise ValueError("OPTIONAL_REPORT_OPERATION")
        if type(result) is not dict:
            raise ValueError("OPTIONAL_REPORT_CALLBACK_RESULT")
        result = {key: result[key] for key in ("name", "sha256", "sequence", "replay", "original_observation_preserved") if key in result}
        body = dict(schema="aql.optional-report.worker.v1", status="PUBLISHED", result=result)
    except Exception as exc:
        body = dict(schema="aql.optional-report.worker.v1", status="DEGRADED", reason=_code(exc))
    output = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(output) > MAX_OUTPUT_BYTES:
        output = b'{"schema":"aql.optional-report.worker.v1","status":"DEGRADED","reason":"OPTIONAL_REPORT_OUTPUT_BOUND"}'
    sys.stdout.buffer.write(output+b"\n"); sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--worker":
        raise SystemExit(2)
    raise SystemExit(_worker_main(int(sys.argv[2])))
