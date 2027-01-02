"use strict";
// Plays each running live, muted, on the creator's card. Uses $, make, last and
// page of app.js, and liveFormat and playLive of player.js.

{
  // Each one holds a connection open, and a browser allows only six to one server.
  // The rest of the page needs some of them.
  const MOST = 3;
  const screens = new Map(); // creator -> {video, stop, address}
  const failed = new Map(); // creator -> when to try again

  function close(name) {
    const screen = screens.get(name);
    if (!screen) return;
    screens.delete(name);
    screen.stop.abort();
    if (screen.address) URL.revokeObjectURL(screen.address);
    screen.video.parentElement?.classList.remove("playing");
    screen.video.remove();
  }

  // Converting H.265 for a browser that cannot play it is work, so only one does.
  let converting = "";

  async function load(name, screen, convert) {
    const { video, stop } = screen;
    const response = await fetch(`/live/${encodeURIComponent(name)}${convert ? "?h264" : ""}`, { signal: stop.signal });
    if (!response.ok) throw new Error("no live");
    const reader = response.body.getReader();
    let first = new Uint8Array();
    let type;
    // The start, up to the first picture, says which format it is.
    while (!(type = window.liveFormat(first))) {
      const { done, value } = await reader.read();
      if (done) throw new Error("no picture");
      const more = new Uint8Array(first.length + value.length);
      more.set(first);
      more.set(value, first.length);
      first = more;
    }
    const Source = window.ManagedMediaSource || window.MediaSource;
    if (!Source?.isTypeSupported(type)) {
      reader.cancel();
      if (convert || !Source || (converting && converting !== name && screens.has(converting))) return false;
      converting = name;
      return load(name, screen, true);
    }
    const source = new Source();
    const opened = new Promise((resolve) => source.addEventListener("sourceopen", resolve, { once: true }));
    screen.address = URL.createObjectURL(source);
    video.src = screen.address;
    await opened;
    const buffer = source.addSourceBuffer(type);
    const ready = () => (buffer.updating ? new Promise((resolve) => buffer.addEventListener("updateend", resolve, { once: true })) : null);
    let data = first;
    let behind = 3; // a fresh picture jumps nearly to the end
    for (;;) {
      buffer.appendBuffer(data);
      await ready();
      if (video.buffered.length) {
        const from = video.buffered.start(0);
        const to = video.buffered.end(video.buffered.length - 1);
        // Stay at the live moment, and remember only a little.
        if (video.currentTime < from || to - video.currentTime > behind) video.currentTime = Math.max(from, to - 2);
        if (to - from > 3) behind = 8;
        if (video.paused) video.play().catch(() => {});
        if (video.currentTime - from > 30) {
          buffer.remove(from, video.currentTime - 10);
          await ready();
        }
      }
      const { done, value } = await reader.read();
      if (done || stop.signal.aborted) return false;
      data = value;
    }
  }

  function open(name) {
    const video = make("video", { muted: true, autoplay: true, playsInline: true, disableRemotePlayback: true });
    const screen = { video, stop: new AbortController() };
    screens.set(name, screen);
    video.onplaying = () => video.parentElement?.classList.add("playing");
    const over = () => {
      if (screens.get(name) !== screen) return;
      close(name);
      failed.set(name, Date.now() + 15000);
    };
    video.onerror = over;
    load(name, screen, false).then(over, over);
  }

  window.showScreens = () => {
    const watching = last && !page() && !document.hidden && !$("#player").open;
    const cards = new Map([...document.querySelectorAll("#jobs .screen[data-name]")].map((box) => [box.dataset.name, box]));
    const wanted = watching ? last.recording.filter((name) => cards.has(name) && !(failed.get(name) > Date.now())).slice(0, MOST) : [];
    for (const name of [...screens.keys()]) if (!wanted.includes(name)) close(name);
    for (const name of wanted) {
      if (!screens.has(name)) open(name);
      const { video } = screens.get(name);
      const box = cards.get(name);
      if (video.parentElement === box) continue;
      // The cards were drawn anew. The picture moves over to the new one.
      box.prepend(video);
      box.classList.toggle("playing", video.readyState > 2);
      if (video.src) video.play().catch(() => {});
    }
  };
  document.addEventListener("visibilitychange", () => window.showScreens());
  $("#player").addEventListener("close", () => window.showScreens());
}
