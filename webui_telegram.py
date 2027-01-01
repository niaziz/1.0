"""Logs in to Telegram from the web page, one step per request."""

import asyncio
import re
from threading import Lock, Thread

import gui_backend as backend
from control import ROOT

# The file that src/upload/telegram.py logs in with.
SESSION = str(ROOT / "tiktok_live_recorder_session")


class TelegramLogin:
    def __init__(self):
        self.lock = Lock()
        self.loop = None
        self.client = None
        self.phone = self.code_hash = None

    def account(self):
        """The name of the connected account, or an empty string."""
        if not backend.telegram_ready():
            return ""
        return str(backend.read_json(backend.TELEGRAM).get("account", ""))

    def step(self, data):
        """Takes the phone, then the code, then a password. Returns what is next."""
        if not backend.telegram_ready():
            raise ValueError("Save the Telegram API ID and hash first.")
        from telethon.errors import RPCError

        with self.lock:
            if self.loop is None:
                self.loop = asyncio.new_event_loop()
                Thread(target=self.loop.run_forever, daemon=True).start()
            future = asyncio.run_coroutine_threadsafe(
                asyncio.wait_for(self._step(data), 60), self.loop
            )
            try:
                return future.result()
            except TimeoutError:
                raise ValueError("Telegram did not answer. Try again.") from None
            except (ConnectionError, EOFError) as error:
                raise ValueError(
                    "Cannot reach Telegram. A firewall, VPN or your provider may "
                    f"block it. ({type(error).__name__})"
                ) from None
            except RPCError as error:
                raise ValueError(str(error).split(" (caused by")[0]) from None

    async def _step(self, data):
        from telethon import TelegramClient
        from telethon.errors import SessionPasswordNeededError

        if data.get("logout"):
            client = await self._connect(TelegramClient)
            await client.log_out()
            return await self._finish("")
        if "phone" in data:
            self.phone = re.sub(r"[\s()/-]", "", str(data["phone"]))
            self.phone = re.sub(r"^00", "+", self.phone)
            if not re.fullmatch(r"\+\d{7,15}", self.phone):
                raise ValueError("Write the phone number like +49 170 1234567.")
            await self._close()
            self.client = await self._connect(TelegramClient)
            if not await self.client.is_user_authorized():
                sent = await self.client.send_code_request(self.phone)
                self.code_hash = sent.phone_code_hash
                return "code"
        elif self.client is None:
            raise ValueError("Start again with the phone number.")
        elif "code" in data:
            try:
                await self.client.sign_in(
                    self.phone,
                    re.sub(r"\D", "", str(data["code"])),
                    phone_code_hash=self.code_hash,
                )
            except SessionPasswordNeededError:
                return "password"
        else:
            await self.client.sign_in(password=str(data["password"]))
        me = await self.client.get_me()
        return await self._finish(me.username or me.first_name or "connected")

    async def _connect(self, client_class):
        config = backend.read_json(backend.TELEGRAM)
        client = client_class(SESSION, int(config["api_id"]), config["api_hash"])
        try:
            await client.connect()
        except BaseException:
            await client.disconnect()  # or the login file stays locked
            raise
        return client

    async def _close(self):
        """Uploads use the same file, so it must not stay open."""
        if self.client is not None:
            await self.client.disconnect()
            self.client = None

    async def _finish(self, account):
        await self._close()
        config = backend.read_json(backend.TELEGRAM)
        backend.write_private_json(backend.TELEGRAM, {**config, "account": account})
        return "done"
