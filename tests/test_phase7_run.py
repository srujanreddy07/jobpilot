import os
import plistlib

import pytest

from jobpilot import paths, run as runmod, schedule
from jobpilot.cli import main
from jobpilot.db import DB


@pytest.fixture
def home():
    main(["init"])
    return paths.data_home()


def test_lock_blocks_second_run_and_recovers_from_stale(home):
    lock = home / "run.lock"
    with runmod.Lock(lock):
        with pytest.raises(RuntimeError, match="in progress"):
            with runmod.Lock(lock):
                pass
    assert not lock.exists()
    lock.write_text("999999")                 # a crashed run's leftover (dead pid)
    with runmod.Lock(lock):
        assert lock.read_text() == str(os.getpid())
    assert (home / "run.stale").exists()      # moved aside, not deleted


def test_stage_failure_is_isolated(home, monkeypatch):
    import jobpilot.sources as sources
    import jobpilot.pipeline as pipeline
    calls = []

    def boom(*a, **k):
        raise ValueError("source exploded")

    monkeypatch.setattr(sources, "discover", boom)
    monkeypatch.setattr(pipeline, "process", lambda *a, **k: calls.append("process") or {"kept": 0})
    monkeypatch.setattr(runmod, "notify", lambda *a: calls.append("notify"))
    res = runmod.run(skip=("score", "tailor", "apply"), quiet=True)
    assert res["status"] == "partial" and "scan: ValueError" in res["errors"][0]
    assert calls[0] == "process"              # later stages still ran
    r = DB().last_runs(1)[0]
    assert r["status"] == "partial"
    assert (paths.backups_dir()).exists()


def test_notify_passes_text_as_argv(monkeypatch):
    seen = {}
    monkeypatch.setattr(runmod.sys, "platform", "darwin")
    monkeypatch.setattr(runmod.subprocess, "run", lambda argv, **k: seen.setdefault("argv", argv))
    evil = 'x" & do shell script "touch /tmp/pwned'
    runmod.notify("JobPilot", evil)
    assert seen["argv"][-1] == evil and evil not in seen["argv"][2]   # never inside the script


def test_plist_has_tool_paths(home):
    d = schedule.build_plist(8, 5)
    assert d["StartCalendarInterval"] == [{"Hour": 8, "Minute": 5}]
    assert d["ProgramArguments"][1:] == ["-m", "jobpilot.cli", "run", "--quiet"]
    assert "/usr/bin" in d["EnvironmentVariables"]["PATH"]
    plistlib.dumps(d)                          # serialisable


def test_pause_resume(home):
    main(["pause"])
    assert (home / "PAUSED").exists()
    main(["resume"])
    assert not (home / "PAUSED").exists()
