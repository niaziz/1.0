"""Writes to the user through their own Telegram bot, and takes its commands."""

import re
import time
from threading import Thread

import requests

import gui_backend as backend
from webui_predict import span

API = "https://api.telegram.org"


COMMANDS = {
    "watch": "Record a creator whenever they are live",
    "alert": "Only tell me when a creator is live",
    "stop": "Stop watching a creator",
    "status": "Who is live, and what is running",
    "tonight": "Who will probably go live, and when",
    "help": "Show the commands",
}
# Commands from while the recorder was off are not carried out much later.
TOO_OLD = 10 * 60


def _call(token, method, patience=15, **data):
    try:
        reply = requests.post(f"{API}/bot{token}/{method}", json=data, timeout=patience)
        answer = reply.json()
    except (requests.RequestException, ValueError) as error:
        # The error's text would hold the address, and with it the token.
        raise ValueError(f"Cannot reach Telegram ({type(error).__name__}).") from None
    if not answer.get("ok"):
        raise ValueError(f"Telegram says: {answer.get('description', 'no')}")
    return answer["result"]


CONNECTED = (
    "Connected. I will write here when a creator goes live.\n"
    "Send /watch name to record someone, or /help for more."
)


def name():
    return str(backend.read_json(backend.TELEGRAM).get("bot_name", ""))


def connect(token):
    """Finds who pressed Start in the bot's chat and sends them a test."""
    token = str(token).strip()
    if not re.fullmatch(r"\d+:[\w-]+", token):
        raise ValueError("A bot token looks like 123456:ABC-def. Copy all of it.")
    bot = _call(token, "getMe")["username"]
    config = backend.read_json(backend.TELEGRAM)
    if token == config.get("bot_token"):
        # listen() has taken the message that says who pressed Start.
        _call(token, "sendMessage", chat_id=config["bot_chat"], text=CONNECTED)
        return
    chats = [
        update["message"]["chat"]["id"]
        for update in _call(token, "getUpdates")
        if update.get("message", {}).get("chat", {}).get("type") == "private"
    ]
    if not chats:
        raise ValueError(
            f"Open t.me/{bot} in Telegram, press Start, then connect again."
        )
    _call(token, "sendMessage", chat_id=chats[-1], text=CONNECTED)
    config.update(bot_token=token, bot_chat=chats[-1], bot_name=bot)
    backend.write_private_json(backend.TELEGRAM, config)


def send(text):
    """Without making the caller wait."""
    config = backend.read_json(backend.TELEGRAM)
    if config.get("bot_token"):
        Thread(target=_send, args=(config, text), daemon=True).start()


def _send(config, text):
    try:
        _call(config["bot_token"], "sendMessage", chat_id=config["bot_chat"], text=text)
    except ValueError as error:
        print(f"Telegram message not sent. {error}", flush=True)


def listen(manager):
    """Carries out the commands from the owner's chat, for as long as it runs."""
    token, offset = None, 0
    while True:
        config = backend.read_json(backend.TELEGRAM)
        if not config.get("bot_token"):
            time.sleep(5)
            continue
        try:
            if config["bot_token"] != token:
                menu = [{"command": c, "description": d} for c, d in COMMANDS.items()]
                _call(config["bot_token"], "setMyCommands", commands=menu)
                token, offset = config["bot_token"], 0
            updates = _call(token, "getUpdates", patience=40, timeout=30, offset=offset)
        except (ValueError, KeyError) as error:
            print(f"Telegram commands: {error}", flush=True)
            time.sleep(30)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message", {})
            # Anyone can find the bot, but only its owner may give commands.
            if (
                message.get("chat", {}).get("id") == config["bot_chat"]
                and time.time() - message.get("date", 0) < TOO_OLD
                and message.get("text")
            ):
                _send(config, answer(manager, message["text"]))


def answer(manager, text):
    """Carries out one command and says what came of it."""
    command, _, names = text.strip().partition(" ")
    command = command.lstrip("/").partition("@")[0].lower()
    try:
        if command in ("watch", "alert"):
            # TikTok names are in lower case, whatever the phone's keyboard does.
            labels = [label for label, _ in backend.parse_targets(names.lower())]
            if not labels:
                return f"Send the name too: /{command} username"
            if any(not label.startswith("@") for label in labels):
                return "Send the username, not a link to one live."
            mode = "automatic" if command == "watch" else "alert"
            for label in labels:
                manager.change_creator(label, on=True, mode=mode)
            does = "I record" if command == "watch" else "I tell you about"
            return f"{does} {', '.join(labels)} from now on."
        if command == "stop":
            labels = [label for label, _ in backend.parse_targets(names)]
            known = manager.library.creators
            labels = [next((k for k in known if k == x.lower()), x) for x in labels]
            if not labels:
                return "Send the name too: /stop username"
            if unknown := [label for label in labels if label not in known]:
                return f"Not in your list: {', '.join(unknown)}"
            for label in labels:
                manager.change_creator(label, on=False)
            return f"Stopped {', '.join(labels)}. A running recording is saved."
        if command == "status":
            return _status(manager.state())
        if command == "tonight":
            return _tonight(manager.state())
    except (ValueError, OSError) as error:
        return f"That did not work: {error}"
    return "\n".join(f"/{name}: {text}" for name, text in COMMANDS.items())


def _tonight(state):
    expected = [
        (creator["expected"], creator["name"])
        for creator in state["creators"]
        if creator["expected"] and not creator["expected"]["late"]
    ]
    lines = [
        f"🕗 {span(window)}: {name}, {window['words']}"
        for window, name in sorted(expected, key=lambda one: one[0]["start"])
    ]
    return "\n".join(lines) or "No clear pattern yet. I need about 5 to 10 lives each."


def _status(state):
    lines = []
    for creator in state["creators"]:
        job = creator["job"]
        status = job["status"] if job and job["active"] else "Off"
        if job and job["since"]:
            minutes = int(state["now"] - job["since"]) // 60
            status += f" for {minutes // 60}:{minutes % 60:02}"
        mark = "🟢" if status.startswith(("Recording", "Live now")) else "⚪"
        lines.append(f"{mark} {creator['name']}: {status}")
    lines += [f"{job['name']}: {job['status']}" for job in state["jobs"]]
    if state["free"] is not None:
        lines.append(f"{state['free'] / 1e9:.0f} GB free")
    return "\n".join(lines) or "Nobody yet. Send /watch username"
