"use strict";
// The window that plays recordings and lives. Uses $, call, face, hue and the
// clock of app.js, and gives it play(video) and playLive(name).

{
  const ICONS = {
    play: "M7 4l13 8-13 8z",
    pause: "M8 5v14M16 5v14",
    rewind: "M4 5v5h5M4.5 10a8 8 0 1 1-.5 4M12 8v4l3 2",
    forward: "M20 5v5h-5M19.5 10a8 8 0 1 0 .5 4M12 8v4l3 2",
    mute: "M4 9v6h4l5 4V5L8 9zM16.5 8.5a5 5 0 0 1 0 7M19 6a9 9 0 0 1 0 12",
    muted: "M4 9v6h4l5 4V5L8 9zM17 9l5 6M22 9l-5 6",
    "zoom-in": "M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13M15.5 15.5L20 20M8 10.5h5M10.5 8v5",
    "zoom-out": "M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13M15.5 15.5L20 20M8 10.5h5",
    "zoom-area": "M4 8V4h4M16 4h4v4M20 16v4h-4M8 20H4v-4M9 9h6v6H9z",
    rotate: "M20 5v5h-5M19.5 10A8 8 0 1 0 20 14",
    photo: "M4 8h3l2-3h6l2 3h3v11H4zM12 10a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7",
    pip: "M3 5h18v14H3zM12 12h6v4h-6z",
    tools: "M4 7h9M19 7h1M4 17h1M11 17h9M16 4.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5M8 14.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5",
    cut: "M6 4a3 3 0 1 0 0 6 3 3 0 0 0 0-6M6 14a3 3 0 1 0 0 6 3 3 0 0 0 0-6M8.5 8.5L20 19M8.5 15.5L20 5",
    wide: "M2 6h20v12H2z",
    full: "M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5",
    "close-player": "M6 6l12 12M18 6L6 18",
  };
  const get = (id) => document.getElementById(id);
  const draw = (id, name = id) => $("path", get(id)).setAttribute("d", ICONS[name]);
  for (const id of Object.keys(ICONS)) if (get(id)) draw(id);

  const dialog = get("player");
  const theater = get("theater");
  const stage = get("stage");
  const video = $("video", stage);
  let playing = null; // {name, creator, live}
  let feed = null; // the live that is being loaded
  const note = (text) => (get("player-note").textContent = text);

  function open(what) {
    playing = what;
    get("player-face").replaceChildren(face(what.creator, what.avatar));
    get("player-name").textContent = what.live ? what.creator : what.name;
    for (const id of ["go-live"]) get(id).hidden = !what.live;
    for (const id of ["cut", "speed-line"]) get(id).hidden = Boolean(what.live);
    get("clip").hidden = true;
    showMenu(false);
    following = false;
    delay = DELAY;
    get("speed").value = "1";
    video.playbackRate = 1;
    note("");
    resetView(true);
    dialog.showModal();
    wake();
    showState();
  }
  window.play = (file) => {
    open({ name: file.name, creator: file.creator, avatar: avatarOf(file.creator) });
    video.src = `/video/${encodeURIComponent(file.name)}`;
    start();
  };
  window.playLive = (name) => {
    open({ name, creator: name, avatar: avatarOf(name), live: true });
    watch(name, false);
  };
  const start = () =>
    video.play().catch((error) => {
      // Some browsers allow sound only after a click on the player itself.
      if (error.name === "NotAllowedError") note("Press Play to start.");
    });

  // A live. It is loaded piece by piece, so one can pause it and go back.

  const KEEP_SECONDS = 180;
  const hex = (n) => n.toString(16).padStart(2, "0").toUpperCase();
  function find(data, name) {
    const codes = [...name].map((c) => c.charCodeAt(0));
    for (let at = 0; at < data.length - 4; at++) if (codes.every((c, i) => data[at + i] === c)) return at + 4;
    return 0;
  }
  // The exact format, which browsers ask for before they take a stream.
  function format(data) {
    const codecs = [];
    let at;
    if ((at = find(data, "avcC"))) codecs.push(`avc1.${hex(data[at + 1])}${hex(data[at + 2])}${hex(data[at + 3])}`);
    else if ((at = find(data, "hvcC"))) {
      const head = data[at + 1];
      let flags = 0;
      for (let bit = 0; bit < 32; bit++) if (data[at + 2 + (bit >> 3)] & (128 >> (bit & 7))) flags += 2 ** bit;
      const limits = [...data.subarray(at + 6, at + 12)];
      while (limits.length && !limits.at(-1)) limits.pop();
      codecs.push([`hvc1.${["", "A", "B", "C"][head >> 6]}${head & 31}`, flags.toString(16).toUpperCase(), `${head & 32 ? "H" : "L"}${data[at + 12]}`, ...limits.map((n) => n.toString(16).toUpperCase())].join("."));
    }
    if (find(data, "mp4a")) codecs.push("mp4a.40.2");
    return `video/mp4; codecs="${codecs.join(",")}"`;
  }
  const edge = () => (video.buffered.length ? video.buffered.end(video.buffered.length - 1) : 0);
  const oldest = () => (video.buffered.length ? video.buffered.start(0) : 0);
  // A little behind, so that a slow moment on the network does not stop it.
  const DELAY = 3;
  let delay = DELAY;
  let following = false; // stays at the live moment, until one pauses or goes back
  const behind = () => edge() - video.currentTime;
  const goLive = () => {
    video.currentTime = Math.max(oldest(), edge() - delay);
    following = true;
    start();
  };
  // Whoever follows the live gets back to it after a hiccup: a little faster when
  // it is close, with a jump when it is far.
  function keepUp() {
    if (!playing?.live) return;
    const late = behind() - delay;
    if (following && !feed?.ended && !video.paused && late > 10) goLive();
    video.playbackRate = following && !feed?.ended && late > 1 ? 1.1 : 1;
  }
  setInterval(keepUp, 500);

  async function watch(name, convert) {
    const me = (feed = { stop: new AbortController(), convert });
    const current = () => feed === me;
    note(convert ? "Converting the picture for this browser..." : "Loading the live...");
    try {
      const response = await fetch(`/live/${encodeURIComponent(name)}${convert ? "?h264" : ""}`, { signal: me.stop.signal });
      if (!response.ok) throw new Error("The live has ended.");
      const reader = response.body.getReader();
      let first = new Uint8Array();
      // The start, up to the first picture, says which format it is.
      while (!find(first, "moof")) {
        const { done, value } = await reader.read();
        if (done) throw new Error("The live has ended.");
        const more = new Uint8Array(first.length + value.length);
        more.set(first);
        more.set(value, first.length);
        first = more;
      }
      const type = format(first);
      const Source = window.ManagedMediaSource || window.MediaSource;
      if (!Source?.isTypeSupported(type)) {
        if (convert) throw new Error("This browser cannot play the live. Use Chrome or Safari.");
        me.stop.abort();
        if (current()) watch(name, true);
        return;
      }
      const source = new Source();
      video.disableRemotePlayback = true; // Safari asks for this
      const opened = new Promise((resolve) => source.addEventListener("sourceopen", resolve, { once: true }));
      me.address = URL.createObjectURL(source);
      video.src = me.address;
      await opened;
      const buffer = source.addSourceBuffer(type);
      const ready = () => (buffer.updating ? new Promise((resolve) => buffer.addEventListener("updateend", resolve, { once: true })) : null);
      const tidy = async (keep) => {
        const until = video.currentTime - keep;
        if (until > oldest() + 1) {
          buffer.remove(0, until);
          await ready();
        }
      };
      let data = first;
      let shown = false;
      for (;;) {
        for (let keep = KEEP_SECONDS; ; keep /= 2) {
          try {
            buffer.appendBuffer(data);
            break;
          } catch (error) {
            // The browser's memory for this is full. Forget the oldest part.
            if (error.name !== "QuotaExceededError") throw error;
            if (keep < 5) goLive();
            await tidy(Math.max(keep, 2));
            await new Promise((resolve) => setTimeout(resolve, 200));
            if (!current()) return;
          }
        }
        await ready();
        if (!current()) return;
        if (!shown && edge() > oldest() + 1) {
          shown = true;
          note("");
          goLive();
        }
        if (edge() - oldest() > KEEP_SECONDS + 20) await tidy(KEEP_SECONDS);
        const { done, value } = await reader.read();
        if (!current()) return;
        if (done) break;
        data = value;
      }
      source.endOfStream();
      me.ended = true;
      note("The live has ended. The recording appears in the list in a moment.");
    } catch (error) {
      if (current()) note(error.message);
    }
  }
  function unload() {
    feed?.stop.abort();
    if (feed?.address) URL.revokeObjectURL(feed.address);
    feed = null;
    video.removeAttribute("src");
    video.load();
  }
  video.onerror = () => {
    if (!video.getAttribute("src")) return;
    if (feed && !feed.convert) {
      const { name } = playing;
      unload();
      watch(name, true);
    } else note("This browser cannot play the video. Download it, and open it with VLC.");
  };
  // After a stop of the network, do not stay behind for good.
  video.onwaiting = () => {
    if (!feed || feed.ended) return;
    if (video.currentTime < oldest()) goLive();
    // The data comes in bursts. Keep more in hand, so that it does not stop again.
    else if (following && video.currentTime > oldest() + 2) delay = Math.min(delay + 1.5, 9);
  };

  // Controls

  const range = () => (playing?.live ? [oldest(), edge()] : [0, video.duration || 0]);
  function seek(time) {
    const [from, to] = range();
    if (playing.live) {
      if (to - time < delay + 1) return goLive();
      following = false;
    }
    video.currentTime = Math.min(Math.max(time, from), Math.max(to - (playing.live ? 0.5 : 0), from));
  }
  const toggle = () => (video.paused ? start() : video.pause());
  let dragging = false;
  function showState() {
    if (!playing) return;
    const [from, to] = range();
    if (!dragging) {
      get("seek").min = from;
      get("seek").max = to || 1;
      get("seek").value = following ? to : video.currentTime;
    }
    draw("toggle", video.paused ? "play" : "pause");
    get("toggle").ariaLabel = video.paused ? "Play" : "Pause";
    draw("mute", video.muted || !video.volume ? "muted" : "mute");
    get("mute").ariaLabel = video.muted ? "Sound on" : "Mute";
    get("volume").value = video.muted ? 0 : video.volume;
    const late = playing.live && !following;
    get("go-live").className = late ? "" : "now";
    get("go-live").title = late ? "Go to the live moment" : "This is the live moment";
    const back = Math.round(behind());
    get("clock").textContent = playing.live ? (late && back > 0 ? `${back} s behind` : "") : `${clock(video.currentTime)} / ${clock(video.duration || 0)}`;
    get("seek").setAttribute("aria-valuetext", playing.live ? `${Math.max(back, 0)} seconds behind` : clock(video.currentTime));
    const size = video.videoWidth ? `${video.videoWidth}×${video.videoHeight}` : "";
    const kind = playing.live ? (feed?.convert ? "Live, converted for this browser" : "Live") : "Recording";
    get("player-info").textContent = [kind, size].filter(Boolean).join(" · ");
    showView();
  }
  for (const event of ["timeupdate", "play", "pause", "volumechange", "loadedmetadata", "progress", "resize", "seeked"]) video.addEventListener(event, showState);
  video.addEventListener("play", () => get("player-note").textContent.startsWith("Press") && note(""));
  video.addEventListener("pause", () => {
    following = false;
    showState();
  });
  get("toggle").onclick = toggle;
  get("rewind").onclick = () => seek(video.currentTime - 10);
  get("forward").onclick = () => seek(video.currentTime + 10);
  get("go-live").onclick = goLive;
  get("seek").oninput = () => {
    dragging = true;
    seek(Number(get("seek").value));
  };
  get("seek").onchange = () => (dragging = false);
  get("mute").onclick = () => (video.muted = !video.muted);
  get("volume").oninput = () => {
    video.volume = get("volume").value;
    video.muted = !video.volume;
    localStorage.setItem("volume", video.volume);
  };
  video.volume = Number(localStorage.getItem("volume") ?? 1);
  get("speed").onchange = () => (video.playbackRate = Number(get("speed").value));
  get("pip").hidden = !document.pictureInPictureEnabled;
  get("pip").onclick = async () => {
    try {
      if (document.pictureInPictureElement) await document.exitPictureInPicture();
      else await video.requestPictureInPicture();
    } catch {
      note("The floating window is not available yet.");
      setTimeout(() => note(""), 2500);
    }
  };
  get("full").onclick = () => (document.fullscreenElement ? document.exitFullscreen() : theater.requestFullscreen?.());
  let idle;
  function wake() {
    theater.classList.remove("idle");
    clearTimeout(idle);
    idle = setTimeout(() => {
      const busy = video.paused || picking || !get("menu").hidden || !get("clip").hidden;
      if (!busy) theater.classList.add("idle");
    }, 3000);
  }
  for (const event of ["pointermove", "pointerdown", "focusin", "keydown"]) theater.addEventListener(event, wake);
  video.addEventListener("pause", wake);
  video.addEventListener("play", wake);
  const showMenu = (on) => {
    get("menu").hidden = !on;
    get("tools").ariaExpanded = String(on);
  };
  get("tools").onclick = () => showMenu(get("menu").hidden);
  theater.addEventListener("pointerdown", (event) => event.target.closest("#menu, #tools") || showMenu(false));
  const showWide = (on) => {
    dialog.classList.toggle("wide", on);
    get("wide").ariaPressed = String(on);
    localStorage.setItem("wide", on ? "1" : "");
  };
  get("wide").onclick = () => showWide(!dialog.classList.contains("wide"));
  showWide(Boolean(localStorage.getItem("wide")));
  // The sides of a wide window show the picture's own colours, not black.
  const glow = get("glow").getContext("2d");
  setInterval(() => playing && video.videoWidth && !document.hidden && glow.drawImage(video, 0, 0, 32, 32), 500);
  get("close-player").onclick = () => dialog.close();
  dialog.onclose = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    if (document.pictureInPictureElement) document.exitPictureInPicture();
    playing = null;
    unload();
  };

  // Zoom. The video is scaled and moved inside the stage; x and y are pixels.

  const MOST = 12;
  let view = { scale: 1, x: 0, y: 0, turn: 0 };
  let picking = false;
  function resetView(turnToo) {
    view = { scale: 1, x: 0, y: 0, turn: turnToo ? 0 : view.turn };
    pick(false);
    showView();
  }
  // Where the picture itself is in the stage at 100%, without the black bars.
  function picture() {
    const [width, height] = [stage.clientWidth, stage.clientHeight];
    const sideways = view.turn % 180 !== 0;
    const [w, h] = sideways ? [video.videoHeight, video.videoWidth] : [video.videoWidth, video.videoHeight];
    const fit = Math.min(width / (w || 1), height / (h || 1));
    return { left: (width - w * fit) / 2, top: (height - h * fit) / 2, width: w * fit, height: h * fit };
  }
  function showView() {
    // The window has the shape of the picture.
    if (video.videoWidth) {
      const ratio = video.videoWidth / video.videoHeight;
      dialog.style.setProperty("--ratio", view.turn % 180 ? 1 / ratio : ratio);
    }
    const [width, height] = [stage.clientWidth, stage.clientHeight];
    view.x = Math.min(0, Math.max(view.x, width * (1 - view.scale)));
    view.y = Math.min(0, Math.max(view.y, height * (1 - view.scale)));
    const turned = view.turn % 180 !== 0;
    // A turned video has to fit the other way round.
    video.style.width = `${turned ? height : width}px`;
    video.style.height = `${turned ? width : height}px`;
    video.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale}) translate(${width / 2}px, ${height / 2}px) rotate(${view.turn}deg) translate(-50%, -50%)`;
    const zoomed = view.scale > 1.001;
    stage.classList.toggle("zoomed", zoomed);
    get("zoom-level").textContent = `${Math.round(view.scale * 100)}%`;
    get("zoom-out").disabled = get("zoom-level").disabled = !zoomed;
    get("zoom-in").disabled = view.scale >= MOST;
    // The small map shows which part of the picture one sees.
    const box = picture();
    get("map").hidden = !zoomed || !box.width;
    if (zoomed && box.width) {
      const small = Math.min(110 / box.width, 110 / box.height);
      get("map").style.cssText = `width:${box.width * small}px;height:${box.height * small}px`;
      const part = visible(box);
      $("i", get("map")).style.cssText = `left:${part.left * 100}%;top:${part.top * 100}%;width:${part.width * 100}%;height:${part.height * 100}%`;
    }
  }
  // The visible part of the picture, as shares of its width and height.
  function visible(box = picture()) {
    const side = (from, size, move, room) => {
      const start = Math.max(0, (-move / view.scale - from) / size);
      const end = Math.min(1, ((room - move) / view.scale - from) / size);
      return [start, Math.max(end - start, 0)];
    };
    const [left, width] = side(box.left, box.width, view.x, stage.clientWidth);
    const [top, height] = side(box.top, box.height, view.y, stage.clientHeight);
    return { left, top, width, height };
  }
  // Zooms and keeps the point under the pointer where it is.
  function zoom(factor, x = stage.clientWidth / 2, y = stage.clientHeight / 2) {
    const scale = Math.min(MOST, Math.max(1, view.scale * factor));
    view.x = x - ((x - view.x) * scale) / view.scale;
    view.y = y - ((y - view.y) * scale) / view.scale;
    view.scale = scale;
    showView();
  }
  function pick(on) {
    picking = on;
    get("zoom-area").ariaPressed = String(on);
    stage.classList.toggle("picking", on);
    get("area").hidden = true;
  }
  const point = (event) => {
    const box = stage.getBoundingClientRect();
    return [event.clientX - box.left, event.clientY - box.top];
  };
  stage.addEventListener("wheel", (event) => {
    event.preventDefault();
    zoom(Math.exp(-Math.max(-60, Math.min(60, event.deltaY)) * (event.ctrlKey ? 0.02 : 0.005)), ...point(event));
  }, { passive: false });

  const fingers = new Map();
  let from = null; // where a press began
  let moved = false;
  stage.onpointerdown = (event) => {
    if (event.button) return;
    // As on a phone: the first touch only brings the controls back.
    const asleep = event.pointerType === "touch" && theater.classList.contains("idle");
    stage.setPointerCapture(event.pointerId);
    fingers.set(event.pointerId, point(event));
    from = point(event);
    moved = fingers.size > 1 || asleep;
  };
  stage.onpointermove = (event) => {
    if (!fingers.has(event.pointerId)) return;
    const [x, y] = point(event);
    const [oldX, oldY] = fingers.get(event.pointerId);
    if (Math.hypot(x - from[0], y - from[1]) > 5) moved = true;
    if (fingers.size === 2) {
      const [a, b] = [...fingers.entries()].find(([id]) => id !== event.pointerId)[1];
      fingers.set(event.pointerId, [x, y]);
      zoom(Math.hypot(x - a, y - b) / (Math.hypot(oldX - a, oldY - b) || 1), (x + a) / 2, (y + b) / 2);
      return;
    }
    if (picking) {
      const box = [Math.min(x, from[0]), Math.min(y, from[1]), Math.abs(x - from[0]), Math.abs(y - from[1])];
      get("area").style.cssText = ["left", "top", "width", "height"].map((side, i) => `${side}:${box[i]}px`).join(";");
      get("area").hidden = false;
      return;
    }
    fingers.set(event.pointerId, [x, y]);
    if (moved) {
      view.x += x - oldX;
      view.y += y - oldY;
      showView();
    }
  };
  stage.onpointerup = (event) => {
    if (!fingers.delete(event.pointerId)) return;
    const [x, y] = point(event);
    if (picking) {
      const [width, height] = [Math.abs(x - from[0]), Math.abs(y - from[1])];
      if (width > 10 && height > 10) {
        const [midX, midY] = [(x + from[0]) / 2, (y + from[1]) / 2];
        const scale = Math.min(MOST, view.scale * Math.min(stage.clientWidth / width, stage.clientHeight / height));
        view.x = stage.clientWidth / 2 - ((midX - view.x) * scale) / view.scale;
        view.y = stage.clientHeight / 2 - ((midY - view.y) * scale) / view.scale;
        view.scale = scale;
        showView();
      }
      pick(false);
    } else if (!moved && !fingers.size) {
      // One click plays or pauses; a double click zooms instead.
      if (event.timeStamp - (stage.lastClick || -1e9) < 300) {
        clearTimeout(stage.click);
        stage.lastClick = 0;
        if (view.scale > 1.001) resetView();
        else zoom(2.5, x, y);
      } else {
        stage.lastClick = event.timeStamp;
        stage.click = setTimeout(toggle, 300);
      }
    }
  };
  stage.onpointercancel = (event) => fingers.delete(event.pointerId);
  new ResizeObserver(() => playing && showView()).observe(stage);
  get("zoom-in").onclick = () => zoom(1.5);
  get("zoom-out").onclick = () => zoom(1 / 1.5);
  get("zoom-level").onclick = () => resetView();
  get("zoom-area").onclick = () => pick(!picking);
  get("rotate").onclick = () => {
    view = { scale: 1, x: 0, y: 0, turn: (view.turn + 90) % 360 };
    showView();
  };

  // Saves what one sees, in the full quality of the video.
  get("photo").onclick = () => {
    showMenu(false);
    if (!video.videoWidth) return;
    const turned = view.turn % 180 !== 0;
    const whole = document.createElement("canvas");
    [whole.width, whole.height] = turned ? [video.videoHeight, video.videoWidth] : [video.videoWidth, video.videoHeight];
    const pen = whole.getContext("2d");
    pen.translate(whole.width / 2, whole.height / 2);
    pen.rotate((view.turn * Math.PI) / 180);
    pen.drawImage(video, -video.videoWidth / 2, -video.videoHeight / 2);
    const part = visible();
    const cut = document.createElement("canvas");
    cut.width = Math.max(1, Math.round(part.width * whole.width));
    cut.height = Math.max(1, Math.round(part.height * whole.height));
    cut.getContext("2d").drawImage(whole, -Math.round(part.left * whole.width), -Math.round(part.top * whole.height));
    const at = playing.live ? new Date().toTimeString().slice(0, 8) : clock(video.currentTime);
    const name = `${playing.name.replace(/\.mp[34]$/, "")} ${at.replaceAll(":", "-")}.png`;
    cut.toBlob((blob) => {
      const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: name });
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
    });
  };

  const KEYS = {
    " ": toggle,
    k: toggle,
    ArrowLeft: () => get("rewind").click(),
    ArrowRight: () => get("forward").click(),
    j: () => get("rewind").click(),
    l: () => get("forward").click(),
    t: () => get("wide").click(),
    o: () => get("tools").click(),
    m: () => get("mute").click(),
    f: () => get("full").click(),
    p: () => get("pip").click(),
    "+": () => zoom(1.5),
    "=": () => zoom(1.5),
    "-": () => zoom(1 / 1.5),
    0: () => resetView(),
    z: () => pick(!picking),
    r: () => get("rotate").click(),
    s: () => get("photo").click(),
    // One picture at a time
    ",": () => video.paused && seek(video.currentTime - 1 / 30),
    ".": () => video.paused && seek(video.currentTime + 1 / 30),
  };
  dialog.onkeydown = (event) => {
    const action = KEYS[event.key];
    if (!action || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.target.matches("input, select") || (event.key === " " && event.target.matches("button"))) return;
    event.preventDefault();
    action();
  };

  // Clips

  const seconds = (text) => text.trim().split(":").reduce((sum, part) => sum * 60 + (part.trim() === "" ? NaN : Number(part)), 0);
  const exact = (time) => `${clock(time)}.${Math.floor((time % 1) * 10)}`;
  get("cut").onclick = () => {
    showMenu(false);
    const { currentTime, duration } = video;
    get("clip-start").value = exact(currentTime);
    get("clip-end").value = exact(Math.min(currentTime + 30, duration || currentTime + 30));
    get("clip-error").textContent = "";
    get("clip").hidden = !get("clip").hidden;
    video.pause();
  };
  get("set-start").onclick = () => (get("clip-start").value = exact(video.currentTime));
  get("set-end").onclick = () => (get("clip-end").value = exact(video.currentTime));
  get("clip").onsubmit = async (event) => {
    event.preventDefault();
    const [begin, end] = [seconds(get("clip-start").value), seconds(get("clip-end").value)];
    try {
      if (Number.isNaN(begin + end)) throw new Error("Write the times like 0:01:30.");
      await call("/api/clip", { name: playing.name, start: begin, end, sound: get("clip-sound").checked, telegram: get("clip-send").checked });
    } catch (error) {
      get("clip-error").textContent = error.message;
      return;
    }
    dialog.close();
    say("Cutting the clip. It appears under Recordings when it is ready.");
    refresh();
  };
}
