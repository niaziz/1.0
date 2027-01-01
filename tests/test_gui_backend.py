import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gui_backend as backend  # noqa: E402


def recorder(**fields):
    """A Recorder that never started a process."""
    job = object.__new__(backend.Recorder)
    job.label, job.status, job.detail, job.error = "@a", "Starting", "", ""
    job.lines, job.stopping, job._many = backend.deque(), False, False
    job.recording_since, job.went_live = None, backend.deque()
    job.saved = backend.deque()
    job.online, job._said = False, backend.deque(maxlen=8)
    job.__dict__.update(fields)
    return job


def say(job, *messages, level="*"):
    for message in messages:
        job.handle_line(f"[{level}] 2026-01-01 10:00:00 - {message}")


def test_parse_targets():
    text = "@one two.x, https://www.tiktok.com/@three/live?a=1 one"
    assert backend.parse_targets(text) == [
        ("@one", ["-user", "one"]),
        ("@two.x", ["-user", "two.x"]),
        ("@three", ["-user", "three"]),
    ]
    link = "https://vm.tiktok.com/ZMabc/"
    assert backend.parse_targets(link) == [(link, ["-url", link])]
    room = "7345678901234567890"
    assert backend.parse_targets(room) == [(f"Room {room}", ["-room_id", room])]


@pytest.mark.parametrize("text", ["-proxy", "https://example.com/@x", "a/b"])
def test_parse_targets_rejects_other_text(text):
    with pytest.raises(ValueError):
        backend.parse_targets(text)


def test_build_args(tmp_path):
    settings = {**backend.DEFAULTS, "output": str(tmp_path), "max_minutes": "2"}
    args = backend.build_args(settings)
    assert args[args.index("-duration") + 1] == "120"
    assert args[args.index("-output") + 1] == str(tmp_path)
    assert "-proxy" not in args and "-telegram" not in args


@pytest.mark.parametrize(
    "bad",
    [
        {"interval": "0"},
        {"interval": "x"},
        {"max_minutes": "1.5"},
        {"proxy": "host:80"},
        {"bitrate": "fast"},
        {"output": " "},
    ],
)
def test_build_args_rejects(bad):
    with pytest.raises(ValueError):
        backend.build_args({**backend.DEFAULTS, **bad})


def test_settings_ignore_values_of_the_wrong_type(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"interval": 3, "proxy": "http://p:1", "old": 1}))
    monkeypatch.setattr(backend, "SETTINGS", path)
    assert backend.load_settings() == {**backend.DEFAULTS, "proxy": "http://p:1"}


def test_status_follows_the_recorder_messages():
    job = recorder()
    say(job, "The user is not live", "Waiting 1 minutes before recheck")
    assert job.status == "Waiting for live"
    say(job, "Started recording (stream 1/2, FLV)...")
    assert job.status == "Recording" and job.recording_since
    say(job, "Recording finished: /x/a_01_flv.mp4")
    assert job.status == "Converting" and job.recording_since is None
    say(job, "Finished converting /x/a_01.mp4")
    assert (job.status, job.detail) == ("Saved", "a_01.mp4")


def test_log_says_once_that_a_creator_is_offline():
    job = recorder()
    offline = ["Found the user", "The user is not live", "Waiting 1 minutes"]
    say(job, *offline * 4)
    assert len(job.lines) < 7
    job.lines.clear()
    say(job, *offline)
    assert not job.lines
    for _ in range(2):
        say(job, "Started recording...", "Recording finished: /x/a_01_flv.mp4")
        say(job, "Finished converting /x/a_01.mp4", *offline)
    assert [*job.lines].count("Started recording...") == 2


def test_stop_does_not_cut_off_a_conversion(tmp_path):
    job = recorder(_stop_file=tmp_path / "stop")
    job.__dict__["_reader"] = type("Alive", (), {"is_alive": lambda self: True})()
    say(job, "Recording finished: /x/a_01_flv.mp4")
    job.stop()
    assert not job._stop_file.exists()
    say(job, "Finished converting /x/a_01.mp4")
    assert not job._stop_file.exists()
    say(job, "Waiting 1 minutes before recheck")
    assert job._stop_file.exists()
    assert job.status == "Stopping"


def run_fake(tmp_path, monkeypatch, body):
    """Starts a Recorder whose src/main.py is `body`."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text(body)
    monkeypatch.setattr(backend, "ROOT", tmp_path)
    return backend.Recorder("@a", [])


def wait_until(condition):
    deadline = time.time() + 15
    while not condition():
        assert time.time() < deadline
        time.sleep(0.05)


LOG = "def log(m, l='*'): print(f'[{l}] 2026-01-01 10:00:00 - {m}', flush=True)\n"


def test_stop_lets_the_recorder_convert(tmp_path, monkeypatch):
    job = run_fake(
        tmp_path,
        monkeypatch,
        LOG + "import time\n"
        "try:\n"
        "    log('Started recording...')\n"
        "    time.sleep(60)\n"
        "except KeyboardInterrupt:\n"
        "    log('Recording finished: x_flv.mp4')\n"
        "    time.sleep(1)\n"
        "    log('Finished converting x.mp4')\n",
    )
    wait_until(lambda: job.status == "Recording")
    job.stop()
    wait_until(lambda: not job.active)
    assert (job.status, job.detail) == ("Finished", "x.mp4")


def test_stop_while_waiting(tmp_path, monkeypatch):
    job = run_fake(
        tmp_path,
        monkeypatch,
        LOG + "import time\nlog('Waiting 1 minutes before recheck')\ntime.sleep(60)",
    )
    wait_until(lambda: job.status == "Waiting for live")
    job.stop()
    wait_until(lambda: not job.active)
    assert job.status == "Stopped"


def test_logged_error_with_exit_code_zero_is_a_failure(tmp_path, monkeypatch):
    job = run_fake(tmp_path, monkeypatch, LOG + "log('Account is private', '!')")
    wait_until(lambda: not job.active)
    assert (job.status, job.detail) == ("Failed", "Account is private")


def test_pace_can_change_while_waiting(monkeypatch, tmp_path):
    from core import tiktok_recorder

    pace, now, slept = tmp_path / "pace", [1000.0], []
    recorder = object.__new__(tiktok_recorder.TikTokRecorder)
    recorder.automatic_interval = 1

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds
        if len(slept) == 5 and not pace.exists():
            pace.write_text("20")

    monkeypatch.setattr(tiktok_recorder.time, "sleep", sleep)
    monkeypatch.setattr(tiktok_recorder.time, "time", lambda: now[0])
    recorder._wait_for_next_check()
    assert slept == [60]  # from the command line
    monkeypatch.setenv("RECORDER_PACE_FILE", str(pace))
    slept.clear()
    recorder._wait_for_next_check()
    assert sum(slept) == 20
    pace.write_text("not a number")
    slept.clear()
    recorder._wait_for_next_check()
    assert sum(slept) == 60
