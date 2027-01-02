import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import time
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

sys.path[:0] = map(str, Path(__file__).resolve().parents[:2])

from test_webui import backend, server, webui  # noqa: E402, F401
import webui_bot  # noqa: E402
from webui import measure  # noqa: E402
from webui_library import Library, creator_of  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg")
LINE = "[*] 2026-01-01 10:00:00 - "


def state(server):  # noqa: F811
    return json.loads(server("/api/state")[1])


def wait_for(check, seconds=20):
    deadline = time.time() + seconds
    while not (result := check()):
        assert time.time() < deadline, "took too long"
        time.sleep(0.05)
    return result


def make_video(path, seconds=4):
    command = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi"]
    command += ["-i", f"testsrc=s=180x320:r=10:d={seconds}"]
    command += ["-f", "lavfi", "-i", f"sine=d={seconds}", "-g", "10"]
    command += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    form = ["-f", "flv"] if path.name.endswith("_flv.mp4") else []
    subprocess.run([*command, *form, str(path)], check=True)


@pytest.fixture
def telegram(server, monkeypatch):  # noqa: F811
    """A connected account, and uploads that do what `results` says."""
    manager = server.manager
    monkeypatch.setattr(manager.telegram, "account", lambda: "sam")
    results, uploads = [], []

    class Upload(backend.Upload):
        active = True

        def __init__(self, path, part=1, start=0):
            self.label = f"Upload {path.name}"
            self.status = self.detail = self.error = ""
            self.lines, self.reached = [], [part, start]
            self.done = False
            uploads.append(self)

    monkeypatch.setattr(backend, "Upload", Upload)
    yield SimpleNamespace(results=results, uploads=uploads)
    for job in uploads:
        job.active = False


@pytest.mark.parametrize(
    "name, creator",
    [
        ("l_a_d_y35 2027-01-01 17-03.mp4", "@l_a_d_y35"),
        ("a 2027-01-01 17-03 (2).mp4", "@a"),
        ("a 2027-01-01 17-03 clip 2.mp3", "@a"),
        ("a 2027-01-01 17-03_flv.mp4", "@a"),
        ("l_a_d_y35_24.mp4", "@l_a_d_y35"),
        ("nonamme033_01_2.mp4", "@nonamme033"),
        ("nonamme033_01_2 clip 1.mp4", "@nonamme033"),
        ("user_77_24.mp4", "@user_77"),
    ],
)
def test_creator_of(name, creator):
    assert creator_of(name, {"@user_77"}) == creator


def test_creators_stay_and_switch(server):  # noqa: F811
    server("/api/start", {"targets": "a", "mode": "automatic"})
    manager = server.manager

    def creator():
        manager.tick()
        return state(server)["creators"][0]

    assert creator()["on"] and not state(server)["jobs"]
    # The other mode needs a new process, which starts when the old one ended.
    assert server("/api/creator", {"name": "@a", "mode": "alert"})[0] == 200
    assert creator()["on"]
    wait_for(lambda: creator() and manager.jobs[manager._active("@a")].alert_only)
    assert backend.read_json(webui.WATCHING)["watching"][0][2] == "alert"
    server("/api/creator", {"name": "@a", "on": False})
    wait_for(lambda: not creator()["on"] and manager._active("@a") is None)
    assert backend.read_json(webui.WATCHING)["watching"] == []
    server("/api/creator", {"name": "@a", "remove": True})
    assert state(server)["creators"] == []
    assert server("/api/creator", {"name": "../x", "on": True})[0] == 404


def test_library_survives_a_restart(server):  # noqa: F811
    library = server.manager.library
    assert library.went_live("@a") and not library.went_live("@a")
    server("/api/favourite", {"name": "a_01.mp4", "on": True})
    library.save()
    again = Library()
    assert not again.went_live("@a")
    video = server.manager.video("a_01.mp4")
    assert again.video(video)["favourite"]
    # Another file under the same name is not the favourite.
    video.write_bytes(b"new")
    assert "favourite" not in again.video(video)


def test_failed_upload_is_tried_again(server, telegram):  # noqa: F811
    manager = server.manager
    assert server("/api/upload", {"name": "a_01.mp4"})[0] == 200
    assert server("/api/upload", {"name": "a_01.mp4"})[0] == 400
    assert server("/api/delete", {"name": "a_01.mp4"})[0] == 400
    (job,) = telegram.uploads
    job.handle_message(False, "Parts sent: 2, up to second 70.5")
    job.active, job.detail = False, "No connection"
    (video,) = state(server)["videos"]
    assert video["error"] == "No connection"
    assert 50 < video["queue"] - time.time() <= 60
    manager.tick()
    assert len(telegram.uploads) == 1
    server("/api/upload", {"name": "a_01.mp4"})
    assert telegram.uploads[1].reached == [3, 70.5]  # not from the beginning
    telegram.uploads[1].active, telegram.uploads[1].done = False, True
    (video,) = state(server)["videos"]
    assert video["sent"] and not video["queue"] and not video["error"]


def test_upload_gives_up_in_the_end(server, telegram):  # noqa: F811
    path = server.manager.video("a_01.mp4")
    server("/api/upload", {"name": "a_01.mp4"})
    for _ in range(5):
        telegram.uploads[-1].active = False
        server.manager.collect()
        if "queue" in server.manager.library.video(path):
            server.manager.library.update(path, queue=1)
            server.manager.tick()
    assert len(telegram.uploads) == 5
    assert "could not be sent" in state(server)["alerts"][-1]["text"]


def test_recordings_are_sent_when_wanted(server, telegram, tmp_path):  # noqa: F811
    server("/api/start", {"targets": "a", "mode": "automatic", "telegram": True})
    job = next(iter(server.manager.jobs.values()))
    job.handle_line(f"{LINE}Finished converting {tmp_path}/videos/a_01.mp4")
    server.manager.tick()
    assert [job.label for job in telegram.uploads] == ["Upload a_01.mp4"]


def test_clean_up(server, monkeypatch, tmp_path):  # noqa: F811
    manager, folder = server.manager, tmp_path / "videos"
    free = [100e9]
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(webui.shutil, "disk_usage", lambda path: usage(0, 0, free[0]))

    def left():
        manager._clean_up()
        return {path.name for path in manager.files()}

    names = {"old.mp4", "sent.mp4", "sent_old.mp4", "star.mp4", "new.mp4"}
    (folder / "a_01.mp4").unlink()
    for name in names:
        (folder / name).write_bytes(b"x")
    for name in ("old.mp4", "sent_old.mp4", "star.mp4"):
        past = time.time() - 9 * 86400
        os.utime(folder / name, (past, past))
    for name in ("sent.mp4", "sent_old.mp4", "star.mp4"):
        manager.library.update(folder / name, sent=1)
    manager.library.update(folder / "star.mp4", favourite=True)

    assert left() == names  # nothing is deleted unless asked for
    free[0] = 1e9
    assert left() == names
    assert state(server)["low"] and len(state(server)["alerts"]) == 1

    assert server("/api/settings", {"clean_sent": "x"})[0] == 400
    server("/api/settings", {"clean_sent": "low"})
    monkeypatch.setattr(  # enough room once one is gone
        webui.shutil,
        "disk_usage",
        lambda path: usage(0, 0, 1e9 if (folder / "sent_old.mp4").exists() else 9e9),
    )
    assert left() == names - {"sent_old.mp4"}
    server("/api/settings", {"clean_sent": "always"})
    assert left() == {"old.mp4", "star.mp4", "new.mp4"}
    server("/api/settings", {"clean_sent": "", "clean_days": "7"})
    assert left() == {"star.mp4", "new.mp4"}


@needs_ffmpeg
def test_clip_and_sound(server, tmp_path):  # noqa: F811
    folder = tmp_path / "videos"
    make_video(folder / "b_01.mp4")
    clip = {"name": "b_01.mp4", "start": 1.5, "end": 3}
    for bad in ({"end": 1}, {"start": -1}, {"end": "nan"}):
        assert server("/api/clip", {**clip, **bad})[0] == 400
    assert server("/api/clip", clip)[0] == 200
    assert server("/api/clip", {**clip, "sound": True})[0] == 200
    names = {"b_01 clip 1.mp4", "b_01 clip 2.mp3"}
    wait_for(lambda: names <= {video["name"] for video in state(server)["videos"]})
    for name in names:
        assert webui.measure(folder / name)["duration"] == pytest.approx(1.5, abs=0.15)
    assert not list(folder.glob("*.cutting"))


@needs_ffmpeg
def test_left_over_recording_is_repaired(server, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(backend, "ROOT", webui.ROOT)
    raw = tmp_path / "videos" / "b 2027-01-01 10-00_flv.mp4"
    make_video(raw)
    manager = server.manager
    manager._repair()
    assert not manager.jobs  # it may still be recorded
    os.utime(raw, (time.time() - 3600,) * 2)
    manager._repair()
    videos = wait_for(
        lambda: [v for v in state(server)["videos"] if v["name"].startswith("b ")]
    )
    assert videos[0]["creator"] == "@b" and not raw.exists()


@needs_ffmpeg
@pytest.mark.parametrize("lost", [0, 50])
def test_watch_a_recording_that_grows(server, monkeypatch, tmp_path, lost):  # noqa: F811
    source = tmp_path / "source_flv.mp4"
    make_video(source, 12)
    data = source.read_bytes()
    raw = tmp_path / "videos" / "a 2027-01-01 10-00_flv.mp4"
    assert server("/live/@a")[0] == 404
    server("/api/start", {"targets": "a", "mode": "automatic"})
    half = len(data) // 2
    raw.write_bytes(data[:half])
    assert state(server)["recording"] == ["@a"]
    got = []

    def play():
        done = []

        def write(chunk):
            got.append(chunk)
            if len(got) == 1:
                with raw.open("ab") as file:
                    # A reconnect leaves a second FLV header in the middle of
                    # the file, maybe after a tag that broke off.
                    file.write(data[half : len(data) - lost] + data)
                done.append(True)

        webui.webui_live.play(raw, lambda: not done, write)

    play()
    played = tmp_path / "played.mp4"
    played.write_bytes(b"".join(got))
    command = ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0"]
    command += ["-show_entries", "stream=nb_read_frames", "-of", "csv=p=0"]
    result = subprocess.run(
        [*command, str(played)], capture_output=True, text=True, check=True
    )
    assert int(result.stdout) > 235 and not result.stderr


@needs_ffmpeg
def test_live_view_starts_near_the_end(tmp_path):
    source = tmp_path / "source_flv.mp4"
    make_video(source, 12)
    data = source.read_bytes()
    raw = tmp_path / "a_flv.mp4"
    raw.write_bytes(data[:-50] + data + data)
    start, setups = webui.webui_live._walk(raw).start()
    assert start > 2 * len(data) - 50
    assert "video setup" in setups


def test_bot_commands(server):  # noqa: F811
    def say(text):
        return webui_bot.answer(server.manager, text)

    assert "Nobody" in say("/status") or "free" in say("/status")
    assert "@sam.1 from now on" in say("/watch Sam.1")
    assert state(server)["creators"][0]["on"]
    assert "@sam.1" in say("/status@my_bot")
    assert "Not in your list" in say("/stop x")
    assert "Stopped @sam.1" in say("/stop Sam.1")
    assert not state(server)["creators"][0]["on"]
    assert "not a TikTok username" in say("/watch a/b")
    assert "/watch:" in say("hello")


def test_bot_obeys_only_its_owner(server, monkeypatch):  # noqa: F811
    backend.write_private_json(backend.TELEGRAM, {"bot_token": "1:a", "bot_chat": 7})
    now = time.time()
    updates = [
        {"chat": {"id": 8}, "text": "/watch stranger", "date": now},
        {"chat": {"id": 7}, "text": "/watch late", "date": now - 3600},
        {"chat": {"id": 7}, "text": "/watch mine", "date": now},
    ]

    class Stop(Exception):
        pass

    def call(token, method, **data):
        if method == "getUpdates":
            if data["offset"]:
                raise Stop
            return [{"update_id": n, "message": m} for n, m in enumerate(updates, 1)]

    monkeypatch.setattr(webui_bot, "_call", call)
    with pytest.raises(Stop):
        webui_bot.listen(server.manager)
    assert list(server.manager.library.creators) == ["@mine"]


def test_alert_only_never_records(tmp_path, monkeypatch):
    """The real recorder in the real process, with a TikTok of its own."""
    fake = f"""
import sys
sys.path.insert(0, {str(webui.ROOT / "src")!r})
from core.tiktok_api import TikTokAPI
TikTokAPI.get_room_id_from_user = lambda *a: "1"
TikTokAPI.is_country_blacklisted = lambda *a: False
TikTokAPI.is_room_alive = lambda *a: True
"""
    script = backend.ALERT_ONLY.replace(
        "from core.tiktok_recorder", fake.strip() + "\nfrom core.tiktok_recorder", 1
    )
    monkeypatch.setattr(backend.Watcher, "SCRIPT", script)
    settings = {**backend.DEFAULTS, "output": str(tmp_path)}
    job = backend.Watcher("@a", ["-user", "a", *backend.build_args(settings)])
    try:
        wait_for(lambda: job.status == "Live now" or not job.active)
        assert list(job.went_live) == ["@a"], list(job.lines)
        job.stop()
        wait_for(lambda: not job.active)
    finally:
        job.process.kill()
    assert job.status == "Stopped"
    assert list(tmp_path.iterdir()) == []


def as_tiktok_sends_it(flv):
    """H.265 under codec id 12, made from the newer FLV that FFmpeg writes."""
    result, at = bytearray(flv[:13]), 13
    while at < len(flv):
        size = int.from_bytes(flv[at + 1 : at + 4], "big")
        header, body = flv[at : at + 11], flv[at + 11 : at + 11 + size]
        at += size + 15
        if header[0] == 9:
            kind = body[0] & 15
            if kind not in (0, 1, 3):  # the end of the sequence, metadata
                continue
            rest = b"\0\0\0" + body[5:] if kind != 1 else body[5:]
            body = bytes([body[0] & 0x70 | 12, min(kind, 1)]) + rest
        size = len(body).to_bytes(3, "big")
        result += header[:1] + size + header[4:] + body
        result += (len(body) + 11).to_bytes(4, "big")
    return bytes(result)


@needs_ffmpeg
def test_full_hd_h265_is_kept_as_it_is(tmp_path, monkeypatch):
    """From the stream to the MP4, through the real recorder."""
    from test_tiktok_recorder import FakeRecordingTikTokAPI

    from core.tiktok_recorder import TikTokRecorder, reads_h265
    from utils.enums import Mode
    from utils.recorder_config import RecorderConfig

    if not reads_h265():
        pytest.skip("needs FFmpeg 6.1")
    flv = tmp_path / "x.flv"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi"]
    command += ["-i", "testsrc=s=1080x1920:r=10:d=3", "-f", "lavfi", "-i", "sine=d=3"]
    command += ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    command += ["-x265-params", "log-level=none:keyint=10", "-c:a", "aac", str(flv)]
    if subprocess.run(command, capture_output=True).returncode:
        pytest.skip("needs libx265")
    data = as_tiktok_sends_it(flv.read_bytes())

    class API(FakeRecordingTikTokAPI):
        prefer_h264 = False

        def download_flv_stream(self, url):
            return iter([data[:100_000], data[100_000:]])

    folder = tmp_path / "out"
    config = RecorderConfig(mode=Mode.MANUAL, cookies={}, output=str(folder))
    recorder = TikTokRecorder(config)
    recorder.tiktok = API(["https://cdn/origin.flv"], [True, False])
    recorder.start_recording("creator", "1")

    (saved,) = folder.iterdir()
    command = ["ffprobe", "-v", "error", "-select_streams", "v:0"]
    command += ["-show_entries", "stream=codec_name,codec_tag_string,width,height"]
    command += ["-of", "csv=p=0", str(saved)]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.stdout.strip() == "hevc,hvc1,1080,1920"
    assert webui.measure(saved)["duration"] == pytest.approx(3, abs=0.2)

    # And it can be watched while it is being recorded.
    raw = tmp_path / "creator 2027-01-01 10-00_flv.mp4"
    raw.write_bytes(data)
    got = []
    webui.webui_live.play(raw, lambda: False, got.append)
    live = tmp_path / "live.mp4"
    live.write_bytes(b"".join(got))
    command[-1] = str(live)
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.stdout.strip() == "hevc,hvc1,1080,1920"


def test_tiktok_login_is_checked_in_its_data_centre(monkeypatch):
    from webui_tiktok import check, clean

    asked = []

    class Client:
        def __init__(self, proxy, cookies):
            assert cookies["sessionid"] == cookies["sessionid_ss"] == "s" * 32
            self.req, self.centre = self, cookies["tt-target-idc"]

        def get(self, url, timeout):
            asked.append(self.centre)
            good = self.centre == good_centre
            data = {"username": "sam"} if good else {"name": "session_expired"}
            return SimpleNamespace(json=lambda: {"data": data})

    monkeypatch.setattr("webui_tiktok.HttpClient", Client)
    good_centre = "useast2a"
    assert check("s" * 32) == ("sam", "useast2a")
    assert asked[0].startswith("eu")
    good_centre = None
    assert check("s" * 32) == ("", None)
    monkeypatch.setattr(Client, "get", lambda *args, **kwargs: {}["blocked"])
    assert check("s" * 32) == (None, None)
    assert clean(f" sessionid_ss={'a' * 32}; ") == "a" * 32
    with pytest.raises(ValueError):
        clean("sam@example.com")


def test_new_login_reaches_whoever_is_waiting(server):  # noqa: F811
    server("/api/start", {"targets": "a b", "mode": "automatic"})
    manager = server.manager
    first, second = manager.jobs.values()
    refused = "TikTok shows this live only to logged-in people. Add your login"
    wait_for(lambda: first.status == second.status == "Waiting for live")
    first.handle_line(LINE + refused)
    first.handle_line(LINE + "Waiting 1 minutes before recheck")
    assert (first.status, first.detail) == ("Login needed", refused)
    second.handle_line(LINE + "Started recording (stream 1/1, FLV)...")
    status, _ = server("/api/settings", {"sessionid_ss": "a" * 32})
    assert status == 200
    assert first.stopping and not second.stopping
    assert state(server)["creators"][0]["on"]


def test_videos_from_the_computer_go_to_telegram(server, telegram, tmp_path):  # noqa: F811
    def send(name, data=b"movie", **headers):
        headers = {"Content_Type": "application/octet-stream", **headers}
        connection = http.client.HTTPConnection(*server.address, timeout=5)
        path = f"/api/file?name={quote(name)}"
        connection.request(
            "POST", path, data, {k.replace("_", "-"): v for k, v in headers.items()}
        )
        response = connection.getresponse()
        return response.status, response.read()

    folder = tmp_path / "videos"
    assert send("my trip.MP4")[0] == 200
    assert send("my trip.mp4", b"other")[0] == 200
    assert (folder / "my trip.mp4").read_bytes() == b"movie"
    assert (folder / "my trip (2).mp4").read_bytes() == b"other"
    assert [job.label for job in telegram.uploads] == ["Upload my trip.mp4"]
    assert send("../../evil.mp4")[0] == 200 and (folder / "evil.mp4").exists()
    for name, data in (
        ("a.exe", b"x"),
        (".mp4", b"x"),
        ("a.mp4", b""),
        ("b.mov", b"x"),
    ):
        assert send(name, data)[0] == 400, name
    # Other websites could send these without asking first.
    assert send("c.mp4", Content_Type="text/plain")[0] == 415
    assert send("c.mp4", Host="evil.example")[0] == 403
    assert not list(folder.glob(".upload-*"))


@needs_ffmpeg
def test_mov_becomes_mp4(server, telegram, tmp_path):  # noqa: F811
    make_video(tmp_path / "x.mp4", 1)
    data = (tmp_path / "x.mp4").read_bytes()
    name = server.manager.add_file("clip.mov", io.BytesIO(data), len(data))
    assert name == "clip.mp4" and measure(tmp_path / "videos" / name)["height"] == 320
