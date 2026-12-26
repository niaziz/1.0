import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core.tiktok_recorder import TikTokRecorder  # noqa: E402
from utils import live_writer  # noqa: E402
from utils.enums import Mode  # noqa: E402
from utils.live_writer import Mp4Recording, RawRecording  # noqa: E402
from utils.recorder_config import RecorderConfig  # noqa: E402

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="needs FFmpeg",
)


def _clip(tmp_path_factory, seconds=4, size="160x120", form="flv", audio=True):
    path = tmp_path_factory.mktemp("clip") / f"clip.{form}"
    args = ["ffmpeg", "-loglevel", "error"]
    args += ["-f", "lavfi", "-i", f"testsrc=size={size}:rate=25"]
    args += ["-f", "lavfi", "-i", "sine=sample_rate=44100"]
    args += ["-map", "0:v", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "25"]
    if audio:
        args += ["-map", "1:a", "-c:a", "aac"]
    subprocess.run([*args, "-t", str(seconds), str(path)], check=True)
    return path.read_bytes()


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return _clip(tmp_path_factory)


@pytest.fixture(scope="module")
def tall_clip(tmp_path_factory):
    return _clip(tmp_path_factory, size="120x160")


@pytest.fixture(scope="module")
def ts_clip(tmp_path_factory):
    return _clip(tmp_path_factory, form="ts")


def _tags(flv):
    pos, tags = 13, []
    while pos < len(flv):
        end = pos + 15 + int.from_bytes(flv[pos + 1 : pos + 4], "big")
        tags.append(flv[pos:end])
        pos = end
    return tags


def _time(tag):
    return int.from_bytes(tag[4:7], "big") | tag[7] << 24


def _moved(tags, by, start=0):
    """The tags from `start` ms on, stamped `by` ms later."""
    result = []
    for tag in tags:
        setup = tag[0] == 18 or tag[12] == 0
        if setup or _time(tag) >= start:
            ts = _time(tag) + by
            stamp = (ts & 0xFFFFFF).to_bytes(3, "big") + bytes([ts >> 24])
            result.append(tag[:4] + stamp + tag[8:])
    return b"".join(result)


def _probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-count_frames"]
        + ["-of", "json", str(path)],
        capture_output=True,
        check=True,
    )
    assert not result.stderr
    info = json.loads(result.stdout)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    return _Info(info, video, audio)


class _Info:
    def __init__(self, info, video, audio):
        self.duration = float(info["format"]["duration"])
        self.frames = int(video["nb_read_frames"])
        self.size = (video["width"], video["height"])
        self.has_audio = bool(audio)


def _record(folder, *connections, protocol="flv", chunk=5000):
    recording = Mp4Recording(str(folder / "anna_26"), protocol)
    for data in connections:
        recording.start_connection()
        for pos in range(0, len(data), chunk):
            recording.write(data[pos : pos + chunk])
    return recording.close()


def _wait_for_output(path):
    deadline = time.time() + 10
    while not path.exists() or path.stat().st_size < 20_000:
        assert time.time() < deadline
        time.sleep(0.05)


def _names(folder):
    return sorted(path.name for path in folder.iterdir())


def _assert_plays(path, seconds=4, size=(160, 120)):
    info = _probe(path)
    assert info.duration == pytest.approx(seconds, abs=0.2)
    assert info.frames == pytest.approx(seconds * 25, abs=1)
    assert info.size == size
    assert info.has_audio
    # Players take the length from the header of the file.
    _, moov = live_writer._read_moov(path)
    header = moov.index(b"mvhd") + 4
    scale = int.from_bytes(moov[header + 12 : header + 16], "big")
    length = int.from_bytes(moov[header + 16 : header + 20], "big")
    assert length / scale == pytest.approx(seconds, abs=0.2)


def test_stream_is_written_straight_to_mp4(tmp_path, clip):
    # A viewer joins a live that has been running for hours.
    data = clip[:13] + _moved(_tags(clip), 9_000_000)
    saved, left = _record(tmp_path, data)
    assert saved == [str(tmp_path / "anna_26.mp4")] and not left
    assert _names(tmp_path) == ["anna_26.mp4"]  # no FLV
    _assert_plays(saved[0])


def test_hls_is_written_straight_to_mp4(tmp_path, ts_clip):
    saved, _ = _record(tmp_path, ts_clip, protocol="hls")
    assert _names(tmp_path) == ["anna_26.mp4"]
    _assert_plays(saved[0])


def test_reconnect_starts_a_new_part(tmp_path, clip):
    # The first connection breaks inside a tag.
    saved, _ = _record(tmp_path, clip[:-100], clip)
    assert _names(tmp_path) == ["anna_26.mp4", "anna_26_part2.mp4"]
    _assert_plays(saved[0])
    _assert_plays(saved[1])


def test_connection_without_video_makes_no_part(tmp_path, clip):
    _record(tmp_path, clip, clip[:13], clip)
    assert _names(tmp_path) == ["anna_26.mp4", "anna_26_part2.mp4"]


def test_new_resolution_starts_a_new_part(tmp_path, clip, tall_clip):
    saved, _ = _record(tmp_path, clip + _moved(_tags(tall_clip), 4000))
    assert len(saved) == 2
    _assert_plays(saved[0])
    _assert_plays(saved[1], size=(120, 160))


def test_repeated_setup_does_not_split_the_video(tmp_path, clip):
    saved, _ = _record(tmp_path, clip + _moved(_tags(clip), 4000))
    assert len(saved) == 1
    _assert_plays(saved[0], seconds=8)


def test_timestamp_restart_starts_a_new_part(tmp_path, clip):
    saved, _ = _record(tmp_path, clip + _moved(_tags(clip), 0))
    assert len(saved) == 2
    _assert_plays(saved[1])


def test_first_frames_stamped_zero_do_not_split_the_video(tmp_path, clip):
    tags = _tags(clip)
    first = next(i for i, t in enumerate(tags) if t[0] == 9 and t[12] == 1)
    data = clip[:13] + b"".join(tags[: first + 1])
    data += _moved(tags[first + 1 :], 9_000_000)
    saved, _ = _record(tmp_path, data)
    assert len(saved) == 1
    _assert_plays(saved[0])


def test_recording_starts_at_a_keyframe(tmp_path, clip):
    saved, _ = _record(tmp_path, clip[:13] + _moved(_tags(clip), 0, start=500))
    _assert_plays(saved[0], seconds=3)


def test_video_without_audio(tmp_path, tmp_path_factory):
    saved, _ = _record(tmp_path, _clip(tmp_path_factory, audio=False))
    info = _probe(saved[0])
    assert info.frames == 100 and not info.has_audio


def test_audio_only_stream_is_kept(tmp_path, clip):
    tags = [tag for tag in _tags(clip) if tag[0] == 8]
    saved, _ = _record(tmp_path, clip[:13] + b"".join(tags))
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration"]
        + ["-of", "csv=p=0", saved[0]],
        capture_output=True,
        text=True,
    )
    kind, duration = result.stdout.strip().split(",")
    assert kind == "audio" and float(duration) == pytest.approx(4, abs=0.2)


def test_unfinished_recording_is_playable(tmp_path, tmp_path_factory):
    # As after a power cut: FFmpeg gets no chance to finish the file.
    clip = _clip(tmp_path_factory, seconds=12)
    recording = Mp4Recording(str(tmp_path / "anna_26"), "flv")
    recording.start_connection()
    recording.write(clip)
    path = tmp_path / "anna_26_recording.mp4"
    part = recording._part
    _wait_for_output(path)
    part._process.kill()
    part._process.wait()
    assert _probe(path).frames >= 25
    recording.close()


def test_ffmpeg_that_refuses_the_stream_loses_nothing(monkeypatch, tmp_path, clip):
    # The live FFmpeg fails; the conversion at the end uses the real one.
    real = live_writer._Part.__init__

    def broken(self, path, input_format, cmd, hevc):
        real(self, path, "matroska", cmd, hevc)

    monkeypatch.setattr(live_writer._Part, "__init__", broken)
    data = clip[:13] + _moved(_tags(clip), 9_000_000)
    saved, left = _record(tmp_path, data)
    assert saved and not left
    assert _names(tmp_path) == ["anna_26.mp4"]
    _assert_plays(saved[0])


def test_ffmpeg_that_dies_later_keeps_both_halves(tmp_path, clip):
    recording = Mp4Recording(str(tmp_path / "anna_26"), "flv")
    recording.start_connection()
    path = tmp_path / "anna_26_recording.mp4"
    recording.write(clip + _moved(_tags(clip), 4000))
    _wait_for_output(path)
    recording.write(_moved(_tags(clip), 8000))
    recording._part._process.kill()
    recording._part._process.wait()
    recording.write(_moved(_tags(clip), 12_000))
    saved, left = recording.close()
    assert [Path(path).name for path in saved] == ["anna_26.mp4", "anna_26_part2.mp4"]
    assert not left
    _assert_plays(saved[1])


def test_damaged_stream_is_saved_and_converted(tmp_path, clip):
    saved, left = _record(tmp_path, clip + b"\xff" * 50 + clip)
    assert Path(saved[0]).name == "anna_26.mp4"
    _assert_plays(saved[0])
    # The stitcher may keep the raw file for repair.
    assert len(saved) == 2 and not left


def test_discard_leaves_nothing(tmp_path, clip):
    recording = Mp4Recording(str(tmp_path / "anna_26"), "flv")
    recording.start_connection()
    recording.write(clip)
    recording.discard()
    assert _names(tmp_path) == []


def test_hevc_is_tagged_for_apple_players():
    assert live_writer._is_hevc(b"\x09" + b"\0" * 10 + b"\x1c\x00")
    assert not live_writer._is_hevc(b"\x09" + b"\0" * 10 + b"\x17\x00")
    assert live_writer._is_hevc(b"\x09" + b"\0" * 10 + b"\x90hvc1")
    assert not live_writer._is_hevc(b"\x09" + b"\0" * 10 + b"\x90av01")


@pytest.mark.parametrize(
    "options, kind",
    [({}, Mp4Recording), ({"convert_after": True}, RawRecording)]
    + [({"bitrate": "1M"}, RawRecording)],
)
def test_recorder_writes_mp4_unless_told_otherwise(tmp_path, options, kind):
    config = RecorderConfig(
        mode=Mode.MANUAL, user="anna", cookies={}, output=str(tmp_path), **options
    )
    recording = TikTokRecorder(config)._open_recording("anna_26", "flv")
    assert type(recording) is kind
    recording.discard()


def test_unfinished_recording_takes_its_name(tmp_path):
    config = RecorderConfig(
        mode=Mode.MANUAL, user="anna", cookies={}, output=str(tmp_path)
    )
    recorder = TikTokRecorder(config)
    name = recorder._next_recording_name("anna")
    (tmp_path / f"{name}_recording.mp4").touch()
    assert recorder._next_recording_name("anna") == f"{name}_1"


def test_recorder_saves_one_mp4_per_connection(monkeypatch, tmp_path, clip):
    class Api:
        alive = iter([True, True, False])

        def get_live_url_candidates(self, room_id, user=None):
            return ["https://example.com/live.flv"]

        def is_room_alive(self, room_id):
            return next(self.alive)

        def is_hls_url(self, url):
            return False

        def download_flv_stream(self, url):
            yield from (clip[i : i + 4096] for i in range(0, len(clip), 4096))

    config = RecorderConfig(
        mode=Mode.MANUAL, user="anna", cookies={}, output=str(tmp_path)
    )
    recorder = TikTokRecorder(config)
    recorder.tiktok = Api()
    sent = []
    monkeypatch.setattr(recorder, "_send_telegram_notification", sent.append)
    recorder.start_recording("anna", "1")
    first, second = sorted(tmp_path.iterdir())
    assert second.name == f"{first.stem}_part2.mp4"
    _assert_plays(first)
    _assert_plays(second)
    assert sent[-1].endswith(f"{first.name} and 1 more part(s)")


def test_console_uploads_every_part_of_the_latest_recording(monkeypatch, tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import control

    names = ["bob_1.mp4", "anna_26.mp4", "anna_26_part2.mp4", "bob_2_recording.mp4"]
    for age, name in enumerate(names):
        (tmp_path / name).touch()
        os.utime(tmp_path / name, (age + 1, age + 1))
    monkeypatch.setattr(control, "OUTPUT", tmp_path)
    assert [path.name for path in control.latest_recording()] == names[1:3]
