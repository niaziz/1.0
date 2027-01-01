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
  const body = await response.json();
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

function jobCard(job) {
  const card = make("article", { className: `job ${KINDS[job.status] || "busy"}` },
    make("i", { ariaHidden: "true", textContent: job.name.replace(/^(Upload )?@?/, "")[0] }),
    make("h3", { textContent: job.name, title: job.name }),
    make("p", { className: "status", textContent: job.status }),
    make("time", { textContent: "" }),
    make("p", { className: "detail", textContent: job.detail, title: job.detail }));
  if (job.stoppable) {
    card.append(make("button", {
      textContent: "Stop",
      ariaLabel: `Stop ${job.name}`,
      onclick: () => act("/api/stop", { id: job.id }),
    }));
  }
  return card;
}

function videoCard(video) {
  const path = encodeURIComponent(video.name);
  const image = make("img", { src: `/thumb/${path}?${video.time}`, alt: "", loading: "lazy" });
  image.onerror = () => image.remove();
  return make("article", { className: "video" },
    make("button", { className: "thumb", ariaLabel: `Play ${video.name}`, onclick: () => play(video.name) }, image),
    make("h3", { textContent: video.name, title: video.name }),
    make("p", { textContent: `${size(video.size)} · ${when(video.time)}` }),
    make("div", { className: "actions" },
      make("a", { textContent: "Download", href: `/video/${path}`, download: video.name }),
      make("button", { textContent: "Telegram", ariaLabel: `Upload ${video.name} to Telegram`, onclick: () => act("/api/upload", { name: video.name }) }),
      make("button", {
        textContent: "Delete",
        ariaLabel: `Delete ${video.name}`,
        onclick: () => confirm(`Delete ${video.name}? This cannot be undone.`) && act("/api/delete", { name: video.name }),
      })));
}

// Redraws only on change, so a refresh never steals focus from a button.
const drawn = {};
function draw(selector, items, card) {
  const text = JSON.stringify(items);
  if (drawn[selector] === text) return;
  drawn[selector] = text;
  $(selector).replaceChildren(...items.map(card));
}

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
  state.jobs.forEach((job, index) => {
    $("time", $("#jobs").children[index]).textContent = job.since ? clock(state.now - job.since) : "";
  });
  const amount = (kind) => state.jobs.filter((job) => KINDS[job.status] === kind).length;
  $("#summary").textContent = `${amount("live")} recording, ${amount("waiting")} waiting`;
  document.title = `${amount("live") ? "● " : ""}TikTok Live Recorder`;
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
}
$("#start").onchange = showMode;
$("#start").onsubmit = async (event) => {
  event.preventDefault();
  const data = { targets: $("#targets").value, mode: event.target.elements.mode.value };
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
  $("#settings-error").textContent = text;
  $("#settings-error").hidden = !text;
}
$("#open-settings").onclick = async () => {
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
    } else if (input.type === "checkbox") input.checked = values[input.name];
    else input.value = values[input.name];
  }
  settingsError("");
  $("#settings").showModal();
};
$("#cancel").onclick = () => $("#settings").close();
form.onsubmit = async (event) => {
  event.preventDefault();
  const data = {};
  for (const input of form.querySelectorAll("input")) {
    if (input.type === "checkbox") data[input.name] = input.checked;
    else if (input.value || !secrets.includes(input.name)) data[input.name] = input.value;
  }
  try {
    await call("/api/settings", data);
  } catch (error) {
    settingsError(error.message);
    return;
  }
  $("#settings").close();
  say("Settings saved. They apply to recordings you start now.");
};

showMode();
(async function loop() {
  await refresh();
  setTimeout(loop, document.hidden ? 5000 : 1000);
})();
