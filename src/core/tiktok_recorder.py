import json
import math
import os
import time
from http.client import HTTPException
from pathlib import Path
from threading import Event, Thread

from requests import HTTPError, RequestException
from requests.exceptions import InvalidSchema, InvalidURL, MissingSchema

from core.tiktok_api import TikTokAPI
from utils.logger_manager import logger
from utils.recorder_config import RecorderConfig
from utils.video_management import VideoManagement, reads_h265
from utils.custom_exceptions import (
    LiveNotFound,
    UserLiveError,
    TikTokRecorderError,
    TikRecUnavailableError,
)
from utils.enums import Mode, TimeOut, TikTokError
from upload.telegram_bot import TelegramBotNotifier

_NETWORK_ERRORS = (ConnectionError, RequestException, HTTPException)
try:
    # TikTok calls go through curl_cffi; its errors do not subclass requests'.
    from curl_cffi.requests.exceptions import RequestException as CurlError

    _NETWORK_ERRORS += (CurlError,)
except ImportError:  # Termux uses plain requests
    pass

# TikTok answers some blocked or rate-limited requests with an HTML or empty
# body. curl_cffi then raises a plain JSONDecodeError, which is just as transient.
_TRANSIENT_ERRORS = _NETWORK_ERRORS + (json.JSONDecodeError,)

# Transient failures the automatic and followers loops wait out and retry.
_RETRYABLE_ERRORS = _TRANSIENT_ERRORS + (TikRecUnavailableError,)

# A stream URL that answers with an HTTP error or cannot be opened at all. These
# belong to the URL, unlike the network errors above.
_BAD_URL_ERRORS = (HTTPError, InvalidSchema, InvalidURL, MissingSchema)
# How often in a row a URL may fail that way, 2 s apart: before any video another
# URL is tried soon, but a recording in progress waits a minute for the stream.
_MAX_REFUSALS = 3
_MAX_REFUSALS_RECORDING = 30

_BLOCKED_ERRORS = tuple(
    str(e)
    for e in (
        TikTokError.COUNTRY_BLACKLISTED,
        TikTokError.COUNTRY_BLACKLISTED_AUTO_MODE,
        TikTokError.COUNTRY_BLACKLISTED_FOLLOWERS_MODE,
        TikTokError.WAF_BLOCKED,
    )
)
_proxy_hint_shown = False


def _is_tiktok_network_error(error) -> bool:
    """True if a network error (or its cause) hit TikTok, not the TikRec service."""
    while error is not None:
        if isinstance(error, TikRecUnavailableError):
            return False
        if isinstance(error, _NETWORK_ERRORS):
            return True
        error = error.__cause__ or error.__context__
    return False


def proxy_hint(proxy, error) -> None:
    """Suggest a proxy once per process when the error is one a new IP can fix."""
    global _proxy_hint_shown
    if proxy or _proxy_hint_shown:
        return

    if any(msg in str(error) for msg in _BLOCKED_ERRORS):
        reason = "TikTok is blocking your IP or country."
    elif _is_tiktok_network_error(error):
        reason = "If this keeps happening, TikTok may be rate-limiting your IP."
    else:
        return

    _proxy_hint_shown = True
    logger.info(
        f"Tip: {reason} A proxy in a country where TikTok LIVE works gives you "
        "a clean IP: -proxy http://user:pass@host:port"
    )


class TikTokRecorder:
    def __init__(self, config: RecorderConfig):
        self.tiktok = TikTokAPI(proxy=config.proxy, cookies=config.cookies)
        self.tiktok.prefer_h264 = config.prefer_h264

        self.url = config.url
        self.user = config.user
        self.room_id = config.room_id
        self.mode = config.mode
        self.automatic_interval = config.automatic_interval
        self.duration = config.duration
        self.output = config.output
        self.bitrate = config.bitrate
        self.ffmpeg_path = config.ffmpeg_path
        self.use_telegram = config.use_telegram
        self.telegram_notifier = None
        if config.telegram_bot_token and config.telegram_chat_id:
            self.telegram_notifier = TelegramBotNotifier(
                config.telegram_bot_token,
                config.telegram_chat_id,
            )
        self._proxy = config.proxy
        self._cookies = config.cookies
        # Set on Ctrl+C in followers mode to stop the recording threads.
        self._stop_event = Event()
        # Set when Ctrl+C ended a recording, so automatic mode exits after it.
        self._stopped_by_user = False

    def _setup(self):
        """Resolve user/room data and validate prerequisites via network calls."""
        if self.mode == Mode.FOLLOWERS:
            self.check_country_blacklisted()

            self.sec_uid = self.tiktok.get_sec_uid()
            if self.sec_uid is None:
                raise TikTokRecorderError("Failed to retrieve sec_uid.")

            logger.info("Followers mode activated\n")
        else:
            if self.url:
                self.user, self.room_id = self.tiktok.get_room_and_user_from_url(
                    self.url
                )

            if not self.user:
                self.user = self.tiktok.get_user_from_room_id(self.room_id)

            if not self.room_id:
                self.room_id = self.tiktok.get_room_id_from_user(self.user)

            self.check_country_blacklisted()

            logger.info(f"USERNAME: {self.user}" + ("\n" if not self.room_id else ""))
            if self.room_id:
                logger.info(
                    f"ROOM_ID:  {self.room_id}"
                    + ("\n" if not self.tiktok.is_room_alive(self.room_id) else "")
                )

    def run(self):
        """
        Resolves prerequisites and runs the recorder in the selected mode.

        If the mode is MANUAL, it checks if the user is currently live and
        if so, starts recording.

        If the mode is AUTOMATIC, it continuously checks if the user is live
        and if not, waits for the specified timeout before rechecking.
        If the user is live, it starts recording.

        if the mode is FOLLOWERS, it continuously checks the followers of
        the authenticated user. If any follower is live, it starts recording
        their live stream in a separate process.
        """
        self._create_output_dir()
        self._setup_with_retry()

        if self.mode == Mode.MANUAL:
            self.manual_mode()

        elif self.mode == Mode.AUTOMATIC:
            self.automatic_mode()

        elif self.mode == Mode.FOLLOWERS:
            self.followers_mode()

    def _create_output_dir(self):
        if self.output:
            Path(self.output).mkdir(parents=True, exist_ok=True)

    def _setup_with_retry(self):
        """In automatic mode, wait out temporary failures during startup too."""
        while True:
            try:
                self._setup()
                return
            except (UserLiveError, *_RETRYABLE_ERRORS) as ex:
                if self.mode != Mode.AUTOMATIC:
                    raise
                logger.error(
                    f"{str(ex).rstrip('.')}. Retrying in {TimeOut.CONNECTION_CLOSED} minutes"
                )
                proxy_hint(self._proxy, ex)
                time.sleep(TimeOut.CONNECTION_CLOSED * TimeOut.ONE_MINUTE)

    def manual_mode(self):
        if not self.tiktok.is_room_alive(self.room_id):
            raise UserLiveError(f"@{self.user}: {TikTokError.USER_NOT_CURRENTLY_LIVE}")

        logger.info(f"@{self.user} is live.")
        self.start_recording(self.user, self.room_id)

    def automatic_mode(self):
        while True:
            try:
                self.room_id = self.tiktok.get_room_id_from_user(self.user)
                self.manual_mode()
                if self._stopped_by_user:
                    return

            except (UserLiveError, LiveNotFound) as ex:
                logger.info(ex)
                logger.info(
                    f"Waiting {self.automatic_interval} minutes before recheck\n"
                )
                proxy_hint(self._proxy, ex)
                self._wait_for_next_check()

            except _RETRYABLE_ERRORS as ex:
                logger.error(
                    f"{str(ex).rstrip('.')}. Retrying in {TimeOut.CONNECTION_CLOSED} minutes"
                )
                proxy_hint(self._proxy, ex)
                time.sleep(TimeOut.CONNECTION_CLOSED * TimeOut.ONE_MINUTE)

    def _wait_for_next_check(self):
        """Waits the interval, or the seconds in the file that the web page writes.
        It may change them while this waits."""
        pace_file = os.environ.get("RECORDER_PACE_FILE")
        normal = self.automatic_interval * TimeOut.ONE_MINUTE
        if not pace_file:
            time.sleep(normal)
            return
        started = time.time()
        while True:
            try:
                seconds = max(10, int(Path(pace_file).read_text()))
            except (OSError, ValueError):
                seconds = normal
            # On the clock, so that time asleep counts as waiting too.
            if not 0 <= time.time() - started < seconds:
                return
            time.sleep(1)

    def followers_mode(self):
        active_recordings = {}  # follower -> Thread
        try:
            self._watch_followers(active_recordings)
        except KeyboardInterrupt:
            self._finish_recordings(active_recordings)
        except Exception:
            self._finish_recordings(active_recordings)
            raise

    def _finish_recordings(self, active_recordings):
        # Recording threads never see Ctrl+C, and as daemons they would die
        # with the process and leave raw files: stop them and let them convert.
        running = [t for t in active_recordings.values() if t.is_alive()]
        logger.info(f"Stopping {len(running)} recording(s)...")
        self._stop_event.set()
        for thread in running:
            thread.join()

    def _watch_followers(self, active_recordings):
        list_loaded = False
        while True:
            try:
                try:
                    followers = self.tiktok.get_followers_list(self.sec_uid)
                except (UserLiveError, LiveNotFound, *_RETRYABLE_ERRORS):
                    raise
                except TikTokRecorderError as ex:
                    # On the first try the cookies are probably wrong. Once the
                    # list has loaded, a bad answer is temporary.
                    if not list_loaded:
                        raise
                    logger.error(
                        f"{str(ex).rstrip('.')}. Retrying in "
                        f"{TimeOut.CONNECTION_CLOSED} minutes"
                    )
                    time.sleep(TimeOut.CONNECTION_CLOSED * TimeOut.ONE_MINUTE)
                    continue
                list_loaded = True

                for follower in followers:
                    if follower in active_recordings:
                        if not active_recordings[follower].is_alive():
                            logger.info(f"Recording of @{follower} finished.")
                            del active_recordings[follower]
                        else:
                            continue

                    try:
                        room_id = self.tiktok.get_room_id_from_user(follower)

                        if not room_id or not self.tiktok.is_room_alive(room_id):
                            continue

                        logger.info(f"@{follower} is live. Starting recording...")

                        thread = Thread(
                            target=self.start_recording,
                            args=(follower, room_id),
                            daemon=True,
                        )
                        thread.start()
                        active_recordings[follower] = thread

                        time.sleep(2.5)

                    except TikTokRecorderError as e:
                        logger.error(f"Error while processing @{follower}: {e}")
                        continue

                    except Exception as e:
                        logger.error(
                            f"Unexpected error processing @{follower}: {e}",
                            exc_info=True,
                        )
                        continue

                print()
                logger.info(
                    f"Waiting {self.automatic_interval} minutes for the next check..."
                )
                time.sleep(self.automatic_interval * TimeOut.ONE_MINUTE)

            except (UserLiveError, LiveNotFound) as ex:
                logger.info(ex)
                logger.info(
                    f"Waiting {self.automatic_interval} minutes before recheck\n"
                )
                proxy_hint(self._proxy, ex)
                time.sleep(self.automatic_interval * TimeOut.ONE_MINUTE)

            except _RETRYABLE_ERRORS as ex:
                logger.error(
                    f"{str(ex).rstrip('.')}. Retrying in {TimeOut.CONNECTION_CLOSED} minutes"
                )
                proxy_hint(self._proxy, ex)
                time.sleep(TimeOut.CONNECTION_CLOSED * TimeOut.ONE_MINUTE)

    def _build_output_path(self, name: str, protocol: str = "flv") -> str:
        suffix = "_hls.ts" if protocol == "hls" else "_flv.mp4"
        return str(Path(self.output or "") / f"{name}{suffix}")

    def _next_recording_name(self, user: str) -> str:
        """`username YYYY-MM-DD HH-MM`, then with " (2)", " (3)" if taken."""
        base = f"{user} {time.strftime('%Y-%m-%d %H-%M')}"
        folder = Path(self.output or "")
        name, number = base, 1
        # A name is taken by a finished MP4 or by an unconverted recording.
        while any(
            (folder / f"{name}{end}").exists()
            for end in (".mp4", "_flv.mp4", "_hls.ts")
        ):
            number += 1
            name = f"{base} ({number})"
        return name

    def _download_stream(self, live_url: str, protocol: str):
        if protocol == "hls":
            return VideoManagement.download_hls_stream(
                live_url,
                duration=self.duration,
                ffmpeg_path=self.ffmpeg_path,
                headers=self.tiktok.get_stream_headers(),
            )
        return self.tiktok.download_flv_stream(live_url)

    def _stopped_while_waiting(self, seconds) -> bool:
        """Wait before a retry. Ctrl+C here must still convert the recording."""
        try:
            time.sleep(seconds)
        except KeyboardInterrupt:
            logger.info("Recording stopped by user.")
            self._stopped_by_user = True
            return True
        return False

    def start_recording(self, user, room_id):
        """
        Start recording live
        """
        if not self.tiktok.prefer_h264 and not reads_h265(self.ffmpeg_path):
            logger.warning(
                "This FFmpeg cannot read H.265 recordings, so a lower quality may be "
                "recorded. Install FFmpeg 6.1 or newer for the best picture."
            )
            self.tiktok.prefer_h264 = True
        live_urls = self.tiktok.get_live_url_candidates(room_id, user=user)
        if not live_urls:
            raise LiveNotFound(TikTokError.RETRIEVE_LIVE_URL)

        self._send_telegram_notification(
            f"🔴 @{user} is LIVE. Recording has started.\n{self.url or ''}".strip()
        )

        min_stream_bytes = 4096
        self._create_output_dir()
        recording_name = self._next_recording_name(user)
        output = None

        for index, live_url in enumerate(live_urls, start=1):
            protocol = "hls" if self.tiktok.is_hls_url(live_url) else "flv"
            output = self._build_output_path(recording_name, protocol)
            Path(output).unlink(missing_ok=True)

            if self.duration:
                logger.info(
                    f"Started recording for {self.duration} seconds "
                    f"(stream {index}/{len(live_urls)}, {protocol.upper()})"
                )
            else:
                logger.info(
                    f"Started recording (stream {index}/{len(live_urls)}, "
                    f"{protocol.upper()})..."
                )

            if details := self.tiktok.stream_details.get(live_url):
                logger.info(f"Quality: {details}")

            buffer_size = 512 * 1024  # 512 KB buffer
            buffer = bytearray()
            written_at = time.monotonic()
            bytes_written = 0

            logger.info("[PRESS CTRL + C ONCE TO STOP]")
            with open(output, "wb") as out_file:
                stop_recording = False
                start_time = None
                # How long the last connection lasted, when the server ended it.
                closed_after = None
                # Server closes in a row that came within 5 s of connecting.
                quick_closes = 0
                # Times in a row the URL was refused.
                refusals = 0
                # Times in a row the URL's server could not be reached.
                failures = 0
                while not stop_recording:
                    connecting = False
                    try:
                        # Followers mode sets this on Ctrl+C and joins the
                        # thread: check it here too, not only when a chunk
                        # arrives, or a stream that sends nothing never stops.
                        if self._stop_event.is_set():
                            stop_recording = True
                            break

                        # A wait before a reconnect can use up -duration.
                        if (
                            self.duration
                            and start_time is not None
                            and time.time() - start_time >= self.duration
                        ):
                            stop_recording = True
                            break

                        if not self.tiktok.is_room_alive(room_id):
                            logger.info("User is no longer live. Stopping recording.")
                            break

                        if closed_after is not None:
                            # Reconnect at once after one quick close, then back
                            # off (4, 8, 10 s) so a server that keeps closing
                            # can't spin the loop and the TikTok API.
                            delay = min(2**quick_closes, 10) if quick_closes > 1 else 0
                            if delay and self.duration:
                                remaining = self.duration - (time.time() - start_time)
                                delay = math.ceil(min(delay, remaining))
                            logger.warning(
                                f"The server closed the stream after {closed_after:.0f}s "
                                "while the user is still live. "
                                + (
                                    f"Reconnecting in {delay}s..."
                                    if delay
                                    else "Reconnecting..."
                                )
                            )
                            closed_after = None
                            if delay:
                                stop_recording = self._stopped_while_waiting(delay)
                                # Recheck -duration and the room after the wait.
                                continue

                        connected_at = time.time()
                        last_chunk_at = None
                        if start_time is None:
                            # -duration counts from the first connection,
                            # not from the last reconnect.
                            start_time = connected_at
                        connecting = True
                        stream = self._download_stream(live_url, protocol)
                        stream_ended = False
                        try:
                            for chunk in stream:
                                refusals = failures = 0
                                buffer.extend(chunk)
                                bytes_written += len(chunk)
                                # At least every second, so that the live can be
                                # watched and a crash loses little.
                                if (
                                    len(buffer) >= buffer_size
                                    or time.monotonic() - written_at >= 1
                                ):
                                    out_file.write(buffer)
                                    out_file.flush()
                                    buffer.clear()
                                    written_at = time.monotonic()

                                now = time.time()
                                # Log FLV stalls that recover on their own: they show
                                # whether a shorter read timeout would help (#491).
                                # HLS arrives one segment at a time, so it's skipped.
                                if (
                                    protocol == "flv"
                                    and last_chunk_at is not None
                                    and now - last_chunk_at >= 5
                                ):
                                    logger.warning(
                                        f"No data for {now - last_chunk_at:.0f}s, "
                                        "then the stream resumed."
                                    )
                                last_chunk_at = now
                                # A connection that lasts resets the backoff,
                                # however it ends.
                                if now - connected_at >= 5:
                                    quick_closes = 0

                                elapsed_time = now - start_time
                                if self.duration and elapsed_time >= self.duration:
                                    stop_recording = True
                                    break

                                if self._stop_event.is_set():
                                    stop_recording = True
                                    break
                            else:
                                stream_ended = True
                        finally:
                            close_stream = getattr(stream, "close", None)
                            if close_stream:
                                close_stream()

                        if stream_ended:
                            if bytes_written < min_stream_bytes:
                                break
                            closed_after = time.time() - connected_at
                            quick_closes = quick_closes + 1 if closed_after < 5 else 0

                    except _BAD_URL_ERRORS as ex:
                        refusals += 1
                        limit = (
                            _MAX_REFUSALS_RECORDING
                            if bytes_written >= min_stream_bytes
                            else _MAX_REFUSALS
                        )
                        if refusals >= limit:
                            logger.error(f"Giving up on this stream URL: {ex}")
                            break
                        logger.warning(f"Stream refused, retrying: {ex}")
                        stop_recording = self._stopped_while_waiting(2)

                    except _TRANSIENT_ERRORS as ex:
                        failures += connecting
                        if (
                            failures >= _MAX_REFUSALS
                            and bytes_written < min_stream_bytes
                            and index < len(live_urls)
                        ):
                            logger.error(f"Cannot reach this stream URL: {ex}")
                            break
                        logger.warning(f"Network hiccup, retrying: {ex}")
                        stop_recording = self._stopped_while_waiting(2)

                    except KeyboardInterrupt:
                        logger.info("Recording stopped by user.")
                        self._stopped_by_user = True
                        stop_recording = True

                    except Exception as ex:
                        logger.error(
                            f"Unexpected error during recording: {ex}",
                            exc_info=True,
                        )
                        # stop_recording marks a deliberate stop (Ctrl+C,
                        # -duration); a failure may still try another URL.
                        break

                    finally:
                        if buffer:
                            out_file.write(buffer)
                            buffer.clear()
                        out_file.flush()

            if bytes_written >= min_stream_bytes or self._stop_event.is_set():
                break

            Path(output).unlink(missing_ok=True)
            # Ctrl+C or -duration before 4 KB arrived: no video to keep, and
            # another URL would ignore the stop.
            if stop_recording:
                logger.info(
                    "Recording stopped before any video arrived. Nothing saved."
                )
                return

            logger.warning(
                f"Stream {index}/{len(live_urls)} returned only {bytes_written} bytes. "
                "Trying another CDN/quality..."
            )
        else:
            raise LiveNotFound(TikTokError.RETRIEVE_LIVE_URL)

        logger.info(f"Recording finished: {Path(output).resolve()}\n")
        mp4_file = VideoManagement.convert_to_mp4(
            output, self.bitrate, self.ffmpeg_path
        )

        self._send_telegram_notification(
            f"✅ @{user}'s LIVE ended. Recording saved: {Path(mp4_file or output).name}"
        )

        if self.use_telegram and mp4_file:
            # Imported here: telethon is only needed for -telegram (#502).
            # Without it, keep the MP4 and keep monitoring.
            try:
                from upload.telegram import Telegram
            except ImportError as ex:
                logger.error(
                    f"Telegram upload skipped: {ex}. "
                    "Install it with: python -m pip install telethon"
                )
                return

            try:
                Telegram().upload(mp4_file)
            except Exception as ex:  # e.g. telegram.json is not filled in
                logger.error(f"Telegram upload failed, {mp4_file} is kept: {ex}")

    def _send_telegram_notification(self, message: str) -> None:
        if self.telegram_notifier is None:
            return

        try:
            self.telegram_notifier.send_message(message)
        except (RequestException, RuntimeError) as error:
            logger.error(f"Could not send Telegram notification: {error}")

    def check_country_blacklisted(self):
        is_blacklisted = self.tiktok.is_country_blacklisted()
        if not is_blacklisted:
            return False

        if self.room_id is None:
            raise TikTokRecorderError(TikTokError.COUNTRY_BLACKLISTED)

        if self.mode == Mode.AUTOMATIC:
            raise TikTokRecorderError(TikTokError.COUNTRY_BLACKLISTED_AUTO_MODE)

        elif self.mode == Mode.FOLLOWERS:
            raise TikTokRecorderError(TikTokError.COUNTRY_BLACKLISTED_FOLLOWERS_MODE)

        return is_blacklisted
