"""Sends a Telegram message through the user's own bot when a creator goes live."""

import re
from threading import Thread

import requests

import gui_backend as backend

API = "https://api.telegram.org"


def _call(token, method, **data):
    try:
        reply = requests.post(f"{API}/bot{token}/{method}", json=data, timeout=15)
        answer = reply.json()
    except (requests.RequestException, ValueError) as error:
        # The error's text would hold the address, and with it the token.
        raise ValueError(f"Cannot reach Telegram ({type(error).__name__}).") from None
    if not answer.get("ok"):
        raise ValueError(f"Telegram says: {answer.get('description', 'no')}")
    return answer["result"]


def name():
    return str(backend.read_json(backend.TELEGRAM).get("bot_name", ""))


def connect(token):
    """Finds who pressed Start in the bot's chat and sends them a test."""
    token = str(token).strip()
    if not re.fullmatch(r"\d+:[\w-]+", token):
        raise ValueError("A bot token looks like 123456:ABC-def. Copy all of it.")
    bot = _call(token, "getMe")["username"]
    chats = [
        update["message"]["chat"]["id"]
        for update in _call(token, "getUpdates")
        if update.get("message", {}).get("chat", {}).get("type") == "private"
    ]
    if not chats:
        raise ValueError(
            f"Open t.me/{bot} in Telegram, press Start, then connect again."
        )
    text = "Connected. I will write here when a creator goes live."
    _call(token, "sendMessage", chat_id=chats[-1], text=text)
    config = backend.read_json(backend.TELEGRAM)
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
