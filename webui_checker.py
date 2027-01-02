"""Looks for the lives of all waiting creators, one after another. A recorder is
only started when somebody is live, so that waiting costs next to nothing."""

import sys
import time
from collections import deque
from threading import Thread, current_thread

import gui_backend as backend

sys.path.append(str(backend.ROOT / "src"))

GAP = 2  # seconds at least between the start of two checks
AT_ONCE = 3  # so that one slow answer does not hold up the others
AGAIN = 10  # after a recording, in case the live goes on
RETRY = 120  # after TikTok could not be asked
NAME = "checker"


def _quiet(record):
    # Every check would say how it went about it. What matters is shown anyway.
    return current_thread().name != NAME


def look(user, proxy):
    """Whether this creator is live at this moment."""
    from core.tiktok_api import TikTokAPI
    from utils.custom_exceptions import LiveNotFound, UserLiveError
    from utils.logger_manager import logger
    from utils.utils import login_cookies

    logger.addFilter(_quiet)  # added once, however often this is called
    api = TikTokAPI(
        proxy=proxy or None,
        cookies=login_cookies(backend.read_json(backend.COOKIES)),
    )
    try:
        room = api.get_room_id_from_user(user)
        return bool(room) and api.is_room_alive(room)
    except LiveNotFound:
        return False
    except UserLiveError as error:
        if "not hosting" in str(error):
            return False
        raise


class Checked(backend.Recorder):
    """A creator who is waited for. While they are live, a recorder of their own
    (`inner`) does the work, and this shows what it does."""

    def __init__(self, label, args, alert_only, settings):
        # Not Recorder's: nothing starts yet.
        self.label = label
        self.args, self.alert_only, self.settings = args, alert_only, settings
        self.status, self.detail, self.error, self.refused = "Starting", "", "", ""
        self.lines, self.went_live, self.saved = deque(), deque(), deque()
        self._said = deque(maxlen=8)
        self.stopping = self.online = self._many = self._done = False
        self.creator = self.recording_since = self.inner = None
        self.checking = False
        self.due = 0
        self.pace = None  # seconds between checks, when not the usual

    @property
    def active(self):
        return not self._done

    def waiting(self, now):
        """Whether it is time to look."""
        idle = not (self._done or self.stopping or self.inner or self.checking)
        return idle and now >= self.due

    def set_pace(self, seconds):
        if self.pace != seconds:
            if self.pace and seconds < self.pace:  # do not sit out the long wait
                self.due = min(self.due, time.time() + seconds)
            self.pace = seconds

    def stop(self):
        if self._done:
            return
        self.stopping = True
        if self.inner:
            self.inner.stop()
            self.sync()
        else:
            self.status, self.detail, self._done = "Stopped", "", True

    def found(self, live, problem=""):
        """The answer of a check."""
        self.checking = False
        if self._done or self.stopping:
            return
        usual = self.pace or int(self.settings()["interval"]) * 60
        self.due = time.time() + (RETRY if problem else usual)
        if problem:
            if self.status != "Retrying":
                self.lines.append(f"{problem.rstrip('.')}. Trying again soon.")
            self.status, self.detail = "Retrying", problem
        elif not live:
            if self.status != "Waiting for live":
                self.lines.append("Waiting for the next live.")
            self.online = False
            self.status = "Waiting for live"
            self.detail = f"Offline at {time.strftime('%H:%M')}"
        elif self.alert_only:
            if not self.online:
                self.went_live.append(self.label)
                self.lines.append(f"{self.label} is live.")
                self.online, self.creator = True, self.label
            self.status, self.detail = "Live now", "Alert only, not recording"
        else:
            self.inner = backend.Recorder(self.label, self.args)
            self.status, self.detail = "Starting", ""

    def sync(self):
        """Takes over what the recorder did."""
        inner = self.inner
        if not inner:
            return
        ended = not inner.active  # asked first, so that nothing is missed
        for name in ("lines", "went_live", "saved"):
            news = getattr(inner, name)
            while news:
                getattr(self, name).append(news.popleft())
        for name in ("status", "detail", "error", "online", "creator"):
            setattr(self, name, getattr(inner, name))
        self.recording_since = inner.recording_since
        if not ended:
            return
        self.inner, self.online = None, False
        if self.stopping:
            self._done = True
        elif self.status == "Finished":
            self.status, self.due = "Waiting for live", time.time() + AGAIN
        else:
            refused = self.error.startswith("TikTok shows this live only")
            self.status = "Login needed" if refused else "Waiting for live"
            self.due = time.time() + int(self.settings()["interval"]) * 60


class Checker:
    """The one that asks TikTok."""

    def __init__(self, manager):
        self.manager = manager
        self.started = 0
        Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.manager.closing:
            if job := self._next():
                Thread(target=self._check, args=(job,), name=NAME, daemon=True).start()
            time.sleep(0.2)

    def _next(self):
        """Whoever has waited longest, if it is time for another check."""
        now = time.time()
        with self.manager.lock:
            jobs = [j for j in self.manager.jobs.values() if isinstance(j, Checked)]
            busy = sum(job.checking for job in jobs)
            due = [job for job in jobs if job.waiting(now)]
            if not due or busy >= AT_ONCE or now - self.started < GAP:
                return None
            job = min(due, key=lambda one: one.due)
            job.checking, self.started = True, now
            return job

    def _check(self, job):
        live, problem = False, ""
        try:
            live = look(job.label[1:], job.settings()["proxy"].strip())
        except Exception as error:  # whatever it is, ask again later
            problem = str(error) or type(error).__name__
        with self.manager.lock:
            job.found(live, problem)
