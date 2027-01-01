import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path[:0] = map(str, Path(__file__).resolve().parents[:2])

from test_webui import backend, server, webui  # noqa: E402, F401
import webui_bot  # noqa: E402
import webui_library  # noqa: E402
from webui_predict import Forecast, windows  # noqa: E402

HELPER = Path(__file__).parents[1] / "mac" / "keep-awake.sh"
# A Wednesday, in the middle of the day
NOW = datetime(2026, 11, 18, 12, 0).timestamp()


def at(days_ago, hour, minute=0, now=NOW):
    day = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0)
    return (day - timedelta(days=days_ago)).timestamp()


def live(days_ago, hour, minute=0, length=3600, now=NOW):
    start = at(days_ago, hour, minute, now)
    return [start, start + length]


def clock(window):
    return [
        datetime.fromtimestamp(window[key]).strftime("%a %H:%M")
        for key in ("start", "end")
    ]


def test_every_evening():
    lives = [live(day, 20, 30 + (day % 3) * 5) for day in range(8, 0, -1)]
    [window] = windows(lives, [], NOW)
    start, end = clock(window)
    assert "Wed 20:10" <= start <= "Wed 20:30" and "Wed 20:40" <= end <= "Wed 21:00"
    assert window["chance"] > 0.8


def test_too_little_is_known():
    assert windows([live(day, 20) for day in range(4, 0, -1)], [], NOW) == []
    # Many lives, but all on two days
    assert windows([live(d, h) for d in (2, 1) for h in range(10, 20)], [], NOW) == []


def test_no_habit():
    hours = [3, 17, 9, 22, 13, 6, 19, 1, 11, 15, 21, 4]
    lives = [live(12 - index, hour) for index, hour in enumerate(hours)]
    assert windows(lives, [], NOW) == []


def test_only_on_one_weekday():
    lives = [live(7 * week, 19) for week in range(6, 0, -1)]  # Wednesdays
    [window] = windows(lives, [], NOW)
    assert clock(window)[0].startswith("Wed 18:")
    tomorrow = NOW + 86400
    lives.append([at(0, 19), at(0, 20)])
    assert windows(lives, [], tomorrow) == []


def test_never_on_one_weekday():
    lives = [live(day, 20) for day in range(42, 0, -1) if day % 7]  # not Wednesdays
    days = [clock(window)[0][:3] for window in windows(lives, [], NOW)]
    assert "Wed" not in days


def test_days_without_the_computer_say_nothing():
    lives = [live(day, 20) for day in (20, 19, 18, 17, 16, 2, 1)]
    seen = [[at(21, 0), at(15, 0)], [at(3, 0), NOW]]
    sure = windows(lives, seen, NOW)[0]["chance"]
    assert sure > 0.7
    # Had somebody looked on the other days, there would be no habit.
    assert windows(lives, [[at(21, 0), NOW]], NOW) == []


def test_lives_that_were_already_on_say_nothing_about_the_start():
    lives = [[*live(day, 20), False] for day in range(8, 0, -1)]
    assert windows(lives, [], NOW) == []


def test_once_live_it_is_no_longer_expected():
    lives = [live(day, 11, 50) for day in range(8, 0, -1)]
    assert clock(windows(lives, [], NOW)[0])[0].startswith("Wed")
    lives.append([at(0, 11, 45), NOW])
    assert all(clock(w)[0].startswith("Thu") for w in windows(lives, [], NOW))


def test_two_lives_a_day():
    lives = sorted(live(day, hour) for day in range(8, 0, -1) for hour in (14, 21))
    found = [clock(window)[0][:6] for window in windows(lives, [], NOW)]
    assert found == ["Wed 13", "Wed 20"]


@pytest.fixture
def forecast(tmp_path, monkeypatch):
    monkeypatch.setattr(webui_library, "STORE", tmp_path / "library.json")
    library = webui_library.Library()
    library.lives["@a"] = [live(day, 20) for day in range(12, 0, -1)]
    library.watched["@a"] = [[at(13, 0), at(0, 23, 59)]]
    forecast = Forecast(library)
    forecast.learn(["@a"], NOW)
    return forecast


def test_guesses_are_judged(forecast):
    near, after = at(0, 19, 40), at(0, 22)
    assert forecast.judge("@a", NOW) is None
    assert forecast.judge("@a", near) and not forecast.judge("@a", near)
    assert forecast.record("@a") == (0, 0)
    assert forecast.judge("@a", after) is None
    assert forecast.record("@a") == (0, 1)  # no live came
    assert forecast.judge("@a", near)
    forecast.library.lives["@a"].append([at(0, 20, 5), at(0, 21)])
    forecast.judge("@a", after)
    assert forecast.record("@a") == (1, 2)
    # Nobody looked, so nobody knows.
    forecast.library.lives["@a"].pop()
    forecast.library.watched["@a"] = []
    forecast.judge("@a", near)
    forecast.judge("@a", after)
    assert forecast.record("@a") == (1, 2)


def test_often_wrong_means_no_pattern(forecast):
    assert forecast.expected("@a", NOW)["words"] == "very likely"
    for _ in range(5):
        forecast.library.guessed("@a", None, False)
    assert forecast.expected("@a", NOW) is None
    assert forecast.near("@a", at(0, 20)) == 0


def test_late(forecast):
    assert forecast.expected("@a", at(0, 21))["late"]
    assert not forecast.expected("@a", at(0, 20))["late"]


def test_paces(forecast):
    names = ["@a", "@b"]
    assert forecast.paces(names, 60, at(0, 20)) == {"@a": 20, "@b": 60}
    assert forecast.paces(names, 60, at(0, 20), careful=True)["@a"] == 60
    # Never slower than chosen, as anybody can go live at an unusual time.
    assert forecast.paces(names, 60, at(0, 8))["@a"] == 60
    assert forecast.paces(names, 60, at(0, 18, 30))["@a"] == 60
    many = [f"@{n}" for n in range(9)]
    for name in many:
        forecast.windows[name] = forecast.windows["@a"]
    assert list(forecast.paces(many, 60, at(0, 20)).values()).count(20) == 5


def job_of(server, name):  # noqa: F811
    return next(j for j in server.manager.jobs.values() if j.label == name)


def wait_for(check):
    deadline = time.time() + 15
    while not (result := check()):
        assert time.time() < deadline, "took too long"
        time.sleep(0.05)
    return result


def expect_a_live(server, monkeypatch):  # noqa: F811
    """@a, who is waited for and will probably be live in some minutes."""
    now = time.time()
    server("/api/start", {"targets": "a", "mode": "automatic"})
    job = job_of(server, "@a")
    wait_for(lambda: job.status == "Waiting for live")
    library = server.manager.library
    library.lives["@a"] = [
        [now - d * 86400, now - d * 86400 + 60] for d in range(9, 0, -1)
    ]
    told = []
    monkeypatch.setattr(webui.bot, "send", told.append)
    server.manager.next_housekeeping = 0
    return job, told


def test_gets_ready(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(webui.webui_tiktok, "check", lambda *args: ("", None))
    backend.write_private_json(backend.COOKIES, {"sessionid_ss": "x"})
    job, told = expect_a_live(server, monkeypatch)
    assert server("/api/awake")[1] == b"watch"
    server.manager.tick()
    assert (Path(job._stop_dir.name) / "pace").read_text() == "20"
    wait_for(lambda: told)
    assert "will probably go live" in told[0] and "login no longer works" in told[0]
    assert server("/api/awake")[1] == b"live"
    creator = json.loads(server("/api/state")[1])["creators"][0]
    assert creator["expected"]["words"] == "very likely"
    assert "@a, very likely" in webui_bot.answer(server.manager, "/tonight")


def test_heads_up_only_if_wanted(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        webui.shutil, "disk_usage", lambda _: type("D", (), {"free": 1e12})
    )
    _, told = expect_a_live(server, monkeypatch)
    server.manager.tick()
    time.sleep(0.3)
    assert not told
    assert server("/api/settings", {"heads_up": "on"})[0] == 200
    assert server("/api/settings", {"heads_up": "maybe"})[0] == 400
    window = server.manager.forecast.windows["@a"][0]
    server.manager._get_ready("@a", window)
    assert told and told[0].startswith("🕗 @a will probably go live")


def test_awake(server):  # noqa: F811
    assert server("/api/awake")[1] == b"no"
    server("/api/start", {"targets": "a", "mode": "automatic"})
    job = job_of(server, "@a")
    wait_for(lambda: job.status == "Waiting for live")
    assert server("/api/awake")[1] == b"watch"
    server("/api/settings", {"keep_awake": "live"})
    assert server("/api/awake")[1] == b"no"
    job.online = True
    assert server("/api/awake")[1] == b"live"
    # The helper knows no password, and nobody else gets in without one.
    server.handler.password = "x"
    assert server("/api/awake?helper") == (200, b"live")
    assert server.manager.helper_seen and server("/api/state")[0] == 401


def test_a_start_that_was_not_seen(forecast):
    library = forecast.library
    library.went_live("@new")
    assert library.lives["@new"][0][2] is False
    library.watched["@b"] = [[time.time() - 3600, time.time()]]
    library.went_live("@b")
    assert library.lives["@b"][0][2] is True


@pytest.fixture
def mac(tmp_path):
    """A computer with the programs of a Mac, which note how they are called."""
    tools = tmp_path / "bin"
    tools.mkdir()
    programs = {
        "uname": "echo Darwin",
        "pmset": 'echo "Now drawing from \'$(cat "$HOME/power")\'"',
        "curl": 'echo "$*" >> "$HOME/curl"; cat "$HOME/answer"',
        "caffeinate": 'echo "$*" >> "$HOME/caffeinate"',
        "launchctl": 'echo "$*" >> "$HOME/launchctl"; [ "$1" != bootout ]',
        "sleep": '[ "$1" = 30 ] && kill $PPID; exit 0',
    }
    for name, text in programs.items():
        (tools / name).write_text(f"#!/bin/bash\n{text}\n")
        (tools / name).chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    (home / "answer").write_text("watch")
    (home / "power").write_text("AC Power")

    def run(*args, script=HELPER):
        for name in ("curl", "caffeinate"):
            (home / name).unlink(missing_ok=True)
        path = f"{tools}:{os.environ['PATH']}"
        environment = {"HOME": str(home), "PATH": path}
        command = ["bash", str(script), *args]
        return subprocess.run(
            command, env=environment, capture_output=True, text=True, timeout=20
        )

    run.home = home
    return run


@pytest.mark.skipif(os.name == "nt", reason="needs bash")
@pytest.mark.parametrize(
    "answer, power, awake",
    [
        ("live", "Battery Power", True),
        ("watch", "AC Power", True),
        ("watch", "Battery Power", False),
        ("no", "AC Power", False),
        ("", "AC Power", False),
    ],
)
def test_helper_keeps_the_mac_awake(mac, answer, power, awake):
    (mac.home / "answer").write_text(answer)
    (mac.home / "power").write_text(power)
    mac("run", "8099")
    time.sleep(0.2)
    assert "127.0.0.1:8099/api/awake?helper" in (mac.home / "curl").read_text()
    assert (mac.home / "caffeinate").exists() == awake


@pytest.mark.skipif(os.name == "nt", reason="needs bash")
def test_helper_installs_and_leaves_nothing(mac):
    import plistlib

    done = mac("install")
    assert done.returncode == 0 and "answers: watch" in done.stdout, done.stderr
    [agent] = (mac.home / "Library" / "LaunchAgents").iterdir()
    data = plistlib.loads(agent.read_bytes())
    script = Path(data["ProgramArguments"][1])
    assert script.read_bytes() == HELPER.read_bytes()
    assert data["ProgramArguments"][2:] == ["run", "8080"] and data["KeepAlive"]
    assert "bootstrap gui/" in (mac.home / "launchctl").read_text()
    assert "The recorder says: watch" in mac("status").stdout
    assert mac("install").returncode == 0  # again, as an update
    mac("uninstall")
    assert not agent.exists() and not script.parent.exists()


def test_timetable_gets_the_recent_lives(server):  # noqa: F811
    now = time.time()
    server("/api/start", {"targets": "a", "mode": "automatic"})
    old, new = [now - 99999, now - 99000], [now - 900, now - 60]
    server.manager.library.lives["@a"] = [old, [*new, True]]
    [creator] = json.loads(server("/api/state")[1])["creators"]
    assert creator["recent"] == [new]
