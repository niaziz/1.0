"""Asks a running Chrome for the HTML of its page, through the DevTools protocol."""

import base64
import json
import os
import socket
import struct
from http.client import HTTPConnection
from urllib.parse import urlparse


class DevTools:
    """A minimal WebSocket client (RFC 6455) for a single page."""

    def __init__(self, port, timeout=5):
        connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            connection.request("GET", "/json/list")
            targets = json.loads(connection.getresponse().read())
        finally:
            connection.close()
        pages = [target for target in targets if target["type"] == "page"]
        if not pages:
            raise OSError("The browser has no page yet.")
        path = urlparse(pages[0]["webSocketDebuggerUrl"]).path
        self._number = 0
        self._socket = socket.create_connection(("127.0.0.1", port), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self._socket.sendall(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        self._file = self._socket.makefile("rb")
        if b" 101 " not in self._file.readline():
            self.close()
            raise OSError("The browser refused the connection.")
        while self._file.readline().strip():
            pass

    def close(self):
        self._socket.close()

    def _read(self, size):
        data = self._file.read(size)
        if len(data) < size:
            raise OSError("The browser closed the connection.")
        return data

    def _message(self):
        text = b""
        while True:
            first, length = self._read(2)
            if length == 126:
                (length,) = struct.unpack(">H", self._read(2))
            elif length == 127:
                (length,) = struct.unpack(">Q", self._read(8))
            data = self._read(length)
            if first & 15 == 8:
                raise OSError("The browser closed the connection.")
            if first & 15 < 3:  # text, or more of it
                text += data
                if first & 128:
                    return json.loads(text)

    def html(self):
        self._number += 1
        question = json.dumps(
            {
                "id": self._number,
                "method": "Runtime.evaluate",
                "params": {"expression": "document.documentElement.outerHTML"},
            }
        ).encode()
        # Zeros are a valid mask. It guards proxies, and there is none here.
        size = struct.pack(">BBH", 0x81, 0x80 | 126, len(question))
        self._socket.sendall(size + bytes(4) + question)
        while (answer := self._message()).get("id") != self._number:
            pass
        return answer.get("result", {}).get("result", {}).get("value") or ""
