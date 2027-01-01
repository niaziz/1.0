"""Watches eBay Germany for new offers and sends them to Telegram.

Only offers that are in Germany. It uses eBay's official Browse API, and saves no
offers and no sellers: on the disk are the searches and the numbers of offers that
were already shown."""

import base64
import hmac
import html
import json
import os
import re
import secrets
import statistics
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, RLock, Thread
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DATA_DIR") or HERE / "data")
PAGES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
EBAY = "https://api.ebay.com"
SCOPE = "https://api.ebay.com/oauth/api_scope"
TELEGRAM = "https://api.telegram.org"
EVERY = 5 * 60
CALLS_PER_DAY = 4000  # eBay allows 5000
COMPARE_EVERY = 6 * 3600
ENOUGH_TO_COMPARE = 10
CHEAP = 0.7
SUSPICIOUS = 0.5
MESSAGES_AT_ONCE = 10
MOST_SEARCHES = 30
MOST_SEEN = 3000


class Problem(Exception):
    """Something the person should read. `wait` is how long to leave eBay alone."""

    def __init__(self, text, wait=0):
        super().__init__(text)
        self.wait = wait


def request(url, data=None, headers=None):
    """The JSON answer. The address may hold a secret, so no error repeats it."""
    try:
        with urlopen(Request(url, data, headers or {}), timeout=30) as response:
            return json.loads(response.read())
    except HTTPError:
        raise
    except (URLError, OSError, ValueError):
        host = urlparse(url).hostname
        raise Problem(f"No connection to {host}. Trying again soon.") from None


# eBay


class Ebay:
    def __init__(self, client_id, client_secret):
        self.keys = (client_id, client_secret)
        self.token = ""
        self.until = 0

    def _log_in(self):
        if time.time() < self.until:
            return
        login = base64.b64encode(":".join(self.keys).encode()).decode()
        body = urlencode({"grant_type": "client_credentials", "scope": SCOPE})
        try:
            answer = request(
                f"{EBAY}/identity/v1/oauth2/token",
                body.encode(),
                {
                    "Authorization": f"Basic {login}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
        except HTTPError as error:
            if error.code in (400, 401):
                raise Problem(
                    "eBay did not accept the keys. Use those for Production, and "
                    "finish the step about account deletion at eBay.",
                    600,
                ) from None
            raise Problem(f"eBay has a problem ({error.code}).", 60) from None
        self.token = answer["access_token"]
        self.until = time.time() + int(answer.get("expires_in", 7200)) - 300

    def find(self, words, filters, limit=200, sort="newlyListed"):
        """The offers, and how many there are in all."""
        self._log_in()
        query = {"q": words, "filter": ",".join(filters), "limit": limit}
        if sort:
            query["sort"] = sort
        try:
            answer = request(
                f"{EBAY}/buy/browse/v1/item_summary/search?"
                + urlencode(query, quote_via=quote),
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "X-EBAY-C-MARKETPLACE-ID": "EBAY_DE",
                    "Accept-Language": "de-DE",
                },
            )
        except HTTPError as error:
            if error.code == 401:
                self.until = 0
                raise Problem(
                    "eBay asked for a new login. Trying again soon."
                ) from None
            if error.code == 403:
                raise Problem(
                    "eBay has not approved searching for your key.", 3600
                ) from None
            if error.code == 429:
                raise Problem("eBay's limit for today is reached.", 3600) from None
            raise Problem(f"eBay refused the search ({error.code}).", 60) from None
        items = [offer(item) for item in answer.get("itemSummaries", [])]
        return [item for item in items if item], int(answer.get("total", 0))


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def offer(item):
    """What the page and the messages need, or None if it is not for Germany."""
    place = item.get("itemLocation") or {}
    auction = "AUCTION" in item.get("buyingOptions", [])
    fixed = "FIXED_PRICE" in item.get("buyingOptions", [])
    price = item.get("price") or item.get("currentBidPrice") or {}
    amount = _number(price.get("value"))
    link = urlparse(item.get("itemWebUrl") or "")
    picture = (item.get("image") or {}).get("imageUrl") or ""
    if (
        place.get("country") != "DE"
        or price.get("currency") != "EUR"
        or amount is None
        or link.scheme != "https"
        or not (link.hostname or "").endswith((".ebay.de", ".ebay.com"))
    ):
        return None
    costs = [
        _number((option.get("shippingCost") or {}).get("value"))
        for option in item.get("shippingOptions") or []
    ]
    costs = [cost for cost in costs if cost is not None]
    shipping = min(costs) if costs else None
    parts = str(item.get("itemId", "")).split("|")
    return {
        "id": parts[1] if len(parts) > 1 else parts[0],
        "title": str(item.get("title", "")),
        "price": amount,
        "shipping": shipping,
        "total": amount + (shipping or 0),
        "auction": auction and not fixed,
        "condition": item.get("condition") or "",
        "place": " ".join(filter(None, (place.get("postalCode"), place.get("city")))),
        "created": _moment(item.get("itemCreationDate")),
        "ends": item.get("itemEndDate") or "",
        "score": _number((item.get("seller") or {}).get("feedbackScore")),
        "url": link._replace(query="", fragment="").geturl(),
        "picture": picture if picture.startswith("https://i.ebayimg.com/") else "",
    }


def _moment(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


# Searches


def clean_search(data):
    """The search as it is saved. Says what is wrong with it."""
    words = " ".join(str(data.get("words", "")).split())
    if not 2 <= len(words) <= 100:
        raise Problem("Write what you are looking for, with 2 to 100 letters.")
    if "*" in words:
        raise Problem("eBay does not take * in a search.")
    amounts = {}
    for name in ("low", "high"):
        text = str(data.get(name) or "").strip().replace(",", ".")
        amounts[name] = _number(text) if text else None
        if text and not (amounts[name] is not None and 0 <= amounts[name] < 1e7):
            raise Problem("Write prices as numbers, like 250.")
    if None not in amounts.values() and amounts["low"] > amounts["high"]:
        raise Problem("The lowest price is above the highest price.")
    condition = data.get("condition")
    zip_code = str(data.get("zip") or "").strip()
    nearby = bool(data.get("nearby"))
    distance = _number(data.get("distance")) or 0
    if nearby and not re.fullmatch(r"\d{5}", zip_code):
        raise Problem("Write the German postcode with 5 digits, like 10115.")
    if nearby and not 1 <= distance <= 500:
        raise Problem("Choose a distance between 1 and 500 km.")
    without = [
        word for word in re.split(r"[,\s]+", str(data.get("without") or "")) if word
    ]
    return {
        "words": words,
        "without": " ".join(without)[:200],
        **amounts,
        "condition": condition if condition in ("new", "used") else "",
        "auctions": bool(data.get("auctions")),
        "nearby": nearby,
        "zip": zip_code if nearby else "",
        "distance": int(distance) if nearby else 0,
    }


def filters(search, compare=False):
    """eBay's filters for it. For comparing, the price does not matter."""
    found = ["itemLocationCountry:DE", "priceCurrency:EUR"]
    limits = []
    for amount in (search["low"], search["high"]):
        known = amount is not None and not compare
        limits.append(f"{amount:.2f}" if known else "")
    found.append(f"price:[{limits[0] or 0}..{limits[1]}]")
    auctions = search["auctions"] and not compare
    found.append(f"buyingOptions:{{FIXED_PRICE{'|AUCTION' if auctions else ''}}}")
    if search["condition"]:
        found.append(f"conditions:{{{search['condition'].upper()}}}")
    if search["nearby"] and not compare:
        found += [
            "pickupCountry:DE",
            f"pickupPostalCode:{search['zip']}",
            f"pickupRadius:{search['distance']}",
            "pickupRadiusUnit:km",
            "deliveryOptions:{SELLER_ARRANGED_LOCAL_PICKUP}",
        ]
    return found


def wanted(search, item):
    words = set(re.findall(r"\w+", item["title"].lower()))
    return not words & set(search["without"].lower().split())


def judge(item, usual):
    """Adds how good the price is, and a reason to be careful."""
    item["usual"] = usual
    item["cheap"] = bool(
        usual and not item["auction"] and item["total"] <= usual * CHEAP
    )
    new_seller = item["score"] is not None and item["score"] < 5
    far_too_cheap = item["cheap"] and item["total"] <= usual * SUSPICIOUS
    item["careful"] = (
        "New seller and a very low price. This can be a scam."
        if new_seller and far_too_cheap
        else "The seller has hardly any ratings."
        if new_seller
        else ""
    )
    return item


# Telegram


def telegram(token, method, **data):
    for last in (False, True):
        try:
            return request(
                f"{TELEGRAM}/bot{token}/{method}",
                json.dumps(data).encode(),
                {"Content-Type": "application/json"},
            )["result"]
        except HTTPError as error:
            try:
                answer = json.loads(error.read())
            except ValueError:
                answer = {}
            pause = (answer.get("parameters") or {}).get("retry_after", 60)
            if error.code == 429 and not last and pause <= 60:
                time.sleep(pause)
                continue
            if error.code in (401, 404):
                raise Problem("Telegram does not know this bot token.") from None
            text = answer.get("description") or error.code
            raise Problem(f"Telegram refused: {text}") from None


def euros(amount):
    text = f"{amount:,.2f}".translate(str.maketrans(",.", ".,"))
    return f"{text.removesuffix(',00')} €"


def message(search, item):
    lines = [f"<b>{html.escape(item['title'])}</b>", ""]
    price = f"<b>{euros(item['price'])}</b>"
    if item["auction"]:
        price += " (auction, current bid)"
    if item["shipping"]:
        price += f" + {euros(item['shipping'])} shipping"
    elif item["shipping"] == 0:
        price += ", free shipping"
    lines.append(price)
    if item["cheap"]:
        less = round(100 - 100 * item["total"] / item["usual"])
        lines.append(f"✅ {less}% below the usual {euros(item['usual'])}")
    lines.append(
        html.escape(" · ".join(filter(None, (item["condition"], item["place"]))))
    )
    if item["careful"]:
        lines.append(f"⚠️ {item['careful']}")
    lines += ["", f"Search: {html.escape(search['words'])}"]
    return "\n".join(lines)


def send_offer(token, chat, search, item):
    button = {"inline_keyboard": [[{"text": "Open on eBay", "url": item["url"]}]]}
    text = message(search, item)
    about = {"chat_id": chat, "parse_mode": "HTML", "reply_markup": button}
    if item["picture"]:
        try:
            telegram(token, "sendPhoto", photo=item["picture"], caption=text, **about)
            return
        except Problem:
            pass  # Telegram could not load the picture
    telegram(token, "sendMessage", text=text, **about)


# The finder


def _load(name, empty):
    try:
        return json.loads((DATA / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty


def _save(name, data):
    """Whole or not at all, and readable only for this user."""
    DATA.mkdir(parents=True, exist_ok=True)
    draft = DATA / f"{name}.new"
    draft.unlink(missing_ok=True)
    handle = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(handle, "w", encoding="utf-8") as file:
        json.dump(data, file)
    os.replace(draft, DATA / name)


class Finder:
    def __init__(self):
        self.lock = RLock()
        self.checking = RLock()  # one check at a time
        self.wake = Event()
        self.settings = _load("settings.json", {})
        self.searches = _load("searches.json", [])
        self.seen = _load("seen.json", {})
        self.offers = {}  # only in memory
        self.states = {}
        self.usual = {}
        self.code = ""
        self.not_before = 0
        self.ebay = None
        self._use_keys()

    def _use_keys(self):
        keys = self.settings.get("client_id"), self.settings.get("client_secret")
        self.ebay = Ebay(*keys) if all(keys) else None
        self.not_before = 0

    # What the page asks for

    def state(self):
        with self.lock:
            offers = [
                {**item, "search": search["id"]}
                for search in self.searches
                for item in self.offers.get(search["id"], [])
            ]
            offers.sort(key=lambda item: item["created"] or 0, reverse=True)
            return {
                "ebay": bool(self.ebay),
                "telegram": bool(self.settings.get("chat")),
                "bot": self.settings.get("bot", ""),
                "code": self.code if self.settings.get("token") else "",
                "every": round(self.pause() / 60),
                "searches": [
                    {**search, **self.states.get(search["id"], {})}
                    for search in self.searches
                ],
                "offers": offers[:300],
            }

    def save_search(self, data):
        search = clean_search(data)
        with self.lock:
            old = next((s for s in self.searches if s["id"] == data.get("id")), None)
            if old is None and len(self.searches) >= MOST_SEARCHES:
                raise Problem(f"More than {MOST_SEARCHES} searches are not possible.")
            search |= {
                "id": old["id"] if old else secrets.token_hex(4),
                "since": time.time(),
                "paused": False,
            }
            if old:
                self.searches[self.searches.index(old)] = search
            else:
                self.searches.insert(0, search)
            self._forget(search["id"])
            _save("searches.json", self.searches)
        self.wake.set()

    def _forget(self, key):
        for where in (self.seen, self.offers, self.states, self.usual):
            where.pop(key, None)

    def _search(self, key):
        for search in self.searches:
            if search["id"] == key:
                return search
        raise Problem("This search is gone. Reload the page.")

    def pause_search(self, data):
        with self.lock:
            search = self._search(data.get("id"))
            search["paused"] = bool(data.get("paused"))
            _save("searches.json", self.searches)
        self.wake.set()

    def delete_search(self, data):
        with self.lock:
            search = self._search(data.get("id"))
            self.searches.remove(search)
            self._forget(search["id"])
            _save("searches.json", self.searches)
            _save("seen.json", self.seen)

    def save_keys(self, data):
        keys = [str(data.get(name) or "").strip() for name in ("id", "secret")]
        if not all(keys):
            raise Problem("Paste both the App ID and the Cert ID.")
        if "-SBX-" in keys[0]:
            raise Problem("These are test keys (Sandbox). Use those for Production.")
        # Says at once whether they work.
        Ebay(*keys).find("fahrrad", ["itemLocationCountry:DE"], limit=1)
        with self.lock:
            self.settings |= {"client_id": keys[0], "client_secret": keys[1]}
            _save("settings.json", self.settings)
            self._use_keys()
        self.wake.set()

    def save_bot(self, data):
        token = str(data.get("token") or "").strip()
        if not re.fullmatch(r"\d{5,}:[\w-]{30,}", token):
            raise Problem("This is not a bot token. BotFather sends it to you.")
        bot = telegram(token, "getMe")["username"]
        with self.lock:
            self.settings |= {"token": token, "bot": bot, "chat": None}
            self.code = secrets.token_urlsafe(12)
            _save("settings.json", self.settings)

    def link_chat(self, _data):
        """Finds the chat in which the person sent the code of this page."""
        token = self.settings.get("token")
        if not token or not self.code:
            raise Problem("Save the bot token first.")
        for update in telegram(token, "getUpdates"):
            post = update.get("message") or {}
            text = str(post.get("text", "")).removeprefix("/start").strip()
            if hmac.compare_digest(text.encode(), self.code.encode()):
                chat = post["chat"]["id"]
                telegram(
                    token,
                    "sendMessage",
                    chat_id=chat,
                    text="Connected. New offers from Germany arrive here.",
                )
                with self.lock:
                    self.settings["chat"] = chat
                    self.code = ""
                    _save("settings.json", self.settings)
                return
        raise Problem("No message yet. Open the bot, press Start, then try again.")

    # Checking

    def pause(self):
        active = sum(not search["paused"] for search in self.searches)
        return max(EVERY, active * 86400 / CALLS_PER_DAY)

    def run(self):
        while True:
            # Cleared first, so that a change during the check starts another one.
            self.wake.clear()
            self.check_all()
            self.wake.wait(max(self.pause(), self.not_before - time.time()))

    def check_all(self):
        with self.checking:
            for search in list(self.searches):
                if search["paused"] or self.ebay is None:
                    continue
                if time.time() < self.not_before:
                    return
                try:
                    self.check(search)
                    state = {"checked": time.time(), "problem": ""}
                except Problem as problem:
                    state = {"problem": str(problem)}
                    self.not_before = time.time() + problem.wait
                except Exception as error:  # one odd answer must not end it all
                    print(f"Check failed: {type(error).__name__}", file=sys.stderr)
                    state = {"problem": "Something went wrong. Trying again soon."}
                with self.lock:
                    if search in self.searches:
                        self.states.setdefault(search["id"], {}).update(state)

    def _usual(self, search):
        """What such a thing costs in the middle, or None if too few are on offer."""
        when, usual = self.usual.get(search["id"], (0, None))
        if time.time() - when > COMPARE_EVERY:
            items, _ = self.ebay.find(
                search["words"], filters(search, compare=True), 100, sort=""
            )
            totals = [item["total"] for item in items if wanted(search, item)]
            enough = len(totals) >= ENOUGH_TO_COMPARE
            usual = statistics.median(totals) if enough else None
            self.usual[search["id"]] = (time.time(), usual)
        return usual

    def check(self, search):
        key = search["id"]
        items, total = self.ebay.find(search["words"], filters(search))
        complete = total <= 200
        usual = self._usual(search)
        items = [judge(item, usual) for item in items if wanted(search, item)]
        with self.lock:
            if search not in self.searches:
                return  # changed or deleted meanwhile
            first = key not in self.seen
            seen = self.seen.setdefault(key, [])
            known = set(seen)
            alerted = {i["id"] for i in self.offers.get(key, []) if i.get("fresh")}
            news = []
            for item in items:
                item["fresh"] = item["id"] in alerted
                if item["id"] in known:
                    continue
                # Among more than 200 offers, old ones move up when others end.
                # Otherwise an old one is here because its price went down.
                old = item["created"] and item["created"] < search["since"]
                if first or (old and not complete):
                    seen.append(item["id"])
                else:
                    news.append(item)
            self.offers[key] = items
            self.states.setdefault(key, {})["found"] = total
        token, chat = self.settings.get("token"), self.settings.get("chat")
        try:
            # The oldest first, so that the newest is the last message.
            for number, item in enumerate(reversed(news)):
                if chat and number < MESSAGES_AT_ONCE:
                    send_offer(token, chat, search, item)
                item["fresh"] = True
                seen.append(item["id"])
            if chat and len(news) > MESSAGES_AT_ONCE:
                more = len(news) - MESSAGES_AT_ONCE
                text = f"{more} more new offers for {search['words']} are on your page."
                telegram(token, "sendMessage", chat_id=chat, text=text)
        finally:
            with self.lock:
                if search in self.searches:
                    del seen[:-MOST_SEEN]
                    _save("seen.json", self.seen)


# The page


class Handler(BaseHTTPRequestHandler):
    finder = None
    server_version = "deal-finder"
    sys_version = ""

    def log_message(self, *_args):
        pass

    def _send(self, status, body, kind):
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src https://i.ebayimg.com data:",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, status=200):
        self._send(status, json.dumps(data).encode(), "application/json")

    def _allowed(self):
        """Other websites must not reach this page under a name of their own."""
        name = urlparse(f"//{self.headers.get('Host', '')}").hostname or ""
        if name in ("localhost", "127.0.0.1") or name.endswith(".localhost"):
            return True
        self._json({"error": "Open this page on the computer it runs on."}, 403)
        return False

    def do_GET(self):
        if not self._allowed():
            return
        if self.path == "/api/state":
            self._json(self.finder.state())
        elif self.path in PAGES:
            name, kind = PAGES[self.path]
            self._send(200, (HERE / "page" / name).read_bytes(), kind)
        else:
            self._json({"error": "Not found."}, 404)

    def do_POST(self):
        actions = {
            "/api/search": self.finder.save_search,
            "/api/pause": self.finder.pause_search,
            "/api/delete": self.finder.delete_search,
            "/api/keys": self.finder.save_keys,
            "/api/bot": self.finder.save_bot,
            "/api/link": self.finder.link_chat,
        }
        if not self._allowed():
            return
        if self.headers.get("Content-Type") != "application/json":
            self._json({"error": "Expected JSON."}, 415)
            return
        try:
            size = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(min(size, 20_000)))
            if not isinstance(data, dict):
                raise ValueError
            actions[self.path](data)
        except Problem as problem:
            self._json({"error": str(problem)}, 400)
        except KeyError:
            self._json({"error": "Not found."}, 404)
        except ValueError:
            self._json({"error": "Could not read this."}, 400)
        else:
            self._json(self.finder.state())


def main():
    Handler.finder = Finder()
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8081"))
    server = ThreadingHTTPServer((host, port), Handler)
    Thread(target=Handler.finder.run, daemon=True).start()
    print(f"Open http://deals.localhost:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
