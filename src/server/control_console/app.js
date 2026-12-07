const element = (id) => document.getElementById(id);
const fields = Object.fromEntries([
  "connection", "stage", "message", "captureId", "updatedAt", "lastSeen",
  "duration", "prompt", "temp", "humid", "sound", "bpm", "controlnet",
  "pressure",
  "error", "events", "eventCount", "archive", "archiveCount",
].map((id) => [id, element(id)]));

function formatTime(value, withDate = true) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat("ja-JP", withDate
    ? { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }
    : { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(date);
}

function number(value, unit, digits = 1) {
  const numeric = Number(value);
  return Number.isFinite(numeric) ? `${numeric.toFixed(digits)} ${unit}` : "—";
}

function renderState(state) {
  const sensors = state.sensors || {};
  const control = state.controlnet || {};
  fields.stage.textContent = String(state.stage || "waiting").toUpperCase();
  fields.stage.classList.toggle("is-error", state.stage === "error");
  fields.message.textContent = state.message || "—";
  fields.captureId.textContent = state.capture_id || "—";
  fields.updatedAt.textContent = formatTime(state.updated_at);
  fields.lastSeen.textContent = formatTime(state.last_seen_at);
  fields.duration.textContent = state.duration_seconds == null ? "—" : `${state.duration_seconds} sec`;
  fields.prompt.textContent = state.prompt || "—";
  fields.temp.textContent = number(sensors.temp, "°C");
  fields.humid.textContent = number(sensors.humid, "%");
  fields.pressure.textContent = number(sensors.pressure, "hPa");
  fields.sound.textContent = Number.isFinite(Number(sensors.sound_dbfs))
    ? number(sensors.sound_dbfs, "dBFS")
    : number(sensors.sound, "%");
  fields.bpm.textContent = number(sensors.bpm, "bpm", 0);
  fields.controlnet.textContent = control.weight == null ? "—" : `weight ${control.weight} / canny ${control.threshold_low}–${control.threshold_high}`;
  fields.error.textContent = state.error || "—";
}

function renderEvents(events) {
  fields.eventCount.textContent = `(${events.length})`;
  fields.events.replaceChildren();
  events.forEach((event) => {
    const item = document.createElement("li");
    const line = document.createElement("span");
    const time = document.createElement("span");
    time.className = "event-time";
    time.textContent = formatTime(event.at, false);
    const stage = document.createElement("span");
    stage.className = "event-stage";
    stage.textContent = String(event.stage || "").toUpperCase();
    line.append(time, stage, document.createTextNode(`  ${event.message || ""}`));
    item.append(line);
    if (event.error) {
      const error = document.createElement("span");
      error.className = "event-error";
      error.textContent = `ERROR: ${event.error}`;
      item.append(error);
    }
    fields.events.append(item);
  });
}

function renderArchive(captures) {
  fields.archiveCount.textContent = `(${captures.length})`;
  fields.archive.replaceChildren();
  captures.forEach((capture) => {
    const item = document.createElement("li");
    const image = document.createElement("img");
    image.src = `${capture.image_url || capture.edge_url}?thumbnail=1`;
    image.alt = "";
    const details = document.createElement("div");
    const time = document.createElement("div");
    time.className = "archive-time";
    time.textContent = formatTime(capture.captured_at);
    const status = document.createElement("div");
    status.className = "archive-status";
    status.textContent = `${String(capture.status || "unknown").toUpperCase()} · ${capture.capture_id}`;
    const prompt = document.createElement("div");
    prompt.className = "archive-prompt";
    prompt.textContent = capture.prompt || "prompt unavailable";
    details.append(time, status, prompt);
    item.append(image, details);
    fields.archive.append(item);
  });
}

async function refresh() {
  try {
    const [stateResponse, eventsResponse, archiveResponse] = await Promise.all([
      fetch("/monitor/api", { cache: "no-store" }),
      fetch("/control/api/events", { cache: "no-store" }),
      fetch("/exhibition/api/history?limit=120", { cache: "no-store" }),
    ]);
    if (!stateResponse.ok || !eventsResponse.ok || !archiveResponse.ok) throw new Error("server response failed");
    renderState(await stateResponse.json());
    renderEvents((await eventsResponse.json()).events || []);
    renderArchive((await archiveResponse.json()).captures || []);
    fields.connection.textContent = "CONNECTED";
    fields.connection.classList.remove("is-error");
  } catch (error) {
    fields.connection.textContent = "CONNECTION LOST";
    fields.connection.classList.add("is-error");
  }
}

refresh();
setInterval(refresh, 1500);
