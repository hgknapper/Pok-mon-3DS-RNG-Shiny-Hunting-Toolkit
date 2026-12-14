"""One-owner read-only GDB coordination for supervised Wild experiments.

Azahar's GDB listener tears down and re-arms after a client disconnect.  The
owner keeps one selected RSP connection alive and serializes continuous and
fresh pre-input observations on that connection.  Requests never open a
second socket.
"""

from __future__ import annotations

import json
import os
import queue
import signal
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping

from .rsp import GDB
from .wild_gdb_lock import WildGDBReadLock


def _process_start_ticks(pid: int | None = None) -> int | None:
    try:
        fields = Path(f"/proc/{pid or os.getpid()}/stat").read_text().split()
        return int(fields[21])
    except (OSError, IndexError, ValueError):
        return None


def atomic_json(path: str | Path, value: Mapping) -> None:
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    os.replace(temporary, path)


def recorder_status_live(value: Mapping | None, *, now: float | None = None, maximum_age: float = 5.0) -> bool:
    """Reject stale status files left by a dead recorder process."""
    if not isinstance(value, Mapping) or value.get("status") != "RECORDING":
        return False
    process = value.get("process")
    heartbeat = value.get("heartbeat")
    if not isinstance(process, Mapping) or not isinstance(heartbeat, (int, float)):
        return False
    if not isinstance(process.get("pid"), int) or not isinstance(process.get("start_ticks"), int):
        return False
    if (now if now is not None else time.time()) - heartbeat > maximum_age:
        return False
    return _process_start_ticks(process["pid"]) == process["start_ticks"]


@dataclass
class ObservationRequest:
    label: str
    screenshot: bool = False
    persist_manifest: bool = True
    event: threading.Event = field(default_factory=threading.Event)
    value: Mapping | None = None
    error: BaseException | None = None


class GDBObservationOwner:
    """Own exactly one GDB connection for a bounded Wild research run."""

    def __init__(self, *, run_dir: str | Path, phase: str, sample_fn: Callable,
                 identity_fn: Callable, storage_base: str | Path,
                 interval: float = .20, timeout: float | None = 120.0,
                 max_in_memory_samples: int | None = None,
                 gdb_factory: Callable = GDB, lock_factory: Callable = WildGDBReadLock,
                 verify_fn: Callable | None = None, enrich_fn: Callable | None = None,
                 incremental_verify_fn: Callable | None = None,
                 sample_sink: Callable[[Mapping], None] | None = None,
                 persist_continuous_manifest: bool = True,
                 continuous_sample_fn: Callable | None = None):
        if not .005 <= interval <= 5 or (timeout is not None and not 5 <= timeout <= 600):
            raise ValueError("invalid owner interval or timeout")
        if max_in_memory_samples is not None and max_in_memory_samples < 16:
            raise ValueError("max_in_memory_samples must be at least 16")
        self.run_dir = Path(run_dir)
        self.phase = phase
        self.sample_fn = sample_fn
        self.identity_fn = identity_fn
        self.storage_base = Path(storage_base)
        self.interval = interval
        self.timeout = timeout
        self.max_in_memory_samples = max_in_memory_samples
        self.gdb_factory = gdb_factory
        self.lock_factory = lock_factory
        self.verify_fn = verify_fn or (lambda manifest, root: [])
        self.incremental_verify_fn = incremental_verify_fn
        self.enrich_fn = enrich_fn
        self.sample_sink = sample_sink
        self.persist_continuous_manifest = bool(persist_continuous_manifest)
        # FAST Wild may supply a compact, RAM-only continuous probe. Queued
        # observations still use ``sample_fn`` and retain the full immutable
        # evidence contract. The compact probe runs on this same owner thread,
        # so there is still exactly one GDB connection and no overlapping read.
        self.continuous_sample_fn = continuous_sample_fn
        self.continuous_probe_count = 0
        self.queue: queue.Queue[ObservationRequest] = queue.Queue()
        self.stop_event = threading.Event()
        self.pause_requested = threading.Event()
        self.pause_ack = threading.Event()
        self.capture_active = threading.Event()
        self.continuous_enabled = threading.Event()
        self.continuous_enabled.set()
        self.first_saved = threading.Event()
        self.started = threading.Event()
        self.done = threading.Event()
        self.lock = threading.RLock()
        self.samples: list[Mapping] = []
        self.total_samples = 0
        self.errors: list[Mapping] = []
        self.connection_count = 0
        self.gdb_session: Mapping | None = None
        self.identity_cache: Mapping | None = None
        self.started_at: float | None = None
        self.deadline: float | None = None
        self.heartbeat: float | None = None
        self.final_status: str | None = None
        self.thread: threading.Thread | None = None
        self._index = 0
        self._owner_pid = os.getpid()
        self._owner_start_ticks = _process_start_ticks()
        self.run_dir.joinpath(self.phase).mkdir(parents=True, exist_ok=False)

    @property
    def status_path(self) -> Path:
        return self.run_dir / "recorder_status.json"

    @property
    def manifest_path(self) -> Path:
        return self.run_dir / self.phase / "manifest.json"

    def _manifest(self, status: str) -> Mapping:
        return {
            "phase": self.phase,
            "created": time.time(),
            "status": status,
            "read_only": True,
            "gameplay_input_sent": False,
            "samples": self.samples,
            "total_samples": self.total_samples,
            "retained_samples": len(self.samples),
            "in_memory_sample_limit": self.max_in_memory_samples,
            "notes": [
                "One GDB owner serializes continuous and pre-input observations.",
                "Every sample uses immutable sample-specific raw files.",
                "No gameplay input is emitted by this recorder.",
            ],
        }

    def _status(self, status: str, *, failures=None) -> Mapping:
        manifest = self._manifest(status)
        if failures is None:
            failures = self.verify_fn(manifest, self.storage_base)
        return {
            "run": self.run_dir.name,
            "phase": self.phase,
            "status": status,
            "read_only": True,
            "gameplay_input_sent": False,
            "process": {"pid": self._owner_pid, "start_ticks": self._owner_start_ticks},
            "deadline": self.deadline,
            "heartbeat": self.heartbeat,
            "samples": self.total_samples,
            "continuous_probe_count": self.continuous_probe_count,
            "retained_samples": len(self.samples),
            "in_memory_sample_limit": self.max_in_memory_samples,
            "errors": self.errors,
            "file_failures": failures,
            "gdb_connection_count": self.connection_count,
            "gdb_session": self.gdb_session,
        }

    def _persist(self, status: str, *, final_audit: bool = False) -> Mapping:
        manifest = self._manifest(status)
        atomic_json(self.manifest_path, manifest)
        if self.incremental_verify_fn is not None and not final_audit and self.samples:
            failures = self.incremental_verify_fn(self.samples[-1], self.storage_base)
        else:
            failures = self.verify_fn(manifest, self.storage_base)
        report = self._status(status, failures=failures)
        atomic_json(self.status_path, report)
        if report["file_failures"]:
            raise RuntimeError(f"immutable recorder persistence verification failed: {report['file_failures']}")
        return report

    def _capture(self, gdb, label: str, screenshot: bool, persist_manifest: bool = True) -> Mapping:
        self.capture_active.set()
        try:
            total_started = time.monotonic()
            identity_started = time.monotonic()
            info = dict(self.identity_fn())
            identity_seconds = time.monotonic() - identity_started
            # The sampler needs the request label for narrow, phase-specific
            # host checks.  In particular, Wild's post-A teardown samples
            # must request fresh window provenance, while ordinary walking
            # deliberately avoids that costly KDE query.  ``phase`` remains
            # the immutable output-directory name, so it cannot identify an
            # individual POST_A request by itself.
            info["_wild_observation_label"] = label
            cached = self.identity_cache
            if isinstance(cached, Mapping) and cached.get("profile") == info.get("profile"):
                info["_wild_verified_identity"] = cached
            sample_started = time.monotonic()
            observation = self.sample_fn(gdb, info, self.run_dir, self.phase, self._index,
                                         screenshot=screenshot, focus=False,
                                         storage_base=self.storage_base)
            sample_seconds = time.monotonic() - sample_started
            observation = dict(observation)
            enrich_seconds = 0.0
            if self.enrich_fn is not None:
                enrich_started = time.monotonic()
                result = self.enrich_fn(observation)
                enrich_seconds = time.monotonic() - enrich_started
                if result is not None:
                    observation = dict(result)
            current_process = observation.get("emulator_process")
            if isinstance(cached, Mapping):
                if (cached.get("profile") != info.get("profile")
                        or cached.get("owner") != {"pid": self._owner_pid, "start_ticks": self._owner_start_ticks}
                        or cached.get("gdb_selection") != self.gdb_session
                        or cached.get("emulator_process") != current_process):
                    observation["game_identity"] = {
                        "status": "GAME_IDENTITY_INVALID",
                        "reason": "cached owner/session/process identity changed",
                        "fingerprints": [],
                    }
                    observation.setdefault("read_errors", []).append({
                        "name": "identity_binding", "error": "cached owner/session/process identity changed"})
                    self.identity_cache = None
            elif (observation.get("game_identity", {}).get("status") == "GAME_IDENTITY_VERIFIED"
                  and current_process):
                self.identity_cache = {
                    "result": dict(observation["game_identity"]),
                    "profile": info.get("profile"),
                    "owner": {"pid": self._owner_pid, "start_ticks": self._owner_start_ticks},
                    "gdb_selection": self.gdb_session,
                    "emulator_process": current_process,
                }
            observation["observation_label"] = label
            observation["owner_connection_count"] = self.connection_count
            observation["gdb_owner_binding"] = {
                "owner": {"pid": self._owner_pid, "start_ticks": self._owner_start_ticks},
                "selection": self.gdb_session, "connection_count": self.connection_count,
            }
            # The immutable files are verified immediately below before this
            # sample becomes eligible for a supervised admission check.
            observation["persisted_verified"] = True
            timing = dict(observation.get("timing") or {})
            timing.update({
                "owner_sample_seconds": sample_seconds,
                "owner_enrich_seconds": enrich_seconds,
                "owner_identity_seconds": identity_seconds,
            })
            observation["timing"] = timing
            self.samples.append(observation)
            self.total_samples += 1
            # A continuous hunt may run for days. Raw captures and each
            # cycle's immutable report remain on disk, while the live owner
            # retains only a bounded rolling window for health/admission and
            # avoids an ever-growing manifest or in-memory list.
            if self.max_in_memory_samples is not None and len(self.samples) > self.max_in_memory_samples:
                del self.samples[:len(self.samples) - self.max_in_memory_samples]
            self._index += 1
            self.heartbeat = time.time()
            persist_started = time.monotonic()
            if persist_manifest:
                self._persist("RECORDING")
            persistence_seconds = time.monotonic() - persist_started
            # Status persistence happens after the sample is immutable. Keep
            # its elapsed measurement in memory for the caller; the next
            # persisted sample carries its own independent timing record.
            observation["timing"].update({
                "owner_manifest_persistence_seconds": persistence_seconds,
                "owner_total_seconds": time.monotonic() - total_started,
            })
            # FAST Wild consumes this publication from the same owner thread.
            # The callback must remain non-blocking and may only publish the
            # completed read; it never performs another GDB operation.
            if self.sample_sink is not None:
                self.sample_sink(observation)
            self.first_saved.set()
            return observation
        finally:
            self.capture_active.clear()

    def _capture_continuous(self, gdb) -> Mapping:
        """Publish one disk-free compact probe on the sole owner thread.

        This path intentionally skips identity discovery, host enrichment,
        immutable read files and manifest/status rewrites. It is only a fast
        transition trigger; every consequential admission still queues a full
        ``_capture`` observation above.
        """
        if self.continuous_sample_fn is None:
            return self._capture(gdb, "CONTINUOUS", False,
                                 self.persist_continuous_manifest)
        self.capture_active.set()
        try:
            started = time.monotonic()
            sequence = self.continuous_probe_count + 1
            observation = dict(self.continuous_sample_fn(gdb, sequence))
            observation.setdefault("observation_label", "CONTINUOUS_TIER1")
            observation.setdefault("owner_connection_count", self.connection_count)
            observation.setdefault("gdb_owner_binding", {
                "owner": {"pid": self._owner_pid, "start_ticks": self._owner_start_ticks},
                "selection": self.gdb_session, "connection_count": self.connection_count,
            })
            timing = dict(observation.get("timing") or {})
            timing["owner_total_seconds"] = time.monotonic() - started
            observation["timing"] = timing
            self.continuous_probe_count = sequence
            self.heartbeat = time.time()
            if self.sample_sink is not None:
                self.sample_sink(observation)
            return observation
        finally:
            self.capture_active.clear()

    def _fail(self, error: BaseException | str) -> None:
        # Publish the error and the invalid status as one owner-side action so
        # a waiting admission cannot observe a half-updated RECORDING file.
        with self.lock:
            self.errors.append({"time": time.time(), "error": str(error)})
            self.heartbeat = time.time()
            self.final_status = "INVALID_INTERRUPTED_ERROR"
            try:
                self._persist(self.final_status, final_audit=True)
            finally:
                self.first_saved.set()
                self.stop_event.set()

    def _run(self) -> None:
        self.started_at = time.time()
        self.deadline = None if self.timeout is None else self.started_at + self.timeout
        try:
            with self.lock_factory(timeout=5):
                with self.gdb_factory(timeout=3) as gdb:
                    self.connection_count += 1
                    self.gdb_session = gdb.select()
                    self.started.set()
                    # Wild execution is RAM-only. The initial immutable
                    # sample is sufficient for readiness; no image request is
                    # needed before the first walking pulse.
                    self._capture(gdb, "CONTINUOUS_INITIAL", False)
                    next_sample = time.monotonic() + self.interval
                    while not self.stop_event.is_set() and (self.deadline is None or time.time() < self.deadline):
                        if self.pause_requested.is_set():
                            self.pause_ack.set()
                            while self.pause_requested.is_set() and not self.stop_event.is_set():
                                time.sleep(.005)
                            self.pause_ack.clear()
                            next_sample = time.monotonic() + self.interval
                            continue
                        wait = max(0.0, next_sample - time.monotonic())
                        try:
                            request = self.queue.get(timeout=wait)
                        except queue.Empty:
                            if self.continuous_enabled.is_set():
                                self._capture_continuous(gdb)
                            next_sample = time.monotonic() + self.interval
                            continue
                        # ``suspend_sampling`` posts this sentinel to wake an
                        # otherwise idle owner immediately. It performs no
                        # guest read, so the acknowledged escape burst still
                        # has zero RAM requests between DOWN, RIGHT and A.
                        if request.label == "__WILD_PAUSE_WAKE__":
                            request.event.set()
                            continue
                        try:
                            request.value = self._capture(gdb, request.label, request.screenshot,
                                                          request.persist_manifest)
                        except BaseException as exc:
                            request.error = exc
                            self._fail(exc)
                        finally:
                            request.event.set()
                        next_sample = time.monotonic() + self.interval
                        if self.stop_event.is_set():
                            break
                    if self.final_status is None:
                        self.final_status = "INVALID_TIMEOUT" if (self.deadline is not None and time.time() >= self.deadline) else "ABORTED"
                        self.heartbeat = time.time()
                        self._persist(self.final_status, final_audit=True)
        except BaseException as exc:
            self._fail(exc)
        finally:
            self.done.set()

    def start(self) -> None:
        if self.thread is not None:
            raise RuntimeError("GDB owner already started")
        self.thread = threading.Thread(target=self._run, name="wild-gdb-owner", daemon=True)
        self.thread.start()

    def wait_first(self, timeout: float = 15.0) -> Mapping:
        if not self.first_saved.wait(timeout):
            raise TimeoutError("GDB owner did not persist a first sample")
        with self.lock:
            if self.errors or not self.samples:
                raise RuntimeError(self.errors[-1]["error"] if self.errors else "owner has no sample")
            if not recorder_status_live(json.loads(self.status_path.read_text()), maximum_age=15):
                raise RuntimeError("first recorder status is not a live, hash-verified owner")
            return self.samples[0]

    def request_observation(self, label: str, *, screenshot: bool = False, timeout: float = 15.0,
                            persist_manifest: bool = True) -> Mapping:
        if self.stop_event.is_set() or self.errors or self.final_status is not None:
            raise RuntimeError("GDB owner is not available for fresh admission")
        request = ObservationRequest(label=label, screenshot=screenshot,
                                     persist_manifest=persist_manifest, event=threading.Event())
        self.queue.put(request)
        if not request.event.wait(timeout):
            raise TimeoutError(f"observation request timed out: {label}")
        if request.error is not None:
            raise RuntimeError(str(request.error))
        if request.value is None:
            raise RuntimeError("GDB owner returned no observation")
        return request.value

    def suspend_sampling(self, timeout: float = 8.0) -> None:
        """Pause after any active read completes, before a host input burst."""
        self.pause_requested.set()
        # A disabled continuous sampler may otherwise be blocked in
        # Queue.get() until its 200 ms interval expires. Wake it without
        # scheduling a capture so the acknowledgement represents only any
        # read that was already active.
        self.queue.put(ObservationRequest(label="__WILD_PAUSE_WAKE__"))
        if not self.pause_ack.wait(timeout):
            self.pause_requested.clear()
            active = self.capture_active.is_set()
            raise TimeoutError("GDB owner did not acknowledge sampling pause" +
                               (" before active read completed" if active else ""))

    def resume_sampling(self) -> None:
        self.pause_requested.clear()

    def set_continuous_sampling(self, enabled: bool) -> None:
        """Toggle idle samples while keeping the sole GDB session available."""
        if enabled:
            self.continuous_enabled.set()
        else:
            self.continuous_enabled.clear()

    def live_status(self) -> Mapping:
        return json.loads(self.status_path.read_text())

    def wait_for_continuous_after(self, sample_count: int, timeout: float = 5.0) -> Mapping:
        """Prove the idle recorder resumed after a queued admission read."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if self.errors:
                    raise RuntimeError(self.errors[-1]["error"])
                later = [row for row in self.samples[sample_count:]
                         if str(row.get("observation_label", "")).startswith("CONTINUOUS")]
                if later:
                    return later[0]
            time.sleep(.01)
        raise TimeoutError("continuous GDB sampling did not resume after queued request")

    def finish(self, status: str, *, observed_transition: bool = False) -> Mapping:
        """Finish only an explicit non-transition diagnostic or observed transition."""
        if status == "COMPLETE" and not observed_transition:
            raise RuntimeError("cannot label a recorder COMPLETE without an observed transition")
        if status not in {"COMPLETE", "INPUT_DISABLED_DRY_RUN_COMPLETE", "ABORTED", "INVALID_INTERRUPTED_ERROR"}:
            raise ValueError("invalid recorder final status")
        if self.errors:
            status = "INVALID_INTERRUPTED_ERROR"
        self.final_status = status
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=10)
        self.heartbeat = time.time()
        self._persist(status, final_audit=True)
        return self.live_status()

    def cancel(self, reason: str = "ABORTED") -> Mapping:
        return self.finish(reason)


def install_owner_signal_handlers(owner: GDBObservationOwner) -> None:
    """Future recorder entry points persist ABORTED state on normal signals."""
    def handler(signum, frame):
        owner.cancel("ABORTED")
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)
