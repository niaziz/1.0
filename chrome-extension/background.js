async function badge(text, title) {
  await chrome.action.setBadgeText({ text });
  await chrome.action.setTitle({ title });
}

chrome.action.onClicked.addListener(async (tab) => {
  const { token } = await chrome.storage.local.get("token");
  if (!token) {
    await chrome.runtime.openOptionsPage();
    return;
  }
  try {
    const url = new URL(tab.url);
    const response = await fetch("http://127.0.0.1:8765/record", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ url: url.origin + url.pathname }),
    });
    const { message } = await response.json();
    await badge(response.ok ? "OK" : "ERR", message);
  } catch {
    await badge("ERR", "Could not reach the bridge. Is it running?");
  }
});
