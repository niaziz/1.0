import importlib.util
import json
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

FILE = Path(__file__).parents[1] / "deal-finder" / "finder.py"
spec = importlib.util.spec_from_file_location("deal_finder", FILE)
deals = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deals)


def item(number, price=500, **more):
    return {
        "itemId": f"v1|{number}|0",
        "title": f"Canyon Fahrrad {number}",
        "price": {"value": str(price), "currency": "EUR"},
        "buyingOptions": ["FIXED_PRICE"],
        "itemLocation": {"country": "DE", "postalCode": "101**", "city": "Berlin"},
        "itemWebUrl": f"https://www.ebay.de/itm/{number}?tracking=1",
        "itemCreationDate": "2999-01-01T00:00:00.000Z",
        "seller": {"username": "some-seller", "feedbackScore": 100},
        "image": {"imageUrl": f"https://i.ebayimg.com/{number}.jpg"},
        **more,
    }


class World:
    """eBay and Telegram, as far as the finder knows them."""

    def __init__(self):
        self.items, self.usual, self.total = [], [], None
        self.searches, self.sent, self.updates = [], [], []
        self.fails = None

    def request(self, url, data=None, headers=None):
        address = urlparse(url)
        method = address.path.rsplit("/", 1)[-1]
        if method == "token":
            return {"access_token": "t", "expires_in": 7200}
        if method == "search":
            query = {k: v[0] for k, v in parse_qs(address.query).items()}
            self.searches.append((query, headers))
            found = self.items if "sort" in query else self.usual
            total = len(found) if self.total is None else self.total
            return {"itemSummaries": found, "total": total}
        if method == "getMe":
            return {"result": {"username": "my_bot"}}
        if method == "getUpdates":
            return {"result": self.updates}
        if self.fails:
            raise self.fails
        self.sent.append((method, json.loads(data)))
        return {"result": {}}


@pytest.fixture
def world(monkeypatch, tmp_path):
    world = World()
    monkeypatch.setattr(deals, "DATA", tmp_path / "data")
    monkeypatch.setattr(deals, "request", world.request)
    return world


@pytest.fixture
def finder(world):
    finder = deals.Finder()
    finder.save_keys({"id": "me-app-PRD-1", "secret": "s"})
    finder.settings |= {"token": "1:a", "chat": 5}
    world.searches.clear()
    return finder


def texts(world):
    return [data.get("caption") or data["text"] for _, data in world.sent]


def test_only_new_offers_are_sent(finder, world):
    finder.save_search({"words": "canyon fahrrad", "high": "800"})
    world.items = [item(1), item(2)]
    finder.check_all()
    assert not world.sent  # they were there before the search
    world.items = [item(3, 450.5), item(1), item(2)]
    finder.check_all()
    finder.check_all()
    assert len(world.sent) == 1
    method, data = world.sent[0]
    assert method == "sendPhoto" and data["chat_id"] == 5
    assert "450,50 €" in data["caption"] and "Berlin" in data["caption"]
    assert json.dumps(data["reply_markup"]).count("https://www.ebay.de/itm/3") == 1
    fresh = [o["id"] for o in finder.state()["offers"] if o["fresh"]]
    assert fresh == ["3"]


def test_only_germany(finder, world):
    finder.save_search({"words": "canyon"})
    finder.check_all()
    query, headers = world.searches[0]
    assert headers["X-EBAY-C-MARKETPLACE-ID"] == "EBAY_DE"
    assert "itemLocationCountry:DE" in query["filter"]
    # Even if eBay sent others
    abroad = item(7, itemLocation={"country": "PL"})
    pounds = item(8, price={"value": "5", "currency": "GBP"})
    odd = item(9, itemWebUrl="https://ebay.de.example.com/itm/9")
    world.items = [abroad, pounds, odd]
    finder.check_all()
    assert not world.sent and not finder.state()["offers"]


def test_filters():
    search = deals.clean_search(
        {
            "words": " canyon  rad ",
            "low": "100",
            "high": "1500000",
            "condition": "used",
            "auctions": True,
            "nearby": "1",
            "zip": "10115",
            "distance": "50",
        }
    )
    assert search["words"] == "canyon rad"
    found = deals.filters(search)
    assert "price:[100.00..1500000.00]" in found and "conditions:{USED}" in found
    assert "buyingOptions:{FIXED_PRICE|AUCTION}" in found
    assert "pickupPostalCode:10115" in found and "pickupRadius:50" in found
    assert "price:[0..]" in deals.filters(search, compare=True)


@pytest.mark.parametrize(
    "bad",
    [
        {"words": ""},
        {"words": "a*b"},
        {"words": "rad", "high": "cheap"},
        {"words": "rad", "high": "nan"},
        {"words": "rad", "low": 9, "high": 5},
        {"words": "rad", "nearby": True, "zip": "1011"},
    ],
)
def test_bad_search(bad):
    with pytest.raises(deals.Problem):
        deals.clean_search(bad)


def test_cheap_and_careful(finder, world):
    finder.save_search({"words": "canyon", "without": "defekt, Kinder"})
    world.usual = [item(n, 1000) for n in range(20, 40)]
    finder.check_all()
    new = {"feedbackScore": 0}
    world.items = [
        item(1, 950),
        item(2, 600, shippingOptions=[{"shippingCost": {"value": "50"}}]),
        item(3, 200, seller=new),
        item(4, 100, title="Canyon DEFEKT"),
        item(5, 1, buyingOptions=["AUCTION"]),
    ]
    finder.check_all()
    offers = {o["id"]: o for o in finder.state()["offers"]}
    assert set(offers) == {"1", "2", "3", "5"}
    assert [offers[n]["cheap"] for n in "1235"] == [False, True, True, False]
    assert "scam" in offers["3"]["careful"] and not offers["2"]["careful"]
    assert any("35% below the usual 1.000 €" in text for text in texts(world))


def test_old_offers(finder, world):
    finder.save_search({"words": "canyon"})
    finder.check_all()
    old = "2020-01-01T00:00:00.000Z"
    world.items, world.total = [item(1, itemCreationDate=old)], 900
    finder.check_all()
    assert not world.sent  # it only moved up
    world.items, world.total = [item(2, itemCreationDate=old)], None
    finder.check_all()
    assert len(world.sent) == 1  # its price came down to the limit


def test_many_at_once_and_failed_messages(finder, world):
    finder.save_search({"words": "canyon"})
    finder.check_all()
    world.items = [item(n) for n in range(15)]
    world.fails = deals.Problem("no Telegram")
    finder.check_all()
    assert finder.state()["searches"][0]["problem"] == "no Telegram"
    world.fails = None
    finder.check_all()
    assert len(world.sent) == deals.MESSAGES_AT_ONCE + 1
    assert texts(world)[-1].startswith("5 more new offers")
    finder.check_all()
    assert len(world.sent) == deals.MESSAGES_AT_ONCE + 1


def test_after_a_restart_and_nothing_personal_on_disk(finder, world):
    finder.save_search({"words": "canyon"})
    world.items = [item(1)]
    finder.check_all()
    again = deals.Finder()
    world.items = [item(2), item(1)]
    again.check_all()
    assert len(world.sent) == 0 or "2" in texts(world)[0]
    saved = "".join(path.read_text() for path in deals.DATA.iterdir())
    assert "some-seller" not in saved and "Fahrrad 1" not in saved
    assert all(path.stat().st_mode & 0o77 == 0 for path in deals.DATA.iterdir())


def test_text_is_escaped(finder, world):
    finder.save_search({"words": "canyon"})
    finder.check_all()
    world.items = [item(1, title="<b>Rad</b> & mehr")]
    finder.check_all()
    assert "&lt;b&gt;Rad&lt;/b&gt; &amp; mehr" in texts(world)[0]


def test_bot_obeys_only_the_code(finder, world):
    finder.save_bot({"token": "12345:" + "a" * 35})
    world.updates = [{"message": {"text": "/start guess", "chat": {"id": 1}}}]
    with pytest.raises(deals.Problem):
        finder.link_chat({})
    code = finder.state()["code"]
    world.updates.append({"message": {"text": f"/start {code}", "chat": {"id": 2}}})
    finder.link_chat({})
    assert finder.settings["chat"] == 2 and finder.state()["telegram"]


def test_checks_stay_below_the_limit(finder):
    for number in range(deals.MOST_SEARCHES):
        finder.save_search({"words": f"rad {number}"})
    calls = deals.MOST_SEARCHES * (86400 / finder.pause() + 4)
    assert calls < 5000
    with pytest.raises(deals.Problem):
        finder.save_search({"words": "one more"})


def test_page(finder):
    handler = type("H", (deals.Handler,), {"finder": finder})
    server = deals.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(method, path, body=None, **headers):
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response.status, response.read().decode()

    kind = {"Content-Type": "application/json"}
    try:
        assert ask("GET", "/")[0] == ask("GET", "/app.js")[0] == 200
        assert ask("GET", "/../finder.py")[0] == 404
        assert ask("GET", "/", Host="evil.example")[0] == 403
        assert ask("POST", "/api/search", '{"words": "rad"}')[0] == 415
        assert ask("POST", "/api/search", "[]", **kind)[0] == 400
        assert ask("POST", "/api/search", '{"words": "rad"}', **kind)[0] == 200
        assert ask("POST", "/api/nothing", "{}", **kind)[0] == 404
        status, text = ask("GET", "/api/state")
        assert json.loads(text)["searches"][0]["words"] == "rad"
        assert "PRD" not in text and "1:a" not in text  # no secrets
    finally:
        server.shutdown()
        server.server_close()


def test_wrong_keys_pause_the_checks(finder, world, monkeypatch):
    def refuse(url, *_):
        raise deals.HTTPError(url, 401, "no", None, None)

    finder.save_search({"words": "rad"})
    finder.ebay.until = 0
    monkeypatch.setattr(deals, "request", refuse)
    finder.check_all()
    assert "did not accept" in finder.state()["searches"][0]["problem"]
    assert finder.not_before > time.time() + 500
