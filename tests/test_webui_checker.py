import sys
import time
from pathlib import Path

sys.path[:0] = map(str, Path(__file__).resolve().parents[:2])

import webui_checker  # noqa: E402
from webui_checker import Checked  # noqa: E402

SETTINGS = {"interval": "1", "proxy": ""}


class Recorder:
    """Stands in for the recorder process."""

    def __init__(self, label, args):
        self.status, self.detail, self.error = "Recording", "", ""
        self.online, self.creator, self.active = True, label, True
        self.recording_since = 5
        self.lines, self.went_live, self.saved = (
            webui_checker.deque([f"{label} is live."]),
            webui_checker.deque([label]),
            webui_checker.deque(),
        )

    def stop(self):
        self.status = "Stopping"


def job(monkeypatch, alert_only=False):
    monkeypatch.setattr(webui_checker.backend, "Recorder", Recorder)
    return Checked("@a", [], alert_only, lambda: SETTINGS)


def test_a_recorder_runs_only_while_live(monkeypatch):
    one = job(monkeypatch)
    assert one.waiting(time.time())
    one.found(False)
    assert one.status == "Waiting for live" and not one.inner
    assert not one.waiting(time.time()) and one.waiting(time.time() + 61)
    one.found(True)
    assert one.inner and not one.waiting(time.time() + 999)
    one.sync()
    assert (one.status, list(one.went_live)) == ("Recording", ["@a"])
    inner = one.inner
    inner.saved.append(("a.mp4", True))
    inner.status, inner.active = "Finished", False
    one.sync()
    assert one.active and not one.inner and list(one.saved) == [("a.mp4", True)]
    assert one.status == "Waiting for live" and one.waiting(time.time() + 11)


def test_stop_waits_for_the_recorder(monkeypatch):
    one = job(monkeypatch)
    one.found(True)
    one.stop()
    assert one.active and one.status == "Stopping"
    one.inner.status, one.inner.active = "Finished", False
    one.sync()
    assert not one.active and one.status == "Finished"


def test_stop_while_waiting_and_late_answers(monkeypatch):
    one = job(monkeypatch)
    one.stop()
    one.found(True)
    assert not one.active and not one.inner


def test_alert_only_tells_once(monkeypatch):
    one = job(monkeypatch, alert_only=True)
    one.found(True)
    one.found(True)
    assert list(one.went_live) == ["@a"] and not one.inner
    assert one.status == "Live now"
    one.found(False)
    assert not one.online and one.status == "Waiting for live"


def test_trouble_is_shown_and_tried_later(monkeypatch):
    one = job(monkeypatch)
    one.found(False, "No connection")
    assert (one.status, one.detail) == ("Retrying", "No connection")
    assert one.waiting(time.time() + webui_checker.RETRY + 1)


def test_a_faster_pace_counts_at_once(monkeypatch):
    one = job(monkeypatch)
    one.set_pace(60)
    one.found(False)
    one.set_pace(20)
    assert one.waiting(time.time() + 21)
