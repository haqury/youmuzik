const urlInput = document.getElementById("url");
const formatInput = document.getElementById("format");
const browserInput = document.getElementById("browser");
const folderInput = document.getElementById("folder");
const cookiesInput = document.getElementById("cookies");
const previewBtn = document.getElementById("previewBtn");
const downloadBtn = document.getElementById("downloadBtn");
const cancelBtn = document.getElementById("cancelBtn");
const openBtn = document.getElementById("openBtn");
const statusEl = document.getElementById("status");
const playlistCard = document.getElementById("playlistCard");
const playlistTitle = document.getElementById("playlistTitle");
const playlistMeta = document.getElementById("playlistMeta");
const trackList = document.getElementById("trackList");
const selectAll = document.getElementById("selectAll");
const progressWrap = document.getElementById("progressWrap");
const progressFill = document.getElementById("progressFill");
const progressText = document.getElementById("progressText");

let playlist = null;
let currentJob = null;
let pollTimer = null;
let lastFolder = folderInput.value;

function setStatus(text, kind = "") {
  statusEl.textContent = text;
  statusEl.className = `status ${kind}`.trim();
}

function payloadBase() {
  return {
    browser: browserInput.value,
    cookies_file: cookiesInput.value.trim(),
    folder: folderInput.value.trim(),
    format: formatInput.value,
  };
}

function formatDuration(seconds) {
  if (!seconds && seconds !== 0) return "";
  const m = Math.floor(seconds / 60);
  const s = String(seconds % 60).padStart(2, "0");
  return `${m}:${s}`;
}

function renderTracks(tracks) {
  trackList.innerHTML = "";
  tracks.forEach((track) => {
    const item = document.createElement("li");
    item.className = "track";
    item.dataset.id = track.id;
    item.innerHTML = `
      <input type="checkbox" class="pick" checked />
      <div>
        <strong></strong>
        <small></small>
      </div>
      <div class="state">${formatDuration(track.duration)}</div>
    `;
    item.querySelector("strong").textContent = track.title;
    item.querySelector("small").textContent = track.artist;
    trackList.appendChild(item);
  });
}

function selectedTracks() {
  if (!playlist) return [];
  const ids = new Set(
    [...trackList.querySelectorAll(".track")]
      .filter((row) => row.querySelector(".pick").checked)
      .map((row) => row.dataset.id)
  );
  return playlist.tracks.filter((track) => ids.has(track.id));
}

function updateTrackRow(track) {
  const row = trackList.querySelector(`.track[data-id="${CSS.escape(track.id)}"]`);
  if (!row) return;
  row.className = `track ${track.status}`;
  const state = row.querySelector(".state");
  if (track.status === "downloading") {
    state.textContent = `${track.progress}%`;
  } else if (track.status === "done") {
    state.textContent = "готово";
  } else if (track.status === "skipped") {
    state.textContent = "уже есть";
  } else if (track.status === "error") {
    state.textContent = track.message || "ошибка";
  } else if (track.status === "cancelled") {
    state.textContent = "стоп";
  } else {
    state.textContent = "в очереди";
  }
}

async function preview() {
  const url = urlInput.value.trim();
  if (!url) {
    setStatus("Вставь ссылку на плейлист.", "error");
    return;
  }
  previewBtn.disabled = true;
  setStatus("Читаю плейлист...");
  try {
    const res = await fetch("/api/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, ...payloadBase() }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Не удалось прочитать плейлист");
    playlist = data;
    playlistTitle.textContent = data.title;
    playlistMeta.textContent = `${data.count} треков${data.uploader ? " · " + data.uploader : ""}`;
    renderTracks(data.tracks);
    playlistCard.classList.remove("hidden");
    progressWrap.classList.add("hidden");
    downloadBtn.disabled = false;
    selectAll.checked = true;
    setStatus("Можно скачивать выбранные треки.", "ok");
  } catch (err) {
    setStatus(err.message, "error");
  } finally {
    previewBtn.disabled = false;
  }
}

async function pollJob() {
  if (!currentJob) return;
  const res = await fetch(`/api/jobs/${currentJob}`);
  const data = await res.json();
  if (!res.ok) {
    setStatus(data.error || "Не удалось получить статус", "error");
    return;
  }
  data.tracks.forEach(updateTrackRow);
  const pct = data.total ? Math.round((data.done / data.total) * 100) : 0;
  progressFill.style.width = `${pct}%`;
  progressText.textContent = `${data.done} из ${data.total}`;
  lastFolder = data.folder || lastFolder;
  if (["finished", "error", "cancelled"].includes(data.status)) {
    clearInterval(pollTimer);
    pollTimer = null;
    downloadBtn.disabled = false;
    cancelBtn.hidden = true;
    previewBtn.disabled = false;
    if (data.status === "finished") setStatus(`Готово. Файлы в ${data.folder}`, "ok");
    if (data.status === "cancelled") setStatus("Загрузка остановлена.");
    if (data.status === "error") setStatus(data.error || "Ошибка загрузки", "error");
  }
}

async function download() {
  const tracks = selectedTracks();
  if (!tracks.length) {
    setStatus("Выбери хотя бы один трек.", "error");
    return;
  }
  downloadBtn.disabled = true;
  previewBtn.disabled = true;
  cancelBtn.hidden = false;
  progressWrap.classList.remove("hidden");
  progressFill.style.width = "0%";
  setStatus("Скачиваю только аудио...");
  try {
    const res = await fetch("/api/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...payloadBase(),
        playlist: playlist.title,
        tracks,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Не удалось начать загрузку");
    currentJob = data.id;
    data.tracks.forEach(updateTrackRow);
    pollTimer = setInterval(pollJob, 600);
    pollJob();
  } catch (err) {
    downloadBtn.disabled = false;
    previewBtn.disabled = false;
    cancelBtn.hidden = true;
    setStatus(err.message, "error");
  }
}

async function cancel() {
  if (!currentJob) return;
  await fetch(`/api/jobs/${currentJob}/cancel`, { method: "POST" });
}

async function openFolder() {
  const res = await fetch("/api/open-folder", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: lastFolder || folderInput.value.trim() }),
  });
  const data = await res.json();
  if (!res.ok) setStatus(data.error || "Не удалось открыть папку", "error");
}

previewBtn.addEventListener("click", preview);
downloadBtn.addEventListener("click", download);
cancelBtn.addEventListener("click", cancel);
openBtn.addEventListener("click", openFolder);
urlInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter") preview();
});
selectAll.addEventListener("change", () => {
  trackList.querySelectorAll(".pick").forEach((box) => {
    box.checked = selectAll.checked;
  });
});
