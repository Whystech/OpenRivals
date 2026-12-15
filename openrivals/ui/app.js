"use strict";

const $ = (selector) => document.querySelector(selector);
const token = $('meta[name="panel-token"]').content;
const labels = {
  play: "PLAY", pilots: "PILOTS & SAVES", inventory: "PILOTS & SAVES / INVENTORY",
  workshop: "PILOTS & SAVES / ITEMS & CURRENCY", gears: "PILOTS & SAVES / PROGRESSION",
  worlds: "WORLD TOOLS", map: "WORLD TOOLS / LIVE MAP", economy: "WORLD TOOLS / ECONOMY",
  events: "EVENTS", "happy-hour": "HAPPY HOUR", display: "CLIENT", setup: "SERVER & PANEL",
};
const pageGroups = {play: "play", pilots: "saves", inventory: "saves", workshop: "saves", gears: "saves",
  worlds: "world", map: "world", economy: "world", events: "events", "happy-hour": "happy-hour", display: "client", setup: "server"};
let state;
let toastTimer;
let busy = false;
let worldDirty = false;
let displayDirty = false;
let auctionLoaded = false;
let inventoryRequest = 0;
let inventoryController;
let inventoryKey = "";
let inventoryContext = "";
let inventoryCharacterId = null;
let pollTimer;
let stateRevision = 0;
let panelClosed = false;
let inventoryData;
const stagedItems = new Map();
const walletDrafts = new Map();
let walletContext = "";
let stagingContext = "";
let progressionData;
let progressionRequest = 0;
let inventorySelection;
let catalogueRequest = 0;
let catalogueFilters = null;
let catalogueOffset = 0;
let happyPlan;
let happyWorld;
let happyDirty = false;
const happyBonusLabels = {
  xp: "XP bonus", spi: "SPI bonus", drops: "Item drop bonus", rare_drops: "Rare drop bonus",
  war_points: "War Point bonus", repair: "XP repair", hp_recovery: "HP recovery",
  shield_recovery: "Shield recovery", sp_recovery: "SP recovery",
  weapon_enchant: "Weapon enchant", armor_enchant: "Armor enchant", other_enchant: "Other enchant",
  spi_discount: "SPI discount", wp_discount: "WP discount",
};
let pilotPictures;
let mapScript;
let installationTimer;
let eventData;
let eventSelection;
let eventLoading = false;
let eventPage = 0;
let eventTimer;
let rewardPage = 0;
let rewardPilotKey = "";
const equipmentSlots = ["Radar", "CPU", "Primary weapon", "Mark", "Secondary weapon", "Armor", "Engine", "Accessory", "Timed accessory", "Pet"];
const itemTypes = {
  0: "Automatic weapons", 1: "Vulcans", 2: "Dualists", 3: "Cannons", 4: "Rifles",
  5: "Gatlings", 6: "Launchers", 7: "Mass drivers", 8: "Rockets", 9: "Missiles",
  10: "Bundles", 11: "Mines", 12: "Shields", 13: "Dummies", 14: "Fixers", 15: "Decoys",
  16: "Armor", 17: "Engines & support", 18: "Energy & fuel", 19: "Currency & materials",
  20: "Cards", 21: "Enchantment cards", 22: "Tanks", 23: "Ammunition", 24: "Quest items",
  25: "Radars", 26: "CPUs", 27: "Gamble cards", 28: "Destruction protection",
  29: "Blasters", 30: "Railguns", 31: "Permanent accessories", 32: "Timed accessories",
  33: "Nation buffs", 34: "Nation event items", 35: "Random boxes", 36: "Marks",
  37: "Support skill items", 38: "Pets", 50: "Attack skills", 51: "Defense skills",
  52: "Support skills", 53: "Attribute skills", 60: "Armor colors", 249: "Pet sockets",
};

function node(tag, className, value) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (value !== undefined) element.textContent = value;
  return element;
}

function amount(value) {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toLocaleString(undefined, {maximumFractionDigits: 2}) : "Unavailable";
}

function pilotBalances(character) {
  const balances = node("dl", "pilot-balances");
  for (const [label, key] of [["SPI", "spi"], ["Total XP", "experience"], ["War points", "war_points"],
    ["Credits", "cash"], ["Queued credits", "pending_credits"], ["Mileage points", "mileage"],
    ["Racing points", "racing_points"], ["Web points", "web_points"]]) {
    balances.append(node("dt", "", label), node("dd", "", amount(character[key])));
  }
  return balances;
}

function notify(message) {
  $("#toast").textContent = message;
  $("#toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("#toast").hidden = true; }, 4500);
}

async function request(path, body, signal) {
  const response = await fetch(path, {
    cache: "no-store",
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-Panel-Token": token },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
  return data;
}

async function perform(work) {
  if (busy) return;
  busy = true;
  document.body.classList.add("busy");
  $("#error").hidden = true;
  try {
    await work();
    const connection = $("#connection");
    if (connection) connection.textContent = "LOCAL PANEL CONNECTED";
  } catch (error) {
    $("#error").textContent = error.message;
    $("#error").hidden = false;
    $("#error").scrollIntoView({ behavior: "smooth", block: "nearest" });
  } finally {
    busy = false;
    document.body.classList.remove("busy");
  }
}

async function action(name, data) {
  stateRevision++;
  if (name === "select" && Object.hasOwn(data, "selected_pilot")) {
    inventoryRequest++;
    inventoryController?.abort();
    inventoryController = null;
    $("#refresh-inventory").disabled = false;
    inventoryCharacterId = null;
    inventoryContext = "";
    inventoryKey = "";
  }
  state = await request("/api/action", { action: name, data });
  render();
}

function route() {
  const page = location.hash.slice(1);
  const current = Object.hasOwn(labels, page) ? page : "play";
  for (const section of document.querySelectorAll(".page")) section.hidden = section.id !== `page-${current}`;
  for (const link of document.querySelectorAll("#main-navigation a, .section-tabs a")) {
    const active = link.dataset.group ? link.dataset.group === pageGroups[current] : link.dataset.page === current;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  for (const tabs of document.querySelectorAll("[data-section-group]")) {
    tabs.hidden = tabs.dataset.sectionGroup !== pageGroups[current];
  }
  $("#inventory-tooltip").hidden = true;
  $("#page-label").textContent = labels[current];
  if (["inventory", "workshop", "gears"].includes(current) && state) loadInventory();
  clearTimeout(eventTimer);
  if (["events", "happy-hour"].includes(current) && state) loadEvents();
}

function eventDateText(value) {
  return value.slice(0, 16).replace("T", " ");
}

function eventName(value) {
  return value.replace(/\\[a-z]/gi, "").trim();
}

function calendarEntry(key) {
  return eventData?.catalogue.concat(eventData.item_rewards ?? []).find((entry) => entry.key === key);
}

function setEventStatus(message) {
  for (const id of ["event-status", "happy-status"]) $(`#${id}`).textContent = message;
}

function renderEventControls() {
  if (!state) return;
  const local = state.worlds.find((world) => world.id === state.selected_world)?.kind === "local";
  const available = local && state.game.ready && state.api_features?.includes("event-calendar");
  if (!available && eventData) {
    clearEventCalendar();
    setEventStatus("Event schedules are available only for the prepared local world.");
  }
  const current = calendarEntry(eventSelection?.key);
  const stale = current && current.revision !== eventSelection.revision;
  const stopped = state.servers.state === "stopped" && ["stopped", "exited"].includes(state.client.state);
  const hosting = Boolean(state.multiplayer?.hosting);
  const reason = !available ? "Prepare and select the local world with the updated dashboard to use event schedules."
    : !eventData ? "Load the event catalogue first."
    : !eventSelection ? "Choose an event from the catalogue."
    : stale ? "This event changed. Select it again to review the current dates."
    : !eventSelection.editable ? eventSelection.reason
    : !stopped || hosting ? "Exit the game and stop game servers / hosting before saving. Start them afterwards to apply."
    : "Ready to save. Start game servers afterwards to load the new dates.";
  $("#save-event").disabled = !available || !eventData || !eventSelection?.editable || stale || !stopped || hosting || eventLoading;
  $("#event-dates").disabled = !available || !eventSelection?.editable;
  $("#event-save-status").textContent = reason;
  $("#refresh-events").disabled = !available || eventLoading;
  $("#refresh-happy").disabled = !available || eventLoading;
  renderHappyControls();
  renderRewardControls();
}

function renderHappyControls() {
  if (happyWorld && happyWorld !== state.selected_world) {
    happyPlan = undefined;
    happyDirty = false;
  }
  const current = eventData?.happy_hour_plans?.find(plan => plan.key === happyPlan?.key);
  const available = state.api_features?.includes("happy-hour-editor") && current?.editable;
  const stale = current && current.revision !== happyPlan.revision;
  const offline = state.servers.state === "stopped" && ["stopped", "exited"].includes(state.client.state)
    && !state.multiplayer?.hosting && !state.multiplayer?.away?.active;
  const plans = eventData?.happy_hour_plans ?? [];
  const otherRules = plans.filter(plan => plan.key !== happyPlan?.key).reduce((total, plan) => total + plan.rules.length, 0);
  $("#happy-editing-name").textContent = happyPlan ? `Editing: ${happyPlan.name}` : "Choose a plan to edit";
  $("#happy-plan-scope").textContent = !current ? "Load saved schedules to review this plan."
    : `${current.name}: ${current.rules.length} saved weekly window(s)${current.rules.length ? "." : " - no weekly bonuses for this plan."} `
      + (happyDirty ? `Unsaved draft: ${happyPlan.rules.length} window(s). The server will use the saved rules until you save and restart it. ` : "")
      + `${otherRules} saved window(s) belong to other plans and are not changed here.`;
  $("#happy-fields").disabled = !available;
  $("#happy-save").disabled = !available || stale || !offline || eventLoading;
  $("#happy-reload").disabled = !current || eventLoading;
  $("#happy-plan").disabled = !eventData?.happy_hour_plans?.length;
  $("#happy-save-status").textContent = !state.api_features?.includes("happy-hour-editor")
    ? "This editor needs the updated dashboard backend. Stop the game, use Close panel server, then relaunch OpenRivals."
    : !current ? "Refresh Happy Hour and choose a nation / server plan."
    : !current.editable ? current.reason
    : stale ? "This plan changed. Reload the saved plan before saving."
    : !offline ? "You can prepare edits now. Exit clients and stop servers / hosting before saving; start servers afterwards to apply."
    : happyDirty ? "Unsaved changes. Saving updates only this plan and records its previous rules."
    : current.rules.length ? `Review ${current.name}. Nothing changes until Save Happy Hour plan.`
    : `${current.name} has no saved weekly windows. Other plans are independent.`;
  renderHappyActivity();
}

function renderHappyActivity() {
  if (!eventData) return;
  const active = eventData.active.filter(entry => entry.kind === "happy_hour");
  $("#happy-active-count").textContent = `${active.length} matching now`;
  const runtime = state.servers.state === "running"
    ? "Game servers are running; native nation and level eligibility still applies. This is schedule-based, not live bonus telemetry."
    : "Game servers are not running; matching windows are not currently applying bonuses in gameplay.";
  $("#happy-active-status").textContent = `As of ${eventDateText(eventData.now)} / host local time. Saved schedules only, not unsaved edits. ${runtime}`;
  renderEventTimeline("#happy-active", active, "No Happy Hour windows are active at this host-local time.");
}

function chooseHappyPlan(key, discard = true) {
  if (discard && happyDirty && !confirm("Discard the unsaved Happy Hour edits?")) {
    $("#happy-plan").value = happyPlan.key;
    return;
  }
  const plan = eventData?.happy_hour_plans?.find(entry => entry.key === key);
  happyPlan = plan ? structuredClone(plan) : undefined;
  if (happyPlan) $("#happy-plan").value = happyPlan.key;
  happyWorld = state.selected_world;
  happyDirty = false;
  renderHappyEditor();
  return true;
}

function renderHappyPlans() {
  const plans = eventData.happy_hour_plans ?? [];
  $("#happy-plans-overview").replaceChildren();
  const total = plans.reduce((count, plan) => count + plan.rules.length, 0);
  $("#happy-plans-status").textContent = `${total} saved weekly window(s) across ${plans.length} plan(s). Removing windows from one plan leaves the others unchanged.`;
  for (const plan of plans) {
    const row = node("tr");
    const action = node("td");
    const edit = node("button", "secondary", `Edit ${plan.name}`);
    edit.type = "button";
    edit.onclick = () => {
      if (chooseHappyPlan(plan.key)) $("#happy-form").scrollIntoView({block: "start"});
    };
    action.append(edit);
    row.append(node("td", "", plan.name),
      node("td", "", plan.rules.length ? `${plan.rules.length} saved window(s)` : "No weekly bonuses / 0 windows"), action);
    $("#happy-plans-overview").append(row);
  }
  $("#happy-plan").replaceChildren(...plans.map(plan => new Option(plan.name, plan.key)));
  if (!happyPlan || happyWorld !== state.selected_world) {
    chooseHappyPlan((plans.find(plan => plan.key.endsWith(":255")) ?? plans[0])?.key, false);
  }
  if (happyPlan) {
    if (!plans.some(plan => plan.key === happyPlan.key)) $("#happy-plan").add(new Option(`${happyPlan.name} / unavailable`, happyPlan.key));
    $("#happy-plan").value = happyPlan.key;
  }
  renderHappyControls();
}

function markHappyDirty() {
  happyDirty = true;
  renderHappyControls();
}

function renderHappyPeriod() {
  if (!happyPlan) return;
  const days = (new Date(`${happyPlan.ends_at}Z`) - new Date(`${happyPlan.starts_at}Z`)) / 86400000;
  $("#happy-period-warning").textContent = days > 366
    ? "Long-running imported period: this can feel permanent. Choose a shorter end date or use a preset."
    : "Weekly bonuses apply only inside these overall dates.";
}

function renderHappyEditor() {
  $("#happy-rules").replaceChildren();
  $("#happy-start").value = happyPlan?.starts_at?.slice(0, 19) ?? "";
  $("#happy-end").value = happyPlan?.ends_at?.slice(0, 19) ?? "";
  const rules = happyPlan?.rules ?? [];
  $("#happy-rule-count").textContent = `${rules.length} weekly window(s)`;
  $("#happy-add-rule").disabled = rules.length >= 128;
  $("#happy-copy-bonuses").disabled = !rules.length;
  $("#happy-disable").disabled = !rules.length;
  const days = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  for (const [index, rule] of rules.entries()) {
    const card = node("article", "happy-rule");
    const heading = node("div", "toolbar");
    const remove = node("button", "secondary", "Remove window");
    remove.type = "button";
    remove.onclick = () => { happyPlan.rules.splice(index, 1); markHappyDirty(); renderHappyEditor(); };
    heading.append(node("strong", "", `Window ${index + 1}`), remove);
    card.append(heading);
    const grid = node("div", "happy-rule-grid");
    for (const [key, label, type, min, max] of [
      ["weekday", "Day", "select"], ["starts_at", "From", "time"], ["ends_at", "Until", "time"],
      ["min_level", "Minimum level", "number", 0, 255], ["max_level", "Maximum level", "number", 0, 255],
    ]) {
      const field = node("label", "", label);
      const input = node(type === "select" ? "select" : "input");
      if (type === "select") days.forEach((day, value) => input.add(new Option(day, value)));
      else { input.type = type; input.step = "1"; input.required = true; }
      if (type === "number") { input.min = min; input.max = max; }
      input.value = rule[key];
      input.oninput = () => { rule[key] = type === "time" ? input.value : Number(input.value); markHappyDirty(); };
      field.append(input);
      grid.append(field);
    }
    card.append(grid);
    const primary = node("div", "happy-rule-grid");
    const advanced = node("details", "happy-advanced");
    advanced.append(node("summary", "", "Recovery, enchantment, repair and discount bonuses"));
    const secondary = node("div", "happy-rule-grid");
    const preview = node("p", "hint");
    const updatePreview = () => { preview.textContent = `XP: +${amount(rule.bonuses.xp)}% = ${amount(1 + rule.bonuses.xp / 100)}x base from this rule alone.`; };
    for (const [key, label] of Object.entries(happyBonusLabels)) {
      const field = node("label", "", `${label} (%)`);
      const input = node("input");
      input.type = "number"; input.min = "0"; input.step = "any"; input.required = true;
      input.max = ["repair", "spi_discount", "wp_discount"].includes(key) ? "100" : "10000";
      input.value = rule.bonuses[key];
      input.dataset.happyBonus = key;
      input.oninput = () => { rule.bonuses[key] = Number(input.value); markHappyDirty(); updatePreview(); };
      field.append(input);
      (["xp", "spi", "drops", "rare_drops", "war_points"].includes(key) ? primary : secondary).append(field);
    }
    advanced.append(secondary);
    updatePreview();
    card.append(primary, preview, advanced);
    $("#happy-rules").append(card);
  }
  if (!rules.length) $("#happy-rules").append(node("p", "hint",
    `${happyPlan?.name ?? "Selected plan"}: no windows in this editor. ${happyDirty ? "Save to remove this plan's saved weekly bonuses." : "This plan has no recurring weekly bonuses."} Other plans are separate.`));
  renderHappyPeriod();
  renderHappyControls();
}

$("#happy-plan").onchange = () => chooseHappyPlan($("#happy-plan").value);
$("#happy-reload").onclick = () => chooseHappyPlan(happyPlan?.key);
for (const [selector, key] of [["#happy-start", "starts_at"], ["#happy-end", "ends_at"]]) {
  $(selector).oninput = () => {
    happyPlan[key] = $(selector).value;
    markHappyDirty();
    renderHappyPeriod();
  };
}
for (const button of document.querySelectorAll("[data-happy-days]")) {
  button.onclick = () => {
    happyPlan.starts_at = eventData.now.slice(0, 19);
    const end = new Date(`${happyPlan.starts_at}Z`);
    end.setUTCDate(end.getUTCDate() + Number(button.dataset.happyDays));
    happyPlan.ends_at = end.toISOString().slice(0, 19);
    markHappyDirty();
    renderHappyEditor();
  };
}
$("#happy-add-rule").onclick = () => {
  if (!happyPlan || happyPlan.rules.length >= 128) return;
  const free = Array.from({length: 7}, (_, day) => day).find(day => !happyPlan.rules.some(rule => rule.weekday === day));
  happyPlan.rules.push({id: null, weekday: free ?? 0, starts_at: "18:00:00", ends_at: "20:00:00",
    min_level: 1, max_level: 120, bonuses: Object.fromEntries(Object.keys(happyBonusLabels).map(key => [key, key === "xp" ? 25 : 0]))});
  markHappyDirty();
  renderHappyEditor();
};
$("#happy-copy-bonuses").onclick = () => {
  for (const rule of happyPlan.rules) rule.bonuses = {...happyPlan.rules[0].bonuses};
  markHappyDirty();
  renderHappyEditor();
};
$("#happy-disable").onclick = () => {
  if (!happyPlan || !happyPlan.rules.length) return;
  happyPlan.rules = [];
  markHappyDirty();
  renderHappyEditor();
};
$("#happy-form").onsubmit = event => {
  event.preventDefault();
  if (!happyPlan || $("#happy-save").disabled) return;
  if (!confirm(`Save ${happyPlan.rules.length} weekly windows for ${happyPlan.name}? Other plans are unchanged and may still grant bonuses. Start game servers afterwards to apply.`)) return;
  const data = {key: happyPlan.key, revision: happyPlan.revision, starts_at: $("#happy-start").value,
    ends_at: $("#happy-end").value, rules: happyPlan.rules};
  perform(async () => {
    const result = await request("/api/events/happy-hour", data);
    happyDirty = false;
    notify(result.message);
    await loadEvents();
    chooseHappyPlan(data.key, false);
  });
};

function renderEventTimeline(selector, entries, emptyText) {
  const target = $(selector);
  target.replaceChildren();
  for (const entry of entries) {
    const row = node("article", "event-occurrence");
    const date = node("div", "event-date");
    const value = entry.starts_at;
    const months = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
    date.append(node("strong", "", value.slice(8, 10)), node("span", "", months[Number(value.slice(5, 7)) - 1]),
      node("span", "", value.slice(0, 4)));
    const body = node("div");
    const detail = entry.kind === "happy_hour" ? entry.detail.replace(/ \/ native rule #\d+$/, "") : entry.detail;
    body.append(node("h3", "", eventName(entry.name)), node("p", "", detail));
    const period = node("p");
    const start = node("time", "", eventDateText(entry.starts_at));
    const end = node("time", "", eventDateText(entry.ends_at));
    start.dateTime = entry.starts_at;
    end.dateTime = entry.ends_at;
    period.append(start, document.createTextNode(" \u2192 "), end);
    body.append(period);
    row.append(date, body);
    target.append(row);
  }
  if (!entries.length) target.append(node("p", "event-empty", emptyText));
}

function renderEventPeriod(entry) {
  $("#event-current-period").hidden = false;
  $("#event-current-period").textContent = "CURRENT DATES\n" + entry.windows
    .map(([start, end]) => `${eventDateText(start)} \u2192 ${eventDateText(end)}`).join("\n");
}

function selectEvent(entry) {
  eventSelection = entry;
  $("#event-selected-name").textContent = eventName(entry.name);
  $("#event-selected-detail").textContent = `${entry.detail} ${entry.rules} existing rule(s); only dates will change.`;
  renderEventPeriod(entry);
  $("#event-start").value = eventData.now.slice(0, 16);
  setEventDuration(24);
  renderEventCatalogue();
  renderEventControls();
  if (matchMedia("(max-width: 900px)").matches) $("#event-form").scrollIntoView({behavior: "smooth", block: "start"});
}

function setEventDuration(hours) {
  const start = new Date(`${$("#event-start").value}Z`);
  if (!Number.isFinite(start.getTime())) return;
  start.setUTCHours(start.getUTCHours() + hours);
  const pad = (value) => String(value).padStart(2, "0");
  $("#event-end").value = `${start.getUTCFullYear()}-${pad(start.getUTCMonth() + 1)}-${pad(start.getUTCDate())}T${pad(start.getUTCHours())}:${pad(start.getUTCMinutes())}`;
}

function renderEventCatalogue() {
  if (!eventData) return;
  const query = $("#event-search").value.trim().toLowerCase();
  const filter = $("#event-filter").value;
  const catalogue = eventData.catalogue.filter(entry => !["reward", "happy_hour"].includes(entry.kind));
  const entries = catalogue.filter((entry) => (!filter || entry.status === filter)
    && `${eventName(entry.name)} ${entry.detail} ${entry.key}`.toLowerCase().includes(query));
  const pages = Math.max(1, Math.ceil(entries.length / 12));
  eventPage = Math.min(eventPage, pages - 1);
  $("#event-results").textContent = `${entries.length} matching events / ${catalogue.length} native templates`;
  $("#event-catalogue").replaceChildren();
  const types = {monster: "MONSTER EVENT", reward: "ITEM REWARD"};
  const statuses = {active: "IN WINDOW", upcoming: "SCHEDULED", expired: "EXPIRED", reference: "REFERENCE"};
  for (const entry of entries.slice(eventPage * 12, (eventPage + 1) * 12)) {
    const card = node("article", `card event-template ${entry.editable ? "" : "reference"} ${entry.key === eventSelection?.key ? "selected" : ""}`);
    const heading = node("div", "toolbar");
    heading.append(node("span", "eyebrow", types[entry.kind]), node("span", "badge", statuses[entry.status]));
    const button = node("button", "secondary", entry.editable ? "Set activation period" : "View native rule");
    button.type = "button";
    button.onclick = () => selectEvent(entry);
    card.append(heading, node("h3", "", eventName(entry.name)),
      node("p", "", `${entry.detail} / ${entry.rules} rule(s)`), button);
    $("#event-catalogue").append(card);
  }
  if (!entries.length) $("#event-catalogue").append(node("p", "event-empty", "No events match these filters."));
  $("#event-page").textContent = `Page ${eventPage + 1} of ${pages}`;
  $("#event-previous").disabled = eventPage === 0;
  $("#event-next").disabled = eventPage >= pages - 1;
}

function renderEventCalendar() {
  $("#event-clock").textContent = eventDateText(eventData.now);
  const active = eventData.active.filter(entry => entry.kind !== "happy_hour");
  const upcoming = eventData.upcoming.filter(entry => entry.kind !== "happy_hour");
  $("#event-active-count").textContent = active.length;
  $("#event-upcoming-count").textContent = upcoming.length;
  renderEventTimeline("#event-active", active, "No supported native events are in their configured window right now.");
  renderEventTimeline("#event-upcoming", upcoming, "Nothing starts in the next 30 days. Choose an event below to plan one.");
  renderEventCatalogue();
  renderRewardCatalogue();
  renderHappyPlans();
}

function rewardPilot() {
  return state?.game.characters.find((entry) => entry.profile_id === $("#reward-pilot").value);
}

function rewardBlocker(entry) {
  const pilot = rewardPilot();
  if (!state?.api_features?.includes("level-rewards")) return "Restart the dashboard to load level-up reward grants.";
  if (!pilot) return "Choose a saved game pilot.";
  if (!entry.regrantable) return entry.regrant_reason;
  if (pilot.level < entry.required_level) return `Requires level ${entry.required_level}.`;
  const gear = {"A-Gear": 256, "B-Gear": 1, "I-Gear": 4096, "M-Gear": 16}[pilot.gear];
  if (!(entry.gear & gear)) return "This reward is for a different gear class.";
  const nation = {1: "Undecided", 2: "BCU", 4: "ANI"}[entry.scope];
  if (entry.scope !== 255 && nation !== pilot.faction) return "This reward is for a different nation.";
  return inventoryEditorBlocker(pilot.profile_id);
}

function renderRewardControls() {
  if (!state) return;
  const pilots = state.game.characters.filter((pilot) => pilot.profile_id);
  const key = pilots.map((pilot) => `${pilot.profile_id}:${pilot.name}:${pilot.level}`).join("|");
  if (key !== rewardPilotKey) {
    const previous = $("#reward-pilot").value || state.selected_pilot;
    $("#reward-pilot").replaceChildren(node("option", "", "Choose a saved game pilot"));
    $("#reward-pilot").firstElementChild.value = "";
    for (const pilot of pilots) {
      const option = node("option", "", `${pilot.name} / Lv ${pilot.level} / ${pilot.gear}`);
      option.value = pilot.profile_id;
      $("#reward-pilot").append(option);
    }
    $("#reward-pilot").value = pilots.some((pilot) => pilot.profile_id === previous) ? previous : "";
    rewardPilotKey = key;
  }
  if (!eventData?.level_rewards) {
    $("#reward-status").textContent = eventData
      ? "Restart the dashboard backend to load the separate rewards list." : "Load the native calendar to see rewards.";
    return;
  }
  const pilot = rewardPilot();
  const blocker = pilot ? inventoryEditorBlocker(pilot.profile_id) : "Choose a saved game pilot.";
  $("#reward-status").textContent = `${eventData.level_rewards.length} level-up rules / ${eventData.item_rewards.length} daily and one-time rules. `
    + (blocker || `Re-grants target ${pilot.name}. Claimed rewards will be duplicated deliberately.`);
  for (const button of document.querySelectorAll("[data-regrant]")) {
    const entry = eventData.level_rewards.find((reward) => reward.key === button.dataset.regrant);
    const reason = !entry || eventLoading ? "Refresh the native rewards first." : rewardBlocker(entry);
    button.disabled = Boolean(reason);
    button.title = reason || `Re-grant to ${pilot.name}`;
    button.nextElementSibling.textContent = reason;
  }
}

function renderRewardCatalogue() {
  $("#reward-list").replaceChildren();
  if (!eventData?.level_rewards) { renderRewardControls(); return; }
  const query = $("#reward-search").value.trim().toLowerCase();
  const group = $("#reward-group").value;
  const entries = eventData[group].filter((entry) =>
    `${entry.name} ${entry.target_id} ${entry.required_level}`.toLowerCase().includes(query));
  const pages = Math.max(1, Math.ceil(entries.length / 12));
  rewardPage = Math.min(rewardPage, pages - 1);
  const nations = {1: "Undecided", 2: "BCU", 4: "ANI", 255: "All nations"};
  for (const entry of entries.slice(rewardPage * 12, (rewardPage + 1) * 12)) {
    const row = node("tr");
    const identity = node("td", "reward-name");
    identity.append(node("strong", "", eventName(entry.name)), node("small", "hint", `Item ${entry.target_id}`));
    const eligibility = node("td");
    const gears = [["B", 1], ["M", 16], ["A", 256], ["I", 4096]].filter(([, mask]) => entry.gear & mask).map(([name]) => name);
    eligibility.textContent = `${gears.join("/") || "No gear"} / ${nations[entry.scope] ?? entry.scope}`;
    const controls = node("td", "reward-actions");
    const button = node("button", "secondary", group === "level_rewards" ? "Re-grant" : "Set period");
    button.type = "button";
    if (group === "level_rewards") {
      button.dataset.regrant = entry.key;
      button.onclick = () => {
        const pilot = rewardPilot();
        if (rewardBlocker(entry)) return;
        if (!confirm(`Give ${entry.quantity} x "${eventName(entry.name)}" to ${pilot.name}? This adds another copy even if already claimed. Level, XP and claim history will not change.`)) return;
        perform(async () => {
          const result = await request("/api/events/regrant", {profile_id: pilot.profile_id,
            reward_id: Number(entry.key.split(":")[1]), revision: entry.revision});
          inventoryKey = "";
          notify(result.message);
          await loadEvents();
        });
      };
    } else {
      button.disabled = !entry.editable;
      button.title = entry.reason;
      button.onclick = () => {
        selectEvent(entry);
        $("#event-form").scrollIntoView({behavior: "smooth", block: "start"});
      };
    }
    controls.append(button, node("small", "hint", group === "level_rewards" ? "" : entry.reason));
    row.append(node("td", "", group === "level_rewards" ? String(entry.required_level) : "Login"),
      identity, node("td", "", String(entry.quantity)), eligibility, controls);
    $("#reward-list").append(row);
  }
  if (!entries.length) {
    const row = node("tr"), cell = node("td", "", "No rewards match this search.");
    cell.colSpan = 5; row.append(cell); $("#reward-list").append(row);
  }
  $("#reward-page").textContent = `${entries.length} rewards / page ${rewardPage + 1} of ${pages}`;
  $("#reward-previous").disabled = rewardPage === 0;
  $("#reward-next").disabled = rewardPage >= pages - 1;
  renderRewardControls();
}

async function loadEvents() {
  if (eventLoading || !state) return;
  clearTimeout(eventTimer);
  eventTimer = undefined;
  const world = state.worlds.find((entry) => entry.id === state.selected_world);
  if (world?.kind !== "local" || !state.game.ready || !state.api_features?.includes("event-calendar")) {
    clearEventCalendar();
    setEventStatus("Event schedules require the local world and an updated, prepared dashboard backend.");
    renderEventControls();
    return;
  }
  eventLoading = true;
  renderEventControls();
  setEventStatus("Reading native schedules...");
  try {
    const data = await request("/api/events");
    if (state.selected_world !== world.id) return;
    eventData = data;
    renderEventCalendar();
    setEventStatus(`Host-local dates / calendar through ${eventDateText(data.through)}. Configured availability, not proof of live delivery. Servers must start with these settings; native eligibility still applies.`);
  } catch (error) {
    clearEventCalendar();
    setEventStatus(`Schedules unavailable: ${error.message}`);
  } finally {
    eventLoading = false;
    renderEventControls();
    clearTimeout(eventTimer);
    if (["#events", "#happy-hour"].includes(location.hash)) eventTimer = setTimeout(loadEvents, 60000);
  }
}

function clearEventCalendar() {
  eventData = undefined;
  eventSelection = undefined;
  $("#happy-plans-overview").replaceChildren();
  $("#happy-plans-status").textContent = "Saved plans are not loaded.";
  $("#happy-active-count").textContent = "UNAVAILABLE";
  $("#happy-active-status").textContent = "Current Happy Hours could not be determined. Refresh the schedules to try again.";
  $("#happy-active").replaceChildren();
  $("#event-clock").textContent = "Not loaded";
  $("#event-selected-name").textContent = "Choose an event";
  $("#event-selected-detail").textContent = "Select a catalogue card to review its rules and set an activation period.";
  $("#event-current-period").hidden = true;
  $("#event-results").textContent = "";
  for (const id of ["event-active-count", "event-upcoming-count"]) $(`#${id}`).textContent = "--";
  for (const id of ["event-active", "event-upcoming", "event-catalogue", "reward-list"]) $(`#${id}`).replaceChildren();
}

$("#refresh-events").onclick = loadEvents;
$("#refresh-happy").onclick = loadEvents;
for (const selector of ["#event-search", "#event-filter"]) {
  $(selector).addEventListener("input", () => { eventPage = 0; renderEventCatalogue(); });
}
$("#event-previous").onclick = () => { eventPage--; renderEventCatalogue(); };
$("#event-next").onclick = () => { eventPage++; renderEventCatalogue(); };
for (const selector of ["#reward-search", "#reward-group"]) {
  $(selector).addEventListener("input", () => { rewardPage = 0; renderRewardCatalogue(); });
}
$("#reward-pilot").onchange = renderRewardControls;
$("#reward-previous").onclick = () => { rewardPage--; renderRewardCatalogue(); };
$("#reward-next").onclick = () => { rewardPage++; renderRewardCatalogue(); };
for (const button of document.querySelectorAll("[data-event-hours]")) {
  button.onclick = () => setEventDuration(Number(button.dataset.eventHours));
}
$("#event-form").onsubmit = (event) => {
  event.preventDefault();
  if (!eventSelection || $("#save-event").disabled) return;
  if ($("#event-end").value <= $("#event-start").value) {
    $("#event-save-status").textContent = "The event must end after it starts.";
    return;
  }
  if (!confirm(`Replace dates for "${eventName(eventSelection.name)}" (${eventSelection.rules} existing rules)? Start game servers afterwards to apply. Existing reward history will not be reset.`)) return;
  perform(async () => {
    const result = await request("/api/events/schedule", {key: eventSelection.key, revision: eventSelection.revision,
      starts_at: $("#event-start").value, ends_at: $("#event-end").value});
    notify(result.message);
    await loadEvents();
    if (eventData) {
      eventSelection = calendarEntry(eventSelection.key);
      if (eventSelection) renderEventPeriod(eventSelection);
      renderEventControls();
    }
  });
};

function pilotArtwork(profileId, className = "", character = null) {
  const artwork = node("div", `pilot-art ${className}`);
  artwork.dataset.pilotArt = profileId || "";
  if (character) artwork.dataset.characterId = String(character.id);
  artwork.setAttribute("aria-hidden", "true");
  return artwork;
}

function renderPilotArtwork() {
  if (!state) return;
  for (const artwork of document.querySelectorAll("[data-pilot-art]")) {
    const profile = state.pilots.find((entry) => entry.id === artwork.dataset.pilotArt);
    const saved = artwork.dataset.characterId
      ? inventoryData?.characters.find((entry) => String(entry.id) === artwork.dataset.characterId)
      : profile ? state.game.characters.find((entry) => entry.profile_id === profile.id) : undefined;
    const gear = saved?.gear ?? profile?.gear;
    const face = saved?.pilot_face ?? profile?.pilot_face ?? ((saved?.gender ?? profile?.gender) === "Female" ? 0 : 100);
    const gearImage = pilotPictures?.gears.find((entry) => entry.gear === gear);
    const portrait = pilotPictures?.portraits.find((entry) => entry.face === face);
    artwork.replaceChildren();
    if (gearImage) {
      const image = node("img", "pilot-gear-art");
      image.src = gearImage.image;
      image.alt = "";
      artwork.append(image);
    } else {
      artwork.append(node("span", "gear-emblem", gear?.[0] ?? "?"));
    }
    if (profile && portrait) {
      const image = node("img", "pilot-portrait");
      image.src = portrait.image;
      image.alt = "";
      artwork.append(image);
    }
  }
}

function renderSelect(selector, entries, selected, emptyLabel) {
  const select = $(selector);
  select.replaceChildren();
  if (emptyLabel) {
    const option = node("option", "", emptyLabel);
    option.value = "";
    select.append(option);
  }
  for (const entry of entries) {
    const option = node("option", "", entry.name);
    option.value = entry.id;
    select.append(option);
  }
  select.value = selected || "";
}

function syncMultiplierSliders() {
  for (const slider of document.querySelectorAll("[data-multiplier]")) {
    const input = $(`#${slider.dataset.multiplier}`);
    slider.value = input.value;
    slider.setAttribute("aria-valuetext", `${input.value}\u00d7`);
  }
}

function fillWorld(world) {
  const form = $("#world-form");
  for (const key of ["id", "name", "kind", "host", "port", "client_path", "server_path"]) {
    form.elements.namedItem(key).value = world[key] ?? "";
  }
  for (const key of ["experience", "drops", "spi"]) {
    form.elements.namedItem(key).value = world.rates[key];
  }
  for (const key of ["respawn_speed", "population"]) {
    form.elements.namedItem(key).value = world.npc?.[key] ?? 1;
  }
  syncMultiplierSliders();
  $("#world-form-title").textContent = "Home world settings";
  worldDirty = false;
}

function fillPilot(profile, saved) {
  const form = $("#pilot-form");
  form.elements.namedItem("id").value = profile?.id ?? "";
  for (const key of ["name", "gender", "gear", "faction"]) {
    const value = (key === "name" || key === "gender") ? saved?.[key] ?? profile?.[key] : profile?.[key];
    form.elements.namedItem(key).value = value ?? (key === "gender" ? "Male" : key === "gear" ? "I-Gear" : key === "faction" ? "Undecided" : "");
  }
  $("#pilot-form-title").textContent = profile ? "Edit pilot profile" : "Create a profile";
  $("#save-pilot").textContent = profile ? "Save profile" : "Create profile";
  $("#new-pilot").hidden = !profile;
  $("#pilot-face").value = saved?.pilot_face ?? profile?.pilot_face ?? ($("#pilot-gender").value === "Male" ? 100 : 0);
  renderPilotPictures();
}

function renderPilotPictures() {
  $("#portrait-pictures").replaceChildren();
  if (!pilotPictures) return;
  const choice = (label, image, selected, select) => {
    const button = node("button", "picture-choice");
    button.type = "button";
    button.setAttribute("aria-pressed", String(selected));
    button.setAttribute("aria-label", label);
    const picture = node("img");
    picture.src = image;
    picture.alt = "";
    button.append(picture);
    button.onclick = () => { select(); renderPilotPictures(); };
    return button;
  };
  const portraits = pilotPictures.portraits;
  for (const [index, portrait] of portraits.entries()) {
    $("#portrait-pictures").append(choice(`${portrait.gender} ${index % 5 + 1}`, portrait.image,
      Number($("#pilot-face").value) === portrait.face, () => {
        $("#pilot-face").value = portrait.face;
        $("#pilot-gender").value = portrait.gender;
      }));
  }
  renderPilotArtwork();
}

async function loadPilotPictures() {
  if (pilotPictures) return;
  if (!state.api_features?.includes("pilot-options")) {
    throw new Error("Restart the dashboard after exiting the game to load pilot pictures. This backend is older than the page.");
  }
  $("#pilot-picture-status").textContent = "Loading original client portraits and gear pictures...";
  pilotPictures = await request("/api/pilot-options");
  $("#pilot-picture-status").textContent = "Original client portraits and native gear armor pictures.";
  renderPilotPictures();
}

function renderStartup(servers) {
  const startup = servers.startup;
  $("#startup-progress").hidden = !startup?.steps.length || !["starting", "failed"].includes(servers.state);
  if (!startup?.steps.length) return;
  $("#startup-bar").max = startup.total;
  $("#startup-bar").value = startup.completed;
  $("#startup-label").textContent = `${servers.state === "starting" ? "Startup" : "Last startup"}: ${startup.completed}/${startup.total} milestones`;
  const maps = startup.maps;
  $("#startup-detail").textContent = `${startup.elapsed_seconds.toFixed(1)}s elapsed / World maps loaded: ${maps.field_loaded} / NPC maps loaded: ${maps.npc_loaded} / NPC connections: ${maps.npc_connected}/${maps.npc_expected ?? "waiting for map count"}`;
  $("#startup-steps").replaceChildren();
  for (const step of startup.steps) {
    const item = node("li", "startup-step");
    const status = step.state === "ready" ? "ready" : step.state === "failed" ? "blocked" : "pending";
    const description = node("div");
    description.append(node("strong", "", step.name), node("p", "hint", step.detail));
    item.append(node("span", `status ${status}`, step.state.toUpperCase()), description);
    $("#startup-steps").append(item);
  }
}

function renderDisplay(runtimeOnly = false) {
  const available = state.display && Array.isArray(state.display_resolutions) && Array.isArray(state.display_modes);
  $("#display-mode").disabled = !available;
  $("#save-display").disabled = !available;
  if (!available) {
    $("#display-resolution").disabled = true;
    $("#display-status").textContent = "Dashboard update pending. Exit the game normally, then close and reopen the dashboard to load display controls. Refreshing this page alone does not update the running backend.";
    return;
  }
  if (!displayDirty && !runtimeOnly) {
    for (const [selector, entries, value] of [
      ["#display-mode", state.display_modes, state.display.mode],
      ["#display-resolution", state.display_resolutions, state.display.resolution],
    ]) {
      $(selector).replaceChildren(...entries.map((entry) => {
        const option = node("option", "", selector === "#display-mode"
          ? entry[0].toUpperCase() + entry.slice(1) : entry.replace("x", " \u00d7 "));
        option.value = entry;
        return option;
      }));
      $(selector).value = value;
    }
  }
  $("#display-resolution").disabled = $("#display-mode").value === "borderless";
  const saved = state.display.mode === "borderless" ? "borderless, desktop resolution"
    : `${state.display.mode}, ${state.display.resolution}`;
  const requested = state.client.requested_display;
  $("#display-status").textContent = `Saved for next launch: ${saved}.`
    + (requested ? ` Last launch requested: ${requested.mode || "windowed"}`
      + (requested.mode === "borderless" ? ", desktop resolution." : `, ${requested.resolution}.`) : "");
}

function render(liveOnly = false) {
  const world = state.worlds.find((entry) => entry.id === state.selected_world);
  const pilot = state.pilots.find((entry) => entry.id === state.selected_pilot);
  const character = state.game.characters.find((entry) => entry.profile_id === state.selected_pilot);
  if (!liveOnly) {
    renderSelect("#pilot-select", state.pilots, state.selected_pilot, "Choose a profile");
    $("#home-world-name").textContent = world.name;
    $("#pilot-count").textContent = state.pilots.length;
    $("#active-pilot-name").textContent = character?.name ?? pilot?.name ?? "Choose your pilot";
    $("#play-pilot-name").textContent = character?.name ?? pilot?.name ?? "No pilot selected";
    $("#play-pilot-detail").textContent = character
      ? `${character.gear} / level ${character.level} / ${amount(character.spi)} SPI`
      : pilot ? `${pilot.gear} / launcher profile` : "Create a profile under Pilots & saves to get started.";
    $("#play-world-name").textContent = world.name;
    $("#context-pilot-art").dataset.pilotArt = state.selected_pilot ?? "";
    $("#play-pilot-art").dataset.pilotArt = state.selected_pilot ?? "";
    $("#pilot-summary").textContent = character
      ? `${character.gear} / ${character.faction} / level ${character.level} / game save`
      : pilot ? `${pilot.gear} / ${pilot.faction} / launcher profile`
      : "No pilot profiles. Create a profile under Pilots & saves.";
    $("#world-kind").textContent = "HOME WORLD";
    const blocked = state.runtime.checks.filter((check) => check.status === "blocked");
    $("#launch-reason").textContent = blocked.length
      ? `${blocked.length} prerequisite check(s) blocked. Open Server & panel for details.`
      : state.game.ready
        ? pilot && !character ? "Create a game pilot under Pilots & saves before launching. A launcher profile alone cannot enter the game."
          : "Launch the original client with your selected pilot and display settings."
        : "Prepare the local runtime in Server & panel before launching.";
  }
  const servers = state.servers;
  const rewardRatesAvailable = state.api_features?.includes("world-reward-rates");
  $("#rates-fields").disabled = !rewardRatesAvailable;
  $("#rates-applied").textContent = !rewardRatesAvailable
    ? "Close and reopen the dashboard after exiting the game to load working XP/drop/SPI controls. Refreshing this page alone does not update the backend."
    : ["starting", "running"].includes(servers.state) && servers.rates
      ? `Current server run: ${servers.rates.experience}\u00d7 XP / ${servers.rates.drops}\u00d7 drops / ${servers.rates.spi}\u00d7 SPI. Saved changes wait for a restart.`
      : ["detected", "unknown", "stopping"].includes(servers.state)
        ? "Active multipliers cannot be confirmed until a managed server start. Stop all servers, then start with the saved settings."
        : "Servers are stopped. Saved reward multipliers apply on the next local start.";
  renderEventControls();
  if (["#events", "#happy-hour"].includes(location.hash) && !eventData && !eventLoading && !eventTimer) loadEvents();
  const npc = servers.npc;
  const populationMaximum = state.npc_limits?.population ?? 2;
  $("#npc-update-status").hidden = populationMaximum >= 50;
  $("#npc-update-status").textContent = `This running dashboard supports population up to ${populationMaximum}\u00d7. Exit the game normally, then close and reopen the dashboard to unlock 50\u00d7. Refreshing this page alone does not update the backend.`;
  $("#npc-applied").textContent = ["starting", "running"].includes(servers.state) && npc
    ? `Current server run: ${npc.respawn_speed}\u00d7 respawn speed / ${npc.population}\u00d7 population. Saved changes wait for a restart.`
    : "Servers are stopped. Saved NPC settings apply on the next local start.";
  $("#refresh-market").disabled = world.kind !== "local" || !state.game.ready;
  const missionCreditsAvailable = state.api_features?.includes("mission-credits");
  $("#refresh-mission-credits").disabled = !missionCreditsAvailable || world.kind !== "local" || !state.game.ready;
  if (!state.api_features?.includes("pilot-options")) $("#pilot-picture-status").textContent = "Restart the dashboard after exiting the game to load native pilot pictures.";
  if (!missionCreditsAvailable) $("#mission-credit-status").textContent = "Restart the dashboard after exiting the game to load mission credit controls.";
  const auctionAvailable = state.api_features?.includes("destruction-auction");
  $("#refresh-destruction-auction").disabled = !auctionAvailable || world.kind !== "local" || !state.game.ready;
  $("#save-destruction-auction").disabled = !auctionAvailable || !auctionLoaded || world.kind !== "local" || !state.game.ready || servers.state !== "stopped";
  if (!auctionAvailable) $("#destruction-auction-status").textContent = "Restart the dashboard after exiting the game to load destruction-auction controls. The running backend is older than this page.";
  if (!missionCreditsAvailable || world.kind !== "local" || !state.game.ready) $("#save-mission-credits").disabled = true;
  const clientActive = ["starting", "running"].includes(state.client.state)
    || Boolean(state.client.pid && state.client.exit_code === null);
  const setupActive = state.installation?.status === "in_progress";
  const recovery = Boolean(state.portable_saves?.recovery_required);
  const away = state.multiplayer?.away;
  const interlocked = setupActive || recovery || away?.active;
  const active = ["starting", "running", "stopping", "detected", "unknown"].includes(servers.state) || clientActive;
  renderInstallation();
  renderMultiplayer();
  const portable = state.api_features?.includes("portable-saves");
  $("#portable-status").textContent = portable ? state.portable_saves.message
    : "Restart the dashboard backend after exiting the game to load portable checkpoint support.";
  $("#export-save").disabled = !portable || active || interlocked || !character || !state.game.ready || world.kind !== "local";
  for (const id of ["import-save-file", "import-save"]) {
    $(`#${id}`).disabled = !portable || active || interlocked || !state.game.ready || world.kind !== "local";
  }
  $("#import-recovery").hidden = !recovery;
  $("#resume-import").disabled = $("#cancel-import").disabled = active || setupActive || !recovery;
  $("#shutdown").disabled = setupActive;
  $("#telemetry-panel").textContent = "Connected";
  $("#telemetry-panel").className = "telemetry-ready";
  $("#telemetry-server").textContent = servers.state;
  $("#telemetry-server").className = servers.state === "running" ? "telemetry-ready" : "";
  $("#telemetry-client").textContent = state.client.state;
  $("#telemetry-client").className = clientActive ? "telemetry-ready" : "";
  $("#runtime-indicator").textContent = `SERVER ${servers.state.toUpperCase()}`;
  $("#runtime-indicator").className = `status ${servers.state === "running" ? "ready" : servers.state === "failed" ? "blocked" : "pending"}`;
  $("#play-npc-summary").textContent = ["starting", "running"].includes(servers.state) && npc
    ? `Local runtime ${servers.state}. ${npc.population}\u00d7 NPC population / ${npc.respawn_speed}\u00d7 respawn speed.`
    : `Local runtime ${servers.state}. Open Server & panel for startup and process details.`;
  $("#server-status").textContent = servers.state.toUpperCase();
  $("#server-status").className = `status ${servers.state === "running" ? "ready" : servers.state === "failed" ? "blocked" : "pending"}`;
  $("#server-message").textContent = servers.error || (state.multiplayer?.guests > 0
    ? "A guest session is still active. Ask the guest to exit and return before stopping the servers."
    : servers.prepared ? servers.message : "Local runtime setup has not been prepared. See the README before starting servers.");
  renderStartup(servers);
  $("#start-servers").disabled = active || interlocked || !servers.prepared || !state.game.ready || world.kind !== "local";
  const serverRecovery = state.api_features?.includes("server-recovery");
  $("#stop-servers").textContent = serverRecovery ? "Stop all game servers" : "Stop local servers";
  $("#stop-servers").disabled = clientActive || setupActive || state.multiplayer?.guests > 0
    || (!serverRecovery && state.multiplayer?.hosting) || !["starting", "running", "failed", "detected", "unknown"].includes(servers.state);
  $("#restart-servers").disabled = !serverRecovery || clientActive || interlocked || state.multiplayer?.guests > 0
    || !servers.prepared || world.kind !== "local" || ["starting", "stopping"].includes(servers.state);
  $("#launch-client").disabled = away?.active
    ? clientActive || away.stage !== "playing" || away.recovery_required
    : interlocked || clientActive || servers.state !== "running" || !character || !state.game.ready || world.kind !== "local";
  $("#pilot-select").disabled = Boolean(away?.active);
  $("#create-game-pilot-help").hidden = !pilot || Boolean(character) || !state.game.ready;
  $("#client-message").textContent = state.client.message;
  renderDisplay(liveOnly);
  $("#server-processes").replaceChildren();
  for (const process of servers.processes) {
    $("#server-processes").append(node("li", "", `${process.name}${process.port ? ` / TCP ${process.port}` : ""} / PID ${process.pid} / ${process.exit_code === null ? "alive" : `exit ${process.exit_code}`}`));
  }
  for (const process of servers.detected || []) {
    $("#server-processes").append(node("li", "", `${process.name} / PID ${process.pid} / detected from this installation`));
  }
  for (const edit of document.querySelectorAll("[data-pilot-edit]")) {
    edit.disabled = interlocked || world.kind !== "local" || (edit.dataset.pilotEdit === "saved" && (clientActive || !state.game.ready));
  }
  clearTimeout(pollTimer);
  if (active || away?.active || state.multiplayer?.hosting) pollTimer = setTimeout(pollServers, servers.state === "starting" ? 1000 : 3000);
  renderMapSupport();
  renderInventoryEditorState();
  if (liveOnly) return;

  $("#pilot-list").replaceChildren();
  if (!state.pilots.length) {
    const empty = node("article", "card");
    empty.append(node("h3", "", "Your first pilot starts here"), node("p", "muted", "Create a launcher profile. No game account or character is created yet."));
    $("#pilot-list").append(empty);
  }
  for (const entry of state.pilots) {
    const saved = state.game.characters.find((character) => character.profile_id === entry.id);
    const card = node("article", `card profile-card ${entry.id === state.selected_pilot ? "selected" : ""}`);
    const emblem = pilotArtwork(entry.id);
    const description = node("div", "profile-description");
    description.append(
      node("h3", "", saved?.name ?? entry.name),
      node("p", "muted", saved ? `${saved.gear} / ${saved.faction} / level ${saved.level} / ${saved.gender ?? "Unknown"}` : `${entry.gear} / ${entry.faction} / ${entry.gender ?? "Male"}`),
      node("small", "hint", saved ? "REAL LOCAL GAME SAVE" : "LAUNCHER PROFILE / NO GAME SAVE"),
    );
    if (saved) description.append(node("p", "pilot-funds",
      `${amount(saved.spi)} SPI / ${amount(saved.war_points)} WP / ${amount(saved.cash)} credits / ${amount(saved.experience)} XP`));
    const buttons = node("div", "profile-actions");
    const select = node("button", "secondary", entry.id === state.selected_pilot ? "Selected" : "Select");
    select.disabled = entry.id === state.selected_pilot;
    select.onclick = () => perform(() => action("select", { selected_pilot: entry.id }));
    const remove = node("button", "quiet danger", "Delete");
    remove.disabled = Boolean(saved);
    if (saved) remove.title = "Game-pilot deletion is not implemented; your save is protected.";
    remove.onclick = () => {
      if (confirm(`Delete launcher profile "${entry.name}"? This does not delete a game character.`)) {
        perform(async () => { await action("pilot.delete", { id: entry.id }); notify("Launcher profile deleted."); });
      }
    };
    buttons.append(select, remove);
    const edit = node("button", "quiet", "Edit");
    edit.dataset.pilotEdit = saved ? "saved" : "profile";
    edit.disabled = world.kind !== "local" || (Boolean(saved) && (clientActive || !state.game.ready));
    edit.onclick = () => perform(async () => {
      fillPilot(entry, saved);
      $("#pilot-form").scrollIntoView({behavior: "smooth", block: "nearest"});
      await loadPilotPictures();
    });
    buttons.append(edit);
    if (!saved) {
      const create = node("button", "primary", "Create game pilot");
      create.disabled = !state.game.ready;
      create.title = state.game.error || "Create a real tutorial character with starter equipment.";
      create.onclick = () => {
        if (!confirm(`Create a real ${entry.gear} game pilot named "${entry.name}"? It starts in the tutorial; nation is chosen in game.`)) return;
        perform(async () => {
          await action("pilot.create_game", { id: entry.id });
          notify("Game pilot and starter equipment created. Gameplay launch is still pending.");
        });
      };
      buttons.append(create);
    }
    card.append(emblem, description, buttons);
    $("#pilot-list").append(card);
  }

  if (!worldDirty) fillWorld(world);
  $("#checks").replaceChildren();
  for (const check of state.runtime.checks) {
    const row = node("article", "card check");
    const detail = node("div");
    detail.append(node("h3", "", check.name), node("p", "muted", check.detail));
    row.append(node("span", `status ${check.status}`, check.status.toUpperCase()), detail);
    $("#checks").append(row);
  }
  renderPilotArtwork();
  $("#network").textContent = state.network.error
    ? `Network detection failed: ${state.network.error}`
    : `Detected LAN addresses: ${state.network.addresses.join(", ") || "none"}`;
  const currentInventory = `${state.selected_world}:${state.selected_pilot}:${character?.id}:${state.game.ready}`;
  if (["#inventory", "#workshop", "#gears"].includes(location.hash) && currentInventory !== inventoryKey) loadInventory();
}

function renderMapSupport() {
  if (!state.api_features?.includes("map-tracking")) {
    $("#map-status").textContent = "Live tracking requires the updated dashboard backend. Exit the game normally, then close and reopen the dashboard. Refreshing this page alone cannot update the backend.";
    $("#refresh-map").disabled = true;
    return;
  }
  if (typeof syncMapContext === "function") {
    syncMapContext();
    return;
  }
  if (mapScript) return;
  mapScript = document.createElement("script");
  mapScript.src = "/map.js";
  mapScript.onload = () => syncMapContext();
  mapScript.onerror = () => {
    $("#map-status").textContent = "The live map interface could not load. Refresh the dashboard to retry.";
    mapScript.remove();
    mapScript = null;
  };
  document.head.append(mapScript);
}

async function pollServers() {
  if (panelClosed) return;
  if (busy) {
    pollTimer = setTimeout(pollServers, 1000);
    return;
  }
  try {
    const revision = stateRevision;
    const lightweight = state.api_features?.includes("live-status");
    const [updated, multiplayer] = await Promise.all([
      request(lightweight ? "/api/live" : "/api/state"),
      state.api_features?.includes("multiplayer-sessions") ? request("/api/multiplayer") : Promise.resolve(null),
    ]);
    if (multiplayer) updated.multiplayer = multiplayer;
    if (panelClosed) return;
    if (busy || revision !== stateRevision) {
      pollTimer = setTimeout(pollServers, 1000);
      return;
    }
    const stopped = state.servers.state !== "stopped" && updated.servers.state === "stopped";
    state = lightweight ? {...state, ...updated} : updated;
    render(true);
    if (stopped) refreshChecks();
  } catch (error) {
    if (panelClosed) return;
    $("#telemetry-panel").textContent = "Unavailable";
    $("#telemetry-panel").className = "";
    $("#error").textContent = `Server status could not be refreshed: ${error.message}`;
    $("#error").hidden = false;
    pollTimer = setTimeout(pollServers, 5000);
  }
}

async function controlServers(name) {
  if (name !== "server.stop_all" && !state.api_features?.includes("home-world")) {
    throw new Error("Close and reopen the dashboard after exiting the game to load automatic home-world hosting.");
  }
  stateRevision++;
  const previous = state.servers.state;
  state = {...state, ...await request("/api/servers/action", {action: name, data: {}})};
  render(true);
  if (previous !== "stopped" && state.servers.state === "stopped") refreshChecks();
}

$("#start-servers").onclick = () => perform(() => state.api_features?.includes("server-recovery")
  ? controlServers("server.start") : action("server.start", {}));
$("#stop-servers").onclick = () => {
  if (!confirm("Stop all game servers and end idle hosting? Exit the game first. SQL and unrelated processes will be left running.")) return;
  perform(() => state.api_features?.includes("server-recovery") ? controlServers("server.stop_all") : action("server.stop", {}));
};
$("#restart-servers").onclick = () => {
  if (!confirm("Stop all game servers from this installation, then restart using the saved world settings? Exit the game first.")) return;
  perform(() => controlServers("server.restart"));
};
$("#launch-client").onclick = () => perform(() => action("client.launch", {}));

function renderMultiplayer() {
  const available = state.api_features?.includes("home-world");
  const multiplayer = state.multiplayer;
  const away = multiplayer?.away;
  const clientActive = ["starting", "running"].includes(state.client.state)
    || Boolean(state.client.pid && state.client.exit_code === null);
  $("#multiplayer-mode").textContent = away?.active ? "AWAY" : multiplayer?.hosting ? "HOSTING" : "SOLO";
  $("#multiplayer-mode").className = `status ${away?.error || away?.overdue ? "blocked" : "ready"}`;
  const age = away?.checkpoint_age_seconds;
  $("#multiplayer-status").textContent = !available
    ? "Restart the dashboard backend to load paired multiplayer support."
    : away?.active
      ? away.stage === "joining"
        ? `Join not finished. Your pilot has not played on this host. Retry the connection or cancel the join to keep your local save. ${away.error || ""}`
        : `Away session (${away.stage}) / last durable local checkpoint ${Math.floor(age)}s ago. ${!clientActive ? "The game client is closed, but this session remains paired until you return to solo. " : ""}${away.error || (away.recovery_required ? "Recovery required: reconnect or return to solo; automatic replication is paused." : away.notice || (away.overdue ? "OVERDUE: recent host progress is not backed up locally." : "Local save protected; automatic replication active."))}`
      : away?.notice || (multiplayer?.hosting
        ? `${multiplayer.guests} connected guest(s). Friend connections use TCP 15105.`
        : "Start game servers to play at home and accept friend connections.");
  $("#host-join-address").value = state.network?.addresses?.[0] || multiplayer?.invitation?.address || "";
  $("#host-share").hidden = !multiplayer?.hosting;
  const locked = !available || state.installation?.status === "in_progress" || state.portable_saves?.recovery_required;
  $("#join-world").disabled = locked || away?.active || multiplayer?.guests > 0 || clientActive || !["stopped", "running"].includes(state.servers.state) || !state.selected_pilot || !state.game.ready;
  const joinHint = $("#join-hint");
  joinHint.textContent = clientActive ? "Exit the game before joining."
    : away?.stage === "joining" ? "Finish or cancel the current join before joining another host."
    : away?.active ? "Return to solo before joining another host." : "";
  joinHint.hidden = !joinHint.textContent;
  $("#sync-away").disabled = locked || !away?.active || away.stage !== "playing";
  $("#resume-away").disabled = locked || !away?.recovery_required || clientActive;
  $("#leave-away").disabled = locked || !away?.active || clientActive;
  $("#leave-away").textContent = away?.stage === "joining" ? "Cancel join (keep local save)" : "Return to solo";
  $("#recover-away").disabled = locked || !away?.active || clientActive;
  $("#recover-away").hidden = away?.stage === "joining";
  $("#away-controls").hidden = !away?.active;
  $("#resume-away").hidden = !away?.recovery_required;
}

async function joinWorld() {
  const address = $("#join-address").value.trim();
  if (!address) throw new Error("Enter the host IP address or domain name.");
  if (state.servers.state !== "stopped") {
    await action("server.stop", {});
    const deadline = Date.now() + 120000;
    while (state.servers.state !== "stopped") {
      if (state.servers.state === "failed") throw new Error(state.servers.error || "Local servers could not stop.");
      if (Date.now() >= deadline) throw new Error("Local servers did not stop in time. Check Server & panel before joining.");
      await new Promise(resolve => setTimeout(resolve, 500));
      state = {...state, ...await request("/api/live")};
      render(true);
    }
  }
  await action("multiplayer.join", {address});
}
$("#join-world").onclick = () => perform(() => joinWorld());
$("#sync-away").onclick = () => perform(() => action("multiplayer.sync", {}));
$("#resume-away").onclick = () => perform(() => action("multiplayer.resume", {}));
$("#leave-away").onclick = () => perform(() => action("multiplayer.leave", {}));
$("#recover-away").onclick = () => {
  if (confirm("Return using only the last checkpoint received on this PC? Progress not received from the host cannot be recovered while it is unavailable.")) {
    perform(() => action("multiplayer.leave", {disconnected: true}));
  }
};

function renderInstallation() {
  const available = state.api_features?.includes("installation");
  const setup = state.installation;
  const installing = setup?.status === "in_progress";
  $("#installation-state").textContent = (setup?.status ?? "unavailable").replaceAll("_", " ").toUpperCase();
  $("#installation-state").className = `status ${setup?.status === "ready" ? "ready" : setup?.status === "failed" ? "blocked" : "pending"}`;
  $("#installation-message").textContent = available ? setup.message
    : "Restart the dashboard backend after exiting the game to load installation support.";
  $("#installation-stage").textContent = setup ? `Stage: ${setup.stage} / ${setup.code}` : "";
  const active = state.servers.state !== "stopped" || ["starting", "running"].includes(state.client.state)
    || Boolean(state.client.pid && state.client.exit_code === null);
  const locked = !available || installing || active || state.portable_saves?.recovery_required
    || state.multiplayer?.away?.active || state.multiplayer?.hosting;
  $("#check-installation").disabled = locked;
  $("#install-runtime").disabled = locked;
  const recovery = state.api_features?.includes("sql-recovery-v1");
  $("#repair-sql").disabled = locked || !recovery;
  $("#remove-sql").disabled = locked || !state.api_features?.includes("sql-instance-removal-v1");
  $("#reset-databases").disabled = locked || !recovery
    || ["sql_damaged", "sql_partial"].includes(setup?.code);
  $("#sql-installer-path").disabled = installing;
  if (installing && !installationTimer) installationTimer = setTimeout(pollInstallation, 1000);
}

async function pollInstallation() {
  installationTimer = undefined;
  if (panelClosed) return;
  try {
    state.installation = await request("/api/installation");
    render(true);
    if (state.installation.status !== "in_progress") {
      state = await request("/api/state");
      render();
    }
  } catch (error) {
    $("#installation-message").textContent = `Setup status could not be refreshed: ${error.message}`;
    $("#error").textContent = error.message;
    $("#error").hidden = false;
    installationTimer = setTimeout(pollInstallation, 5000);
  }
}

$("#check-installation").onclick = () => perform(() => action("installation.check", {}));
$("#install-runtime").onclick = () => perform(() => action("installation.start", {
  approve_uac: true,
  sql_installer: $("#sql-installer-path").value.trim() || null,
}));
$("#repair-sql").onclick = () => {
  if (!confirm("Open the signed Microsoft SQL Express setup? Select Maintenance > Repair for the dedicated OPENRIVALS instance, then check setup again. This does not reset databases.")) return;
  perform(() => action("installation.repair", {}));
};
$("#remove-sql").onclick = () => {
  const confirmation = prompt("Microsoft Setup will remove only the OPENRIVALS SQL engine. All its pilots, items and progress may become unrecoverable. Other SQL instances are not targeted. Type REMOVE OPENRIVALS SQL to continue.");
  if (confirmation !== "REMOVE OPENRIVALS SQL") return;
  perform(() => action("installation.remove", {confirmation}));
};
$("#reset-databases").onclick = () => {
  const confirmation = prompt("This permanently deletes ALL OpenRivals SQL pilots, items and progress. Type ERASE OPENRIVALS DATABASES to continue.");
  if (confirmation !== "ERASE OPENRIVALS DATABASES") return;
  perform(() => action("installation.reset", {confirmation}));
};

$("#export-save").onclick = () => perform(async () => {
  const response = await fetch("/api/saves/export", {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Panel-Token": token},
    body: JSON.stringify({pilot_id: state.selected_pilot}),
  });
  if (!response.ok) throw new Error((await response.json()).error || `Export failed (${response.status}).`);
  const url = URL.createObjectURL(await response.blob());
  const download = document.createElement("a");
  download.href = url;
  download.download = `OpenRivals-${state.selected_pilot}.json`;
  download.hidden = true;
  document.body.append(download);
  download.click();
  download.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  notify("Portable checkpoint stored locally; browser download requested.");
});
$("#import-save-form").onsubmit = (event) => {
  event.preventDefault();
  const file = $("#import-save-file").files[0];
  if (!file) return;
  perform(async () => {
    if (!file.size || file.size > 32 * 1024 * 1024 + 4096) throw new Error("Choose a checkpoint up to 32 MiB.");
    const response = await fetch("/api/saves/import", {
      method: "POST", headers: {"Content-Type": "application/json", "X-Panel-Token": token}, body: file,
    });
    const updated = await response.json();
    if (!response.ok) {
      state = await request("/api/state");
      render();
      throw new Error(updated.error || `Import failed (${response.status}).`);
    }
    state = updated;
    render();
    fillPilot(null);
    $("#import-save-file").value = "";
    notify("Portable pilot imported and checkpoint published.");
  });
};
$("#resume-import").onclick = () => perform(() => action("saves.resume", {}));
$("#cancel-import").onclick = () => perform(() => action("saves.cancel", {}));

async function loadInventory() {
  const generation = ++inventoryRequest;
  inventoryController?.abort();
  inventoryController = null;
  const context = `${state.selected_world}:${state.selected_pilot}`;
  if (inventoryContext !== context) inventoryCharacterId = null;
  inventoryContext = context;
  const character = state.game.characters.find((entry) => entry.profile_id === state.selected_pilot);
  inventoryKey = `${state.selected_world}:${state.selected_pilot}:${character?.id}:${state.game.ready}`;
  const message = $("#inventory-message");
  $("#refresh-inventory").disabled = false;
  $("#inventory-empty-title").textContent = "Loading inventory...";
  $("#inventory-empty").hidden = false;
  $("#inventory-content").hidden = true;
  $("#inventory-tooltip").hidden = true;
  inventoryData = null;
  inventorySelection = null;
  $("#inventory-edit-card").hidden = true;
  $("#inventory-gallery").replaceChildren();
  renderWorkshop();
  if (!state.game.ready) {
    $("#inventory-empty-title").textContent = "Inventory unavailable";
    message.textContent = state.game.error;
    return;
  }
  message.textContent = "Reading your pilot's game inventory...";
  const controller = new AbortController();
  inventoryController = controller;
  $("#refresh-inventory").disabled = true;
  try {
    if (!state.api_features?.includes("account-inventory")) throw new Error("Close and reopen the dashboard to load account gear slots.");
    const query = inventoryCharacterId === null ? "" : `?character_id=${inventoryCharacterId}`;
    const result = await request(`/api/inventory${query}`, undefined, controller.signal);
    if (generation !== inventoryRequest) return;
    if (!result.character) {
      $("#inventory-empty-title").textContent = "Choose a game pilot";
      message.textContent = "Choose an active pilot above, then create its game character under Pilots & profiles.";
      return;
    }
    $("#inventory-title").textContent = `${result.character.name} / ${result.character.gear} / level ${result.character.level}`;
    inventoryData = result;
    inventoryCharacterId = result.character.id;
    renderInventorySlots();
    const typeFilter = $("#inventory-type");
    const selectedType = typeFilter.value;
    typeFilter.replaceChildren(new Option("All types", "all"));
    const kinds = [...new Set([...result.items, ...result.warehouse].map((item) => item.kind))];
    kinds.sort((a, b) => itemType(a).localeCompare(itemType(b)));
    for (const kind of kinds) typeFilter.add(new Option(itemType(kind), String(kind)));
    if (kinds.some((kind) => String(kind) === selectedType)) typeFilter.value = selectedType;
    renderInventoryItems();
    renderInventoryEditorState();
    renderWorkshop();
    if (location.hash === "#gears") loadProgression();
    $("#inventory-empty").hidden = true;
    $("#inventory-content").hidden = false;
  } catch (error) {
    if (generation === inventoryRequest) {
      inventoryData = null;
      $("#inventory-empty-title").textContent = "Inventory could not be loaded";
      message.textContent = `Inventory could not be read: ${error.message}`;
      $("#workshop-status").textContent = message.textContent;
      $("#progression-status").textContent = message.textContent;
    }
  } finally {
    if (generation === inventoryRequest) {
      inventoryController = null;
      $("#refresh-inventory").disabled = false;
    }
  }
}

function renderInventorySlots() {
  const {characters, character, max_characters: maximum} = inventoryData;
  $("#inventory-slot-count").textContent = `${characters.length} / ${maximum} occupied`;
  $("#inventory-slots").replaceChildren();
  for (const entry of characters) {
    const button = node("button", "inventory-character");
    button.type = "button";
    button.dataset.characterId = String(entry.id);
    button.setAttribute("aria-pressed", String(entry.id === character.id));
    button.append(node("span", "eyebrow", entry.gear), node("strong", "", entry.name),
      node("span", "hint", `Level ${entry.level} / ${entry.faction}`));
    if (entry.profile_id === state.selected_pilot) button.append(node("span", "hint", "Primary profile character"));
    button.onclick = () => {
      inventoryCharacterId = entry.id;
      loadInventory();
    };
    $("#inventory-slots").append(button);
  }
  for (let index = characters.length; index < maximum; index++) {
    const empty = node("div", "inventory-character inventory-character-empty");
    empty.append(node("span", "eyebrow", "AVAILABLE SLOT"), node("strong", "", "No character"),
      node("span", "hint", "Create another character in the native client."));
    $("#inventory-slots").append(empty);
  }
}

function itemType(kind) {
  return itemTypes[kind] ?? (Number.isInteger(kind) ? `Type ${kind}` : "Unknown type");
}

function renderNativeItemText(target, text) {
  target.replaceChildren();
  let color = "";
  let start = 0;
  for (const match of text.matchAll(/\\([rgbycmweqaptln])/g)) {
    if (match.index > start) target.append(node("span", color ? `native-color-${color}` : "", text.slice(start, match.index)));
    if (match[1] === "n") target.append("\n");
    else color = color === match[1] ? "" : match[1];
    start = match.index + match[0].length;
  }
  if (start < text.length) target.append(node("span", color ? `native-color-${color}` : "", text.slice(start)));
}

function hasItemQuantity(item) {
  return item.countable === true || item.has_charges === true;
}

function showItemDetails(item, target) {
  const tooltip = $("#inventory-tooltip");
  tooltip.replaceChildren(node("h3", "", item.name || `Item #${item.item_id}`));
  if (item.icon) {
    const picture = node("img", "catalogue-preview-icon");
    picture.src = item.icon;
    picture.alt = item.name || `Item #${item.item_id}`;
    tooltip.prepend(picture);
  }
  tooltip.append(node("p", "eyebrow", itemType(item.kind)));
  if (item.description) {
    const description = node("p", "item-description");
    renderNativeItemText(description, item.description);
    tooltip.append(description);
  }
  const details = node("dl", "item-stats");
  const gears = [["B-Gear", 15], ["M-Gear", 240], ["A-Gear", 3840], ["I-Gear", 61440]]
    .filter(([, mask]) => item.required_gear & mask).map(([name]) => name);
  const values = [
    ["Quantity", hasItemQuantity(item) ? item.quantity : undefined], ["Enchants", item.enchants],
    ["Required level", item.required_level], ["Supported gears", gears.join(" / ") || undefined],
    ["Base ability (min)", item.ability_min], ["Base ability (max)", item.ability_max],
    ["Weight", item.weight], ["Base hit rate", item.hit_rate], ["Base defense", item.defense],
    ["Range", item.range], ["Base endurance", item.endurance], ["Reattack time (ms)", item.reattack_ms],
    ["Shots", item.shots], ["Volleys", item.volleys], ["Base price", item.base_price],
  ];
  for (const [label, value] of values) {
    if (value === undefined || value === null || (value === 0 && !["Quantity", "Enchants"].includes(label))) continue;
    details.append(node("dt", "", label), node("dd", "", typeof value === "string" ? value
      : Number.isInteger(value) ? value.toLocaleString() : Number(value.toFixed(4)).toLocaleString()));
  }
  tooltip.append(details);
  if (item.icon_error) tooltip.append(node("p", "hint", `Picture unavailable: ${item.icon_error}`));
  tooltip.hidden = false;
  const bounds = target.getBoundingClientRect();
  tooltip.style.left = `${Math.max(12, Math.min(bounds.left, window.innerWidth - tooltip.offsetWidth - 12))}px`;
  tooltip.style.top = `${Math.max(12, Math.min(bounds.bottom + 8, window.innerHeight - tooltip.offsetHeight - 12))}px`;
}

function itemTile(item) {
  const tile = node("button", `item-tile ${item.wear ? "is-equipped" : ""}`);
  tile.type = "button";
  tile.setAttribute("aria-label", `${item.name || `Item #${item.item_id}`}${hasItemQuantity(item) ? `, quantity ${item.quantity}` : ""}${item.wear ? ", equipped" : ""}`);
  if (item.icon) {
    const image = node("img", "item-picture");
    image.src = item.icon;
    image.alt = "";
    tile.append(image);
  } else {
    tile.append(node("span", "missing-icon", "No picture"));
  }
  if (hasItemQuantity(item)) tile.append(node("span", "item-quantity", `x${item.quantity.toLocaleString()}`));
  tile.append(node("span", "item-name", item.name || `Item #${item.item_id}`));
  attachItemDetails(tile, item);
  return tile;
}

function attachItemDetails(target, item) {
  target.setAttribute("aria-describedby", "inventory-tooltip");
  for (const event of ["mouseenter", "click"]) target.addEventListener(event, () => showItemDetails(item, target));
  target.addEventListener("focus", () => requestAnimationFrame(() => {
    if (document.activeElement === target) showItemDetails(item, target);
  }));
  for (const event of ["mouseleave", "blur"]) target.addEventListener(event, () => { $("#inventory-tooltip").hidden = true; });
}

function renderInventoryItems() {
  if (!inventoryData) return;
  const {character, items: equipment} = inventoryData;
  const warehouse = $("#inventory-storage").value === "warehouse";
  const items = warehouse ? inventoryData.warehouse : cargoItems();
  $("#inventory-storage-title").textContent = warehouse ? `${character.name}'s warehouse` : "Cargo";
  $("#inventory-tooltip").hidden = true;
  $("#inventory-pilot").replaceChildren(
    node("h2", "", character.name),
    pilotArtwork(state.selected_pilot, "", character),
    node("p", "muted", `${character.gear} / ${character.faction}`),
    node("p", "", `Level ${character.level}`),
    pilotBalances(character),
    node("p", "hint", `${equipment.filter((item) => item.wear).length} equipped / ${equipment.filter((item) => !item.wear).length} cargo stacks / ${inventoryData.warehouse.length} warehouse stacks`),
  );
  renderPilotArtwork();
  $("#inventory-equipped").replaceChildren();
  for (const [slot, label] of equipmentSlots.entries()) {
    const container = node("div", "equipment-slot");
    container.append(node("h3", "hint", label));
    const equipped = equipment.filter((item) => item.wear && item.slot === slot);
    if (equipped.length) for (const item of equipped) container.append(itemTile(item));
    else container.append(node("div", "empty-slot", "Empty"));
    $("#inventory-equipped").append(container);
  }
  const term = $("#inventory-search").value.trim().toLowerCase();
  const type = $("#inventory-type").value;
  const filtered = items.filter((item) => (type === "all" || String(item.kind) === type)
    && `${item.name || ""} ${item.item_id}`.toLowerCase().includes(term));
  $("#inventory-count").textContent = `${filtered.length} of ${items.length} saved item slots`;
  $("#inventory-gallery").replaceChildren();
  for (const item of filtered) {
    const tile = itemTile(item);
    tile.classList.add("cargo-tile");
    tile.dataset.itemUid = item.id;
    tile.dataset.editable = String(!warehouse && item.editable === true);
    tile.title = !warehouse && item.editable ? "Select to edit this cargo item while offline" : "Inspect saved item";
    if (!warehouse && item.editable) tile.onclick = () => selectInventoryItem(item);
    if (item.enchants) tile.append(node("span", "cargo-enchants", `+${item.enchants}`));
    $("#inventory-gallery").append(tile);
  }
  if (!filtered.length) $("#inventory-gallery").append(node("p", "hint", items.length
    ? "No items match your filters." : warehouse ? "This warehouse compartment is empty." : "This character's cargo is empty."));
  if (!warehouse && !term && type === "all") renderFreeCargoSlots($("#inventory-gallery"));
  renderCargoCapacity("#inventory-capacity");
}

function renderFreeCargoSlots(target) {
  for (let index = 0; index < (inventoryData?.cargo?.free_slots ?? 0); index++) {
    const empty = node("div", "cargo-empty");
    empty.setAttribute("aria-hidden", "true");
    target.append(empty);
  }
}

function cargoItems() {
  return (inventoryData?.items ?? []).filter((item) => !item.wear && item.item_id !== 7000022);
}

function renderCargoCapacity(selector) {
  const target = $(selector);
  target.replaceChildren();
  const cargo = inventoryData?.cargo;
  if (!cargo) {
    target.append(node("p", "hint", inventoryData ? "Restart the dashboard backend to load cargo capacity." : "Reading saved cargo capacity..."));
    return;
  }
  for (const [label, value] of [["Cargo items", `${amount(cargo.cargo_used)} / ${amount(cargo.cargo_limit)}`],
    ["Free cargo slots", amount(cargo.free_slots)],
    ["Equipped weight / max", `${amount(cargo.weight)} / ${amount(cargo.max_weight)}`]]) {
    const metric = node("div", "cargo-metric");
    metric.append(node("span", "hint", label), node("strong", "", value));
    target.append(metric);
  }
  target.append(node("p", "hint cargo-capacity-note", cargo.weight_error
    || `Saved snapshot. Native load counts equipped items, not loose cargo. ${cargo.slots_used} / ${cargo.slot_limit} editor slots used, including equipment and SPI; expansions are not spent by the editor.`));
}

function renderWorkshopCargo() {
  renderCargoCapacity("#workshop-capacity");
  const target = $("#workshop-cargo");
  target.replaceChildren();
  const items = cargoItems();
  for (const item of items) {
    const tile = itemTile(item);
    tile.classList.add("cargo-tile");
    target.append(tile);
  }
  if (!items.length) target.append(node("p", "hint", inventoryData ? "This character's cargo is empty." : "Reading current cargo..."));
  renderFreeCargoSlots(target);
}

function inventoryEditorBlocker(profileId = state?.selected_pilot) {
  if (!state?.api_features?.includes("inventory-editor")) return "Close and reopen the dashboard to load inventory editing.";
  if (state.installation?.status === "in_progress") return "Wait for setup to finish before editing inventory.";
  if (state.portable_saves?.recovery_required || state.multiplayer?.away?.active) return "Finish save recovery or return to solo before editing inventory.";
  if (["running", "starting"].includes(state.client.state) || (state.client.pid && state.client.exit_code === null)) return "Exit the game before editing inventory.";
  if (state.servers.state !== "stopped" || state.multiplayer?.hosting) return "Use Stop all game servers in Server & panel before adding cargo.";
  if (!state.game.ready) return `Database unavailable: ${state.game.error || "refresh installation checks."}`;
  if (!state.game.characters.some(character => character.profile_id === profileId)) return "Select a pilot with a real game character.";
  return "";
}

function inventoryEditorAvailable() {
  return !inventoryEditorBlocker() && !inventoryViewBlocker();
}

function inventoryViewBlocker() {
  if (!inventoryData?.character || inventoryContext !== `${state.selected_world}:${state.selected_pilot}`) {
    return "Refresh inventory and select an account character before editing.";
  }
  if (location.hash === "#inventory" && $("#inventory-storage").value === "warehouse") return "Warehouse inspection is read-only. Switch to character equipment & cargo to edit cargo.";
  return "";
}

function renderInventoryEditorState() {
  const available = Boolean(inventoryEditorAvailable());
  const message = available ? `Offline editor ready for ${inventoryData.character.name}. Before/after portable checkpoints protect the entire account roster.`
    : inventoryEditorBlocker() || inventoryViewBlocker();
  $("#inventory-editor-status").textContent = message;
  $("#inventory-add-status").textContent = available ? "" : message;
  $("#inventory-add-fields").disabled = !available;
  $("#inventory-edit-fields").disabled = !available;
  for (const tile of document.querySelectorAll("#inventory-gallery .cargo-tile")) {
    tile.classList.toggle("is-editable", available && tile.dataset.editable === "true");
  }
  for (const control of document.querySelectorAll("#wallet-controls button, #wallet-controls input")) control.disabled = !available;
  $("#progression-fields").disabled = Boolean(inventoryEditorBlocker()) || !progressionData
    || progressionData.character.id !== inventoryData?.character.id;
  $("#staging-submit").disabled = !available || !stagedItems.size || !state.api_features?.includes("inventory-batch");
  updateStagingSummary();
}

function stageItem(item) {
  if (busy) return;
  if (!inventoryData?.character) { notify("Choose an account character before staging items."); return; }
  if (!stagedItems.has(item.item_id) && stagedItems.size >= 61) { notify("A manifest supports at most 61 item selections."); return; }
  const entry = stagedItems.get(item.item_id) ?? {item, quantity: 0};
  if (entry.quantity >= (item.countable ? 2000000000 : 61)) { notify("This staged item has reached its quantity limit."); return; }
  entry.quantity++;
  stagedItems.set(item.item_id, entry);
  renderStaging();
}

function updateStagingSummary() {
  const entries = [...stagedItems.values()];
  const valid = entries.every(({item, quantity}) => Number.isSafeInteger(quantity) && quantity > 0
    && quantity <= (item.countable ? 2000000000 : 61));
  const slots = entries.reduce((sum, {item, quantity}) => sum + (item.countable ? 1 : quantity), 0);
  $("#staging-count").textContent = `${entries.length} SELECTION${entries.length === 1 ? "" : "S"}`;
  $("#staging-summary").textContent = !entries.length ? "Your manifest is empty. Choose items from the catalogue."
    : !valid ? "Every quantity must be a positive whole number within its displayed limit."
    : `${amount(slots)} new cargo slots. The native 61-slot limit, including existing cargo, is checked atomically before delivery.`
      + (slots > 61 ? " Reduce this manifest: it exceeds the entire cargo capacity." : "");
  $("#staging-submit").disabled = !entries.length || !valid || slots > 61 || !inventoryEditorAvailable()
    || !state?.api_features?.includes("inventory-batch");
}

function renderStaging() {
  const grid = $("#staging-items");
  grid.replaceChildren();
  for (const [id, entry] of stagedItems) {
    const {item} = entry;
    const card = node("div", "staged-item");
    card.append(itemTile({...item, quantity: entry.quantity}));
    const label = node("label", "", item.countable ? "Stack quantity" : "Separate pieces");
    label.htmlFor = `staged-quantity-${id}`;
    const input = node("input");
    input.id = label.htmlFor;
    input.type = "number"; input.min = "1"; input.max = item.countable ? "2000000000" : "61";
    input.step = "1"; input.required = true; input.value = entry.quantity;
    input.oninput = () => {
      if (busy) { input.value = entry.quantity; return; }
      entry.quantity = Number(input.value);
      const badge = card.querySelector(".item-quantity");
      if (badge) badge.textContent = `x${amount(entry.quantity)}`;
      updateStagingSummary();
    };
    const shortcuts = node("div", "quantity-shortcuts");
    for (const increment of [10, 100, 1000, 100000]) {
      const button = node("button", "secondary", increment >= 1000 ? `+${increment / 1000}K` : `+${increment}`);
      button.type = "button";
      button.title = `Add ${amount(increment)} to this staged quantity`;
      button.disabled = increment >= Number(input.max);
      button.onclick = () => {
        if (busy) return;
        const quantity = entry.quantity + increment;
        if (!Number.isSafeInteger(quantity) || quantity > Number(input.max)) { notify(`Maximum quantity: ${amount(Number(input.max))}.`); return; }
        entry.quantity = quantity;
        renderStaging();
      };
      shortcuts.append(button);
    }
    const remove = node("button", "quiet danger", "Remove");
    remove.type = "button";
    remove.onclick = () => { if (!busy) { stagedItems.delete(id); renderStaging(); } };
    card.append(label, input, shortcuts, remove);
    grid.append(card);
  }
  for (let index = stagedItems.size; index < Math.max(12, Math.ceil(stagedItems.size / 4) * 4); index++) {
    const empty = node("div", "staging-empty");
    empty.setAttribute("aria-hidden", "true");
    grid.append(empty);
  }
  updateStagingSummary();
}

function renderWorkshop() {
  const character = inventoryData?.character;
  for (const selector of ["#workshop-character", "#progression-character"]) {
    renderSelect(selector, (inventoryData?.characters ?? []).map((entry) => ({
      id: entry.id, name: `${entry.name} / ${entry.gear} / level ${entry.level}`,
    })), character?.id, character ? null : "Choose a profile with a game character");
    $(selector).disabled = !character;
  }
  $("#workshop-status").textContent = character
    ? `Delivering to ${character.name}. ${inventoryEditorBlocker() || "Offline editing is ready; full-account checkpoints protect every change."}`
    : "Reading account characters. Select a prepared local profile with a game character.";
  if (character) {
    const context = `${state.selected_pilot}:${character.id}`;
    if (stagingContext && stagingContext !== context && stagedItems.size) {
      stagedItems.clear();
      notify("Staging cleared because the delivery character changed.");
    }
    stagingContext = context;
  }
  renderStaging();
  renderWallet(character);
  renderWorkshopCargo();
  renderInventoryEditorState();
}

function renderWallet(character) {
  const target = $("#wallet-controls");
  target.replaceChildren();
  if (!character) return;
  const context = `${state.selected_pilot}:${character.id}`;
  if (walletContext && walletContext !== context) {
    if (walletDrafts.size) notify("Pending currency amounts cleared because the delivery character changed.");
    walletDrafts.clear();
  }
  walletContext = context;
  for (const [key, label, shared] of [["spi", "SPI", false], ["cash", "Credits", true],
    ["mileage", "Mileage", true], ["war_points", "War Points", false], ["racing_points", "Racing Points", false]]) {
    const form = node("form", "card wallet-card");
    form.append(node("span", "eyebrow", shared ? "SHARED ACCOUNT WALLET" : character.name.toUpperCase()),
      node("h3", "", label), node("strong", "wallet-current", amount(character[key])));
    const input = node("input");
    input.id = `wallet-${key}`; input.type = "number"; input.min = "0"; input.max = "2000000000";
    input.step = "1"; input.required = true; input.value = walletDrafts.get(key) ?? "0";
    const caption = node("label", "", "Pending amount to set / add");
    caption.htmlFor = input.id;
    const slider = node("input");
    slider.type = "range"; slider.min = input.min; slider.max = input.max; slider.step = "1"; slider.value = input.value;
    slider.setAttribute("aria-label", `${label} amount slider`);
    const preview = node("p", "hint wallet-preview");
    const updateDraft = () => {
      if (input.value === "0") walletDrafts.delete(key);
      else walletDrafts.set(key, input.value);
      slider.value = input.value;
      const value = Number(input.value);
      preview.textContent = input.value !== "" && Number.isSafeInteger(value) && value >= 0 && value <= 2000000000
        ? `After Add: ${amount(character[key] + value)} / after Set: ${amount(value)}. Not saved yet.`
        : "Enter a whole pending amount from 0 to 2,000,000,000.";
    };
    slider.oninput = () => { input.value = slider.value; updateDraft(); };
    input.oninput = updateDraft;
    const edit = (operation, value) => perform(async () => {
      const blocker = inventoryEditorBlocker() || inventoryViewBlocker();
      if (blocker) throw new Error(blocker);
      if (!state.api_features?.includes("wallet-editor")) throw new Error("Restart the dashboard to load character-aware wallets.");
      if (inventoryData.character.id !== character.id) throw new Error("The selected character changed. Refresh balances.");
      await action("wallet.edit", {profile_id: state.selected_pilot, character_id: character.id,
        currency: key, operation, value, ...(operation === "set" ? {expected: character[key]} : {})});
      walletDrafts.delete(key);
      await loadInventory();
      notify(`${label} ${operation === "add" ? "granted" : "set"} and account checkpoint saved.`);
    });
    const controls = node("div", "quick-links");
    const set = node("button", "secondary", "Set balance");
    set.type = "submit";
    const add = node("button", "secondary", "Add amount");
    add.type = "button";
    add.onclick = () => { if (form.reportValidity()) edit("add", Number(input.value)); };
    controls.append(set, add);
    const shortcuts = node("div", "quantity-shortcuts");
    for (const value of [10, 100, 1000, 100000]) {
      const button = node("button", "secondary", `+${amount(value)}`);
      button.type = "button";
      button.title = `Stage ${amount(value)}; save once with Add amount or Set balance`;
      button.onclick = () => {
        if (!form.reportValidity()) return;
        const next = Number(input.value) + value;
        if (next > 2000000000) { notify("The pending amount cannot exceed 2,000,000,000."); return; }
        input.value = next;
        updateDraft();
      };
      shortcuts.append(button);
    }
    form.onsubmit = (event) => { event.preventDefault(); edit("set", Number(input.value)); };
    form.append(caption, slider, input, shortcuts, preview, controls);
    updateDraft();
    target.append(form);
  }
}

function renderMissionProgress(target, missions) {
  const fragment = document.createDocumentFragment();
  for (const mission of missions) {
    const card = node("div", "mission-card");
    card.append(node("strong", "", mission.name));
    if (mission.objectives.length) {
      const list = node("ul");
      for (const objective of mission.objectives) {
        const progress = objective.current === null ? "progress unavailable"
          : objective.required === null ? amount(objective.current)
          : `${amount(objective.current)} / ${amount(objective.required)}`;
        list.append(node("li", "hint", `${objective.label} - ${progress}`));
      }
      card.append(list);
    } else {
      card.append(node("p", "hint", "No counted objectives in the saved definition. Check the mission in game."));
    }
    fragment.append(card);
  }
  if (!missions.length) fragment.append(node("p", "hint", "No active missions in the saved data."));
  target.replaceChildren(fragment);
}

async function loadProgressionMissions(characterId, generation, context) {
  const target = $("#progression-missions");
  target.textContent = "Reading saved mission progress...";
  try {
    if (!state.api_features?.includes("mission-progress-v1")) throw new Error("Exit the game, then restart the dashboard to load mission progress.");
    const data = await request(`/api/mission-progress?${new URLSearchParams({character_id: String(characterId)})}`);
    if (generation !== progressionRequest || context !== `${state.selected_pilot}:${inventoryData?.character.id}`) return;
    renderMissionProgress(target, data.missions);
  } catch (error) {
    if (generation === progressionRequest) target.textContent = `Mission progress unavailable: ${error.message}`;
  }
}

async function loadProgression() {
  const generation = ++progressionRequest;
  const context = `${state.selected_pilot}:${inventoryData?.character.id}`;
  progressionData = null;
  $("#progression-fields").disabled = true;
  $("#progression-stats").replaceChildren();
  $("#progression-missions").textContent = "Reading saved mission progress...";
  $("#progression-status").textContent = "Reading saved character statistics...";
  try {
    if (!state.api_features?.includes("gear-progression")) throw new Error("Restart the dashboard to load native progression editing.");
    const data = await request(`/api/progression?character_id=${inventoryData.character.id}`);
    if (generation !== progressionRequest || context !== `${state.selected_pilot}:${inventoryData?.character.id}`) return;
    progressionData = data;
    const character = data.character;
    loadProgressionMissions(character.id, generation, context);
    $("#progression-level").min = data.levels[0].level;
    $("#progression-level").max = data.levels.at(-1).level;
    $("#progression-level").value = character.level;
    $("#progression-points").max = "255";
    $("#progression-points").value = "0";
    for (const [key, label] of [["level", "Current level"], ["max_level", "Highest level reached"],
      ["experience", "Total experience"], ["bonus_points", "Unspent upgrade points"],
      ["bonus_total", "Extra reset-credit points"], ["attack", "Attack"], ["defense", "Defense"],
      ["fuel", "Fuel stat"], ["soul", "Spirit stat"], ["shield", "Shield stat"], ["dodge", "Evasion"],
      ["hp", "Saved maximum HP"], ["current_hp", "Current HP"], ["dp", "Saved maximum shield"],
      ["current_dp", "Current shield"], ["sp", "Maximum skill SP"], ["current_sp", "Current skill SP"],
      ["ep", "Maximum fuel EP"], ["current_ep", "Current fuel EP"]]) {
      const card = node("div", "progression-stat");
      card.append(node("span", "hint", label), node("strong", "", amount(character[key])));
      $("#progression-stats").append(card);
    }
    $("#progression-rules").textContent = "Native levels 1-120 award 1 unspent upgrade point per level. "
      + "This build does not automatically distribute points into the six stats. XP is set to the target level's start. "
      + "Lowering level removes corresponding unspent points (to zero); spent stats are not refunded or erased. "
      + "Extra grants also increase native reset credit. The native byte/reset budget is checked before saving; equipment-derived pools are rebuilt at login.";
    $("#progression-status").textContent = `${character.name}: last saved database values. ${inventoryEditorBlocker() || "Ready for a protected offline edit."}`;
    $("#progression-fields").disabled = Boolean(inventoryEditorBlocker());
  } catch (error) {
    if (generation === progressionRequest) {
      $("#progression-status").textContent = `Progression unavailable: ${error.message}`;
      $("#progression-missions").textContent = "Mission progress unavailable.";
    }
  }
}

$("#progression-form").onsubmit = (event) => {
  event.preventDefault();
  if (!progressionData) return;
  const character = progressionData.character;
  perform(async () => {
    const blocker = inventoryEditorBlocker();
    if (blocker) throw new Error(blocker);
    if (character.id !== inventoryData?.character.id) throw new Error("The selected character changed. Refresh progression.");
    await action("progression.edit", {profile_id: state.selected_pilot, character_id: character.id,
      level: Number($("#progression-level").value), bonus_points: Number($("#progression-points").value),
      expected_revision: character.revision});
    await loadInventory();
    notify("Progression saved and full-account checkpoint recorded.");
  });
};

for (const selector of ["#workshop-character", "#progression-character"]) {
  $(selector).onchange = () => {
    if (busy) { $(selector).value = inventoryData?.character.id ?? ""; return; }
    inventoryCharacterId = Number($(selector).value);
    loadInventory();
  };
}
$("#refresh-workshop").onclick = loadInventory;
$("#staging-clear").onclick = () => { if (!busy) { stagedItems.clear(); renderStaging(); } };

function selectInventoryItem(item) {
  if (!inventoryEditorAvailable() || item.editable !== true) return;
  inventorySelection = item;
  $("#inventory-tooltip").hidden = true;
  $("#inventory-edit-card").hidden = false;
  $("#inventory-edit-selection").textContent = `${item.name} / item ${item.item_id} / stack ${item.id}`;
  $("#inventory-edit-quantity").value = item.countable ? item.quantity : 1;
  $("#inventory-edit-quantity").disabled = !item.countable;
  $("#inventory-save-quantity").hidden = !item.countable;
  $("#inventory-edit-card").scrollIntoView({block: "nearest", behavior: "smooth"});
}

async function editInventory(data) {
  const blocker = inventoryEditorBlocker() || inventoryViewBlocker();
  if (blocker) throw new Error(blocker);
  await action("inventory.edit", {profile_id: state.selected_pilot, character_id: inventoryData.character.id, ...data});
  await loadInventory();
  notify("Inventory updated and portable checkpoint saved.");
}

for (const [kind, label] of Object.entries(itemTypes)) {
  if (Number(kind) <= 37) $("#item-catalogue-type").add(new Option(label, kind));
}
$("#item-catalogue-form").onsubmit = (event) => {
  event.preventDefault();
  const filters = new URLSearchParams({q: $("#item-catalogue-search").value.trim()});
  for (const [key, selector] of [["kind", "#item-catalogue-type"], ["max_level", "#item-catalogue-level"]]) {
    if ($(selector).value !== "") filters.set(key, $(selector).value);
  }
  loadCataloguePage(filters, 0);
};
$("#item-catalogue-previous").onclick = () => loadCataloguePage(catalogueFilters, catalogueOffset - 50);
$("#item-catalogue-next").onclick = () => loadCataloguePage(catalogueFilters, catalogueOffset + 50);

function loadCataloguePage(filters, offset) {
  if (busy || !filters || offset < 0) return;
  const generation = ++catalogueRequest;
  perform(async () => {
    if (offset && !state.api_features?.includes("catalogue-pagination")) {
      throw new Error("Restart the dashboard after stopping the game session to load catalogue pagination.");
    }
    const parameters = new URLSearchParams(filters);
    if (offset) parameters.set("offset", offset);
    const result = await request(`/api/item-catalogue?${parameters}`);
    if (generation !== catalogueRequest) return;
    catalogueFilters = new URLSearchParams(filters);
    catalogueOffset = offset;
    $("#item-catalogue-results").replaceChildren();
    $("#item-catalogue-status").textContent = result.items.length
      ? `Showing items ${offset + 1}-${offset + result.items.length}.${result.truncated ? " More results on the next page." : ""}`
      : "No matching items.";
    $("#item-catalogue-pagination").hidden = !offset && !result.truncated;
    $("#item-catalogue-page").textContent = `Page ${offset / 50 + 1}`;
    $("#item-catalogue-previous").disabled = offset === 0;
    $("#item-catalogue-next").disabled = !result.truncated;
    for (const item of result.items) {
      const button = itemTile({...item, quantity: 1});
      button.classList.add("catalogue-tile");
      button.append(node("span", "hint", `#${item.item_id} / level ${item.required_level}`));
      button.setAttribute("aria-label", `Stage ${item.name}`);
      button.onclick = () => stageItem(item);
      $("#item-catalogue-results").append(button);
    }
  });
}
$("#inventory-add-form").onsubmit = (event) => {
  event.preventDefault();
  if (!stagedItems.size) return;
  const items = [...stagedItems.values()].map(({item, quantity}) => ({item_id: item.item_id, quantity}));
  perform(async () => {
    if (!state.api_features?.includes("inventory-batch")) throw new Error("Restart the dashboard to load atomic cargo manifests.");
    await editInventory({operation: "batch", items});
    stagedItems.clear();
    renderStaging();
  });
};
$("#inventory-edit-form").onsubmit = (event) => {
  event.preventDefault();
  if (!inventorySelection) return;
  perform(() => editInventory({
    operation: "quantity", item_uid: inventorySelection.id, expected_quantity: inventorySelection.quantity,
    quantity: Number($("#inventory-edit-quantity").value),
  }));
};
$("#inventory-remove").onclick = () => {
  if (!inventorySelection || !confirm(`Remove this entire stack of ${inventorySelection.name}?`)) return;
  perform(() => editInventory({
    operation: "remove", item_uid: inventorySelection.id, expected_quantity: inventorySelection.quantity,
  }));
};
$("#inventory-edit-cancel").onclick = () => {
  inventorySelection = null;
  $("#inventory-edit-card").hidden = true;
};

$("#inventory-search").oninput = renderInventoryItems;
$("#inventory-type").onchange = renderInventoryItems;
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") $("#inventory-tooltip").hidden = true;
});
window.addEventListener("scroll", () => { $("#inventory-tooltip").hidden = true; }, true);
$("#refresh-inventory").onclick = loadInventory;
$("#inventory-storage").onchange = () => {
  inventorySelection = null;
  $("#inventory-edit-card").hidden = true;
  renderInventoryItems();
  renderInventoryEditorState();
};

$("#display-resolution").onchange = () => { displayDirty = true; };
$("#display-mode").onchange = () => { displayDirty = true; renderDisplay(); };
$("#display-form").onsubmit = (event) => {
  event.preventDefault();
  if ($("#save-display").disabled) {
    notify($("#display-status").textContent);
    return;
  }
  const resolution = $("#display-resolution").value;
  const mode = $("#display-mode").value;
  perform(async () => {
    await action("display.save", { resolution, mode });
    displayDirty = false;
    render();
    notify("Display settings saved for the next client launch. Your running game is unchanged.");
  });
};

$("#pilot-form").onsubmit = (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = Object.fromEntries(new FormData(form));
  const editing = Boolean(payload.id);
  if (!editing) delete payload.id;
  payload.pilot_face = Number(payload.pilot_face);
  if (pilotPictures && !pilotPictures.portraits.some((portrait) => portrait.face === payload.pilot_face)) delete payload.pilot_face;
  perform(async () => {
    await action("pilot.save", payload);
    fillPilot(null);
    notify(editing ? "Pilot profile saved. Changes apply on next login." : "Profile created. Prepare its game identity before launching.");
  });
};
$("#new-pilot").onclick = () => fillPilot(null);
async function loadMissionCredits() {
  if (!state.api_features?.includes("mission-credits")) {
    throw new Error("Restart the dashboard after exiting the game to load mission credit controls.");
  }
  const policy = await request("/api/mission-credits");
  $("#mission-credit-enabled").checked = policy.enabled;
  $("#mission-credit-percent").value = policy.percentage;
  $("#save-mission-credits").disabled = !policy.native_supported;
  $("#mission-credit-status").textContent = policy.native_supported
    ? `${policy.enabled ? "Enabled" : "Disabled"} / ${policy.percentage}%. Changes apply immediately to future completions.`
    : "Deploy the updated native FieldServer, then restart local servers before enabling this feature.";
}
async function loadDestructionAuction() {
  if (!state.api_features?.includes("destruction-auction")) {
    throw new Error("Restart the dashboard after exiting the game to load destruction-auction controls.");
  }
  const auction = await request("/api/destruction-auction");
  document.querySelectorAll("[data-auction]").forEach((input) => {
    const value = auction.policy[input.dataset.auction];
    if (input.type === "checkbox") input.checked = value;
    else input.value = value;
  });
  const stock = auction.stock;
  auctionLoaded = true;
  $("#save-destruction-auction").disabled = state.servers.state !== "stopped";
  $("#destruction-auction-status").textContent =
    `${stock.pending} pending / ${stock.active} active / ${stock.claimable} awaiting a winner's claim. `
    + (auction.native_supported ? "Saved rules apply on the next local server start."
      : "Updated native FieldServer not deployed yet; saved rules will apply after deployment and restart.");
}
$("#refresh-destruction-auction").onclick = () => perform(loadDestructionAuction);
$("#destruction-auction-form").onsubmit = (event) => {
  event.preventDefault();
  perform(async () => {
    const policy = Object.fromEntries([...document.querySelectorAll("[data-auction]")].map((input) =>
      [input.dataset.auction, input.type === "checkbox" ? input.checked : Number(input.value)]));
    await action("destruction_auction.save", policy);
    await loadDestructionAuction();
    notify("Auction rules saved. Start local servers to apply them.");
  });
};
$("#refresh-mission-credits").onclick = () => perform(loadMissionCredits);
$("#mission-credit-form").onsubmit = (event) => {
  event.preventDefault();
  perform(async () => {
    await action("mission_credits.save", {
      enabled: $("#mission-credit-enabled").checked,
      percentage: Number($("#mission-credit-percent").value),
    });
    await loadMissionCredits();
    notify("Mission credit policy saved. Existing SPI and XP rewards are unchanged.");
  });
};
$("#refresh-market").onclick = () => perform(async () => {
  const market = await request("/api/market");
  $("#market-status").textContent = !market.installed ? "Market migration is not installed yet. Start the updated local servers first."
    : `${market.enabled ? "Automatic stock enabled" : "Automatic stock disabled"} / ${market.stock_per_nation} target listings per nation / ${market.cash_spi_rate} SPI per native cash-price unit. `
      + (market.nations.length ? market.nations.map((entry) =>
        `${entry.nation === 2 ? "BCU" : "ANI"}: ${entry.listings} listings; next expiry ${new Date(entry.next_expiry).toLocaleString()}`).join(" / ")
        : "No active generated listings yet; the native worker stocks them at startup.");
});

$("#world-form").addEventListener("input", (event) => {
  worldDirty = true;
  const multiplier = event.target.dataset.multiplier;
  if (multiplier) $(`#${multiplier}`).value = event.target.value;
  syncMultiplierSliders();
});
$("#world-form").onsubmit = (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = Object.fromEntries(new FormData(form));
  if (!payload.id) delete payload.id;
  payload.port = Number(payload.port);
  payload.rates = {};
  for (const key of ["experience", "drops", "spi"]) {
    payload.rates[key] = Number(form.elements.namedItem(key).value);
    delete payload[key];
  }
  payload.npc = {};
  for (const key of ["respawn_speed", "population"]) {
    payload.npc[key] = Number(form.elements.namedItem(key).value);
    delete payload[key];
  }
  if (payload.npc.population > (state.npc_limits?.population ?? 2)) {
    notify($("#npc-update-status").textContent);
    return;
  }
  perform(async () => {
    await action("world.save", payload);
    fillWorld(state.worlds.find((entry) => entry.id === state.selected_world));
    notify("World settings saved. NPC spawning applies on the next local server start; XP/drop/SPI presets have not been applied.");
  });
};

$("#pilot-select").onchange = (event) => {
  const value = event.target.value || null;
  perform(() => action("select", { selected_pilot: value }));
};
async function refreshChecks() {
  const revision = stateRevision;
  $("#refresh").disabled = true;
  try {
    const updated = await request("/api/state");
    if (revision !== stateRevision) return;
    state = {...updated, servers: state.servers, client: state.client, multiplayer: state.multiplayer};
    render();
  } catch (error) {
    $("#error").textContent = `Installation checks failed: ${error.message}`;
    $("#error").hidden = false;
  } finally {
    $("#refresh").disabled = false;
  }
}
$("#refresh").onclick = refreshChecks;
$("#shutdown").onclick = () => {
  if (!confirm("Stop the local control panel? Its managed local game servers will be shut down first.")) return;
  perform(async () => {
    await request("/api/shutdown", {});
    panelClosed = true;
    clearTimeout(pollTimer);
    clearTimeout(installationTimer);
    document.body.replaceChildren(node("main", "closed", "OpenRivals panel stopped. You can close this window."));
  });
};
window.addEventListener("hashchange", route);
route();
perform(async () => {
  state = await request("/api/state?checks=defer");
  render();
}).then(async () => {
  if (!state) return;
  await refreshChecks();
  await perform(async () => {
    if (state.game.ready) {
      if (state.api_features?.includes("pilot-options")) await loadPilotPictures();
      if (state.api_features?.includes("mission-credits")) await loadMissionCredits();
      if (state.api_features?.includes("destruction-auction")) await loadDestructionAuction();
    }
  });
});
