"""Learns when creators go live, and says when the next live will probably start.

For a time of day, it looks at the same time on earlier days: how often did a live
start then? Recent days count more, and the same day of the week counts most. Days
on which nobody was watching, as the computer was off, say nothing and are left out."""

import time
from bisect import bisect_left
from datetime import datetime, timedelta

MINUTE = 60
HOUR = 60 * MINUTE
DAYS = 56
HALF_LIFE = 21  # days after which a live counts half
NEAR = 45 * MINUTE  # starts this close to each other are the same habit
ENOUGH_LIVES = 5
ENOUGH_DAYS = 4
POSSIBLE, LIKELY, VERY_LIKELY = 0.3, 0.45, 0.7
EARLY = 15 * MINUTE  # get ready this long before
FAST_SECONDS = 20
MOST_FAST = 5  # creators who are checked that often at the same time


def true_starts(lives):
    """The starts that were really seen. Others were on before anyone looked."""
    return sorted(live[0] for live in lives if len(live) < 3 or live[2])


def _watched(intervals, start, end):
    """Whether somebody was watching for at least half of this time."""
    seen = sum(max(0, min(end, b) - max(start, a)) for a, b in intervals)
    return seen >= (end - start) / 2


def windows(lives, intervals, now):
    """The expected lives from a few hours ago until tomorrow, in order of time:
    [{"start", "end", "chance"}]. Lives that have started already are left out."""
    starts = [s for s in true_starts(lives) if s > now - DAYS * 24 * HOUR]
    if len(starts) < ENOUGH_LIVES:
        return []
    days = [datetime.fromtimestamp(start) for start in starts]
    if len({day.date() for day in days}) < ENOUGH_DAYS:
        return []
    first_watched = intervals[0][0] if intervals else now
    today = datetime.fromtimestamp(now).replace(second=0, microsecond=0)
    found = []
    for minute in sorted({(d.hour * 60 + d.minute) // 10 * 10 for d in days}):
        for ahead in (-1, 0, 1):
            centre = today.replace(hour=0, minute=0) + timedelta(days=ahead)
            centre += timedelta(minutes=minute)
            if not now - 4 * HOUR < centre.timestamp() < now + 24 * HOUR:
                continue
            chance, offsets = _chance(centre, starts, intervals, first_watched, now)
            if chance >= POSSIBLE and len(offsets) >= 3:
                # Of equal ones, the one in the middle of its lives.
                off = abs(sum(offsets) / len(offsets))
                found.append((-round(chance, 2), off, centre.timestamp(), offsets))
    chosen = []
    for chance, _, centre, offsets in sorted(found, key=lambda one: one[:3]):
        if any(abs(centre - other[0]) < 2 * HOUR for other in chosen):
            continue
        last = len(offsets) - 1
        start = centre + sorted(offsets)[round(last * 0.1)]
        end = centre + sorted(offsets)[round(last * 0.9)]
        if (missing := 30 * MINUTE - (end - start)) > 0:
            start, end = start - missing / 2, end + missing / 2
        step = 10 * MINUTE
        window = {
            "start": int(start // step * step),
            "end": int(-(-end // step) * step),
            "chance": -chance,
        }
        if not any(window["start"] - 2 * NEAR < live[0] <= now for live in lives):
            chosen.append((centre, window))
    return sorted((window for _, window in chosen), key=lambda one: one["start"])


def _chance(centre, starts, intervals, first_watched, now):
    """How probable a live is then, and how far from it the earlier ones began."""
    hits = total = same_hits = same_total = 0
    offsets = []
    for back in range(1, DAYS + 1):
        past = (centre - timedelta(days=back)).timestamp()
        if past > now:
            continue
        if past < starts[0] - NEAR:
            break
        index = bisect_left(starts, past - NEAR)
        hit = index < len(starts) and starts[index] <= past + NEAR
        # Of the time before the recorder kept a record, the lives are known.
        known = past < first_watched or _watched(intervals, past - NEAR, past + NEAR)
        if not hit and not known:
            continue
        weight = 0.5 ** (back / HALF_LIFE)
        total += weight
        hits += weight * hit
        if back % 7 == 0:
            same_total += weight
            same_hits += weight * hit
        if hit:
            offsets.append(starts[index] - past)
    everyday = hits / (total + 0.5)
    # The same weekday has the last word, once there are a few of them.
    return (same_hits + everyday) / (same_total + 1), offsets


class Forecast:
    """The expectations for all creators. `library` keeps what has to last."""

    def __init__(self, library):
        self.library = library
        self.windows = {}
        self.next_time = 0

    def learn(self, names, now):
        """Works out the windows anew, at most every few minutes."""
        if now < self.next_time:
            return
        self.next_time = now + 5 * MINUTE
        self.windows = {
            name: windows(
                self.library.lives.get(name, []),
                self.library.watched.get(name, []),
                now,
            )
            for name in names
        }

    def _next(self, name, now):
        """A very likely live that is late, or else the next one that is about as
        likely as the likeliest."""
        coming = []
        for window in self.windows.get(name, []):
            if window["end"] >= now:
                coming.append(window)
            elif window["end"] + 2 * HOUR > now and window["chance"] >= VERY_LIKELY:
                return window
        best = max((window["chance"] for window in coming), default=0)
        return next((one for one in coming if one["chance"] >= best - 0.2), None)

    def record(self, name):
        """(right, all) of the last guesses."""
        past = self.library.guesses.get(name, {}).get("past", [])[-10:]
        return sum(past), len(past)

    def trusted(self, name):
        right, all_ = self.record(name)
        return all_ < 5 or right >= 0.4 * all_

    def expected(self, name, now):
        """What to show for a creator, or None without a clear pattern."""
        window = self._next(name, now)
        if window is None or not self.trusted(name):
            return None
        right, all_ = self.record(name)
        chance = window["chance"]
        words = (
            "very likely"
            if chance >= VERY_LIKELY
            else "likely"
            if chance >= LIKELY
            else "possible"
        )
        return {
            **window,
            "words": words,
            "late": now > window["end"],
            "right": right,
            "of": all_,
        }

    def judge(self, name, now):
        """Notes guesses and whether they came true. Gives a window that has just
        come near, once."""
        guess = self.library.guesses.get(name, {})
        if open_ := guess.get("open"):
            start, end = open_
            if now <= end + NEAR:
                return None
            lives = self.library.lives.get(name, [])
            hit = any(start - NEAR <= live[0] <= end + NEAR for live in lives)
            if hit or _watched(self.library.watched.get(name, []), start, end):
                self.library.guessed(name, None, hit)
            else:
                self.library.guessed(name, None)
        for window in self.windows.get(name, []):
            if window["start"] - EARLY <= now < window["end"]:
                self.library.guessed(name, [window["start"], window["end"]])
                return window
        return None

    def near(self, name, now):
        """How probable a live is at this moment, 0 if none is expected."""
        if not self.trusted(name):
            return 0
        chances = [
            window["chance"]
            for window in self.windows.get(name, [])
            if window["start"] - EARLY <= now <= window["end"] + 30 * MINUTE
        ]
        return max((c for c in chances if c >= LIKELY), default=0)

    def quiet(self, name, now):
        """Whether this creator was never live around this time of the day."""
        lives = [
            live
            for live in self.library.lives.get(name, [])
            if live[0] > now - DAYS * 24 * HOUR
        ]
        if len(lives) < 10:
            return False
        day = 24 * HOUR
        return not any(
            (now - live[0] + 2 * HOUR) % day <= live[1] - live[0] + 4 * HOUR
            for live in lives
        )

    def paces(self, names, normal, now, careful=False):
        """Seconds between two checks for each of them. `careful`: TikTok refuses
        requests at the moment, so none are checked faster."""
        likely = {name: self.near(name, now) for name in names}
        fast = sorted(filter(likely.get, names), key=likely.get, reverse=True)
        fast = [] if careful else fast[:MOST_FAST]
        return {
            name: min(FAST_SECONDS, normal)
            if name in fast
            else normal * 2
            if not likely[name] and self.quiet(name, now)
            else normal
            for name in names
        }


def span(window):
    """Like "20:30 to 21:00", on this computer's clock."""
    return " to ".join(
        time.strftime("%H:%M", time.localtime(window[key])) for key in ("start", "end")
    )
