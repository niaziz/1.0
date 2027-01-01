import html
import json
import re
import time
from urllib.parse import urlparse

from http_utils.http_client import HttpClient
from utils.browser import load_page
from utils.enums import StatusCode, TikTokError
from utils.logger_manager import logger
from utils.custom_exceptions import (
    UserLiveError,
    TikTokRecorderError,
    LiveNotFound,
    TikRecUnavailableError,
)


# TikTok's own levels, for when it leaves them out. "origin" is what the creator sends.
_LEVELS = {
    "origin": 10,
    "uhd_60": 6,
    "uhd": 5,
    "hd_60": 4,
    "hd": 3,
    "sd": 2,
    "ld": 1,
}
_AUDIO_ONLY = "ao"


def _is_user(item, name):
    return "roomId" in item and str(item.get("uniqueId")).lower() == name.lower()


def _is_live_room(item, name):
    user = item.get("user")
    return (
        isinstance(item.get("liveRoom"), dict)
        and isinstance(user, dict)
        and str(user.get("uniqueId")).lower() == name.lower()
    )


def _page_data(content):
    """The JSON blocks of a page."""
    for script in re.findall(
        r"<script[^>]*application/json[^>]*>(.*?)</script>", content, re.DOTALL
    ):
        try:
            yield json.loads(script)
        except ValueError:
            continue


def _find(data, wanted, name):
    """The first object for which wanted(object, name), from anywhere in the JSON."""
    pending = [data]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if wanted(item, name):
                return item
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return None


class TikTokAPI:
    ACTIVE_ROOM_STATUSES = {"2", "3"}
    TIKREC_MAX_ATTEMPTS = 3
    TIKREC_BACKOFF_SECONDS = 1

    def __init__(self, proxy, cookies):
        self.BASE_URL = "https://www.tiktok.com"
        self.WEBCAST_URL = "https://webcast.tiktok.com"
        self.API_URL = "https://www.tiktok.com/api-live/user/room/"
        self.TIKREC_API = "https://tikrec.com"

        self._proxy = proxy
        self.logged_in = bool(cookies and cookies.get("sessionid_ss"))
        # H.264 plays everywhere, but TikTok has its best pictures only in H.265.
        self.prefer_h264 = False
        self.stream_details = {}  # stream URL -> its quality in words
        self._last_page = (None, 0, "")  # user, time and HTML of a good live page
        self._room_users = {}  # room ID -> username, to find the live page again
        self.http_client = HttpClient(proxy, cookies).req
        self._http_client_stream = HttpClient(proxy, cookies).req_stream

    def _is_authenticated(self) -> bool:
        response = self.http_client.get(f"{self.BASE_URL}/foryou")
        response.raise_for_status()

        content = response.text
        return "login-title" not in content

    def is_country_blacklisted(self) -> bool:
        """
        Checks if the user is in a blacklisted country that requires login
        """
        response = self.http_client.get(f"{self.BASE_URL}/live", allow_redirects=False)

        return response.status_code == StatusCode.REDIRECT

    def is_room_alive(self, room_id: str) -> bool:
        """
        Checking whether the user is live.
        """
        if not room_id:
            raise UserLiveError(TikTokError.USER_NOT_CURRENTLY_LIVE)

        user = self._room_users.get(room_id)
        try:
            if self._is_room_alive_in_api(room_id):
                return True
        except ValueError:  # a block page instead of JSON
            page_user = user and self._get_user_from_live_page(user)
            if not page_user:
                raise
            return self._is_live_in(page_user, room_id)

        # TikTok calls some rooms offline that are live, so the page has a say.
        page_user = user and self._get_user_from_live_page(user, False, quiet=True)
        if not page_user or not self._is_live_in(page_user, room_id):
            return False
        logger.info("TikTok's check says offline, but the live page says live.")
        return True

    def _is_live_in(self, page_user: dict, room_id: str) -> bool:
        return (
            str(page_user["roomId"]) == str(room_id)
            and str(page_user.get("status")) in self.ACTIVE_ROOM_STATUSES
        )

    def _is_room_alive_in_api(self, room_id: str) -> bool:
        alive_data = self.http_client.get(
            f"{self.WEBCAST_URL}/webcast/room/check_alive/"
            f"?aid=1988&region=CH&room_ids={room_id}&user_is_login=true"
        ).json()

        data_list = alive_data.get("data")
        if (
            not isinstance(data_list, list)
            or not data_list
            or not isinstance(data_list[0], dict)
            or not data_list[0].get("alive", False)
        ):
            return False

        room_info = self.http_client.get(
            f"{self.WEBCAST_URL}/webcast/room/info/?aid=1988&room_id={room_id}"
        ).json()

        status_code = room_info.get("status_code", 0)
        if status_code == 4003110:
            return True

        if status_code != 0:
            return False

        room_data = room_info.get("data") or {}
        room_status = room_data.get("status")
        if (
            room_status is not None
            and str(room_status) not in self.ACTIVE_ROOM_STATUSES
        ):
            return False

        stream_url = room_data.get("stream_url") or {}
        sdk_stream_data = (
            (stream_url.get("live_core_sdk_data") or {})
            .get("pull_data", {})
            .get("stream_data")
        )

        return bool(
            sdk_stream_data
            or stream_url.get("flv_pull_url")
            or stream_url.get("hls_pull_url")
            or stream_url.get("hls_pull_url_map")
            or stream_url.get("rtmp_pull_url")
        )

    def get_sec_uid(self):
        """
        Returns the sec_uid of the authenticated user.
        """
        response = self.http_client.get(f"{self.BASE_URL}/foryou")

        sec_uid = re.search('"secUid":"(.*?)",', response.text)
        if sec_uid:
            sec_uid = sec_uid.group(1)

        return sec_uid

    def get_user_from_room_id(self, room_id) -> str:
        """
        Given a room_id, I get the username
        """
        data = self.http_client.get(
            f"{self.WEBCAST_URL}/webcast/room/info/?aid=1988&room_id={room_id}"
        ).json()

        if "Follow the creator to watch their LIVE" in json.dumps(data):
            raise UserLiveError(TikTokError.ACCOUNT_PRIVATE_FOLLOW)

        if "This account is private" in json.dumps(data):
            raise UserLiveError(TikTokError.ACCOUNT_PRIVATE)

        display_id = data.get("data", {}).get("owner", {}).get("display_id")
        if display_id is None:
            raise TikTokRecorderError(TikTokError.USERNAME_ERROR)

        return display_id

    def get_room_and_user_from_url(self, live_url: str):
        """
        Given a url, get user and room_id.
        """
        # Without "www", TikTok answers with a redirect to it.
        live_url = re.sub(
            r"^(?:https?://)?(?:m\.)?tiktok\.com",
            "https://www.tiktok.com",
            live_url,
        )
        response = self.http_client.get(live_url, allow_redirects=False)
        content = response.text
        user = None

        if response.status_code == StatusCode.REDIRECT:
            raise UserLiveError(TikTokError.COUNTRY_BLACKLISTED)

        if response.status_code == StatusCode.MOVED:  # MOBILE URL
            matches = re.findall(r"com/@([^/?#]+)/(?:live)?", content)
            if len(matches) < 1:
                raise LiveNotFound(TikTokError.INVALID_TIKTOK_LIVE_URL)

            user = matches[0]

        # https://www.tiktok.com/@<username>/live
        # https://www.tiktok.com/@<username>
        match = re.match(
            r"https?://(?:www\.)?tiktok\.com/@([^/?#]+)(?:/live)?",
            live_url,
        )
        if match:
            user = match.group(1)

        if not user:
            raise LiveNotFound(TikTokError.INVALID_TIKTOK_LIVE_URL)

        room_id = self.get_room_id_from_user(user)

        return user, room_id

    def _tikrec_get_room_id_signed_url(self, user: str) -> str:
        last_error = None

        for attempt in range(1, self.TIKREC_MAX_ATTEMPTS + 1):
            try:
                response = self.http_client.get(
                    f"{self.TIKREC_API}/tiktok/room/api/sign",
                    params={"unique_id": user},
                    timeout=10,
                )
                response.raise_for_status()
                data = response.json()

                signed_path = data.get("signed_path")
                if not signed_path:
                    raise ValueError("response does not include signed_path")

                return f"{self.BASE_URL}{signed_path}"
            except Exception as error:
                last_error = error
                if attempt == self.TIKREC_MAX_ATTEMPTS:
                    break

                delay = self.TIKREC_BACKOFF_SECONDS * (2 ** (attempt - 1))
                logger.warning(
                    f"TikRec request failed ({attempt}/{self.TIKREC_MAX_ATTEMPTS}). "
                    f"Retrying in {delay} second(s)."
                )
                time.sleep(delay)

        raise TikRecUnavailableError(
            "TikRec could not resolve the RoomID after "
            f"{self.TIKREC_MAX_ATTEMPTS} attempts. Retry later or pass "
            f"-room_id <ROOM_ID>. Last error: {last_error}"
        ) from last_error

    def get_room_id_from_user(self, user: str) -> str | None:
        """
        Given a username, get the room_id.
        When the API lookup is refused, read it from the live page instead.
        """
        try:
            room_id = self._get_room_id_from_api(user)
        except (UserLiveError, TikRecUnavailableError, ValueError):
            page_user = self._get_user_from_live_page(user)
            if page_user is None:
                raise
            room_id = page_user["roomId"] or None
        else:
            # An answer without a room can also be an error of the lookup, so
            # nobody counts as offline before their live page says so too.
            if not room_id and (found := self._get_user_from_live_page(user, False)):
                room_id = found["roomId"] or None
        self._room_users[room_id] = user
        return room_id

    def _live_pages(self, user: str, with_browser: bool = True):
        """Yield the live page's HTML: from a plain request, then a real browser."""
        url = f"{self.BASE_URL}/@{user}/live"

        def plain_request():
            return self.http_client.get(url).text

        def browser():
            logger.info("Opening the live page in a browser...")
            return load_page(url, self._proxy)

        for load in (plain_request, browser) if with_browser else (plain_request,):
            try:
                content = load()
            except Exception as error:
                logger.warning(f"Could not read the live page: {error}")
                continue
            if content:
                yield content

    def _get_user_from_live_page(
        self, user: str, with_browser: bool = True, quiet: bool = False
    ) -> dict | None:
        """Read the user, with room ID and live status, from the live page."""
        if not quiet:
            logger.info("The lookup failed. Reading the live page instead...")
        for content in self._live_pages(user, with_browser):
            for data in _page_data(content):
                if found := _find(data, _is_user, user):
                    self._last_page = (user, time.monotonic(), content)
                    if not quiet:
                        logger.info("Found the user on the live page.")
                    return found
        if not quiet:
            logger.warning("The live page did not show the user either.")
        return None

    def _get_room_id_from_api(self, user: str) -> str | None:
        signed_url = self._tikrec_get_room_id_signed_url(user)

        response = self.http_client.get(signed_url)
        content = response.text

        if not content or "Please wait" in content:
            raise UserLiveError(TikTokError.WAF_BLOCKED)

        data = response.json()
        return (data.get("data") or {}).get("user", {}).get("roomId")

    def get_followers_list(self, sec_uid) -> list:
        """
        Returns all followers for the authenticated user by paginating
        """
        followers = []
        cursor = 0
        has_more = True

        ms_token = self.http_client.get(
            f"{self.BASE_URL}/api/user/list/?"
            "WebIdLastTime=1747672102&aid=1988&app_language=it-IT&app_name=tiktok_web&"
            "browser_language=it-IT&browser_name=Mozilla&browser_online=true&"
            "browser_platform=Linux%20x86_64&"
            "browser_version=5.0%20%28X11%3B%20Linux%20x86_64%29%20AppleWebKit%2F537.36%20%28KHTML%2C%20like%20Gecko%29%20Chrome%2F140.0.0.0%20Safari%2F537.36&"
            "channel=tiktok_web&cookie_enabled=true&count=5&data_collection_enabled=true&"
            "device_id=7506194516308166166&device_platform=web_pc&focus_state=true&"
            "from_page=user&history_len=3&is_fullscreen=false&is_page_visible=true&"
            "maxCursor=0&minCursor=0&odinId=7246312836442604570&os=linux&priority_region=IT&"
            "referer=&region=IT&root_referer=https%3A%2F%2Fwww.tiktok.com%2Flive&scene=21&"
            "screen_height=1080&screen_width=1920&tz_name=Europe%2FRome&user_is_login=true&"
            "verifyFp=verify_mh4yf0uq_rdjp1Xwt_OoTk_4Jrf_AS8H_sp31opbnJFre&webcast_language=it-IT&"
            "msToken=GphHoLvRR4QxA5AWVwDkrs3AbumoK5H8toE8LVHtj6cce3ToGdXhMfvDWzOXG-0GXUWoaGVHrwGNA4k_NnjuFFnHgv2S5eMjsvtkAhwMPa13xLmvP7tumx0KreFjPwTNnOj-BvAkPdO5Zrev3hoFBD9lHVo=&X-Bogus=&X-Gnarly="
        ).cookies.get("msToken")
        if not ms_token:
            raise TikTokRecorderError("TikTok sent no msToken for the followers list.")

        while has_more:
            url = (
                "https://www.tiktok.com/api/user/list/?"
                "WebIdLastTime=1747672102&aid=1988&app_language=it-IT&app_name=tiktok_web"
                "&browser_language=it-IT&browser_name=Mozilla&browser_online=true"
                "&browser_platform=Linux%20x86_64&browser_version=5.0%20%28X11%3B%20Linux%20x86_64%29%20AppleWebKit%2F537.36%20%28KHTML%2C%20like%20Gecko%29%20Chrome%2F140.0.0.0%20Safari%2F537.36&channel=tiktok_web&"
                "cookie_enabled=true&count=5&data_collection_enabled=true&device_id=7506194516308166166"
                "&device_platform=web_pc&focus_state=true&from_page=user&history_len=3&"
                f"is_fullscreen=false&is_page_visible=true&maxCursor={cursor}&minCursor={cursor}&"
                "odinId=7246312836442604570&os=linux&priority_region=IT&referer=&"
                "region=IT&scene=21&screen_height=1080&screen_width=1920"
                "&tz_name=Europe%2FRome&user_is_login=true&"
                f"secUid={sec_uid}&verifyFp=verify_mh4yf0uq_rdjp1Xwt_OoTk_4Jrf_AS8H_sp31opbnJFre&"
                f"webcast_language=it-IT&msToken={ms_token}&X-Bogus=&X-Gnarly="
            )

            response = self.http_client.get(url)

            if response.status_code != StatusCode.OK:
                raise TikTokRecorderError("Failed to retrieve followers list.")

            if not response.content:
                raise TikTokRecorderError("Empty response from TikTok followers API.")

            data = response.json()
            user_list = data.get("userList", [])

            for user in user_list:
                username = user.get("user", {}).get("uniqueId")
                if username:
                    followers.append(username)

            has_more = data.get("hasMore", False)
            new_cursor = data.get("minCursor", 0)

            if new_cursor == cursor:
                break

            cursor = new_cursor

        if not followers:
            raise TikTokRecorderError("Followers list is empty.")

        return followers

    def _recent_pages(self, user: str):
        """The live pages, first the one that the lookup has just read."""
        name, when, content = self._last_page
        if name == user and time.monotonic() - when < 60:
            yield content
        yield from self._live_pages(user)

    def _page_streams(self, user: str) -> tuple[list, list[str]]:
        """
        What the live page offers: its stream data, or else any stream URLs.
        The page has the original picture, which the webcast API leaves out.
        """
        for content in self._recent_pages(user):
            for data in _page_data(content):
                if found := _find(data, _is_live_room, user):
                    room = found["liveRoom"]
                    streams = [
                        (room.get(key) or {}).get("pull_data") or {}
                        for key in ("hevcStreamData", "streamData")
                    ]
                    if any(stream.get("stream_data") for stream in streams):
                        return streams, []

            # The page holds JSON, some of it inside JSON strings.
            content = re.sub(r"\\+u002F", "/", content, flags=re.IGNORECASE)
            content = re.sub(r"\\+u0026", "&", content)
            for kind in ("flv", "m3u8"):
                urls = [
                    html.unescape(url)
                    for url in re.findall(
                        rf"https?://[^\s\"'<>\\]+\.{kind}[^\s\"'<>\\]*", content
                    )
                ]
                if urls := [url for url in urls if "only_audio=1" not in url]:
                    # Names end in _hd, _sd and so on, or in nothing for the original.
                    def level(url):
                        name = urlparse(url).path.rpartition("/")[2]
                        quality = re.search(r"_(or4|uhd|hd|sd|ld)", name)
                        key = quality[1] if quality else "origin"
                        return _LEVELS.get(key, _LEVELS["origin"])

                    logger.info("Found the stream on the live page.")
                    return [], sorted(urls, key=level, reverse=True)
        return [], []

    def _ranked_streams(self, all_pull_data: list[dict]) -> tuple[list[str], list[str]]:
        """The URLs of all qualities, best first, and those with sound only."""
        entries, audio = [], []
        for pull_data in all_pull_data:
            qualities = (pull_data.get("options") or {}).get("qualities") or []
            levels = {q["sdk_key"]: q["level"] for q in qualities}
            streams = json.loads(pull_data.get("stream_data") or "{}").get("data") or {}
            for key, entry in streams.items():
                main = (entry or {}).get("main") or {}
                urls = [main.get("flv"), main.get("hls") or main.get("m3u8")]
                if key == _AUDIO_ONLY:
                    audio += urls
                    continue
                try:
                    details = json.loads(main.get("sdk_params") or "{}")
                except ValueError:
                    details = {}
                size = str(details.get("resolution") or "")
                width, _, height = size.partition("x")
                pixels = int(width) * int(height) if (width + height).isdigit() else 0
                h264 = str(details.get("VCodec") or "h264").lower() == "h264"
                level = levels.get(key, _LEVELS.get(key, 0))
                rank = (level, pixels, h264)
                if self.prefer_h264:
                    rank = (h264, *rank)
                entries.append((rank, urls))
                words = [size, key, "H.264" if h264 else "H.265"]
                if bitrate := details.get("vbitrate"):
                    words.append(f"{bitrate / 1e6:.1f} Mbit/s")
                for url in urls:
                    self.stream_details.setdefault(url, ", ".join(filter(None, words)))
        entries.sort(key=lambda entry: entry[0], reverse=True)
        return [url for _, urls in entries for url in urls], audio

    def _streams_from_page(self, user: str | None) -> list[str]:
        """Every stream that the live page shows, best first."""
        if not user:
            return []
        streams, urls = self._page_streams(user)
        ranked, _ = self._ranked_streams(streams)
        return list(dict.fromkeys(url for url in ranked + urls if url))

    def _add_live_url_candidate(self, candidates: list[str], url: str | None) -> None:
        if url and url not in candidates:
            candidates.append(url)

    def get_live_urls(self, room_id: str, user: str = None) -> list[str]:
        """
        Return candidate CDN URLs (flv or m3u8) for the streaming.
        If the API returns status code 4003110 and a username is provided,
        falls back to scraping the live page directly.
        """
        try:
            data = self.http_client.get(
                f"{self.WEBCAST_URL}/webcast/room/info/?aid=1988&room_id={room_id}"
            ).json()
        except ValueError:  # a block page instead of JSON
            if urls := self._streams_from_page(user):
                return urls
            raise

        if "This account is private" in json.dumps(data):
            raise UserLiveError(TikTokError.ACCOUNT_PRIVATE)

        status_code = data.get("status_code", 0)

        if status_code == 4003110:
            if user:
                logger.info(
                    "API blocked by WAF (4003110). Trying fallback: extract stream URL from live page..."
                )
                if urls := self._streams_from_page(user):
                    return urls

            raise UserLiveError(
                TikTokError.LIVE_RESTRICTION_LOGGED_IN
                if self.logged_in
                else TikTokError.LIVE_RESTRICTION
            )

        room_data = data.get("data") or {}
        room_status = room_data.get("status")
        if status_code != 0 or (
            room_status is not None
            and str(room_status) not in self.ACTIVE_ROOM_STATUSES
        ):
            # Only reached when the room counts as live, so ask the page.
            if urls := self._streams_from_page(user or self._room_users.get(room_id)):
                return urls
            if status_code == 0:
                raise UserLiveError(TikTokError.USER_NOT_CURRENTLY_LIVE)

        # TikTok sends null for the parts a stream does not have.
        stream_url = room_data.get("stream_url") or {}
        pull_data = (stream_url.get("live_core_sdk_data") or {}).get("pull_data") or {}
        all_pull_data = [pull_data]
        user = user or self._room_users.get(room_id)
        offered = json.loads(pull_data.get("stream_data") or "{}").get("data") or {}
        if user and "origin" not in offered and not self.prefer_h264:
            logger.info("Looking for a better picture on the live page...")
            all_pull_data += self._page_streams(user)[0]

        candidates = []
        videos, audio = self._ranked_streams(all_pull_data)
        flv_pull_url = stream_url.get("flv_pull_url") or {}
        legacy = [
            flv_pull_url.get(key) for key in ("FULL_HD1", "HD1", "SD2", "SD1")
        ] + [stream_url.get("hls_pull_url"), stream_url.get("rtmp_pull_url")]
        for url in (*videos, *legacy, *audio):
            self._add_live_url_candidate(candidates, url)
        return candidates

    def get_live_url(self, room_id: str, user: str = None) -> str | None:
        """Return the first candidate CDN URL for the streaming."""
        live_urls = self.get_live_urls(room_id, user=user)
        if live_urls:
            return live_urls[0]
        return None

    def get_live_url_candidates(self, room_id: str, user: str = None) -> list[str]:
        """Return candidate CDN URLs for the streaming."""
        return self.get_live_urls(room_id, user=user)

    @staticmethod
    def is_hls_url(live_url: str) -> bool:
        """Return whether a stream URL points to an HLS playlist."""
        return urlparse(live_url).path.lower().endswith((".m3u8", ".m3u"))

    def get_stream_headers(self) -> dict[str, str]:
        """Return HTTP headers used for direct stream requests."""
        session_headers = self._http_client_stream.headers
        headers = {
            name: session_headers[name]
            for name in ("User-Agent", "Referer", "Origin", "Accept-Language")
            if name in session_headers
        }
        cookie_header = "; ".join(
            f"{cookie.name}={cookie.value}"
            for cookie in self._http_client_stream.cookies
        )
        if cookie_header:
            headers["Cookie"] = cookie_header
        return headers

    def download_flv_stream(self, live_url: str):
        """Yield FLV stream bytes from a direct HTTP response."""
        with self._http_client_stream.get(
            live_url,
            stream=True,
            timeout=(10, 30),
        ) as stream:
            stream.raise_for_status()
            for chunk in stream.iter_content(chunk_size=4096):
                if chunk:
                    yield chunk

    def download_live_stream(self, live_url: str):
        """Backward-compatible alias for FLV stream downloads."""
        yield from self.download_flv_stream(live_url)
