"use strict";

let mapTimer;
let mapGeneration = 0;
let mapContext = "";
let mapData;
let mapCatalogue;
let mapLoading = false;
let mapUnavailable = false;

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
    mapUnavailable = false;
    clearTimeout(mapTimer);
    $("#map-tooltip").hidden = true;
    $("#map-count").textContent = "NPC count: unavailable";
    drawWorldMap();
    if (location.hash === "#map") loadWorldMap();
  }
}

function scheduleMapRefresh() {
  clearTimeout(mapTimer);
  if (!panelClosed && !document.hidden && location.hash === "#map" && $("#map-auto").checked && !mapUnavailable) {
    mapTimer = setTimeout(loadWorldMap, 5000);
  }
}

async function loadMapCatalogue() {
  if (mapCatalogue) return;
  mapCatalogue = await request("/api/map-catalogue");
  const selected = $("#map-id").value;
  renderSelect("#map-id", mapCatalogue.maps, selected || mapData?.map_id || mapCatalogue.maps[0]?.id);
  mapContext = currentMapContext();
}

async function loadWorldMap() {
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
    : follow && !character ? "Select a pilot with a real game character, or disable Follow selected pilot to inspect a map."
    : "";
  if (unavailable) {
    mapUnavailable = true;
    $("#map-status").textContent = unavailable;
    $("#world-map").classList.add("stale");
    return;
  }
  mapUnavailable = false;
  mapLoading = true;
  $("#refresh-map").disabled = true;
  try {
    const query = new URLSearchParams({character_id: String(character?.id ?? 0)});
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
      return;
    }
    await loadMapCatalogue();
    if (generation !== mapGeneration || panelClosed) return;
    mapData = data;
    $("#map-tooltip").hidden = true;
    mapUnavailable = false;
    const name = mapCatalogue.maps.find((entry) => entry.id === data.map_id)?.name ?? `Map ${data.map_id}`;
    $("#map-title").textContent = `${name} / channel ${data.channel}`;
    $("#map-count").textContent = `NPC count: ${data.monsters.length.toLocaleString()}`;
    $("#map-status").textContent = `${new Date(data.sampled_at * 1000).toLocaleTimeString()} snapshot`
      + ` / cached ${data.age_seconds.toFixed(1)}s when fetched / ${data.world_width} \u00d7 ${data.world_height} world units.`
      + (data.player ? "" : " Selected pilot is not on this map/channel.");
    $("#world-map").classList.remove("stale");
    drawWorldMap();
  } catch (error) {
    if (generation !== mapGeneration || panelClosed) return;
    $("#map-tooltip").hidden = true;
    $("#map-status").textContent = `Live map unavailable: ${error.message}`
      + (mapData ? " The dimmed dots are from the last successful snapshot." : "");
    $("#map-count").textContent = mapData ? `Last snapshot: ${mapData.monsters.length.toLocaleString()} NPCs (stale)`
      : "NPC count: unavailable";
    $("#world-map").classList.add("stale");
  } finally {
    mapLoading = false;
    $("#refresh-map").disabled = false;
    if (generation !== mapGeneration) loadWorldMap();
    else scheduleMapRefresh();
  }
}

function mapTransform() {
  const canvas = $("#world-map");
  const padding = 44;
  const scale = mapData ? Math.min((canvas.width - 2 * padding) / mapData.world_width,
    (canvas.height - 2 * padding) / mapData.world_height) : 1;
  const left = mapData ? (canvas.width - mapData.world_width * scale) / 2 : padding;
  const top = mapData ? (canvas.height - mapData.world_height * scale) / 2 : padding;
  return {scale, left, top};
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
  const {scale, left, top} = mapTransform();
  const width = mapData.world_width * scale;
  const height = mapData.world_height * scale;
  context.lineWidth = 1;
  context.strokeStyle = "#243444";
  context.textAlign = "center";
  for (let i = 0; i <= 8; i++) {
    const x = left + width * i / 8;
    const y = top + height * i / 8;
    context.beginPath();
    context.moveTo(x, top);
    context.lineTo(x, top + height);
    context.moveTo(left, y);
    context.lineTo(left + width, y);
    context.stroke();
    context.fillText(Math.round(mapData.world_width * i / 8), x, top + height + 24);
    context.textAlign = "right";
    context.fillText(Math.round(mapData.world_height * (1 - i / 8)), left - 8, y + 5);
    context.textAlign = "center";
  }
  context.fillStyle = "#ef8b79";
  context.beginPath();
  for (const monster of mapData.monsters) {
    const x = left + monster.x * scale;
    const y = top + height - monster.z * scale;
    context.moveTo(x + 2.4, y);
    context.arc(x, y, 2.4, 0, Math.PI * 2);
  }
  context.fill();
  if (mapData.player) {
    const x = left + mapData.player.x * scale;
    const y = top + height - mapData.player.z * scale;
    context.fillStyle = "#73e5ce";
    context.strokeStyle = "#e4ecf4";
    context.beginPath();
    context.arc(x, y, 6, 0, Math.PI * 2);
    context.fill();
    context.stroke();
  }
}

$("#world-map").onpointermove = (event) => {
  const tooltip = $("#map-tooltip");
  if (!mapData) return;
  const canvas = event.currentTarget;
  const bounds = canvas.getBoundingClientRect();
  const mouseX = (event.clientX - bounds.left) * canvas.width / bounds.width;
  const mouseY = (event.clientY - bounds.top) * canvas.height / bounds.height;
  const {scale, left, top} = mapTransform();
  let nearest;
  let distance = (10 * canvas.width / bounds.width) ** 2;
  for (const monster of mapData.monsters) {
    const x = left + monster.x * scale;
    const y = top + (mapData.world_height - monster.z) * scale;
    const candidate = (mouseX - x) ** 2 + (mouseY - y) ** 2;
    if (candidate < distance) {
      nearest = monster;
      distance = candidate;
    }
  }
  tooltip.hidden = !nearest;
  if (!nearest) return;
  tooltip.textContent = `${mapCatalogue?.monsters[nearest.kind] ?? "Unknown monster"}`
    + `\nType ${nearest.kind} / index ${nearest.id}\nX ${nearest.x.toFixed(1)}, Z ${nearest.z.toFixed(1)}`
    + (canvas.classList.contains("stale") ? "\nSTALE SNAPSHOT" : "");
  tooltip.style.left = `${Math.max(0, Math.min(event.clientX - bounds.left + 12, bounds.width - 270))}px`;
  tooltip.style.top = `${Math.max(0, event.clientY - bounds.top - 75)}px`;
};
$("#world-map").onpointerleave = () => { $("#map-tooltip").hidden = true; };
$("#refresh-map").onclick = () => { mapUnavailable = false; loadWorldMap(); };
for (const selector of ["#map-follow", "#map-id", "#map-channel"]) {
  $(selector).onchange = () => {
    $("#map-id").disabled = $("#map-follow").checked;
    $("#map-channel").disabled = $("#map-follow").checked;
    syncMapContext();
  };
}
$("#map-auto").onchange = scheduleMapRefresh;
document.addEventListener("visibilitychange", () => {
  clearTimeout(mapTimer);
  if (!document.hidden && location.hash === "#map") loadWorldMap();
});
window.addEventListener("hashchange", () => {
  clearTimeout(mapTimer);
  if (location.hash === "#map") loadWorldMap();
});
drawWorldMap();
