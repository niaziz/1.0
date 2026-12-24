import requests


class TelegramBotNotifier:
    def __init__(self, token: str, chat_id: str):
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self._chat_id = chat_id

    def send_message(self, message: str) -> None:
        response = requests.post(
            self._url,
            json={"chat_id": self._chat_id, "text": message},
            timeout=15,
        )
        response.raise_for_status()

        if not response.json().get("ok"):
            raise RuntimeError("Telegram rejected the notification.")
