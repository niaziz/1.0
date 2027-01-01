"use strict";
const get = (id) => document.getElementById(id);
const make = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(Boolean));
  return node;
};
const euros = (n) => n.toLocaleString("de-DE", { style: "currency", currency: "EUR", minimumFractionDigits: n % 1 ? 2 : 0 });
const hue = (text) => [...text].reduce((sum, c) => (sum * 31 + c.charCodeAt(0)) % 3600, 7) / 10;
let state = null;
let editing = null;
let drawn = "";

async function call(path, data) {
  const response = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.error);
  state = answer;
  draw();
}
// Runs an action, blocks its button meanwhile, and shows what went wrong.
async function act(button, error, action) {
  button.disabled = true;
  error.textContent = "";
  try {
    await action();
    return true;
  } catch (problem) {
    error.textContent = problem instanceof TypeError ? "The program does not answer. Is it running?" : problem.message;
    return false;
  } finally {
    button.disabled = false;
  }
}

function describe(search) {
  const price = search.low && search.high ? `${euros(search.low)} to ${euros(search.high)}` : search.high ? `up to ${euros(search.high)}` : search.low ? `from ${euros(search.low)}` : "";
  const where = search.nearby ? `pick up within ${search.distance} km of ${search.zip}` : "all of Germany";
  const condition = { new: "new", used: "used" }[search.condition];
  const text = [price, condition, where, search.auctions && "auctions too", search.without && `without ${search.without}`].filter(Boolean).join(" · ");
  return text[0].toUpperCase() + text.slice(1);
}
function status(search) {
  if (search.paused) return "Paused";
  if (!state.ebay) return "Waiting for the eBay keys";
  if (search.problem) return search.problem;
  if (!search.checked) return "First check is running";
  const time = new Date(search.checked * 1000).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
  return `${(search.found ?? 0).toLocaleString("de-DE")} offers, checked at ${time}`;
}
function card(search) {
  const error = make("p", { className: "careful", role: "alert" });
  const button = (text, action) => {
    const node = make("button", { type: "button", textContent: text, ariaLabel: `${text}: ${search.words}` });
    node.onclick = () => act(node, error, action);
    return node;
  };
  const node = make("article", { className: "search" },
    make("h3", { textContent: search.words }), make("p", { textContent: describe(search) }), make("p", { className: "state", textContent: status(search) }), error,
    make("div", {},
      button("Change", async () => edit(search)),
      button(search.paused ? "Continue" : "Pause", () => call("/api/pause", { id: search.id, paused: !search.paused })),
      button("Delete", async () => confirm(`Delete the search "${search.words}"?`) && call("/api/delete", { id: search.id }))));
  node.style.setProperty("--hue", hue(search.id));
  return node;
}
function offer(item) {
  const extra = item.auction ? "current bid" : item.shipping ? `+ ${euros(item.shipping)} shipping` : item.shipping === 0 ? "free shipping" : "";
  const picture = item.picture ? make("img", { src: item.picture, alt: "", loading: "lazy" }) : make("div", { className: "blank" });
  const node = make("a", { className: "offer", href: item.url, target: "_blank", rel: "noopener noreferrer" }, picture,
    make("div", {},
      item.fresh && make("p", { className: "fresh", textContent: "New" }),
      make("h3", { textContent: item.title }),
      make("p", { className: "price" }, `${euros(item.price)} `, make("small", { textContent: extra })),
      item.cheap && make("p", { className: "good", textContent: `${Math.round(100 - (100 * item.total) / item.usual)}% below the usual price` }),
      make("p", { className: "soft", textContent: [item.condition, item.place].filter(Boolean).join(" · ") }),
      item.careful && make("p", { className: "careful", textContent: `Careful: ${item.careful}` })));
  node.style.setProperty("--hue", hue(item.search));
  return node;
}
function draw() {
  const notice = !state.ebay ? "Open Settings and connect eBay to start." : !state.telegram ? "Connect Telegram in Settings to get a message for every new offer." : "";
  get("notice").textContent = notice;
  get("notice").hidden = !notice;
  get("ebay-state").textContent = state.ebay ? "Connected" : "Not connected";
  get("telegram-state").textContent = state.telegram ? `Connected to @${state.bot}` : "Not connected";
  get("link").hidden = !state.code;
  if (state.code) get("bot-link").href = `https://t.me/${state.bot}?start=${state.code}`;
  get("every").textContent = state.searches.length ? `Checked every ${state.every} minutes.` : "";
  get("no-searches").hidden = state.searches.length > 0;
  const offers = state.offers.filter((item) => !get("only-cheap").checked || item.cheap);
  get("no-offers").hidden = offers.length > 0;
  get("no-offers").textContent = state.offers.length ? "No low prices at the moment." : "Offers appear here once a search is running.";
  // Only when something changed, so that nobody loses the focus or the place.
  const now = JSON.stringify([state, get("only-cheap").checked]);
  if (now === drawn) return;
  drawn = now;
  get("searches").replaceChildren(...state.searches.map(card));
  get("offers").replaceChildren(...offers.map(offer));
}
async function refresh() {
  try {
    state = await (await fetch("/api/state")).json();
    draw();
  } catch {
    get("notice").textContent = "The program does not answer. Is it running?";
    get("notice").hidden = false;
  }
}

const form = get("search");
const showNear = () => document.querySelectorAll(".near").forEach((node) => (node.hidden = !form.nearby.value));
form.nearby.onchange = showNear;
function edit(search) {
  editing = search?.id ?? null;
  form.reset();
  if (search) {
    for (const name of ["words", "low", "high", "condition", "zip", "without"]) form[name].value = search[name] ?? "";
    form.nearby.value = search.nearby ? "1" : "";
    if (search.nearby) form.distance.value = search.distance;
    form.auctions.checked = search.auctions;
    form.words.focus();
  }
  showNear();
  get("save").textContent = search ? "Save" : "Watch";
  get("cancel").hidden = !search;
  get("search-error").textContent = "";
}
get("cancel").onclick = () => edit(null);
form.onsubmit = async (event) => {
  event.preventDefault();
  const data = { ...Object.fromEntries(new FormData(form)), auctions: form.auctions.checked, nearby: Boolean(form.nearby.value), id: editing };
  if (await act(get("save"), get("search-error"), () => call("/api/search", data))) edit(null);
  for (const wait of [1500, 4000]) setTimeout(refresh, wait);
};
get("only-cheap").onchange = draw;
get("open-settings").onclick = () => get("settings").showModal();
get("close-settings").onclick = () => get("settings").close();
for (const [id, path] of [["keys", "/api/keys"], ["bot", "/api/bot"]]) {
  get(id).onsubmit = async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(get(id)));
    const done = await act(get(id).querySelector(".primary"), get(id).querySelector(".error"), () => call(path, data));
    if (done) get(id).reset();
  };
}
get("linked").onclick = () => act(get("linked"), get("bot").querySelector(".error"), () => call("/api/link", {}));
refresh();
setInterval(() => document.hidden || refresh(), 15000);
