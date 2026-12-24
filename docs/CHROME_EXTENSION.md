# Chrome Extension: Start Recording

This extension sends the current TikTok profile/LIVE URL to a local bridge,
which starts the recorder on the same computer. Chrome extensions cannot
launch local programs directly. The bridge only listens on `127.0.0.1`, checks
the extension ID and a private token, and accepts only TikTok profile/LIVE
URLs.

## 1. Load the extension

1. Open `chrome://extensions` and enable **Developer mode**.
2. Select **Load unpacked** and choose this repository's `chrome-extension`
   folder.
3. Copy the extension ID shown on its card.

## 2. Start the bridge

From the repository root, generate a private token and start the bridge. Keep
the terminal open. This example uses macOS/Linux shell syntax:

```bash
export TIKTOK_RECORDER_TOKEN="$(openssl rand -hex 32)"
echo "$TIKTOK_RECORDER_TOKEN"
uv run python src/extension_bridge.py --extension-id YOUR_EXTENSION_ID
```

Open the extension's **Details → Extension options**, paste the printed token
into **Local bridge token**, and select **Save token**. The token is stored in
this Chrome profile's local extension storage. The bridge must remain running.
When restarting the bridge in a new terminal, set a new token and save that
token in the extension options. If you reuse the existing shell session and
token, you can reuse the token already saved in Chrome.

## 3. Record

Open a `www.tiktok.com/@username/live` page (or the creator's profile) and
click the extension icon once. The recorder runs with the same settings and
output directory as:

```bash
uv run python src/main.py -url "https://www.tiktok.com/@username/live" -no-update-check
```

Only one recorder process can be started by the bridge at a time. The extension
badge shows whether the launch request was accepted; errors from the recorder
appear in the bridge's terminal. If the bridge is not running, start it before
clicking the extension.

## Security notes

- The bridge binds only to localhost; do not expose its port on your network.
- Keep the token private. It grants the extension permission to start the
  recorder and is not meant to be embedded in a published extension.
- The bridge accepts only the extension ID supplied at startup and valid
  `www.tiktok.com` profile/LIVE URLs.
- This only starts the recorder; it does not bypass TikTok network/IP blocks
  or add a stop-recording button.
- For a distributed extension, replace the token-based localhost bridge with
  Chrome Native Messaging and a proper installer.
