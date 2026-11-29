let currentRoot = "Movies";
let currentPath = "";
let selectedQueue = [];
let searchTimeout = null;
let eventSource = null;
let currentFolderFiles = [];
let currentSearchResults = [];

// Natural sorting in JavaScript (handles S01E01, S01E02, S01E10 properly)
function naturalCompare(a, b) {
  return a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });
}

// Initialization
document.addEventListener("DOMContentLoaded", () => {
  loadDirectory("");
  pollDriveStatus();
  setInterval(pollDriveStatus, 5000);
});

// Drive Status
async function pollDriveStatus() {
  try {
    const res = await fetch("/api/drive");
    const data = await res.json();
    const badge = document.getElementById("drive-badge");
    const text = document.getElementById("drive-text");

    if (data.is_busy) {
      badge.className = "badge badge-warning";
      text.textContent = "Drive Busy / Burning";
    } else if (data.is_blank) {
      badge.className = "badge badge-success";
      text.textContent = `Ready (${data.product || "Blank DVD-R"})`;
    } else if (data.has_media) {
      badge.className = "badge badge-warning";
      text.textContent = "Disc Inserted (Not Blank)";
    } else {
      badge.className = "badge badge-neutral";
      text.textContent = "No Disc Inserted";
    }
  } catch (err) {
    console.error("Drive poll error:", err);
  }
}

// Navigation & Browsing
function switchRoot(rootKey) {
  currentRoot = rootKey;
  currentPath = "";
  document.getElementById("tab-movies").classList.toggle("active", rootKey === "Movies");
  document.getElementById("tab-tv").classList.toggle("active", rootKey === "TV Shows");
  document.getElementById("search-input").value = "";
  document.getElementById("clear-search-btn").style.display = "none";
  loadDirectory("");
}

async function loadDirectory(subPath) {
  currentPath = subPath;
  updateBreadcrumbs(subPath);

  const container = document.getElementById("file-list");
  container.innerHTML = '<div class="loading-spinner">Loading files...</div>';

  try {
    const res = await fetch(`/api/browse?root=${encodeURIComponent(currentRoot)}&path=${encodeURIComponent(subPath)}`);
    const data = await res.json();
    currentFolderFiles = data.files || [];
    renderFileList(data.directories, data.files);
  } catch (err) {
    container.innerHTML = `<div class="empty-queue"><p>Error loading directory: ${err.message}</p></div>`;
  }
}

function updateBreadcrumbs(subPath) {
  const container = document.getElementById("breadcrumbs");
  container.innerHTML = `<span class="crumb" onclick="navigateTo('')">${currentRoot}</span>`;

  if (!subPath) return;

  const parts = subPath.split("/").filter(Boolean);
  let accumulated = "";
  for (const part of parts) {
    accumulated += (accumulated ? "/" : "") + part;
    const target = accumulated;
    container.innerHTML += ` <span>/</span> <span class="crumb" onclick="navigateTo('${target}')">${part}</span>`;
  }
}

function navigateTo(targetPath) {
  loadDirectory(targetPath);
}

function renderFileList(dirs, files) {
  const container = document.getElementById("file-list");
  container.innerHTML = "";

  // If there are files in this folder, add an "Add All" banner at the top
  if (files && files.length > 0) {
    const allBar = document.createElement("div");
    allBar.className = "bulk-action-bar";
    allBar.innerHTML = `
      <span>Found <strong>${files.length}</strong> videos in this folder</span>
      <button class="btn btn-sm btn-primary" onclick="addAllCurrentFolder()">
        ➕ Add All ${files.length} Episodes
      </button>
    `;
    container.appendChild(allBar);
  }

  if (dirs.length === 0 && (!files || files.length === 0)) {
    container.innerHTML = '<div class="empty-queue"><p>No folders or video files found here</p></div>';
    return;
  }

  // Render subdirectories
  for (const d of dirs) {
    const item = document.createElement("div");
    item.className = "file-item is-dir";
    item.innerHTML = `
      <div class="file-info" onclick="loadDirectory('${escapeJs(d.rel_path)}')">
        <span class="file-icon">📁</span>
        <div>
          <span class="file-name">${escapeHtml(d.name)}</span>
        </div>
      </div>
      <div class="dir-actions">
        <button class="btn btn-xs btn-ghost" onclick="event.stopPropagation(); addFolderByPath('${escapeJs(d.rel_path)}', '${escapeJs(d.name)}')">
          ➕ Add Folder
        </button>
      </div>
    `;
    container.appendChild(item);
  }

  // Render video files (sorted naturally)
  for (const f of files) {
    const isAdded = selectedQueue.some(item => item.path === f.path);
    const sizeMb = (f.size / (1024 * 1024)).toFixed(0);
    const item = document.createElement("div");
    item.className = "file-item";
    item.innerHTML = `
      <div class="file-info">
        <span class="file-icon">🎬</span>
        <div>
          <span class="file-name">${escapeHtml(f.name)}</span>
          <span class="file-meta">${sizeMb} MB</span>
        </div>
      </div>
      <button class="add-btn" onclick="addToQueue('${escapeJs(f.path)}', '${escapeJs(f.name)}')" ${isAdded ? 'disabled' : ''}>
        ${isAdded ? '✓' : '+'}
      </button>
    `;
    container.appendChild(item);
  }
}

// Bulk Add from Folder
async function addAllCurrentFolder() {
  if (!currentFolderFiles || currentFolderFiles.length === 0) return;
  const paths = currentFolderFiles.map(f => f.path);
  await addBatchVideos(paths);
}

async function addFolderByPath(subPath, folderName) {
  const container = document.getElementById("file-list");
  const prevHtml = container.innerHTML;
  container.innerHTML = `<div class="loading-spinner">Scanning and probing all episodes in "${escapeHtml(folderName)}"...</div>`;

  try {
    const res = await fetch("/api/folder_videos", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ root: currentRoot, path: subPath })
    });
    const videos = await res.json();
    if (!videos || videos.length === 0) {
      alert(`No video files found in ${folderName}`);
      container.innerHTML = prevHtml;
      return;
    }

    // Add probed videos into queue preserving natural sort order
    let addedCount = 0;
    for (const v of videos) {
      if (!selectedQueue.some(item => item.path === v.path)) {
        selectedQueue.push({
          path: v.path,
          filename: v.filename,
          duration: v.duration,
          width: v.width,
          height: v.height,
          probing: false
        });
        addedCount++;
      }
    }

    renderQueue();
    updateCapacityMetrics();
    loadDirectory(currentPath);
  } catch (err) {
    alert("Error adding folder: " + err.message);
    container.innerHTML = prevHtml;
  }
}

async function addBatchVideos(paths) {
  // Filter out already added paths
  const newPaths = paths.filter(p => !selectedQueue.some(item => item.path === p));
  if (newPaths.length === 0) return;

  // Add optimistic placeholders
  newPaths.forEach(p => {
    const fn = p.split("/").pop();
    selectedQueue.push({ path: p, filename: fn, duration: 0, probing: true });
  });

  renderQueue();

  try {
    const res = await fetch("/api/probe_batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths: newPaths })
    });
    const probedList = await res.json();

    probedList.forEach(probed => {
      const entry = selectedQueue.find(item => item.path === probed.path);
      if (entry) {
        entry.duration = probed.duration;
        entry.width = probed.width;
        entry.height = probed.height;
        entry.audio_streams = probed.audio_streams || [];
        entry.selected_audio_stream_index = probed.selected_audio_stream_index ?? null;
        entry.selected_audio_label = probed.selected_audio_label || "";
        entry.probing = false;
      }
    });
  } catch (err) {
    console.error("Batch probe failed:", err);
  }

  renderQueue();
  updateCapacityMetrics();
  loadDirectory(currentPath);
}

// Search
function debounceSearch() {
  clearTimeout(searchTimeout);
  const q = document.getElementById("search-input").value.trim();
  document.getElementById("clear-search-btn").style.display = q ? "block" : "none";

  if (!q) {
    loadDirectory(currentPath);
    return;
  }

  searchTimeout = setTimeout(async () => {
    const container = document.getElementById("file-list");
    container.innerHTML = '<div class="loading-spinner">Searching library...</div>';
    try {
      const res = await fetch(`/api/search?q=${encodeURIComponent(q)}&root=${encodeURIComponent(currentRoot)}&limit=300`);
      const results = await res.json();
      currentSearchResults = results;
      renderSearchResults(results);
    } catch (err) {
      container.innerHTML = `<div class="empty-queue"><p>Search error: ${err.message}</p></div>`;
    }
  }, 200);
}

function clearSearch() {
  document.getElementById("search-input").value = "";
  document.getElementById("clear-search-btn").style.display = "none";
  loadDirectory(currentPath);
}

function renderSearchResults(results) {
  const container = document.getElementById("file-list");
  container.innerHTML = "";

  if (results.length === 0) {
    container.innerHTML = '<div class="empty-queue"><p>No matching video files found</p></div>';
    return;
  }

  // Bulk add search results button
  const allBar = document.createElement("div");
  allBar.className = "bulk-action-bar";
  allBar.innerHTML = `
    <span>Found <strong>${results.length}</strong> matching item${results.length === 1 ? '' : 's'}</span>
    <button class="btn btn-sm btn-primary" onclick="addAllSearchResults()">
      ➕ Add All ${results.length} Results
    </button>
  `;
  container.appendChild(allBar);

  for (const f of results) {
    const isAdded = selectedQueue.some(item => item.path === f.path);
    const sizeMb = (f.size / (1024 * 1024)).toFixed(0);
    const item = document.createElement("div");
    item.className = "file-item";

    let metaHtml = "";
    if (f.media_type === "TV") {
      const seriesDisplay = f.series || f.folder;
      const seasonDisplay = f.season ? ` • ${escapeHtml(f.season)}` : "";
      metaHtml = `<span class="badge badge-info" style="font-size: 0.7rem; padding: 2px 6px;">TV</span> <span class="file-series">${escapeHtml(seriesDisplay)}</span>${seasonDisplay} • ${sizeMb} MB`;
    } else {
      const yearDisplay = f.year ? `(${f.year}) • ` : "";
      metaHtml = `<span class="badge badge-neutral" style="font-size: 0.7rem; padding: 2px 6px;">Movie</span> ${yearDisplay}${sizeMb} MB`;
    }

    item.innerHTML = `
      <div class="file-info">
        <span class="file-icon">🎬</span>
        <div>
          <span class="file-name">${escapeHtml(f.name)}</span>
          <span class="file-meta">${metaHtml}</span>
        </div>
      </div>
      <button class="add-btn" onclick="addToQueue('${escapeJs(f.path)}', '${escapeJs(f.name)}')" ${isAdded ? 'disabled' : ''}>
        ${isAdded ? '✓' : '+'}
      </button>
    `;
    container.appendChild(item);
  }
}

async function addAllSearchResults() {
  if (!currentSearchResults || currentSearchResults.length === 0) return;
  const paths = currentSearchResults.map(f => f.path);
  await addBatchVideos(paths);
}

// Queue Management & Sorting
async function addToQueue(path, name) {
  if (selectedQueue.some(item => item.path === path)) return;

  const entry = { path, filename: name, duration: 0, probing: true };
  selectedQueue.push(entry);
  renderQueue();

  try {
    const res = await fetch("/api/probe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path })
    });
    const probed = await res.json();
    entry.duration = probed.duration;
    entry.width = probed.width;
    entry.height = probed.height;
    entry.audio_streams = probed.audio_streams || [];
    entry.selected_audio_stream_index = probed.selected_audio_stream_index ?? null;
    entry.selected_audio_label = probed.selected_audio_label || "";
    entry.probing = false;
  } catch (err) {
    console.error("Probe failed:", err);
    entry.probing = false;
  }

  renderQueue();
  updateCapacityMetrics();

  const searchVal = document.getElementById("search-input").value.trim();
  if (searchVal) debounceSearch();
  else loadDirectory(currentPath);
}

function sortQueue() {
  selectedQueue.sort((a, b) => naturalCompare(a.filename, b.filename));
  renderQueue();
  updateCapacityMetrics();
}

function removeFromQueue(index) {
  selectedQueue.splice(index, 1);
  renderQueue();
  updateCapacityMetrics();
  loadDirectory(currentPath);
}

function moveUp(index) {
  if (index <= 0) return;
  const temp = selectedQueue[index];
  selectedQueue[index] = selectedQueue[index - 1];
  selectedQueue[index - 1] = temp;
  renderQueue();
}

function moveDown(index) {
  if (index >= selectedQueue.length - 1) return;
  const temp = selectedQueue[index];
  selectedQueue[index] = selectedQueue[index + 1];
  selectedQueue[index + 1] = temp;
  renderQueue();
}

function clearQueue() {
  selectedQueue = [];
  renderQueue();
  updateCapacityMetrics();
  loadDirectory(currentPath);
}

function renderQueue() {
  const container = document.getElementById("queue-list");
  if (selectedQueue.length === 0) {
    container.innerHTML = `
      <div class="empty-queue">
        <div class="empty-icon">📁</div>
        <p>No movies or episodes selected yet</p>
        <span class="subtext">Browse folders or search on the left and click "+" to add</span>
      </div>
    `;
    return;
  }

  container.innerHTML = "";
  selectedQueue.forEach((item, idx) => {
    const mins = item.probing ? "Probing..." : `${Math.round(item.duration / 60)} mins`;

    let audioHtml = "";
    if (item.audio_streams && item.audio_streams.length > 1) {
      const options = item.audio_streams.map(a => 
        `<option value="${a.stream_index}" ${a.stream_index === item.selected_audio_stream_index ? 'selected' : ''}>${escapeHtml(a.label)}</option>`
      ).join("");
      audioHtml = `
        <div class="queue-audio-selector">
          <span class="audio-icon" title="Audio Track">🔊</span>
          <select onchange="updateQueueAudioTrack(${idx}, this.value)" class="audio-dropdown" title="Audio Track Selection">
            ${options}
          </select>
        </div>
      `;
    } else if (item.selected_audio_label) {
      audioHtml = `<div class="file-meta-audio">🔊 ${escapeHtml(item.selected_audio_label)}</div>`;
    }

    const div = document.createElement("div");
    div.className = "queue-item";
    div.innerHTML = `
      <div class="queue-title-info">
        <span class="title-num">Title ${idx + 1}</span>
        <div>
          <span class="queue-name">${escapeHtml(item.filename)}</span>
          <span class="file-meta">${mins}</span>
          ${audioHtml}
        </div>
      </div>
      <div class="queue-actions">
        ${idx > 0 ? `<button class="icon-btn" onclick="moveUp(${idx})" title="Move Up">▲</button>` : ''}
        ${idx < selectedQueue.length - 1 ? `<button class="icon-btn" onclick="moveDown(${idx})" title="Move Down">▼</button>` : ''}
        <button class="icon-btn" onclick="removeFromQueue(${idx})" title="Remove">✕</button>
      </div>
    `;
    container.appendChild(div);
  });
}

function updateQueueAudioTrack(index, streamIndexStr) {
  const streamIdx = parseInt(streamIndexStr, 10);
  if (selectedQueue[index]) {
    selectedQueue[index].selected_audio_stream_index = streamIdx;
    const found = (selectedQueue[index].audio_streams || []).find(a => a.stream_index === streamIdx);
    if (found) {
      selectedQueue[index].selected_audio_label = found.label;
    }
  }
}

// Capacity Gauge Calculation
async function updateCapacityMetrics() {
  const burnBtn = document.getElementById("burn-btn");
  if (selectedQueue.length === 0) {
    document.getElementById("meter-fill").style.width = "0%";
    document.getElementById("space-text").textContent = "0 MB / 4,400 MB";
    document.getElementById("percentage-text").textContent = "0% Used";
    document.getElementById("runtime-val").textContent = "0m";
    document.getElementById("bitrate-val").textContent = "-";
    document.getElementById("titles-val").textContent = "0";
    document.getElementById("quality-badge").textContent = "Ready";
    document.getElementById("quality-badge").className = "badge badge-neutral";
    document.getElementById("warning-box").style.display = "none";
    burnBtn.disabled = true;
    return;
  }

  try {
    const res = await fetch("/api/calculate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items: selectedQueue })
    });
    const data = await res.json();

    const meterFill = document.getElementById("meter-fill");
    meterFill.style.width = `${data.percentage_used}%`;
    meterFill.style.backgroundColor = data.quality_color;

    document.getElementById("space-text").textContent = `${data.estimated_size_mb} MB / 4,400 MB`;
    document.getElementById("percentage-text").textContent = `${data.percentage_used}% Used`;
    document.getElementById("runtime-val").textContent = data.duration_formatted;
    document.getElementById("bitrate-val").textContent = `${data.video_bitrate_kbps} kbps`;
    document.getElementById("titles-val").textContent = data.count;

    const badge = document.getElementById("quality-badge");
    badge.textContent = data.quality_tier;
    badge.style.color = data.quality_color;
    badge.style.borderColor = data.quality_color;
    badge.style.background = "rgba(255,255,255,0.05)";

    const warnBox = document.getElementById("warning-box");
    if (data.warning) {
      warnBox.textContent = `⚠️ ${data.warning}`;
      warnBox.style.display = "block";
    } else {
      warnBox.style.display = "none";
    }

    burnBtn.disabled = !data.can_fit || selectedQueue.length === 0;

    const labelInput = document.getElementById("disc-label");
    if (labelInput.value === "ODYSSEY_DVD" && selectedQueue.length > 0) {
      const cleanStem = selectedQueue[0].filename.replace(/\.[^/.]+$/, "").replace(/[^A-Za-z0-9]/g, "_").toUpperCase();
      labelInput.value = cleanStem.slice(0, 18);
    }
  } catch (err) {
    console.error("Calculate failed:", err);
  }
}

// Burn Process
async function startBurn() {
  if (selectedQueue.length === 0) return;

  const label = document.getElementById("disc-label").value.trim() || "ODYSSEY_DVD";
  const speed = parseInt(document.getElementById("burn-speed").value, 10) || 4;

  const modal = document.getElementById("burn-modal");
  const modalTitle = document.getElementById("burn-modal-title");
  const modalStatus = document.getElementById("burn-modal-status");
  const stepText = document.getElementById("current-step-text");
  const progressBar = document.getElementById("burn-progress-bar");
  const percentText = document.getElementById("burn-percent-text");
  const consoleLog = document.getElementById("log-console");
  const closeBtn = document.getElementById("close-modal-btn");

  modal.style.display = "flex";
  modalTitle.textContent = "Burning DVD for Honda Odyssey";
  modalStatus.className = "badge badge-info";
  modalStatus.textContent = "Starting";
  stepText.textContent = "Preparing pipeline...";
  progressBar.style.width = "0%";
  percentText.textContent = "0%";
  consoleLog.innerHTML = "";
  closeBtn.style.display = "none";

  try {
    const res = await fetch("/api/burn", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        items: selectedQueue,
        label: label,
        speed: speed
      })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || "Failed to start burn");
    }

    listenBurnEvents();
  } catch (err) {
    modalStatus.className = "badge badge-danger";
    modalStatus.textContent = "Failed";
    stepText.textContent = `Error: ${err.message}`;
    closeBtn.style.display = "inline-block";
  }
}

function listenBurnEvents() {
  if (eventSource) eventSource.close();
  eventSource = new EventSource("/api/burn/events");

  const modalStatus = document.getElementById("burn-modal-status");
  const stepText = document.getElementById("current-step-text");
  const progressBar = document.getElementById("burn-progress-bar");
  const percentText = document.getElementById("burn-percent-text");
  const consoleLog = document.getElementById("log-console");
  const closeBtn = document.getElementById("close-modal-btn");

  eventSource.onmessage = (e) => {
    const state = JSON.parse(e.data);

    progressBar.style.width = `${state.progress}%`;
    percentText.textContent = `${state.progress}%`;
    stepText.textContent = state.current_step;

    if (state.logs && state.logs.length > 0) {
      consoleLog.innerHTML = state.logs.map(line => `<div>${escapeHtml(line)}</div>`).join("");
      consoleLog.scrollTop = consoleLog.scrollHeight;
    }

    if (state.status === "completed") {
      modalStatus.className = "badge badge-success";
      modalStatus.textContent = "Success";
      closeBtn.style.display = "inline-block";
      eventSource.close();
    } else if (state.status === "error") {
      modalStatus.className = "badge badge-danger";
      modalStatus.textContent = "Error";
      stepText.textContent = state.error_message || "An error occurred during burning";
      closeBtn.style.display = "inline-block";
      eventSource.close();
    } else {
      modalStatus.className = "badge badge-info";
      modalStatus.textContent = state.status.toUpperCase();
    }
  };

  eventSource.onerror = () => {
    console.log("SSE closed or disconnected");
  };
}

function closeBurnModal() {
  document.getElementById("burn-modal").style.display = "none";
  if (eventSource) {
    eventSource.close();
    eventSource = null;
  }
}

function escapeHtml(str) {
  if (!str) return "";
  return str.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function escapeJs(str) {
  if (!str) return "";
  return str.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
}

// ----------------------------------------------------
// Burn History
// ----------------------------------------------------
let cachedHistory = [];

async function openHistoryModal() {
  const modal = document.getElementById("history-modal");
  const loading = document.getElementById("history-loading");
  const list = document.getElementById("history-list");

  modal.style.display = "flex";
  loading.style.display = "block";
  list.innerHTML = "";

  try {
    const res = await fetch("/api/history");
    if (!res.ok) throw new Error("Failed to load history");
    cachedHistory = await res.json();
    renderHistory(cachedHistory);
  } catch (err) {
    list.innerHTML = `<div class="empty-queue" style="padding: 30px;"><p>Failed to load burn history: ${escapeHtml(err.message)}</p></div>`;
  } finally {
    loading.style.display = "none";
  }
}

function closeHistoryModal() {
  const modal = document.getElementById("history-modal");
  if (modal) modal.style.display = "none";
}

function handleHistoryBackdropClick(event) {
  if (event.target && event.target.id === "history-modal") {
    closeHistoryModal();
  }
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeHistoryModal();
  }
});

function renderHistory(burns) {
  const list = document.getElementById("history-list");
  const countEl = document.getElementById("history-count");

  const total = burns ? burns.length : 0;
  countEl.textContent = `${total} past burn${total === 1 ? "" : "s"}`;

  if (!burns || burns.length === 0) {
    list.innerHTML = `
      <div class="empty-queue" style="padding: 40px 20px;">
        <div class="empty-icon">📜</div>
        <p>No burn history recorded yet</p>
        <span class="subtext">Completed and attempted burns will appear here automatically</span>
      </div>
    `;
    return;
  }

  list.innerHTML = burns.map(burn => {
    let statusBadge = '<span class="badge badge-neutral">Unknown</span>';
    if (burn.status === "completed") {
      statusBadge = '<span class="badge badge-success">✓ Completed</span>';
    } else if (burn.status === "failed") {
      statusBadge = '<span class="badge badge-danger">✕ Failed</span>';
    } else if (burn.status === "interrupted") {
      statusBadge = '<span class="badge badge-warning">⚠ Interrupted</span>';
    }

    const titlesCount = burn.titles ? burn.titles.length : 0;
    const hasPaths = burn.titles && burn.titles.some(t => t.path);

    let durationStr = "";
    if (burn.duration_seconds && burn.duration_seconds > 0) {
      const mins = Math.floor(burn.duration_seconds / 60);
      const secs = burn.duration_seconds % 60;
      durationStr = `${mins}m ${secs}s`;
    }

    const isoStr = burn.iso_size_mb && burn.iso_size_mb > 0
      ? `${burn.iso_size_mb.toLocaleString()} MB`
      : "";

    const speedStr = burn.speed ? `${burn.speed}x` : "4x";

    return `
      <div class="history-card" id="history-item-${escapeHtml(burn.id)}">
        <div class="history-card-header">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
            <span class="history-label">${escapeHtml(burn.disc_label || "ODYSSEY_DVD")}</span>
            ${statusBadge}
          </div>
          <span class="history-date">${escapeHtml(burn.formatted_date || "")}</span>
        </div>

        <div class="history-meta-bar">
          <span>🎬 ${titlesCount} title${titlesCount === 1 ? "" : "s"}</span>
          ${isoStr ? `<span>💾 ${isoStr}</span>` : ""}
          <span>⚡ ${speedStr} write</span>
          ${durationStr ? `<span>⏱️ ${durationStr}</span>` : ""}
        </div>

        ${burn.titles && burn.titles.length > 0 ? `
          <div class="history-titles-list">
            ${burn.titles.map((t, idx) => `
              <div class="history-title-row">
                <span class="history-title-name" title="${escapeHtml(t.name || t.path || '')}">
                  <span class="history-title-num">${idx + 1}.</span> ${escapeHtml(t.name || t.path || 'Unknown')}
                </span>
                ${t.audio_track ? `<span class="history-audio-tag">${escapeHtml(t.audio_track)}</span>` : ""}
              </div>
            `).join("")}
          </div>
        ` : ""}

        ${burn.error ? `
          <div class="history-error-box">
            <strong>Error:</strong> ${escapeHtml(burn.error)}
          </div>
        ` : ""}

        <div class="history-actions">
          ${hasPaths ? `
            <button class="btn btn-sm btn-primary" onclick="loadHistoryIntoQueue('${escapeJs(burn.id)}')">
              📥 Load into Queue
            </button>
          ` : `
            <button class="btn btn-sm btn-secondary" disabled title="Source files unavailable">
              Path Unavailable
            </button>
          `}
          <button class="btn btn-sm btn-ghost text-danger" onclick="deleteHistoryItem('${escapeJs(burn.id)}')" title="Delete entry">
            🗑️ Delete
          </button>
        </div>
      </div>
    `;
  }).join("");
}

async function loadHistoryIntoQueue(burnId) {
  const burn = cachedHistory.find(b => b.id === burnId);
  if (!burn || !burn.titles) return;

  const validPaths = burn.titles.map(t => t.path).filter(Boolean);
  if (validPaths.length === 0) {
    alert("No valid file paths found for this historical burn.");
    return;
  }

  // Set disc label if custom
  if (burn.disc_label && burn.disc_label !== "ODYSSEY_DVD") {
    const labelInput = document.getElementById("disc-label");
    if (labelInput) labelInput.value = burn.disc_label;
  }

  // Set speed if recorded
  if (burn.speed) {
    const speedSelect = document.getElementById("burn-speed");
    if (speedSelect) speedSelect.value = String(burn.speed);
  }

  closeHistoryModal();

  // Load into queue using existing batch addition logic
  await addBatchVideos(validPaths);
}

async function deleteHistoryItem(burnId) {
  try {
    const res = await fetch(`/api/history/${encodeURIComponent(burnId)}`, {
      method: "DELETE"
    });
    if (!res.ok) throw new Error("Failed to delete history item");

    cachedHistory = cachedHistory.filter(b => b.id !== burnId);
    renderHistory(cachedHistory);
  } catch (err) {
    alert(`Could not delete history item: ${err.message}`);
  }
}

async function clearAllHistory() {
  if (!confirm("Are you sure you want to clear your entire burn history?")) {
    return;
  }

  try {
    const res = await fetch("/api/history/clear", { method: "POST" });
    if (!res.ok) throw new Error("Failed to clear history");

    cachedHistory = [];
    renderHistory(cachedHistory);
  } catch (err) {
    alert(`Could not clear history: ${err.message}`);
  }
}
