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
  "Waiting for live": "waiting",
  "Watching follows": "waiting",
  Starting: "waiting",
  Retrying: "problem",
  Failed: "problem",
  Converting: "busy",
  Uploading: "busy",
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

// Each creator keeps one hue. Steps of the golden angle keep neighbours apart.
const hues = JSON.parse(localStorage.getItem("hues") || "{}");
function hue(name) {
  if (!(name in hues)) {
    hues[name] = Object.keys(hues).length;
    localStorage.setItem("hues", JSON.stringify(hues));
  }
  return (200 + hues[name] * 137.5) % 360;
}
// Files are named creator_DAY.mp4, or creator_DAY_NUMBER.mp4 for later ones.
function creator(file) {
  const name = `@${file.replace(/_\d+\.mp4$/, "")}`;
  return name in hues ? name : name.replace(/_\d+$/, "");
}
function tint(element, name) {
  element.style.setProperty("--hue", hue(name));
  return element;
}

function jobCard(job) {
  const card = make("article", { className: `job ${KINDS[job.status] || "busy"}` },
    make("h3", { textContent: job.name, title: job.name }),
    make("p", { className: "status", textContent: job.status + (job.telegram && job.active ? ", then Telegram" : "") }),
    make("time", { textContent: "" }),
    make("p", { className: "detail", textContent: job.detail, title: job.detail }));
  if (job.stoppable) {
    card.append(make("button", {
      textContent: "Stop",
      ariaLabel: `Stop ${job.name}`,
      onclick: () => act("/api/stop", { id: job.id }),
    }));
  }
  return tint(card, job.name.startsWith("Upload ") ? creator(job.name.slice(7)) : job.name);
}

function videoCard(video) {
  const path = encodeURIComponent(video.name);
  const image = make("img", { src: `/thumb/${path}?${video.time}`, alt: "", loading: "lazy" });
  image.onerror = () => image.remove();
  return tint(make("article", { className: "video" },
    make("button", { className: "thumb", ariaLabel: `Play ${video.name}`, onclick: () => play(video.name) }, image),
    make("h3", { title: video.name }, make("span", { textContent: video.name })),
    make("p", { textContent: `${size(video.size)} · ${when(video.time)}` }),
    make("div", { className: "actions" },
      make("a", { textContent: "Download", href: `/video/${path}`, download: video.name }),
      make("button", { textContent: "Send to Telegram", ariaLabel: `Send ${video.name} to Telegram`, onclick: () => act("/api/upload", { name: video.name }) }),
      make("button", {
        textContent: "Delete",
        ariaLabel: `Delete ${video.name}`,
        onclick: () => confirm(`Delete ${video.name}? This cannot be undone.`) && act("/api/delete", { name: video.name }),
      }))), creator(video.name));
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

async function refresh() {
  let state;
  try {
    state = await call("/api/state");
  } catch {
    $("#summary").textContent = "No connection to the recorder";
    return;
  }
  draw("#jobs", state.jobs, jobCard);
  draw("#videos", state.videos, videoCard);
  addLog(state.log);
  telegram = state.telegram;
  botName = state.bot;
  showAlerts(state.alerts);
  state.jobs.forEach((job, index) => {
    $("time", $("#jobs").children[index]).textContent = job.since ? clock(state.now - job.since) : "";
  });
  const amount = (kind) => state.jobs.filter((job) => KINDS[job.status] === kind).length;
  $("#summary").textContent = `${amount("live")} recording, ${amount("waiting")} waiting`;
  document.title = `${amount("live") ? "● " : ""}tiktokinberlin`;
  $("#free").textContent = state.free === null ? "" : `${size(state.free)} free`;
  $("#stop-all").disabled = !state.jobs.some((job) => job.stoppable);
  $("#clear").disabled = !state.jobs.some((job) => !job.active);
}

// Start

const HINTS = {
  automatic: "Waits for the live and records every one. Separate several names with spaces.",
  manual: "Records once if they are live at this moment.",
  followers: "Uses the TikTok login in Settings.",
};
function showMode() {
  const { mode } = $("#start").elements;
  $("#hint").textContent = HINTS[mode.value];
  $("#targets").disabled = mode.value === "followers";
  localStorage.setItem("send", $("#start").elements.telegram.checked ? "1" : "");
}
$("#start").elements.telegram.checked = localStorage.getItem("send") === "1";
$("#start").onchange = showMode;
$("#start").onsubmit = async (event) => {
  event.preventDefault();
  const { mode, telegram: send } = event.target.elements;
  const data = { targets: $("#targets").value, mode: mode.value, telegram: send.checked };
  if (await act("/api/start", data)) $("#targets").value = "";
};
$("#stop-all").onclick = () => act("/api/stop-all");
$("#clear").onclick = () => act("/api/clear");

// Player

function play(name) {
  $("#player p").textContent = name;
  $("#player video").src = `/video/${encodeURIComponent(name)}`;
  $("#player").showModal();
  $("#player video").play().catch(() => {});
}
$("#player button").onclick = () => $("#player").close();
$("#player").onclose = () => {
  $("#player video").removeAttribute("src");
  $("#player video").load();
};

// Settings

const form = $("#settings form");
const secrets = ["sessionid_ss", "api_hash"];
function settingsError(text) {
  if (text) setTimeout(() => $("#settings-error").scrollIntoView({ block: "nearest" }));
  $("#settings-error").textContent = text;
  $("#settings-error").hidden = !text;
}
// With `login`, it opens at the next step that Telegram needs.
async function openSettings(login) {
  let values;
  try {
    values = await call("/api/settings");
  } catch (error) {
    say(error.message);
    return;
  }
  for (const input of form.querySelectorAll("input")) {
    if (secrets.includes(input.name)) {
      input.value = "";
      input.placeholder = values.saved[input.name] ? "Saved. Type to replace" : "Not set";
    } else if (input.name) input.value = values[input.name];
  }
  $("#bot-token").value = "";
  showBot();
  settingsError("");
  telegramReady = Boolean(values.api_id && values.saved.api_hash);
  telegramStep(login && telegramReady ? "phone" : "");
  $("#settings").showModal();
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
function showBot() {
  $("#bot-state").textContent = botName
    ? `Connected: @${botName}.`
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
  for (const { name, value } of form.querySelectorAll("input[name]")) {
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
  try {
    await call("/api/settings", formData());
  } catch (error) {
    settingsError(error.message);
    return;
  }
  $("#settings").close();
  say("Settings saved. They apply to recordings you start now.");
};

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
    say("Browsers allow notifications only on http://tiktokinberlin.localhost or over HTTPS.");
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
(async function loop() {
  await refresh();
  setTimeout(loop, document.hidden ? 5000 : 1000);
})();
