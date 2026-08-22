import json
import multiprocessing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.collector import (
    AdvisoryLock,
    CollectorScheduler,
    SchedulerConfig,
    TickResult,
    load_scheduler_status,
    render_launchd_plist,
)
from src.collector.contracts import CollectionSummary
from src.collector.cursor import open_state_database
from src.collector.diagnostics import normalize_scheduler_code
from src.collector.lock import LockUnavailable


class FixedRng:
    def __init__(self, value):
        self.value = value

    def randint(self, _low, _high):
        return self.value


class SpyRuntime:
    def __init__(self, state_path, summaries):
        self.connection = open_state_database(state_path)
        self.summaries = tuple(summaries)
        self.adapters = None
        self.closed = False

    def collect_all(self, adapters):
        self.adapters = tuple(adapters)
        return self.summaries

    def close(self):
        self.closed = True
        self.connection.close()


def summary(provider, *, accepted=1, errors=0, codes=()):
    return CollectionSummary(
        provider=provider,
        accepted_events=accepted,
        error_count=errors,
        diagnostic_codes=tuple(codes),
        isolated=bool(errors and not accepted),
    )


def _hold_lock(lock_path, ready_queue, release_event):
    handle = AdvisoryLock(Path(lock_path)).try_acquire()
    ready_queue.put(handle is not None)
    release_event.wait(2)
    if handle is not None:
        handle.release()


class TestSchedulerAndDrift(unittest.TestCase):
    def test_advisory_lock_competes_without_pid_body_or_stale_takeover(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "collector.lock"
            first = AdvisoryLock(path).try_acquire()
            self.assertIsNotNone(first)
            self.assertEqual(path.read_bytes(), b"")
            second = AdvisoryLock(path).try_acquire()
            self.assertIsNone(second)
            first.release()
            replacement = AdvisoryLock(path).try_acquire()
            self.assertIsNotNone(replacement)
            replacement.release()

    def test_lock_unavailable_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "not-a-directory"
            parent.write_text("control-canary")
            with self.assertRaises(LockUnavailable):
                AdvisoryLock(parent / "collector.lock").try_acquire()

    def test_advisory_lock_is_exclusive_across_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "collector.lock")
            ready = multiprocessing.Queue()
            release = multiprocessing.Event()

            process = multiprocessing.Process(
                target=_hold_lock,
                args=(path, ready, release),
            )
            process.start()
            self.assertTrue(ready.get(timeout=2))
            self.assertIsNone(AdvisoryLock(Path(path)).try_acquire())
            release.set()
            process.join(timeout=2)
            self.assertEqual(process.exitcode, 0)
            replacement = AdvisoryLock(Path(path)).try_acquire()
            self.assertIsNotNone(replacement)
            replacement.release()

    def test_tick_holds_jitter_and_records_provider_lag(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = str(Path(directory) / "state.db")
            observed = {"sleeps": [], "runtimes": []}
            summaries = (
                summary("good", accepted=2),
                summary("bad", accepted=0, errors=1, codes=("provider_error",)),
            )

            def runtime_factory():
                runtime = SpyRuntime(state_path, summaries)
                observed["runtimes"].append(runtime)
                return runtime

            scheduler = CollectorScheduler(
                state_path,
                runtime_factory,
                lambda: ("adapter-good", "adapter-bad"),
                config=SchedulerConfig(
                    backend="launchd",
                    interval_seconds=600,
                    max_jitter_seconds=5,
                    collector_version="test-1",
                ),
                sleep=observed["sleeps"].append,
                rng=FixedRng(3),
            )
            result = scheduler.run_tick()
            self.assertEqual(result.status, "partial")
            self.assertEqual(result.jitter_seconds, 3)
            self.assertEqual(observed["sleeps"], [3])
            self.assertTrue(observed["runtimes"][0].closed)
            status = load_scheduler_status(state_path)
            self.assertEqual(status["backend"], "launchd")
            self.assertEqual(status["interval_seconds"], 600)
            self.assertEqual(status["pending_outbox_count"], 0)
            self.assertEqual(status["last_tick"]["status"], "partial")
            self.assertEqual(status["providers"]["good"]["lag_seconds"] >= 0, True)
            self.assertEqual(status["providers"]["bad"]["last_error_code"], "provider_error")
            encoded = json.dumps(status, sort_keys=True)
            self.assertNotIn("control-canary", encoded)
            self.assertNotIn("/private/", encoded)

    def test_lock_contention_does_not_open_runtime_or_state(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = str(Path(directory) / "state.db")
            lock_path = Path(directory) / "collector.lock"
            held = AdvisoryLock(lock_path).try_acquire()
            self.assertIsNotNone(held)
            called = []

            def runtime_factory():
                called.append(True)
                raise AssertionError("runtime must not open while lock is held")

            scheduler = CollectorScheduler(
                state_path,
                runtime_factory,
                lambda: (),
                lock_path=str(lock_path),
                config=SchedulerConfig(max_jitter_seconds=0),
            )
            result = scheduler.run_tick()
            self.assertEqual(result, TickResult(status="locked"))
            self.assertEqual(called, [])
            self.assertFalse(Path(state_path).exists())
            held.release()

    def test_runtime_or_adapter_failure_is_recorded_without_exception_text(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = str(Path(directory) / "state.db")
            runtime = SpyRuntime(state_path, ())
            scheduler = CollectorScheduler(
                state_path,
                lambda: runtime,
                lambda: (_ for _ in ()).throw(RuntimeError("secret path canary")),
                config=SchedulerConfig(max_jitter_seconds=0),
            )
            result = scheduler.run_tick()
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.error_code, "scheduler_error")
            status = load_scheduler_status(state_path)
            self.assertEqual(status["last_tick"]["diagnostic_codes"], ("scheduler_error",))
            self.assertNotIn("secret", json.dumps(status))
            self.assertNotIn("canary", json.dumps(status))

    def test_launchd_renderer_uses_argv_and_no_shell(self):
        plist = render_launchd_plist(
            "/usr/local/bin/collector",
            ("run-tick", "--config", "/private/config canary.json"),
            interval_seconds=900,
            stdout_path="/private/control.log",
        )
        self.assertIn("<key>ProgramArguments</key>", plist)
        self.assertIn("<string>run-tick</string>", plist)
        self.assertIn("&amp;", render_launchd_plist("/bin/collector", ("--x&y",)))
        self.assertIn("<key>RunAtLoad</key><true/>", plist)
        self.assertIn("<key>StartInterval</key><integer>900</integer>", plist)
        self.assertNotIn("/bin/sh", plist)
        self.assertNotIn("launchctl", plist)

    def test_scheduler_codes_are_bounded_and_allowlisted(self):
        self.assertEqual(normalize_scheduler_code("provider_error"), "provider_error")
        self.assertEqual(normalize_scheduler_code("secret/path"), None)
        self.assertEqual(normalize_scheduler_code("unknown arbitrary"), None)


if __name__ == "__main__":
    unittest.main()
