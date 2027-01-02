"use strict";
const $ = (selector, root = document) => root.querySelector(selector);

// Builds an element. Text always goes in as text, never as HTML.
function make(tag, props = {}, ...children) {
  const element = Object.assign(document.createElement(tag), props);
  element.append(...children);
  return element;
}

async function call(path, data) {
  const options = data && {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  };
  const response = await fetch(path, options);
  const body = await response.json().catch(() => ({ error: `The recorder answered with error ${response.status}.` }));
  if (!response.ok) throw new Error(body.error);
  return body;
}

function say(text) {
  $("#message").textContent = text;
  $("#message").hidden = !text;
}

async function act(path, data = {}) {
  try {
    say((await call(path, data)).message);
  } catch (error) {
    say(error.message);
    if (error.message === "Log in to Telegram first.") await openSettings(true);
    return false;
  }
  await refresh();
  return true;
}

const KINDS = {
  Recording: "live",
  "Live now": "live",
  "Waiting for live": "waiting",
  "Watching follows": "waiting",
  Starting: "waiting",
  Retrying: "problem",
  "Login needed": "problem",
  Failed: "problem",
  Converting: "busy",
  Uploading: "busy",
  Cutting: "busy",
  Off: "off",
  Stopping: "busy",
  Saved: "done",
  Finished: "done",
  Stopped: "off",
};
const size = (bytes) =>
  bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(bytes / 1e6, 0.1).toFixed(1)} MB`;
const clock = (seconds) => {
  const s = Math.max(Math.floor(seconds), 0);
  const two = (n) => String(n).padStart(2, "0");
  return `${Math.floor(s / 3600)}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}`;
};
const when = (time) =>
  new Date(time * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

// Each creator keeps one hue, never a red one. Golden steps keep neighbours apart.
const hues = JSON.parse(localStorage.getItem("hues") || "{}");
function hue(name) {
  if (!(name in hues)) {
    hues[name] = Object.keys(hues).length;
    localStorage.setItem("hues", JSON.stringify(hues));
  }
  return 60 + ((140 + hues[name] * 167) % 270);
}
function tint(element, name) {
  element.style.setProperty("--hue", hue(name));
  return element;
}

// A picture, or the first letter without one.
function face(name, version) {
  const box = tint(make("span", { className: "face", ariaHidden: "true" }, name.replace("@", "")[0].toUpperCase()), name);
  if (version) {
    const image = make("img", { src: `/avatar/${encodeURIComponent(name)}?${version}`, alt: "" });
    image.onerror = () => image.remove();
    box.append(image);
  }
  return box;
}
const avatarOf = (name) => last?.creators.find((one) => one.name === name)?.avatar;
const change = (name, data) => act("/api/creator", { name, ...data });
const watchButton = (name) =>
  make("button", { textContent: "Watch", ariaLabel: `Watch ${name} live`, onclick: () => playLive(name) });
const ago = (time) => {
  const hours = (Date.now() / 1000 - time) / 3600;
  if (hours < 1) return "under an hour ago";
  if (hours < 24) return `${Math.floor(hours)} h ago`;
  return new Date(time * 1000).toLocaleDateString([], { dateStyle: "medium" });
};

// "tonight, 20:30 to 21:00" on this computer's clock.
function expectedTime({ start, end }) {
  const from = new Date(start * 1000);
  const days = Math.round((new Date(start * 1000).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 864e5);
  const day = days > 0 ? "tomorrow" : days < 0 ? "yesterday" : from.getHours() >= 18 ? "tonight" : "today";
  return `${day}, ${clockTime(start)} to ${clockTime(end)}`;
}
const expectedText = (one) => (one.late ? `Usually live by now (${clockTime(one.start)} to ${clockTime(one.end)}), but not today` : `${one.words[0].toUpperCase()}${one.words.slice(1)} ${expectedTime(one)}`);

// The timetable is a line for each creator, from 8 hours ago to 10 hours ahead.
const HOUR = 3600;
const isLive = ({ job }) => job?.active && KINDS[job.status] === "live";
function drawTimetable() {
  const rows = last.creators
    .filter((one) => isLive(one) || one.expected || one.recent.length)
    .sort((a, b) => isLive(b) - isLive(a) || (a.expected?.start ?? Infinity) - (b.expected?.start ?? Infinity));
  $("#timetable").hidden = !rows.length || Boolean(page());
  // In steps of 5 minutes, so that the lines are not redrawn at every refresh.
  const now = Math.floor(last.now / 300) * 300;
  const from = now - 8 * HOUR;
  const at = (time) => Math.min(Math.max((time - from) / (18 * HOUR), 0), 1) * 100;
  const first = new Date(from * 1000);
  first.setHours(first.getHours() + 1, 0, 0, 0);
  const marks = [];
  for (let time = first / 1000; time < from + 18 * HOUR; time += HOUR) {
    const hour = new Date(time * 1000).getHours();
    if (hour % 3 === 0) marks.push([at(time), `${hour}:00`]);
  }
  draw("#hour-marks", marks, ([left, text]) => Object.assign(make("span", { textContent: text }), { style: `left: ${left}%` }));
  const live = rows.filter(isLive).length;
  const coming = rows.find((one) => one.expected && !one.expected.late && !isLive(one));
  $("#next").textContent = [
    live ? `${live} live now.` : "",
    coming ? `Next is probably ${coming.name}, ${expectedTime(coming.expected)}.` : "",
  ].filter(Boolean).join(" ");
  const items = rows.map((one) => ({ name: one.name, live: isLive(one), recent: one.recent, expected: one.expected, now, shown: at(now) }));
  draw("#lines", items, (item) => timetableRow(item, at));
}
function timetableRow({ name, live, recent, expected, now, shown }, at) {
  const record = expected?.of >= 3 ? `. Right ${expected.right} of the last ${expected.of} times` : "";
  const text = live ? "Live now" : expected ? `${expectedText(expected)}${record}` : `Was live until ${clockTime(recent.at(-1)[1])}`;
  const track = make("div", { className: "track", ariaHidden: "true" });
  const bar = (kind, start, end) => track.append(Object.assign(make("i", { className: kind }), { style: `left: ${at(start)}%; width: ${at(end) - at(start)}%` }));
  recent.forEach(([start, end], index) => bar("was", start, live && index === recent.length - 1 ? now : end));
  if (expected && !live) bar("expected", expected.start, expected.end);
  track.append(Object.assign(make("b", {}), { style: `left: ${shown}%` }));
  if (live) track.append(Object.assign(make("em", {}), { style: `left: ${shown}%` }));
  return tint(make("li", {},
    make("div", {}, make("a", { href: `#${name}`, textContent: name }), make("p", { textContent: text })),
    track), name);
}

// "1080x1920, origin, H.265, 2 Mbit/s" says little to most people.
function plain(detail) {
  const size = /^(\d+)x(\d+),/.exec(detail || "");
  if (!size) return detail;
  const lines = Math.min(size[1], size[2]);
  return lines >= 1080 ? "Full HD" : lines >= 720 ? "HD" : "Standard quality";
}

function creatorCard(creator) {
  const { name, job } = creator;
  const running = job?.active;
  const status = running || job?.status === "Failed" ? job.status : creator.on ? "Starting" : "Off";
  const kept = !running && creator.last ? `Last live: ${ago(creator.last[1])}` : "";
  const extra = [creator.mode === "alert" ? "alert only" : "", creator.telegram && creator.mode !== "alert" ? "then Telegram" : ""].filter(Boolean);
  const offline = creator.expected && status === "Waiting for live" ? expectedText(creator.expected) : job?.detail;
  const detail = (status === "Off" ? kept : plain(offline)) || "";
  const card = make("article", { className: `job ${KINDS[status] || "busy"}` },
    screen(face(name, creator.avatar), [status, ...extra].join(", ")),
    make("h3", { title: name }, make("a", { href: `#${name}`, textContent: name })),
    make("p", { className: "detail", textContent: detail, title: detail }));
  const buttons = make("div", { className: "buttons" });
  if (creator.live) buttons.append(watchButton(name));
  if (status === "Login needed") buttons.append(make("button", { textContent: "Add login", onclick: () => openSettings(false, "sessionid_ss") }));
  buttons.append(make("button", {
    className: "switch",
    role: "switch",
    ariaChecked: String(creator.on),
    ariaLabel: `Watch for ${name}`,
    title: creator.on ? "Turn off" : "Turn on",
    onclick: () => change(name, { on: !creator.on }),
  }));
  card.append(make("div", { className: "bottom" }, buttons));
  if (creator.live) {
    const box = $(".screen", card);
    box.dataset.name = name;
    box.append(make("button", { className: "open", ariaLabel: `Watch ${name} live with sound`, title: "Watch with sound", onclick: () => playLive(name) }));
  }
  return tint(card, name);
}

// Shaped like the phone screen that a live is shown on.
const screen = (picture, status) =>
  make("div", { className: "screen" }, picture, make("time", {}), make("p", { className: "status", textContent: status }));

// Everything else that runs: room links, all I follow, uploads, clips, repairs.
function jobCard(job) {
  const card = make("article", { className: `job ${KINDS[job.status] || "busy"}` },
    screen(make("span", { className: "face", ariaHidden: "true", textContent: job.name.replace("@", "")[0].toUpperCase() }), job.status + (job.telegram && job.active ? ", then Telegram" : "")),
    make("h3", { textContent: job.name, title: job.name }),
    make("p", { className: "detail", textContent: job.detail, title: job.detail }));
  const buttons = make("div", { className: "buttons" });
  for (const name of job.watch) {
    const button = watchButton(name);
    if (job.watch.length > 1) button.textContent = `Watch ${name}`;
    buttons.append(button);
  }
  if (job.stoppable) {
    buttons.append(make("button", {
      textContent: "Stop",
      ariaLabel: `Stop ${job.name}`,
      onclick: () => act("/api/stop", { id: job.id }),
    }));
  }
  card.append(make("div", { className: "bottom" }, buttons));
  return tint(card, job.owner || job.name);
}

function sending(video) {
  if (video.uploading) return `Sending to Telegram ${video.uploading}`;
  if (video.queue && video.error) return `Not sent yet. Next try ${clockTime(video.queue)}. ${video.error}`;
  if (video.queue) return "Waiting to be sent to Telegram";
  if (video.error) return `Not sent to Telegram. ${video.error}`;
  return video.sent ? "On Telegram" : "";
}
const clockTime = (time) => new Date(time * 1000).toLocaleTimeString([], { timeStyle: "short" });

function videoCard(video) {
  const path = encodeURIComponent(video.name);
  const sound = video.name.endsWith(".mp3");
  const thumb = make("button", { className: `thumb${sound ? " sound" : ""}`, ariaLabel: `Play ${video.name}`, onclick: () => play(video) });
  if (!sound) {
    const image = make("img", { src: `/thumb/${path}?${video.time}`, alt: "", loading: "lazy" });
    image.onerror = () => image.remove();
    thumb.append(image);
  }
  if (video.duration) thumb.append(make("span", { className: "length", textContent: clock(video.duration) }));
  const star = make("button", {
    className: "star",
    ariaPressed: String(Boolean(video.favourite)),
    ariaLabel: `Favourite ${video.name}`,
    title: video.favourite ? "Remove from favourites" : "Keep as favourite",
    textContent: video.favourite ? "★" : "☆",
    onclick: () => act("/api/favourite", { name: video.name, on: !video.favourite }),
  });
  const note = sending(video);
  const actions = make("div", { className: "actions" }, make("a", { textContent: "Download", href: `/video/${path}`, download: video.name }));
  if (!video.uploading && !(video.queue && !video.error)) {
    actions.append(make("button", {
      textContent: video.queue ? "Try now" : video.sent ? "Send again" : "Send to Telegram",
      ariaLabel: `Send ${video.name} to Telegram`,
      onclick: () => act("/api/upload", { name: video.name }),
    }));
  }
  actions.append(make("button", {
    textContent: "Delete",
    ariaLabel: `Delete ${video.name}`,
    onclick: () => confirm(`Delete ${video.name}? This cannot be undone.`) && act("/api/delete", { name: video.name }),
  }));
  return tint(make("article", { className: "video" },
    thumb,
    star,
    // Files from the computer have no creator in the list.
    make("h3", { title: video.name }, make(last.creators.some((one) => one.name === video.creator) ? "a" : "span", { href: `#${video.creator}`, textContent: video.name.replace(/\.mp4$/, "") })),
    make("p", { textContent: [video.height ? `${video.width}×${video.height}` : "", size(video.size), when(video.time)].filter(Boolean).join(" · ") }),
    make("p", { className: `sending${video.error ? " problem" : ""}`, textContent: note, title: note, hidden: !note }),
    actions), video.creator);
}

// Redraws only on change, so a refresh never steals focus from a button.
const drawn = {};
function draw(selector, items, card) {
  const text = JSON.stringify(items);
  if (drawn[selector] === text) return;
  drawn[selector] = text;
  $(selector).replaceChildren(...items.map(card));
}

let botName = "";
let telegram = ""; // the connected account
let lastLog = 0;
function addLog(lines) {
  const log = $("#log");
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  // A restarted server counts from 1 again.
  if (lines.length && lines.at(-1)[0] < lastLog) lastLog = 0;
  for (const [id, time, name, text] of lines) {
    if (id <= lastLog) continue;
    lastLog = id;
    log.append(make("p", {}, make("time", { textContent: time }), make("b", { textContent: name }), ` ${text}`));
  }
  while (log.childElementCount > 400) log.firstChild.remove();
  if (atEnd) log.scrollTop = log.scrollHeight;
}

// What the lists show, from the newest state and the chosen filter.
let last = null;
const RANK = { live: 0, problem: 1, busy: 1, waiting: 1, done: 1, off: 2 };
function all() {
  const creators = last.creators.map((creator) => ({ ...creator, live: last.recording.includes(creator.name) }));
  const rank = ({ on, job }) => (job?.active ? RANK[KINDS[job.status]] ?? 1 : on ? 1 : 2);
  const known = last.creators.map(({ name }) => name);
  const jobs = last.jobs
    .filter((job) => !(job.name.startsWith("Upload ") && job.active))
    .map((job) => ({
      ...job,
      watch: job.stoppable ? last.recording.filter((name) => (job.creator ? job.creator === name : job.name === "People I follow" && !known.includes(name))) : [],
      owner: job.creator || last.videos.find(({ name }) => job.name.includes(name.replace(/\.mp4$/, "")))?.creator,
    }));
  return [...creators.sort((a, b) => rank(a) - rank(b)), ...jobs];
}
function shownVideos() {
  const words = $("#search").value.toLowerCase().split(/\s+/).filter(Boolean);
  const order = {
    new: (a, b) => b.time - a.time,
    old: (a, b) => a.time - b.time,
    size: (a, b) => b.size - a.size,
    long: (a, b) => (b.duration || 0) - (a.duration || 0),
    creator: (a, b) => a.creator.localeCompare(b.creator) || b.time - a.time,
  }[$("#sort").value];
  const uploading = Object.fromEntries(last.jobs.filter((job) => job.active && job.name.startsWith("Upload ")).map((job) => [job.name.slice(7), job.detail || "…"]));
  return last.videos
    .filter((video) => !page() || video.creator === page())
    .filter((video) => !$("#only-favourites").checked || video.favourite)
    .filter((video) => {
      const text = `${video.name} ${video.creator} ${when(video.time)}`.toLowerCase();
      return words.every((word) => text.includes(word));
    })
    .sort(order)
    .map((video) => ({ ...video, uploading: uploading[video.name] }));
}
function drawLists() {
  drawTimetable();
  draw("#jobs", all(), (item) => ("job" in item ? creatorCard(item) : jobCard(item)));
  const videos = shownVideos();
  draw("#videos", videos, videoCard);
  const filtered = $("#search").value || $("#only-favourites").checked;
  $("#no-videos").textContent = filtered ? "No video fits this search." : "Finished videos appear here.";
  $("#filter").hidden = !last.videos.length;
  drawCreator();
  window.showScreens?.();
}
for (const id of ["#search", "#sort", "#only-favourites"]) $(id).oninput = () => last && drawLists();

// The page of one creator, at #@name

const page = () => {
  const name = decodeURIComponent(location.hash.slice(1));
  return name.startsWith("@") ? name : "";
};
let lives = [];
let livesOf = "";
async function loadLives() {
  const name = page();
  const found = await call(`/api/lives/${encodeURIComponent(name)}`).catch(() => []);
  if (name === page()) [lives, livesOf] = [found, name];
}
async function showPage() {
  const name = page();
  for (const id of ["#start", "#watching", "#activity"]) $(id).hidden = Boolean(name);
  $("#creator").hidden = !name;
  $("#search").value = "";
  $("#only-favourites").checked = false;
  lives = [];
  livesOf = "";
  if (last) drawLists();
  scrollTo(0, 0);
  if (name) {
    await loadLives();
    if (last) drawLists();
  }
}
window.onhashchange = showPage;

// How many lives were on in each hour of the day, on this computer's clock.
function byHour() {
  const hours = Array(24).fill(0);
  for (const [start, end] of lives) {
    const seen = new Set();
    for (let time = start; time < end; time += 1800) seen.add(new Date(time * 1000).getHours());
    seen.add(new Date(end * 1000).getHours());
    for (const hour of seen) hours[hour] += 1;
  }
  return hours;
}
const span = (from, length) => `${from}:00 to ${(from + length) % 24}:00`;
// The three hours in which most lives start, if that is a habit at all.
function habit() {
  if (livesOf !== page()) return "";
  if (lives.length < 3) return `${lives.length ? "Only " : ""}${lives.length || "No"} ${lives.length === 1 ? "live" : "lives"} seen so far. The usual time shows after 3.`;
  const starts = Array(24).fill(0);
  for (const [start] of lives) starts[new Date(start * 1000).getHours()] += 1;
  const windows = starts.map((_, from) => [0, 1, 2].reduce((sum, add) => sum + starts[(from + add) % 24], 0));
  const most = Math.max(...windows);
  if (most < lives.length * 0.5) return `${lives.length} lives seen, at no regular time.`;
  return `Mostly starts from ${span(windows.indexOf(most), 3)} (${most} of ${lives.length} lives).`;
}
function drawCreator() {
  const name = page();
  if (!name) return;
  const creator = last.creators.find((one) => one.name === name);
  const videos = last.videos.filter((video) => video.creator === name);
  const job = creator?.job;
  $("#creator-name").textContent = name;
  $("#creator-status").textContent = !creator ? "Not in your list" : job?.active ? job.status : creator.on ? "Starting" : "Off";
  tint($("#creator"), name);
  draw("#creator-face", [[name, creator?.avatar]], ([who, version]) => face(who, version));
  const controls = { saved: Boolean(creator), on: creator?.on, mode: creator?.mode, telegram: creator?.telegram, name, live: last.recording.includes(name) };
  draw("#creator-controls", [controls], creatorControls);
  const seconds = videos.reduce((sum, video) => sum + (video.duration || 0), 0);
  const bytes = videos.reduce((sum, video) => sum + video.size, 0);
  const newest = Math.max(creator?.last?.[1] || 0, lives.at(-1)?.[1] || 0);
  const numbers = [["Videos", String(videos.length)], ["Recorded", seconds < 3600 ? `${Math.round(seconds / 60)} min` : `${(seconds / 3600).toFixed(1)} hours`], ["Size", size(bytes)], ["Last live", newest ? when(newest) : "Not seen yet"]];
  draw("#creator-numbers", numbers, ([term, value]) => make("div", {}, make("dt", { textContent: term }), make("dd", { textContent: value })));
  const hours = byHour();
  const next = creator?.expected;
  const record = next?.of >= 3 ? ` This was right ${next.right} of the last ${next.of} times.` : "";
  $("#hours-text").textContent = [next && `${expectedText(next)}.${record}`, habit()].filter(Boolean).join(" ");
  $("#hours").hidden = $("#hours-axis").hidden = !lives.length;
  $("#hours").ariaLabel = `Lives by hour: ${hours.map((n, hour) => (n ? `${hour}:00, ${n}` : "")).filter(Boolean).join("; ")}`;
  const most = Math.max(...hours, 1);
  draw("#hours", hours.map((n, hour) => [n, hour, most]), ([n, hour]) => {
    const bar = make("div", {}, make("i"));
    bar.dataset.tip = `${span(hour, 1)}: ${n} ${n === 1 ? "live" : "lives"}`;
    bar.firstChild.style.height = `${(n / most) * 100}%`;
    return bar;
  });
}
function creatorControls({ saved, on, mode, telegram: send, name, live }) {
  const box = make("div", { className: "choices" });
  if (live) box.append(Object.assign(watchButton(name), { textContent: "Watch live", className: "primary" }));
  if (!saved) {
    box.append(make("button", { textContent: "Add to my creators", className: "primary", onclick: () => change(name, { on: true }) }));
    return box;
  }
  const choice = (value, text) => make("option", { value, textContent: text, selected: value === mode });
  const select = make("select", { ariaLabel: "When they are live", onchange: (event) => change(name, { mode: event.target.value }) },
    choice("automatic", "Record when live"), choice("alert", "Alert only"));
  const check = make("input", { type: "checkbox", checked: send, onchange: async (event) => {
    // Without a Telegram login it stays off.
    if (!(await change(name, { telegram: event.target.checked }))) event.target.checked = send;
  } });
  box.append(
    make("button", { textContent: on ? "Stop watching" : "Start watching", onclick: () => change(name, { on: !on }) }),
    select,
    make("label", { className: "check" }, check, "Send to Telegram"),
    make("button", { textContent: "Remove", onclick: () => confirm(`Remove ${name} from your list? The videos stay.`) && change(name, { remove: true }) }));
  return box;
}

async function refresh() {
  let state;
  try {
    state = await call("/api/state");
  } catch {
    $("#summary").textContent = "No connection to the recorder";
    return;
  }
  last = state;
  drawLists();
  addLog(state.log);
  telegram = state.telegram;
  botName = state.bot;
  showAlerts(state.alerts);
  all().forEach((job, index) => {
    const since = (job.job || job).since;
    $("time", $("#jobs").children[index]).textContent = since ? clock(state.now - since) : "";
  });
  const statuses = [...state.creators.map(({ job }) => job), ...state.jobs].filter((job) => job?.active);
  const amount = (kind) => statuses.filter((job) => KINDS[job.status] === kind).length;
  $("#summary").textContent = `${amount("live")} live, ${amount("waiting")} waiting`;
  document.title = `${amount("live") ? "● " : ""}Berlin`;
  $("#free").textContent = state.free === null ? "" : `${size(state.free)} free`;
  $("#low").hidden = !state.low;
  $("#low").textContent = state.low ? `Only ${size(state.free)} left for recordings. Delete videos, or let Settings do it.` : "";
  $("#stop-all").disabled = !state.creators.some(({ on }) => on) && !state.jobs.some((job) => job.stoppable);
  $("#clear").hidden = !state.jobs.some((job) => !job.active);
}

// Start

const HINTS = {
  automatic: "Waits for the live and records every one. Separate several names with spaces.",
  manual: "Records once if they are live at this moment.",
  alert: "Tells you when they go live, without recording.",
  followers: "Uses the TikTok login in Settings.",
};
function showMode() {
  const { mode } = $("#start").elements;
  $("#hint").textContent = HINTS[mode.value];
  const chosen = [...mode].find((one) => one.checked).nextElementSibling.textContent;
  $("#chosen").textContent = chosen + ($("#start").elements.telegram.checked ? ", then Telegram" : "");
  $("#targets").disabled = mode.value === "followers";
  localStorage.setItem("send", $("#start").elements.telegram.checked ? "1" : "");
}
$("#start").elements.telegram.checked = localStorage.getItem("send") === "1";
$("#start").onchange = showMode;
showMode();
$("#start").onsubmit = async (event) => {
  event.preventDefault();
  const { mode, telegram: send } = event.target.elements;
  const data = { targets: $("#targets").value, mode: mode.value, telegram: send.checked };
  if (await act("/api/start", data)) $("#targets").value = "";
};
$("#stop-all").onclick = () => act("/api/stop-all");
$("#clear").onclick = () => act("/api/clear");

// Settings

const form = $("#settings form");
const secrets = ["sessionid_ss", "api_hash"];
function settingsError(text) {
  if (text) setTimeout(() => $("#settings-error").scrollIntoView({ block: "nearest" }));
  $("#settings-error").textContent = text;
  $("#settings-error").hidden = !text;
}
// With `login`, it opens at the next step that Telegram needs.
async function openSettings(login, field) {
  let values;
  try {
    values = await call("/api/settings");
  } catch (error) {
    say(error.message);
    return;
  }
  for (const input of form.querySelectorAll("input, select")) {
    if (secrets.includes(input.name)) {
      input.value = "";
      input.placeholder = values.saved[input.name] ? "Saved. Type to replace" : "Not set";
    } else if (input.name) input.value = values[input.name];
  }
  $("#bot-token").value = "";
  showBot();
  showHelper();
  settingsError("");
  telegramReady = Boolean(values.api_id && values.saved.api_hash);
  telegramStep(login && telegramReady ? "phone" : "");
  $("#settings").showModal();
  if (field) {
    form.elements[field].scrollIntoView({ block: "center" });
    form.elements[field].focus();
  }
  if (login) {
    $("#telegram-state").scrollIntoView({ block: "center" });
    (telegramReady ? $("#telegram-input") : form.elements.api_id).focus();
  }
}
$("#open-settings").onclick = () => openSettings(false);
// The first step is hidden until Connect is pressed: phone, code, then password.
const STEPS = {
  phone: "Phone, with + and country",
  code: "Code from Telegram",
  password: "Two-step password",
};
let step = "";
let telegramReady = false; // the API ID and hash are saved
function telegramStep(next) {
  step = next;
  $("#telegram-step").hidden = !step;
  $("#telegram-step span").textContent = STEPS[step] || "";
  $("#telegram-input").value = "";
  $("#telegram-input").type = step === "password" ? "password" : "text";
  $("#telegram-connect").textContent = step ? "Continue" : "Log in to Telegram";
  $("#telegram-connect").hidden = Boolean(telegram);
  $("#telegram-off").hidden = !telegram;
  $("#telegram-state").textContent = telegram
    ? `Connected as ${telegram}.`
    : {
        phone: "Last part: log in once with your phone number.",
        code: "Telegram sent a code to your Telegram app, not by SMS. Look for the chat named Telegram.",
        password: "Your account has a two-step password. Enter it here.",
      }[step] ||
      (telegramReady
        ? "The API ID and hash are saved, but you are not logged in yet."
        : "Get the API ID and hash at my.telegram.org, under API development tools.");
  if (step) $("#telegram-input").focus();
}
async function telegramCall(data) {
  settingsError("");
  $("#telegram-connect").disabled = true;
  try {
    const next = (await call("/api/telegram", data)).message;
    await refresh();
    telegramStep(next === "done" ? "" : next);
  } catch (error) {
    settingsError(error.message);
  }
  $("#telegram-connect").disabled = false;
}
$("#telegram-connect").onclick = async () => {
  if (step) return telegramCall({ [step]: $("#telegram-input").value });
  try {
    await call("/api/settings", formData());
    settingsError("");
    telegramReady = true;
    telegramStep("phone");
  } catch (error) {
    settingsError(error.message);
  }
};
function showHelper() {
  $("#helper-state").textContent = last?.helper
    ? "The helper runs on your Mac."
    : "The helper is not running. To install it once, open Terminal in the project folder and run: bash mac/keep-awake.sh install";
}
function showBot() {
  $("#bot-state").textContent = botName
    ? `Connected: @${botName}. It writes when a creator goes live. Send it /watch name, /alert name, /stop name, /status or /tonight.`
    : "In Telegram, open @BotFather, send /newbot and paste its token here. Then open your new bot and press Start.";
}
$("#bot-connect").onclick = async () => {
  $("#bot-connect").disabled = true;
  try {
    await call("/api/bot", { token: $("#bot-token").value });
    await refresh();
    settingsError("");
    $("#bot-token").value = "";
    showBot();
  } catch (error) {
    settingsError(error.message);
  }
  $("#bot-connect").disabled = false;
};
$("#telegram-off").onclick = () => telegramCall({ logout: true });
$("#telegram-input").onkeydown = (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  $("#telegram-connect").click();
};
$("#cancel").onclick = () => $("#settings").close();
function formData() {
  const data = {};
  for (const { name, value } of form.querySelectorAll("[name]")) {
    if (value || !secrets.includes(name)) data[name] = value;
  }
  return data;
}
form.onsubmit = async (event) => {
  event.preventDefault();
  // Save in the middle of the login means "go on", and so does a new API hash.
  if (step && $("#telegram-input").value) return $("#telegram-connect").click();
  if (!telegram && !step && form.elements.api_id.value && form.elements.api_hash.value) {
    return $("#telegram-connect").click();
  }
  let message;
  const save = $("#settings [value=save]");
  save.disabled = true;
  try {
    ({ message } = await call("/api/settings", formData()));
  } catch (error) {
    settingsError(error.message);
    return;
  } finally {
    save.disabled = false;
  }
  $("#settings").close();
  say(message || "Settings saved. They apply to recordings you start now.");
};

// Videos from this computer go to Telegram. The recorder keeps a copy.

function sendFile(file, text) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", `/api/file?name=${encodeURIComponent(file.name)}`);
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.responseType = "json";
    request.upload.onprogress = ({ loaded, total }) => {
      $("#sending").textContent = loaded < total ? `${text}: ${Math.floor((loaded / total) * 100)}%` : `${text}: preparing`;
    };
    request.onload = () => (request.status === 200 ? resolve(request.response.message) : reject(new Error(request.response?.error || `Error ${request.status}.`)));
    request.onerror = () => reject(new Error("The file could not be handed over. Check that the recorder is running."));
    request.send(file);
  });
}
$("#pick").onclick = async () => {
  if (!telegram) {
    say("Log in to Telegram first.");
    return openSettings(true);
  }
  $("#file").click();
};
$("#file").onchange = async () => {
  const files = [...$("#file").files];
  $("#file").value = "";
  $("#pick").disabled = true;
  $("#sending").hidden = false;
  say("");
  for (const file of files) {
    try {
      say(await sendFile(file, `Adding ${file.name}`));
    } catch (error) {
      say(`${file.name}: ${error.message}`);
      break;
    }
    await refresh();
  }
  $("#sending").hidden = true;
  $("#pick").disabled = false;
};
// Leaving the page now would stop it.
window.addEventListener("beforeunload", (event) => $("#pick").disabled && event.preventDefault());

// Notifications. The server wakes sw.js through the browser's push service, even
// with this page closed. Without one, the open page shows them itself.

let worker = null;
let subscription = null;
let lastAlert = null;
const wanted = () => localStorage.getItem("notify") === "1" && Notification.permission === "granted";

function showNotify() {
  $("#notify").textContent = worker && wanted() ? "Alerts on" : "Notify me";
}
function showAlerts(alerts) {
  const newest = alerts.at(-1)?.id ?? 0;
  if (lastAlert !== null && worker && wanted() && !subscription) {
    for (const alert of alerts) {
      if (alert.id > lastAlert) worker.active?.postMessage(alert);
    }
  }
  lastAlert = newest;
}
// Registers this browser with its push service and the server. Null if it can't.
async function subscribe(quiet) {
  const { key } = await call("/api/push");
  if (!key || !worker.pushManager) return null;
  const bytes = Uint8Array.from(atob(key.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
  const register = async () => {
    const old = await worker.pushManager.getSubscription();
    // The server's key is new when its data was deleted.
    if (old && String(new Uint8Array(old.options.applicationServerKey)) !== String(bytes)) await old.unsubscribe();
    return worker.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes });
  };
  // Chrome keeps trying for minutes when it cannot reach its push service.
  const tooLong = new Promise((_, reject) => setTimeout(reject, 8000));
  try {
    const made = await Promise.race([register(), tooLong]);
    await call("/api/push", { endpoint: made.endpoint, quiet });
    return made;
  } catch {
    return null;
  }
}
$("#notify").onclick = async () => {
  if (!worker) {
    say("Browsers allow notifications only on http://berlin.localhost or over HTTPS.");
    return;
  }
  if (wanted()) {
    localStorage.removeItem("notify");
    if (subscription) {
      await act("/api/push/off", { endpoint: subscription.endpoint });
      await subscription.unsubscribe();
      subscription = null;
    }
    showNotify();
    return;
  }
  if ((await Notification.requestPermission()) !== "granted") {
    say("Notifications are blocked. Allow them from the icon beside the page's address.");
    return;
  }
  localStorage.setItem("notify", "1");
  say("Turning notifications on...");
  // The server answers with a test notification.
  subscription = await subscribe(false);
  if (subscription) {
    say("Notifications are on, even when this page is closed.");
  } else {
    worker.active?.postMessage({ id: 0, name: "" });
    say("Notifications are on while this page is open. The browser's push service, needed when it is closed, did not answer.");
  }
  showNotify();
};
async function startWorker() {
  if (!("serviceWorker" in navigator && "Notification" in window)) return;
  try {
    await navigator.serviceWorker.register("/sw.js");
    worker = await navigator.serviceWorker.ready;
  } catch {
    worker = null;
  }
  showNotify();
  if (worker && wanted()) subscription = await subscribe(true).catch(() => null);
}

startWorker();
showMode();
showPage();
(async function loop() {
  await refresh();
  setTimeout(loop, document.hidden ? 5000 : 1000);
})();
