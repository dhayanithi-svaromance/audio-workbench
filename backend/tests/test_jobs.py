"""Job queue tests. Deterministic: no sleeps; gates are threading.Events and inline mode (workers=0)."""
import logging
import threading
import time

import pytest

from audio_workbench.jobs import (
    CANCELLED,
    FAILED,
    QUEUED,
    RUNNING,
    SUCCEEDED,
    JobError,
    JobManager,
    default_workers,
)

class Gate:
    def __init__(self): self.started, self.release = threading.Event(), threading.Event()
    def fn(self, value="ok", check=True):
        def run(ctx):
            self.started.set()
            assert self.release.wait(5)
            if check: ctx.check_cancelled()
            return value
        return run

@pytest.fixture
def m():
    man = JobManager(workers=2); yield man; assert man.shutdown(2.0)

def test_inline_success_progress_and_revision():
    m = JobManager(workers=0)
    def fn(ctx):
        ctx.report(0.5, "half"); ctx.report(0.2); ctx.report(7.0); return 42
    job, created = m.submit("decode", "f1", {}, fn)
    assert created and job["state"] == QUEUED and job["progress"] is None
    assert m.run_pending() == 1
    j = m.get(job["id"])
    assert j["state"] == SUCCEEDED and j["progress"] == 1.0 and m.result(job["id"]) == 42
    assert m.list(since=j["revision"])["jobs"] == []            # nothing newer -> empty poll
    assert [x["id"] for x in m.list(since=0)["jobs"]] == [job["id"]]

def test_progress_monotonic_clamped_and_never_1_while_running(m):
    g = Gate(); seen = []
    def fn(ctx):
        for p in (0.3, 0.1, 1.7):
            ctx.report(p); seen.append(m.get(ctx.job_id)["progress"])
        return g.fn()(ctx)
    job, _ = m.submit("decode", "f", {}, fn); g.started.wait(5)
    assert seen == [0.3, 0.3, 0.999]                            # wrong container duration cannot show 170 %
    g.release.set(); assert m.wait(job["id"])["progress"] == 1.0

def test_cancel_while_queued_never_runs():
    m = JobManager(workers=0); ran = []
    job, _ = m.submit("decode", "f", {}, lambda ctx: ran.append(1))
    assert m.cancel(job["id"])["state"] == CANCELLED
    assert m.run_pending() == 0 and ran == []
    assert m.cancel(job["id"])["state"] == CANCELLED            # idempotent

def test_cancel_running_is_cooperative(m):
    g = Gate(); job, _ = m.submit("decode", "f", {}, g.fn()); g.started.wait(5)
    v = m.cancel(job["id"]); assert v["state"] == RUNNING and v["cancel_requested"]
    g.release.set(); assert m.wait(job["id"])["state"] == CANCELLED

def test_cancel_racing_completion_completed_work_wins(m):
    g = Gate(); job, _ = m.submit("decode", "f", {}, g.fn(check=False)); g.started.wait(5)
    m.cancel(job["id"]); g.release.set()                        # fn returns normally after cancel was requested
    assert m.wait(job["id"])["state"] == SUCCEEDED
    assert m.cancel(job["id"])["state"] == SUCCEEDED            # cancel after the end: 200, unchanged

def test_cancel_hook_unblocks_blocking_io(m):
    blocked = threading.Event(); started = threading.Event()
    def fn(ctx):
        ctx.on_cancel(blocked.set)                               # stands in for proc.kill()
        started.set(); assert blocked.wait(5); raise BrokenPipeError("pipe closed by kill")
    job, _ = m.submit("decode", "f", {}, fn); started.wait(5)
    m.cancel(job["id"]); assert m.wait(job["id"])["state"] == CANCELLED   # not "failed"

def test_dedup_and_retry_semantics(m):
    g = Gate(); a, ca = m.submit("spec", "f", {"n_fft": 2048, "channel": "mean"}, g.fn()); g.started.wait(5)
    b, cb = m.submit("spec", "f", {"channel": "mean", "n_fft": 2048}, g.fn())     # key order irrelevant
    assert ca and not cb and a["id"] == b["id"]
    c, cc = m.submit("spec", "f", {"n_fft": 4096, "channel": "mean"}, lambda ctx: 1)
    assert cc and c["id"] != a["id"]
    g.release.set(); m.wait(a["id"])
    # A finished job is not a reason to skip: callers check that the product exists before submitting.
    d, cd = m.submit("spec", "f", {"n_fft": 2048, "channel": "mean"}, lambda ctx: 2)
    assert cd and d["id"] != a["id"] and m.wait(d["id"])["state"] == SUCCEEDED
    assert m.latest("spec", "f", {"channel": "mean", "n_fft": 2048})["id"] == d["id"]
    assert m.latest("spec", "f", {"n_fft": 512, "channel": "mean"}) is None
    def boom(ctx): raise JobError("decode_failed", "FFmpeg exited with code 1")
    e, _ = m.submit("decode", "f", {}, boom); assert m.wait(e["id"])["error"]["code"] == "decode_failed"
    f, cf = m.submit("decode", "f", {}, lambda ctx: "second try")
    assert cf and f["id"] != e["id"] and m.wait(f["id"])["state"] == SUCCEEDED   # retry == submit again

def test_resubmit_while_cancel_pending_creates_new_job(m):
    g = Gate(); a, _ = m.submit("spec", "f", {}, g.fn()); g.started.wait(5)
    m.cancel(a["id"]); b, cb = m.submit("spec", "f", {}, lambda ctx: "new")
    assert cb and b["id"] != a["id"]
    g.release.set(); assert m.wait(a["id"])["state"] == CANCELLED and m.wait(b["id"])["state"] == SUCCEEDED

def test_unexpected_exception_does_not_leak_paths_or_kill_worker(m, caplog):
    def boom(ctx): raise FileNotFoundError(2, "No such file or directory", "/tmp/audio-workbench-abc/1f/pcm.f32.partial")
    with caplog.at_level(logging.ERROR, logger="audio_workbench.jobs"):
        a, _ = m.submit("decode", "f", {}, boom); v = m.wait(a["id"])
    assert "pcm.f32.partial" in caplog.text                     # the detail goes to the service log only
    assert v["state"] == FAILED and "/tmp" not in v["error"]["message"] and v["error"]["code"] == "internal_error"
    b, _ = m.submit("decode", "g", {}, lambda ctx: 1); assert m.wait(b["id"])["state"] == SUCCEEDED

def test_lifo_and_bump_newest_request_runs_first():
    m = JobManager(workers=0); order = []
    ids = [m.submit("decode", f"f{i}", {}, (lambda i: lambda ctx: order.append(i))(i))[0]["id"] for i in range(4)]
    m.submit("decode", "f1", {}, lambda ctx: None)             # user clicks file 1 again -> bump, no new job
    m.run_pending(); assert order == [1, 3, 2, 0]

def test_cancel_file_and_forget(m):
    g = Gate(); a, _ = m.submit("decode", "f", {}, g.fn()); g.started.wait(5)
    b, _ = m.submit("spec", "other", {}, lambda ctx: 1)
    assert m.cancel_file("f") == [a["id"]]; g.release.set()
    assert m.wait(a["id"])["state"] == CANCELLED and m.wait(b["id"])["state"] == SUCCEEDED
    m.forget_file("f"); assert m.get(a["id"]) is None and m.get(b["id"]) is not None

def test_history_bounded_but_active_jobs_kept():
    m = JobManager(workers=0, history=3)
    ids = [m.submit("k", "f", {"i": i}, lambda ctx: 1)[0]["id"] for i in range(10)]
    assert len(m.list()["jobs"]) == 10                           # queued jobs are never evicted
    m.run_pending(); assert len(m.list()["jobs"]) == 3

def test_shutdown_cancels_and_joins_quickly():
    m = JobManager(workers=2); g = Gate()
    a, _ = m.submit("decode", "f", {}, lambda ctx: (ctx.on_cancel(g.release.set), g.fn()(ctx))[1]); g.started.wait(5)
    q = [m.submit("decode", f"q{i}", {}, g.fn())[0]["id"] for i in range(5)]
    t = time.monotonic(); assert m.shutdown(2.0) and time.monotonic() - t < 1.0
    assert m.get(a["id"])["state"] == CANCELLED
    with pytest.raises(RuntimeError): m.submit("decode", "z", {}, lambda ctx: 1)

def test_default_workers_never_zero(monkeypatch):
    import os
    for n in (None, 1, 2, 64):
        monkeypatch.setattr(os, "cpu_count", lambda n=n: n); assert 1 <= default_workers() <= 4

def test_stress_many_threads_submit_cancel(m):
    ids = []; lock = threading.Lock()
    def client(i):
        for k in range(200):
            j, _ = m.submit("k", f"f{i % 5}", {"k": k % 7}, lambda ctx: ctx.check_cancelled())
            with lock: ids.append(j["id"])
            if k % 3 == 0: m.cancel(j["id"])
    ts = [threading.Thread(target=client, args=(i,)) for i in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    for jid in set(ids):
        if m.get(jid): assert m.wait(jid, 10)["state"] in (SUCCEEDED, CANCELLED)


def test_wait_and_result_for_unknown_job():
    m = JobManager(workers=0)
    assert m.get("nope") is None and m.result("nope") is None and m.cancel("nope") is None
    with pytest.raises(KeyError):
        m.wait("nope", 0.01)
    job, _ = m.submit("k", "f", {}, lambda ctx: 1)
    with pytest.raises(TimeoutError):
        m.wait(job["id"], 0.01)


def test_on_cancel_after_cancel_runs_the_hook_at_once(m):
    g = Gate(); fired = threading.Event()
    def fn(ctx):
        g.started.set(); assert g.release.wait(5)
        ctx.on_cancel(fired.set)                                 # registered after cancel was requested
        ctx.check_cancelled()
    job, _ = m.submit("k", "f", {}, fn); g.started.wait(5)
    m.cancel(job["id"]); g.release.set()
    assert m.wait(job["id"])["state"] == CANCELLED and fired.is_set()


def test_since_polling_reports_only_changes():
    m = JobManager(workers=0)
    a, _ = m.submit("k", "f", {"i": 1}, lambda ctx: ctx.report(0.5, "half"))
    b, _ = m.submit("k", "g", {"i": 2}, lambda ctx: 1)
    rev = m.list()["revision"]
    assert m.list(since=rev) == {"revision": rev, "jobs": [], "removed": [], "resync": False}
    m.cancel(a["id"])
    changed = m.list(since=rev)
    assert [j["id"] for j in changed["jobs"]] == [a["id"]] and changed["revision"] > rev
    assert [j["id"] for j in m.list(file_id="g")["jobs"]] == [b["id"]]


def test_jobs_of_a_closed_file_leave_history_when_they_end():
    import threading
    from audio_workbench.jobs import JobManager

    release = threading.Event()
    jobs = JobManager(workers=1)
    try:
        def slow(ctx):
            release.wait(5)
            ctx.check_cancelled()

        view, _ = jobs.submit("decode", "f1", {}, slow)
        other, _ = jobs.submit("decode", "f2", {}, lambda ctx: None)
        deadline = __import__("time").monotonic() + 5
        while jobs.get(view["id"])["state"] != "running":
            assert __import__("time").monotonic() < deadline
        jobs.cancel_file("f1")
        jobs.forget_file("f1")
        release.set()
        jobs.wait(other["id"])
        deadline = __import__("time").monotonic() + 5
        while jobs.get(view["id"]) is not None:
            assert __import__("time").monotonic() < deadline, "the job of the closed file is still listed"
        assert [j["file_id"] for j in jobs.list()["jobs"]] == ["f2"]
    finally:
        release.set()
        jobs.shutdown(5)



def test_pollers_learn_which_jobs_left_the_list():
    m = JobManager(workers=0, history=2)
    a, _ = m.submit("k", "f", {"i": 1}, lambda ctx: 1)
    m.run_pending()
    rev = m.list()["revision"]
    m.forget_file("f")                        # a closed file's finished job leaves at once
    out = m.list(since=rev)
    assert out["removed"] == [a["id"]] and out["jobs"] == [] and out["revision"] > rev and not out["resync"]
    assert m.list(since=out["revision"])["removed"] == []
    assert m.list()["removed"] == []          # a full listing needs no removals
    rev = out["revision"]
    ids = []
    for i in range(3):                        # history=2: the oldest finished job ages out
        v, _ = m.submit("k", "g", {"i": i}, lambda ctx: 1)
        ids.append(v["id"])
        m.run_pending()
    assert m.list(since=rev)["removed"] == [ids[0]]


def test_a_poller_too_far_behind_is_told_to_resync(monkeypatch):
    import audio_workbench.jobs as jobs_mod

    m = JobManager(workers=0, history=0)
    monkeypatch.setattr(m, "_removed", jobs_mod.deque(maxlen=2))
    for i in range(4):
        m.submit("k", f"f{i}", {}, lambda ctx: 1)
        m.run_pending()
    assert m.list(since=0)["resync"] is True
    latest = m.list()["revision"]
    assert m.list(since=latest)["resync"] is False
