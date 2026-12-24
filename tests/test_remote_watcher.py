import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import remote_watcher  # noqa: E402


def test_remote_watcher_passes_proxy_environment_variable(monkeypatch, tmp_path):
    captured = {}

    monkeypatch.setenv("TIKTOK_LIVE_URL", "https://www.tiktok.com/@creator/live")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    monkeypatch.setenv("TIKTOK_PROXY", "http://user:pass@proxy.example:8080")
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(remote_watcher, "read_cookies", lambda: {})

    class FakeRecorder:
        def __init__(self, config):
            captured["config"] = config

        def run(self):
            captured["ran"] = True

    monkeypatch.setattr(remote_watcher, "TikTokRecorder", FakeRecorder)

    remote_watcher.main()

    assert captured["ran"] is True
    assert captured["config"].proxy == "http://user:pass@proxy.example:8080"
