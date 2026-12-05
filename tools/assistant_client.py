"""Python client and Godot launcher for the ivoyager_assistant TCP server.

Needs only the protocol (SPECIFICATION.md section 3), not any particular
project, so a project's own test scripts build on it:

    from assistant_client import AssistantClient, GodotLauncher

`AssistantClient` sends requests and batches, with `describe()`, `get()` and
`invoke()` helpers, raising `AssistantError` on an error response.
`GodotLauncher` starts a project on a free port, tied to this Python process,
and reports leaks Godot prints at quit (SPECIFICATION.md section 7.3).
Python 3, stdlib only.
"""

import json
import socket
import subprocess
import sys
import threading
import time
import uuid


DEFAULT_PORT = 29071
CREATE_SUSPENDED = 0x4


def _hold_in_job(proc):
    """Holds `proc`, created suspended, in a job tied to this Python process,
    then resumes it (Windows only; elsewhere returns None).

    A test script that is killed outright (a timeout, a task runner stopping
    it) never reaches its cleanup, and the Godot it launched would run on
    holding its port. A job object that kills its members when its last
    handle closes lets the OS clean up instead. Returns the job, whose handle
    must stay open for as long as Godot should live. If `proc` can't be
    resumed, it is killed and the error raised.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "read_ops", "write_ops", "other_ops",
            "read_bytes", "write_bytes", "other_bytes")]

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("per_process_user_time_limit", ctypes.c_int64),
            ("per_job_user_time_limit", ctypes.c_int64),
            ("limit_flags", wintypes.DWORD),
            ("minimum_working_set_size", ctypes.c_size_t),
            ("maximum_working_set_size", ctypes.c_size_t),
            ("active_process_limit", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority_class", wintypes.DWORD),
            ("scheduling_class", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits),
            ("io", IoCounters),
            ("process_memory_limit", ctypes.c_size_t),
            ("job_memory_limit", ctypes.c_size_t),
            ("peak_process_memory_used", ctypes.c_size_t),
            ("peak_job_memory_used", ctypes.c_size_t),
        ]

    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    handle = wintypes.HANDLE(int(proc._handle))
    try:
        job = kernel32.CreateJobObjectW(None, None)
        limits = ExtendedLimits()
        limits.basic.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = bool(job) and kernel32.SetInformationJobObject(
            wintypes.HANDLE(job), JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits), ctypes.sizeof(limits))
        ok = ok and kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), handle)
        if not ok:
            print("GodotLauncher: could not hold Godot in a job (error %d); it will"
                  " outlive a killed script" % ctypes.get_last_error())
        # Popen keeps no handle to the main thread it created suspended.
        if ntdll.NtResumeProcess(handle) != 0:
            raise OSError("GodotLauncher: could not resume the Godot it launched")
    except BaseException:
        proc.kill()
        raise
    return job


_ports_handed_out = set()
_ports_lock = threading.Lock()


def pick_free_port():
    """A localhost port nothing is listening on now, for a launched instance.

    Never the same port twice in one Python process, so launchers started
    together from several threads cannot be handed one port before any of
    their games has bound it.
    """
    with _ports_lock:
        while True:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            if port not in _ports_handed_out:
                _ports_handed_out.add(port)
                return port


# =============================================================================
# Godot launcher with output capture + leak detection
# =============================================================================

class GodotLauncher:
    """Spawn Godot with captured stdout/stderr; detect leak warnings at quit.

    For test scripts that drive Godot via the Assistant TCP server with a
    --launch-style flag. Without output capture, Godot's quit-time diagnostics
    (RID/ObjectDB/resource leak warnings) flow to a detached console on Windows
    and are invisible to the test, so leaks slip past green test runs.

    Several launchers can run at once when each is given port=0, which
    picks a free port (read it back from launcher.port); the default is the
    config's 29071. Every launch also passes an instance id, and
    check_instance() proves a connected client reached that instance and
    not another one holding the port.

    extra_args go to the engine, before --path; user_args go after the "--"
    separator, where the project reads them with OS.get_cmdline_user_args().

    A launched Godot does not outlive the Python process that launched it,
    even when that process is killed outright (Windows).

    Usage:
        launcher = GodotLauncher(godot_exe, project_dir, port=0)
        launcher.start()
        client = AssistantClient(port=launcher.port)
        client.connect()
        launcher.check_instance(client)
        # ... run TCP test sequence, send quit ...
        launcher.shutdown_and_report()
        if launcher.leaks:
            success = False
    """

    DEFAULT_LEAK_MARKERS = (
        "leaked at exit",
        "resources still in use at exit",
        "were leaked.",
    )

    def __init__(self, godot, project, leak_markers=None, tail_lines=30,
                 extra_args=(), port=DEFAULT_PORT, user_args=()):
        self.godot = godot
        self.project = project
        self.extra_args = list(extra_args)
        self.user_args = list(user_args)
        self.port = port or pick_free_port()
        self.instance_id = uuid.uuid4().hex
        self.leak_markers = tuple(
            m.lower() for m in (leak_markers or self.DEFAULT_LEAK_MARKERS))
        self.tail_lines = tail_lines
        self._proc = None
        self._job = None
        self._captured = []
        self._reader = None
        self.leaks = []

    def start(self):
        self._proc = subprocess.Popen(
            [self.godot] + self.extra_args + ["--path", self.project, "--",
             "--assistant-port=%d" % self.port,
             "--assistant-instance=%s" % self.instance_id] + self.user_args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            # Godot's console wrapper starts the game as a child process at
            # once, and only a child started inside the job is held by it.
            creationflags=CREATE_SUSPENDED if sys.platform == "win32" else 0,
        )
        self._job = _hold_in_job(self._proc)
        # Daemon reader thread keeps the kernel pipe drained so long runs
        # (e.g. economy tests spanning game-years) never block on a full buffer.
        self._reader = threading.Thread(target=self._drain, daemon=True)
        self._reader.start()

    def check_instance(self, client):
        """Raises unless `client` is connected to the instance this launched."""
        info = client.call("get_project_info").get("result", {})
        if info.get("instance_id") != self.instance_id:
            raise RuntimeError(
                "port %d is served by another Godot (process %s), not the one launched;"
                " is an orphaned instance holding it?" % (self.port, info.get("process_id")))

    def _drain(self):
        try:
            for line in iter(self._proc.stdout.readline, ""):
                self._captured.append(line)
        except (ValueError, OSError):
            pass
        finally:
            try:
                self._proc.stdout.close()
            except Exception:
                pass

    def shutdown_and_report(self, wait_timeout=10):
        """Wait for Godot to exit, print output tail, populate self.leaks."""
        if not self._proc:
            return
        try:
            self._proc.wait(timeout=wait_timeout)
        except subprocess.TimeoutExpired:
            print("\nGodot did not exit within %ds; killing." % wait_timeout)
            self._proc.kill()
            self._proc.wait(timeout=5)
        if self._reader:
            self._reader.join(timeout=2)

        tail = self._captured[-self.tail_lines:]
        if tail:
            print("\n--- Godot output (last %d lines) ---" % len(tail))
            for line in tail:
                sys.stdout.write(line if line.endswith("\n") else line + "\n")
            print("--- end Godot output ---")

        self.leaks = []
        for raw in self._captured:
            line = raw.rstrip("\r\n")
            if any(marker in line.lower() for marker in self.leak_markers):
                self.leaks.append(line)

        if self.leaks:
            print("\n*** Object/resource leaks detected at quit ***")
            for line in self.leaks:
                print("  " + line)
        else:
            print("\nNo object/resource leaks detected at quit.")


# =============================================================================
# TCP Client
# =============================================================================

class AssistantError(RuntimeError):
    """An error response; `code` is one of SPECIFICATION.md section 3.3."""

    def __init__(self, code, message):
        super().__init__("[%s] %s" % (code, message))
        self.code = code


class AssistantClient:
    """TCP client for the ivoyager_assistant JSON-RPC server."""

    def __init__(self, host="127.0.0.1", port=29071, timeout=10.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock = None
        self._buffer = b""
        self._request_id = 0

    def connect(self, retries=30, delay=2.0):
        for attempt in range(retries):
            try:
                self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self._sock.settimeout(self.timeout)
                self._sock.connect((self.host, self.port))
                return
            except (ConnectionRefusedError, OSError):
                self._sock = None
                if attempt < retries - 1:
                    time.sleep(delay)
        raise ConnectionError(
            "Could not connect to %s:%d after %d attempts" % (self.host, self.port, retries)
        )

    def close(self):
        if self._sock:
            self._sock.close()
            self._sock = None

    def call(self, method, params=None):
        """Sends one request; returns the whole response, "result" or "error"."""
        self._sock.sendall((json.dumps(self._make_request(method, params)) + "\n").encode("utf-8"))
        return self._recv_response()

    def batch(self, requests):
        """Sends [(method, params), ...] as one JSON-RPC batch, executed in order in
        one frame; returns the responses in order."""
        batch = [self._make_request(method, params) for method, params in requests]
        self._sock.sendall((json.dumps(batch) + "\n").encode("utf-8"))
        return self._recv_response()

    def describe(self, **params):
        """Every declared object, class, member, widget and action
        (SPECIFICATION.md section 4.2)."""
        return self.result("describe", params)

    def get(self, address, *properties):
        """Declared properties of the object at `address` (all if none named)."""
        params = {"object": address}
        if properties:
            params["properties"] = list(properties)
        return self.result("get", params)

    def invoke(self, address, method, **args):
        """Calls a declared method with named arguments; returns its result."""
        return self.result("call", {"object": address, "method": method, "args": args})

    def result(self, method, params=None):
        """Sends one request; returns its result or raises AssistantError."""
        return self.check(self.call(method, params))

    @staticmethod
    def check(response):
        """The result of one response, or AssistantError for an error response."""
        if "error" in response:
            raise AssistantError(response["error"].get("code"), response["error"].get("message"))
        return response.get("result")

    def _make_request(self, method, params):
        self._request_id += 1
        request = {"id": self._request_id, "method": method}
        if params:
            request["params"] = params
        return request

    def _recv_response(self):
        while True:
            newline_pos = self._buffer.find(b"\n")
            if newline_pos >= 0:
                line = self._buffer[:newline_pos]
                self._buffer = self._buffer[newline_pos + 1:]
                return json.loads(line.decode("utf-8"))
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("Server closed connection")
            self._buffer += chunk
