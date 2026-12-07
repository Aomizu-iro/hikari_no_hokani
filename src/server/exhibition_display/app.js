const mainImage = document.getElementById("mainImage");
const imagePanel = document.querySelector(".image-panel");
const imageState = document.getElementById("imageState");
const historyElement = document.getElementById("history");
const archiveOverlay = document.getElementById("archiveOverlay");
const archiveGrid = document.getElementById("archiveGrid");
const archivePage = document.getElementById("archivePage");
const generationSound = document.getElementById("generationSound");

const values = {
  prompt: document.getElementById("prompt"),
  bpm: document.getElementById("bpm"),
  sound: document.getElementById("sound"),
  temp: document.getElementById("temp"),
  humid: document.getElementById("humid"),
  pressure: document.getElementById("pressure"),
  timestamp: document.getElementById("timestamp"),
};

let captures = [];
let selectedIndex = 0;
const archivePageSize = 20;
let activeCaptureId = null;
let viewMode = "live";
let lastStage = "waiting";
let idleTimer = null;
let displayInitialized = false;
let lastCompletedCaptureId = null;
let controllerSequence = 0;
let controllerInitialized = false;
let soundUnlocked = false;

async function unlockSound() {
  if (soundUnlocked) return;
  try {
    generationSound.muted = true;
    await generationSound.play();
    generationSound.pause();
    generationSound.currentTime = 0;
    generationSound.muted = false;
    soundUnlocked = true;
  } catch (error) {
    console.warn("Sound playback needs a user interaction", error);
  }
}

function playGenerationSound() {
  if (!soundUnlocked) return;
  generationSound.currentTime = 0;
  generationSound.play().catch((error) => console.warn("Could not play generation sound", error));
}

document.addEventListener("pointerdown", unlockSound, { once: true });
document.addEventListener("keydown", unlockSound, { once: true });

document.addEventListener("keydown", (event) => {
  if (event.repeat) return;
  const keyboardActions = {
    ArrowLeft: "left",
    ArrowRight: "right",
    ArrowUp: "up",
    ArrowDown: "down",
    Enter: "press",
    " ": "press",
    Escape: "back",
    Backspace: "back",
  };
  const action = keyboardActions[event.key];
  if (!action) return;
  event.preventDefault();
  handleControllerAction(action);
});

function formatNumber(value, unit, digits = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? `${number.toFixed(digits)} ${unit}` : "—";
}

function firstSensorValue(sensors, ...keys) {
  for (const key of keys) {
    if (sensors[key] !== undefined && sensors[key] !== null) return sensors[key];
  }
  return null;
}

function formatTimestamp(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat("ja-JP", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).format(date);
}

function setImage(url) {
  if (!url || mainImage.dataset.url === url) return;
  mainImage.classList.remove("is-visible");
  const nextImage = new Image();
  nextImage.onload = () => {
    mainImage.src = url;
    mainImage.dataset.url = url;
    requestAnimationFrame(() => mainImage.classList.add("is-visible"));
  };
  nextImage.src = `${url}?v=${Date.now()}`;
}

function renderDetails(capture) {
  const sensors = capture.sensors || {};
  values.prompt.textContent = capture.prompt || "—";
  values.bpm.textContent = formatNumber(firstSensorValue(sensors, "bpm", "heart_rate"), "bpm");
  const soundDbfs = firstSensorValue(sensors, "sound_dbfs");
  values.sound.textContent = Number.isFinite(Number(soundDbfs))
    ? formatNumber(soundDbfs, "dBFS", 1)
    : formatNumber(firstSensorValue(sensors, "sound", "sound_level"), "%", 1);
  values.temp.textContent = formatNumber(firstSensorValue(sensors, "temp", "temperature", "temperature_c"), "°C", 1);
  values.humid.textContent = formatNumber(firstSensorValue(sensors, "humid", "humidity", "humidity_percent"), "%", 1);
  values.pressure.textContent = formatNumber(firstSensorValue(sensors, "pressure", "pressure_hpa"), "hPa", 1);
  values.timestamp.textContent = formatTimestamp(capture.captured_at);
}

function selectedCapture() {
  return captures[selectedIndex] || null;
}

function clampSelection(index) {
  return Math.max(0, Math.min(index, Math.max(0, captures.length - 1)));
}

function selectCapture(index, mode = "generated") {
  if (!captures.length) return;
  selectedIndex = clampSelection(index);
  const capture = selectedCapture();
  activeCaptureId = capture.capture_id;
  const reconstructing = mode === "edge" || !capture.image_url;
  imagePanel.classList.toggle("is-reconstructing", reconstructing);
  imageState.hidden = !reconstructing;
  setImage(reconstructing ? capture.edge_url : capture.image_url);
  renderDetails(capture);
  renderHistory();
  renderArchiveGrid();
}

function renderHistory() {
  historyElement.replaceChildren();
  captures.slice(0, 12).reverse().forEach((capture) => {
    const originalIndex = captures.indexOf(capture);
    const button = document.createElement("button");
    button.type = "button";
    button.classList.toggle("is-active", capture.capture_id === activeCaptureId);
    button.setAttribute("aria-label", `撮影 ${formatTimestamp(capture.captured_at)}`);
    const thumbnail = document.createElement("img");
    thumbnail.src = `${capture.image_url || capture.edge_url}?thumbnail=1`;
    thumbnail.alt = "";
    button.append(thumbnail);
    button.addEventListener("click", () => {
      viewMode = "detail";
      archiveOverlay.hidden = true;
      selectCapture(originalIndex);
    });
    historyElement.append(button);
  });
}

function renderArchiveGrid() {
  if (archiveOverlay.hidden) return;
  archiveGrid.replaceChildren();
  const pageStart = Math.floor(selectedIndex / archivePageSize) * archivePageSize;
  const pageEnd = Math.min(pageStart + archivePageSize, captures.length);
  archivePage.textContent = `${pageStart + 1}–${pageEnd} / ${captures.length}`;
  captures.slice(pageStart, pageEnd).forEach((capture, pageIndex) => {
    const index = pageStart + pageIndex;
    const item = document.createElement("div");
    item.className = "archive-item";
    item.classList.toggle("is-selected", index === selectedIndex);
    const image = document.createElement("img");
    image.src = `${capture.image_url || capture.edge_url}?thumbnail=1`;
    image.alt = "";
    const label = document.createElement("span");
    label.textContent = formatTimestamp(capture.captured_at);
    item.append(image, label);
    archiveGrid.append(item);
  });
}

function openArchive() {
  if (!captures.length) return;
  viewMode = "archive";
  archiveOverlay.hidden = false;
  renderArchiveGrid();
}

function closeArchive() {
  archiveOverlay.hidden = true;
}

function moveSelection(delta) {
  if (!captures.length) return;
  selectCapture(selectedIndex + delta);
}

function handleControllerAction(action) {
  if (!captures.length) return;
  if (viewMode === "archive") {
    if (action === "left") moveSelection(-1);
    if (action === "right") moveSelection(1);
    if (action === "up") moveSelection(-5);
    if (action === "down") moveSelection(5);
    if (action === "press") {
      viewMode = "detail";
      closeArchive();
      selectCapture(selectedIndex);
    }
    if (action === "back") {
      viewMode = "live";
      closeArchive();
    }
    return;
  }

  if (action === "press") {
    openArchive();
    return;
  }
  if (action === "back") {
    viewMode = "live";
    return;
  }
  if (action === "left") {
    viewMode = "detail";
    moveSelection(1);
  }
  if (action === "right") {
    viewMode = "detail";
    moveSelection(-1);
  }
}

async function refreshHistory() {
  const priorCaptureId = activeCaptureId;
  const response = await fetch("/exhibition/api/history?limit=120", { cache: "no-store" });
  if (!response.ok) throw new Error("Could not load capture history");
  const payload = await response.json();
  captures = Array.isArray(payload.captures) ? payload.captures : [];
  const preservedIndex = captures.findIndex((capture) => capture.capture_id === priorCaptureId);
  if (preservedIndex >= 0) selectedIndex = preservedIndex;
  else selectedIndex = clampSelection(selectedIndex);
}

async function pollController() {
  try {
    const response = await fetch(`/control/api/commands?after=${controllerSequence}`, { cache: "no-store" });
    if (!response.ok) return;
    const payload = await response.json();
    const commands = payload.commands || [];
    if (!controllerInitialized) {
      commands.forEach((command) => {
        controllerSequence = Math.max(controllerSequence, command.id || 0);
      });
      controllerInitialized = true;
      return;
    }
    commands.forEach((command) => {
      controllerSequence = Math.max(controllerSequence, command.id || 0);
      handleControllerAction(command.action);
    });
  } catch (error) {
    console.warn("Controller polling failed", error);
  }
}

function startIdleCycle() {
  clearInterval(idleTimer);
  idleTimer = setInterval(() => {
    if (lastStage !== "waiting" || viewMode !== "live" || captures.length < 2) return;
    moveSelection(selectedIndex + 1);
  }, 12000);
}

async function refreshDisplay() {
  try {
    await refreshHistory();
    const response = await fetch("/monitor/api", { cache: "no-store" });
    const state = response.ok ? await response.json() : { stage: "waiting" };
    lastStage = state.stage || "waiting";
    const newest = captures[0];
    const isGenerating = ["received", "interpreting", "generating"].includes(lastStage);
    const isNewCompletion = newest?.capture_id && newest.capture_id !== lastCompletedCaptureId;

    if (isGenerating && newest) {
      viewMode = "live";
      closeArchive();
      selectCapture(0, "edge");
      renderDetails({ ...newest, prompt: state.prompt || newest.prompt, sensors: state.sensors || newest.sensors });
    } else if (lastStage === "completed" && newest?.image_url && (!displayInitialized || isNewCompletion)) {
      viewMode = "live";
      closeArchive();
      selectCapture(0);
      if (displayInitialized) playGenerationSound();
      lastCompletedCaptureId = newest.capture_id;
    } else if (!activeCaptureId && newest) {
      selectCapture(0);
    } else {
      renderHistory();
      renderArchiveGrid();
    }
    displayInitialized = true;
  } catch (error) {
    console.warn("Exhibition display refresh failed", error);
  }
}

refreshDisplay().then(startIdleCycle);
setInterval(refreshDisplay, 2000);
setInterval(pollController, 250);
