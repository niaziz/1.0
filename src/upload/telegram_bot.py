import requests


class TelegramBotNotifier:
    def __init__(self, token: str, chat_id: str):
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self._token = token
        self._chat_id = chat_id

    def send_message(self, message: str) -> None:
        try:
            response = requests.post(
                self._url,
                json={"chat_id": self._chat_id, "text": message},
                timeout=15,
            )
            response.raise_for_status()
        except requests.RequestException as error:
            # The message holds the URL, and with it the token. "from None" keeps
            # the original out of logged tracebacks.
            raise RuntimeError(str(error).replace(self._token, "<token>")) from None

        if not response.json().get("ok"):
            raise RuntimeError("Telegram rejected the notification.")
