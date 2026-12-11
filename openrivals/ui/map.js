"use strict";

let mapTimer;
let mapGeneration = 0;
let mapContext = "";
let mapData;
let mapCatalogue;
let mapLoading = false;
let mapUnavailable = false;
let selectedMonster = null;
let mapImage;
let mapImageId = null;
let pilotDetails = {};
let pilotDetailsKey = "";
let pilotDetailsTime = 0;
let pilotDetailsRequest = 0;
let pilotDetailsLoaded = false;
let dropRequest = 0;
let selectedPilotId = null;
let pilotMissionRequest = 0;
const mapUpdateRequired = "The running dashboard needs an update. Exit the game normally, stop local servers, then close and reopen the dashboard.";

function mapDetailsSupported() {
  return state.api_features?.includes("map-details-v1");
}

function currentMapContext() {
  const world = state.worlds.find((entry) => entry.id === state.selected_world);
  return [world.id, world.kind, state.selected_pilot, state.servers.state, $("#map-follow").checked,
    $("#map-id").value, $("#map-channel").value].join(":");
}

function syncMapContext() {
  if (!state) return;
  const context = currentMapContext();
  if (context !== mapContext) {
    mapContext = context;
    mapGeneration++;
    mapData = null;
    selectedMonster = null;
    selectedPilotId = null;
    pilotMissionRequest++;
    $("#map-pilot-missions").textContent = "Select a pilot to inspect saved mission progress.";
    mapImage = null;
    mapImageId = null;
    pilotDetails = {};
    pilotDetailsKey = "";
    pilotDetailsLoaded = false;
    pilotDetailsRequest++;
    dropRequest++;
    $("#map-drops").textContent = "Select an NPC to see its drops.";
    $("#map-texture-status").textContent = "";
    renderMapPilots();
    mapUnavailable = false;
    clearTimeout(mapTimer);
    $("#map-tooltip").hidden = true;
    $("#map-count").textContent = "NPC count: unavailable";
    renderMapNpcs();
    drawWorldMap();
    if (location.hash === "#map") loadWorldMap();
  }
}

function scheduleMapRefresh() {
  clearTimeout(mapTimer);
  if (!panelClosed && !document.hidden && location.hash === "#map" && $("#map-auto").checked) {
    const interval = $("#map-interval");
    if (!interval.checkValidity()) {
      $("#map-status").textContent = "Choose a whole-number update interval from 1 to 300 seconds.";
      return;
    }
    mapTimer = setTimeout(() => loadWorldMap(Number(interval.value) < 5), Number(interval.value) * 1000);
  }
}

async function loadMapCatalogue() {
  if (mapCatalogue) return;
  mapCatalogue = await request("/api/map-catalogue");
  const selected = $("#map-id").value;
  renderSelect("#map-id", mapCatalogue.maps, selected || mapData?.map_id || mapCatalogue.maps[0]?.id);
  mapContext = currentMapContext();
}

async function loadWorldMap(force = false) {
  clearTimeout(mapTimer);
  if (panelClosed || !state || location.hash !== "#map" || document.hidden) return;
  if (mapLoading) {
    scheduleMapRefresh();
    return;
  }
  const generation = mapGeneration;
  const world = state.worlds.find((entry) => entry.id === state.selected_world);
  const character = state.game.characters.find((entry) => entry.profile_id === state.selected_pilot);
  const follow = $("#map-follow").checked;
  $("#map-id").disabled = follow;
  $("#map-channel").disabled = follow;
  const unavailable = !state.api_features?.includes("map-tracking")
    ? "Live tracking requires the updated dashboard backend. Exit the game normally, then close and reopen the dashboard."
    : world.kind !== "local" ? "Select the local world to track its NPCs."
    : state.servers.state !== "running" ? "Start local servers to use live map tracking."
    : "";
  if (unavailable) {
    mapUnavailable = true;
    $("#map-status").textContent = unavailable;
    $("#world-map").classList.add("stale");
    renderMapNpcs();
    scheduleMapRefresh();
    return;
  }
  if (force && !mapDetailsSupported()) {
    $("#map-status").textContent = `Immediate refresh unavailable. ${mapUpdateRequired}`;
    scheduleMapRefresh();
    return;
  }
  mapUnavailable = false;
  mapLoading = true;
  $("#refresh-map").disabled = true;
  try {
    const query = new URLSearchParams({character_id: String(character?.id ?? 0), pilots: "1"});
    if (force) query.set("force", "1");
    if (!follow) {
      await loadMapCatalogue();
      if (!$("#map-id").value || !$("#map-channel").checkValidity()) {
        throw new Error("Choose a map and an internal channel between 0 and 65534.");
      }
      query.set("map_id", $("#map-id").value);
      query.set("channel", $("#map-channel").value);
    }
    const data = await request(`/api/map?${query}`);
    if (generation !== mapGeneration || panelClosed) return;
    if (!data.native_supported) {
      mapUnavailable = true;
      $("#map-status").textContent = data.message;
      $("#world-map").classList.add("stale");
      renderMapNpcs();
      return;
    }
    await loadMapCatalogue();
    if (generation !== mapGeneration || panelClosed) return;
    mapData = data;
    loadMapImage(data.map_id);
    loadPilotDetails(data.players ?? []);
    $("#map-tooltip").hidden = true;
    mapUnavailable = false;
    const name = mapCatalogue.maps.find((entry) => entry.id === data.map_id)?.name ?? `Map ${data.map_id}`;
    $("#map-title").textContent = `${name} / channel ${data.channel}`;
    $("#map-count").textContent = `NPC count: ${data.monsters.length.toLocaleString()}`;
    $("#map-status").textContent = `${new Date(data.sampled_at * 1000).toLocaleTimeString()} snapshot`
      + ` / cached ${data.age_seconds.toFixed(1)}s when fetched / ${data.world_width} \u00d7 ${data.world_height} world units.`
      + ` ${data.players?.length ?? (data.player ? 1 : 0)} pilot(s) on this map/channel.`;
    $("#world-map").classList.remove("stale");
    renderMapNpcs();
    renderMapPilots();
    drawWorldMap();
  } catch (error) {
    if (generation !== mapGeneration || panelClosed) return;
    $("#map-tooltip").hidden = true;
    $("#map-status").textContent = `Live map unavailable: ${error.message}`
      + (mapData ? " The dimmed dots are from the last successful snapshot." : "");
    $("#map-count").textContent = mapData ? `Last snapshot: ${mapData.monsters.length.toLocaleString()} NPCs (stale)`
      : "NPC count: unavailable";
    $("#world-map").classList.add("stale");
    renderMapNpcs();
  } finally {
    mapLoading = false;
    $("#refresh-map").disabled = false;
    if (generation !== mapGeneration) loadWorldMap();
    else scheduleMapRefresh();
  }
}

async function loadMapImage(mapId) {
  if (mapImageId === mapId) return;
  mapImageId = mapId;
  mapImage = null;
  if (!mapDetailsSupported()) {
    $("#map-texture-status").textContent = `Map texture unavailable. ${mapUpdateRequired}`;
    return;
  }
  $("#map-texture-status").textContent = "Loading native map texture...";
  try {
    const data = await request(`/api/map-texture?${new URLSearchParams({map_id: String(mapId)})}`);
    const image = new Image();
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = () => reject(new Error("Native map image could not be displayed."));
      image.src = data.image;
    });
    if (mapImageId !== mapId) return;
    mapImage = image;
    $("#map-texture-status").textContent = "";
    drawWorldMap();
  } catch (error) {
    if (mapImageId !== mapId) return;
    $("#map-texture-status").textContent = `Map texture unavailable: ${error.message}`;
  }
}

async function loadPilotDetails(players) {
  const ids = players.map((player) => player.id).sort((a, b) => a - b);
  const key = ids.join(",");
  if (key === pilotDetailsKey && Date.now() - pilotDetailsTime < 30000) return;
  pilotDetailsKey = key;
  pilotDetailsTime = Date.now();
  const generation = ++pilotDetailsRequest;
  pilotDetails = {};
  pilotDetailsLoaded = false;
  if (!ids.length) {
    pilotDetailsLoaded = true;
    return;
  }
  if (!mapDetailsSupported()) {
    pilotDetails = {error: mapUpdateRequired};
    pilotDetailsLoaded = true;
    return;
  }
  try {
    const data = await request(`/api/map-pilots?${new URLSearchParams({ids: key})}`);
    if (generation !== pilotDetailsRequest) return;
    pilotDetails = data.pilots;
    pilotDetailsLoaded = true;
    if (selectedPilotId !== null) loadPilotMissions(selectedPilotId);
  } catch (error) {
    if (generation !== pilotDetailsRequest) return;
    pilotDetails = {error: error.message};
    pilotDetailsLoaded = true;
  }
  renderMapPilots();
}

function renderMapPilots() {
  const list = $("#map-pilot-list");
  const players = mapData?.players ?? [];
  if (selectedPilotId !== null && !players.some((player) => player.id === selectedPilotId)) {
    selectedPilotId = null;
    pilotMissionRequest++;
    $("#map-pilot-missions").textContent = "The selected pilot left this snapshot.";
  }
  const fragment = document.createDocumentFragment();
  for (const player of players) {
    const details = pilotDetails[player.id];
    const row = node("button", "map-pilot");
    row.type = "button";
    row.setAttribute("aria-pressed", String(player.id === selectedPilotId));
    if (details?.gear_icon) {
      const picture = node("img");
      picture.src = details.gear_icon;
      picture.alt = details.gear;
      row.append(picture);
    } else if (details) {
      const missing = node("span", "hint", details.gear || "Unknown gear");
      missing.title = details.gear_icon_error || "Gear image unavailable.";
      row.append(missing);
    }
    const text = node("span");
    text.append(node("strong", "", player.name || "Unnamed pilot"),
      node("small", "hint", `Level ${details?.level ?? "unavailable"} (saved) / ${amount(player.hp)} / ${amount(player.max_hp)} HP (live)`),
      node("small", "hint", details ? `Saved active quests: ${details.quests.join(", ") || "none"}`
        : pilotDetails.error ? `Saved quests unavailable: ${pilotDetails.error}`
        : pilotDetailsLoaded ? "Saved quests unavailable." : "Loading saved quests..."));
    row.append(text);
    row.onclick = () => {
      selectedPilotId = player.id;
      renderMapPilots();
      loadPilotMissions(player.id);
    };
    fragment.append(row);
  }
  if (!players.length) fragment.append(node("p", "hint", "No pilots in this map snapshot."));
  list.replaceChildren(fragment);
}

async function loadPilotMissions(characterId) {
  const generation = ++pilotMissionRequest;
  const target = $("#map-pilot-missions");
  target.textContent = "Reading saved mission progress...";
  try {
    if (!state.api_features?.includes("mission-progress-v1")) throw new Error(mapUpdateRequired);
    const data = await request(`/api/mission-progress?${new URLSearchParams({character_id: String(characterId)})}`);
    if (generation !== pilotMissionRequest || selectedPilotId !== characterId) return;
    renderMissionProgress(target, data.missions);
  } catch (error) {
    if (generation === pilotMissionRequest) target.textContent = `Mission progress unavailable: ${error.message}`;
  }
}

async function loadMonsterDrops(monster) {
  const generation = ++dropRequest;
  const container = $("#map-drops");
  if (!mapDetailsSupported()) {
    container.textContent = `Drops unavailable. ${mapUpdateRequired}`;
    return;
  }
  container.textContent = "Loading configured drops...";
  try {
    const data = await request(`/api/map-drops?${new URLSearchParams({kind: String(monster.kind)})}`);
    if (generation !== dropRequest) return;
    const fragment = document.createDocumentFragment();
    for (const drop of data.drops) {
      const row = node("div", "map-drop");
      const chance = Math.min(100, Math.max(0, drop.probability / 10000));
      const dropType = drop.drop_type === 0 ? "Normal drop"
        : drop.drop_type === 1 ? "Infinity stage clear" : `Drop type ${drop.drop_type}`;
      if (drop.icon) {
        const picture = node("img");
        picture.src = drop.icon;
        picture.alt = "";
        row.append(picture);
      } else {
        const missing = node("span", "hint", "?");
        missing.title = drop.icon_error || "Item image unavailable.";
        row.append(missing);
      }
      const text = node("span");
      text.append(node("strong", "", drop.name),
        node("small", "hint", `${chance.toLocaleString(undefined, {maximumFractionDigits: 4})}% base / quantity ${drop.min_count}-${drop.max_count}`
          + (drop.quest_id ? ` / Quest: ${drop.quest_name}` : ` / ${dropType}`)));
      row.append(text);
      fragment.append(row);
    }
    if (!data.drops.length) fragment.append(node("p", "hint", "No configured item drops for this NPC."));
    container.replaceChildren(fragment);
  } catch (error) {
    if (generation === dropRequest) container.textContent = `Drops unavailable: ${error.message}`;
  }
}

function mapTransform() {
  const canvas = $("#world-map");
  const padding = 44;
  const size = Math.min(canvas.width - 2 * padding, canvas.height - 2 * padding);
  return {size, left: (canvas.width - size) / 2, top: (canvas.height - size) / 2};
}

function mapPoint(entity) {
  const {size, left, top} = mapTransform();
  if (mapData.map_id === 1001 || mapData.map_id === 1002) {
    const xMax = mapData.map_id === 1001 ? 2791 : 2795;
    const zMin = mapData.map_id === 1001 ? 1756 : 1762;
    return {x: left + (xMax - entity.x) / 1036 * size, y: top + (entity.z - zMin) / 1042 * size};
  }
  return {x: left + (1 - entity.x / 10240) * size, y: top + entity.z / 10240 * size};
}

function drawWorldMap() {
  const canvas = $("#world-map");
  const context = canvas.getContext("2d");
  context.clearRect(0, 0, canvas.width, canvas.height);
  context.fillStyle = "#8197ac";
  context.font = "14px Segoe UI, sans-serif";
  if (!mapData) {
    context.textAlign = "center";
    context.fillText("No live map snapshot", canvas.width / 2, canvas.height / 2);
    return;
  }
  const {size, left, top} = mapTransform();
  if (mapImage) context.drawImage(mapImage, left, top, size, size);
  context.lineWidth = 1;
  context.strokeStyle = mapImage ? "#24344488" : "#243444";
  context.textAlign = "center";
  for (let i = 0; i <= 8; i++) {
    const x = left + size * i / 8;
    const y = top + size * i / 8;
    context.beginPath();
    context.moveTo(x, top);
    context.lineTo(x, top + size);
    context.moveTo(left, y);
    context.lineTo(left + size, y);
    context.stroke();
    const special = mapData.map_id === 1001 || mapData.map_id === 1002;
    const xMax = mapData.map_id === 1001 ? 2791 : 2795;
    const zMin = mapData.map_id === 1001 ? 1756 : 1762;
    context.fillText(Math.round(special ? xMax - 1036 * i / 8 : 10240 * (1 - i / 8)), x, top + size + 24);
    context.textAlign = "right";
    context.fillText(Math.round(special ? zMin + 1042 * i / 8 : 10240 * i / 8), left - 8, y + 5);
    context.textAlign = "center";
  }
  context.save();
  context.beginPath();
  context.rect(left, top, size, size);
  context.clip();
  context.fillStyle = "#ef8b79";
  context.beginPath();
  for (const monster of mapData.monsters) {
    const {x, y} = mapPoint(monster);
    context.moveTo(x + 2.4, y);
    context.arc(x, y, 2.4, 0, Math.PI * 2);
  }
  context.fill();
  for (const player of mapData.players ?? (mapData.player ? [mapData.player] : [])) {
    const {x, y} = mapPoint(player);
    context.fillStyle = "#73e5ce";
    context.strokeStyle = "#e4ecf4";
    context.beginPath();
    context.arc(x, y, 6, 0, Math.PI * 2);
    context.fill();
    context.stroke();
    if (player.name) {
      context.fillStyle = "#b9fff0";
      context.fillText(player.name, x, y - 12);
    }
  }
  const selected = mapData.monsters.find((monster) => monster.id === selectedMonster?.id && monster.kind === selectedMonster.kind);
  if (selected) {
    context.strokeStyle = "#f4c368";
    context.lineWidth = 3;
    context.beginPath();
    const {x, y} = mapPoint(selected);
    context.arc(x, y, 11, 0, Math.PI * 2);
    context.stroke();
  }
  context.restore();
}

function renderMapNpcs() {
  const list = $("#map-npc-list");
  list.classList.toggle("stale", $("#world-map").classList.contains("stale"));
  const fragment = document.createDocumentFragment();
  const term = $("#map-npc-search").value.trim().toLowerCase();
  const monsters = mapData?.monsters ?? [];
  const selected = monsters.find((entry) => entry.id === selectedMonster?.id && entry.kind === selectedMonster.kind);
  if (selectedMonster && !selected) {
    selectedMonster = null;
    dropRequest++;
    $("#map-drops").textContent = "The selected NPC left this snapshot.";
    $("#map-selection-status").textContent = "The selected NPC left this snapshot.";
  } else {
    $("#map-selection-status").textContent = selected
      ? `${mapCatalogue.monsters[selected.kind] ?? "Unnamed NPC"} / ${amount(selected.hp)} / ${amount(selected.max_hp)} HP`
      : "Select an NPC to mark it in gold.";
  }
  for (const monster of monsters) {
    const name = mapCatalogue?.monsters[monster.kind] || "Unnamed NPC";
    if (!`${name} ${monster.kind} ${monster.id}`.toLowerCase().includes(term)) continue;
    const button = node("button", "map-npc");
    button.type = "button";
    button.dataset.monsterId = monster.id;
    button.dataset.monsterKind = monster.kind;
    button.setAttribute("aria-pressed", String(selectedMonster?.id === monster.id && selectedMonster.kind === monster.kind));
    const caption = node("span");
    caption.append(node("strong", "", name));
    const health = node("span", "npc-health");
    health.append(node("span", "", `${amount(monster.hp)} / ${amount(monster.max_hp)} HP`));
    const bar = node("progress");
    bar.max = monster.max_hp ?? 1; bar.value = monster.hp ?? 0;
    bar.setAttribute("aria-label", `${name} health`);
    health.append(bar);
    button.append(caption, health);
    button.onclick = () => selectMapMonster(monster);
    fragment.append(button);
  }
  if (!fragment.childNodes.length) fragment.append(node("p", "hint", monsters.length ? "No NPCs match your filter." : "No NPCs in this map snapshot."));
  list.replaceChildren(fragment);
}

function selectMapMonster(monster, scroll = false) {
  const changed = selectedMonster?.id !== monster.id || selectedMonster.kind !== monster.kind;
  selectedMonster = {id: monster.id, kind: monster.kind};
  if (scroll && ![...$("#map-npc-list").querySelectorAll(".map-npc")].some((button) =>
    Number(button.dataset.monsterId) === monster.id && Number(button.dataset.monsterKind) === monster.kind)) {
    $("#map-npc-search").value = "";
    renderMapNpcs();
  }
  $("#map-selection-status").textContent = `${mapCatalogue?.monsters[monster.kind] ?? "Unnamed NPC"} / ${amount(monster.hp)} / ${amount(monster.max_hp)} HP`;
  for (const button of $("#map-npc-list").querySelectorAll(".map-npc")) {
    const active = Number(button.dataset.monsterId) === monster.id && Number(button.dataset.monsterKind) === monster.kind;
    button.setAttribute("aria-pressed", String(active));
    if (active && scroll) button.scrollIntoView({block: "nearest"});
  }
  if (changed) loadMonsterDrops(monster);
  drawWorldMap();
}

$("#map-npc-search").oninput = renderMapNpcs;

function mapMonsterAt(event) {
  if (!mapData) return null;
  const canvas = event.currentTarget;
  const bounds = canvas.getBoundingClientRect();
  const mouseX = (event.clientX - bounds.left) * canvas.width / bounds.width;
  const mouseY = (event.clientY - bounds.top) * canvas.height / bounds.height;
  const {size, left, top} = mapTransform();
  if (mouseX < left || mouseX > left + size || mouseY < top || mouseY > top + size) return null;
  let nearest;
  let distance = (10 * canvas.width / bounds.width) ** 2;
  for (const monster of mapData.monsters) {
    const {x, y} = mapPoint(monster);
    const candidate = (mouseX - x) ** 2 + (mouseY - y) ** 2;
    if (candidate < distance) {
      nearest = monster;
      distance = candidate;
    }
  }
  return nearest;
}

$("#world-map").onpointermove = (event) => {
  const tooltip = $("#map-tooltip");
  const nearest = mapMonsterAt(event);
  tooltip.hidden = !nearest;
  if (!nearest) return;
  const bounds = event.currentTarget.getBoundingClientRect();
  tooltip.textContent = `${mapCatalogue?.monsters[nearest.kind] ?? "Unknown monster"}`
    + `\nType ${nearest.kind} / index ${nearest.id}\nX ${nearest.x.toFixed(1)}, Z ${nearest.z.toFixed(1)}`
    + `\nHP ${amount(nearest.hp)} / ${amount(nearest.max_hp)}`
    + (canvas.classList.contains("stale") ? "\nSTALE SNAPSHOT" : "");
  tooltip.style.left = `${Math.max(0, Math.min(event.clientX - bounds.left + 12, bounds.width - 270))}px`;
  tooltip.style.top = `${Math.max(0, event.clientY - bounds.top - 75)}px`;
};
$("#world-map").onclick = (event) => {
  const monster = mapMonsterAt(event);
  if (monster) selectMapMonster(monster, true);
};
$("#world-map").onpointerleave = () => { $("#map-tooltip").hidden = true; };
$("#refresh-map").onclick = () => { mapUnavailable = false; loadWorldMap(true); };
for (const selector of ["#map-follow", "#map-id", "#map-channel"]) {
  $(selector).onchange = () => {
    $("#map-id").disabled = $("#map-follow").checked;
    $("#map-channel").disabled = $("#map-follow").checked;
    syncMapContext();
  };
}
$("#map-auto").onchange = scheduleMapRefresh;
$("#map-interval").oninput = scheduleMapRefresh;
document.addEventListener("visibilitychange", () => {
  clearTimeout(mapTimer);
  if (!document.hidden && location.hash === "#map") loadWorldMap();
});
window.addEventListener("hashchange", () => {
  clearTimeout(mapTimer);
  if (location.hash === "#map") loadWorldMap();
});
drawWorldMap();
