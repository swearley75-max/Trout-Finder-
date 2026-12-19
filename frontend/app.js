/* Regional Trout Finder — Mobile-First Frontend Application */

const state = {
  activeTab: "explore",
  zip: "26101",
  radius: 200,
  stateFilter: "ALL",
  lastSearchPayload: null,
  catalog: [],
  logs: [],
};

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatTimestamp(iso) {
  if (!iso) return "Not yet refreshed";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function showToast(msg) {
  const el = document.getElementById("toast-banner");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 4500);
}

/* ==================== TAB SWITCHING ==================== */
function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("hidden", panel.id !== `tab-${tabName}`);
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
  if (tabName === "logbook") {
    loadLogs();
  } else if (tabName === "status") {
    loadAgenciesAndSettings();
  }
}

/* ==================== STREAM SEARCH & RENDER ==================== */
async function performStreamSearch() {
  const zipInput = document.getElementById("zip-input");
  const radiusSelect = document.getElementById("radius-select");
  const zip = zipInput.value.trim();
  const radius = Number(radiusSelect.value) || 200;

  const errEl = document.getElementById("streams-error");
  const loadEl = document.getElementById("streams-loading");
  const listEl = document.getElementById("streams-list");

  if (!/^\d{5}$/.test(zip)) {
    errEl.textContent = "Please enter a valid 5-digit U.S. ZIP code (for example, 26101).";
    errEl.classList.remove("hidden");
    return;
  }

  state.zip = zip;
  state.radius = radius;
  errEl.classList.add("hidden");
  loadEl.classList.remove("hidden");

  try {
    const params = new URLSearchParams({
      zip: state.zip,
      radius: String(state.radius),
      state: state.stateFilter,
      live_usgs: "1",
    });
    const resp = await fetch(`/api/streams?${params.toString()}`);
    const data = await resp.json();
    loadEl.classList.add("hidden");

    if (!resp.ok) {
      errEl.textContent = data.error || "Unable to search streams for that ZIP code.";
      errEl.classList.remove("hidden");
      listEl.innerHTML = "";
      return;
    }

    state.lastSearchPayload = data;
    renderSearchSummary(data);
    renderStreamsList(data);
  } catch (err) {
    loadEl.classList.add("hidden");
    errEl.textContent = `Network error while querying streams: ${err.message}`;
    errEl.classList.remove("hidden");
  }
}

function renderSearchSummary(data) {
  const origin = data.origin;
  const sc = data.state_counts || {};
  document.getElementById("explore-count-badge").textContent = String(data.returned_count);

  const summaryEl = document.getElementById("origin-summary");
  summaryEl.innerHTML = `
    Showing <strong>${data.returned_count}</strong> trout stream${data.returned_count === 1 ? "" : "s"}
    within <strong>${data.radius_miles} mi</strong> of
    <strong>${escapeHtml(origin.city)}, ${escapeHtml(origin.state)} ${escapeHtml(origin.zip)}</strong>
    — sorted by distance across state lines.
  `;

  const pills = document.querySelectorAll("#state-filter-pills .pill");
  pills.forEach((btn) => {
    const st = btn.dataset.state;
    btn.classList.toggle("active", st === state.stateFilter);
    if (st === "ALL") {
      btn.textContent = `All States (${data.total_in_radius})`;
    } else {
      btn.textContent = `${st} (${sc[st] || 0})`;
    }
  });
}

function renderUsgsPanel(stream) {
  const u = stream.usgs || {};
  if (!u.has_gauge) {
    return `
      <div class="info-box">
        <div class="info-box-header">
          <span class="info-box-title">Stream Conditions (USGS)</span>
          <span class="condition-chip ungauged">Ungauged Reach</span>
        </div>
        <div class="meta-line">No USGS telemetry gauge on this small headwater/park creek — check local rainfall &amp; nearby basin flows.</div>
      </div>
    `;
  }

  const cfsText = u.flow_cfs !== null && u.flow_cfs !== undefined ? `${u.flow_cfs} CFS` : "N/A";
  const htText = u.gauge_height_ft !== null && u.gauge_height_ft !== undefined ? `${u.gauge_height_ft} ft` : "N/A";
  const obsText = u.observed_at ? `Updated ${formatTimestamp(u.observed_at)}` : "Live USGS Station";

  return `
    <div class="info-box">
      <div class="info-box-header">
        <span class="info-box-title">Live USGS Conditions (#${escapeHtml(u.site_id)})</span>
        <span class="condition-chip">${escapeHtml(u.status_label || "Live Feed")}</span>
      </div>
      <div class="usgs-metrics">
        <div class="metric">
          <span class="metric-val">${escapeHtml(cfsText)}</span>
          <span class="metric-lbl">Discharge (Flow)</span>
        </div>
        <div class="metric">
          <span class="metric-val">${escapeHtml(htText)}</span>
          <span class="metric-lbl">Gauge Height</span>
        </div>
        <div class="metric">
          <span class="metric-lbl">${escapeHtml(obsText)}</span>
          <a class="official-link" href="${escapeHtml(u.usgs_url)}" target="_blank" rel="noopener">USGS Hydrograph ↗</a>
        </div>
      </div>
    </div>
  `;
}

function renderStockingPanel(stream) {
  const st = stream.stocking || {};
  const events = st.stream_events && st.stream_events.length > 0 ? st.stream_events : [];
  const notices = !events.length && st.state_notices ? st.state_notices.slice(0, 1) : [];
  const refreshedLabel = st.last_refreshed_at
    ? `Cached ${formatTimestamp(st.last_refreshed_at)}`
    : "Curated Schedule + Official Link";

  let eventsHtml = "";
  events.forEach((ev) => {
    eventsHtml += `
      <div class="stocking-event-item">
        <strong>${escapeHtml(ev.stocked_date)}:</strong> ${escapeHtml(ev.status_text)}
      </div>
    `;
  });
  notices.forEach((ev) => {
    eventsHtml += `
      <div class="stocking-event-item">
        <strong>${escapeHtml(st.agency_code)} Update (${escapeHtml(ev.stocked_date)}):</strong> ${escapeHtml(ev.status_text)}
      </div>
    `;
  });

  return `
    <div class="info-box">
      <div class="info-box-header">
        <span class="info-box-title">Stocking Schedule (${escapeHtml(st.agency_code)})</span>
        <span class="meta-line">${escapeHtml(refreshedLabel)}</span>
      </div>
      <p class="stocking-text">${escapeHtml(st.default_schedule)}</p>
      ${eventsHtml}
      <a class="official-link" href="${escapeHtml(st.official_url)}" target="_blank" rel="noopener">
        Official ${escapeHtml(st.agency_code)} Stocking Page &amp; Live Schedule ↗
      </a>
    </div>
  `;
}

function renderStreamsList(data) {
  const listEl = document.getElementById("streams-list");
  if (!data.streams || data.streams.length === 0) {
    listEl.innerHTML = `
      <div class="empty-card">
        No stocked trout streams found within ${escapeHtml(data.radius_miles)} miles for the selected filter.
        Try expanding the radius to 200 miles or selecting "All States".
      </div>
    `;
    return;
  }

  listEl.innerHTML = data.streams
    .map((stream) => {
      const apsHtml = (stream.access_points || [])
        .map(
          (ap) => `
          <div class="access-item">
            <div class="access-item-top">
              <span class="access-name">${escapeHtml(ap.name)}</span>
              <span class="access-dist">${ap.distance_miles} mi • ~${escapeHtml(ap.drive_time_text)} drive</span>
            </div>
            <div class="access-coords">GPS Parking: ${escapeHtml(ap.coordinates_text)}${ap.amenities ? ` • ${escapeHtml(ap.amenities)}` : ""}</div>
            <p class="access-notes">${escapeHtml(ap.parking_notes)}</p>
            <div class="access-actions">
              <a
                href="${escapeHtml(ap.google_maps_url)}"
                target="_blank"
                rel="noopener"
                class="btn btn-maps btn-sm"
              >
                Directions in Google Maps ↗
              </a>
              <button
                type="button"
                class="btn btn-outline btn-sm log-here-btn"
                data-stream-id="${escapeHtml(stream.id)}"
                data-ap-id="${escapeHtml(ap.id)}"
                data-cfs="${stream.usgs && stream.usgs.flow_cfs !== null && stream.usgs.flow_cfs !== undefined ? stream.usgs.flow_cfs : ""}"
                data-ht="${stream.usgs && stream.usgs.gauge_height_ft !== null && stream.usgs.gauge_height_ft !== undefined ? stream.usgs.gauge_height_ft : ""}"
              >
                + Log Trip Here
              </button>
            </div>
          </div>
        `
        )
        .join("");

      return `
        <article class="stream-card" data-stream-id="${escapeHtml(stream.id)}" data-state="${escapeHtml(stream.state)}">
          <div class="stream-top">
            <div class="stream-title-group">
              <div class="badges-row">
                <span class="state-tag state-${escapeHtml(stream.state)}">${escapeHtml(stream.state)}</span>
                <span class="type-tag">${escapeHtml(stream.water_type)}</span>
                ${stream.trip_log_count > 0 ? `<span class="type-tag">${stream.trip_log_count} Logged Trip${stream.trip_log_count > 1 ? "s" : ""}</span>` : ""}
              </div>
              <h2>${escapeHtml(stream.name)}</h2>
              <div class="meta-line">${escapeHtml(stream.county)} County • ${escapeHtml(stream.region)} • ${escapeHtml(stream.species)}</div>
            </div>
            <div class="distance-pill">
              <span class="miles">${stream.distance_miles} mi</span>
              <span class="drive">~${escapeHtml(stream.drive_time_text)}</span>
            </div>
          </div>

          <p class="stream-desc">${escapeHtml(stream.description)}</p>
          <div class="meta-line"><strong>Regulations:</strong> ${escapeHtml(stream.regulations)}</div>

          ${renderUsgsPanel(stream)}
          ${renderStockingPanel(stream)}

          <div>
            <h3 class="access-section-title">Public Access Points &amp; Turn-by-Turn Navigation (${stream.access_points.length})</h3>
            <div class="access-list">${apsHtml}</div>
          </div>
        </article>
      `;
    })
    .join("");

  listEl.querySelectorAll(".log-here-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      openLogFormForStream(
        btn.dataset.streamId,
        btn.dataset.apId,
        btn.dataset.cfs,
        btn.dataset.ht
      );
    });
  });
}

/* ==================== CATALOG & PERSONAL LOGBOOK ==================== */
async function loadCatalog() {
  const resp = await fetch("/api/streams/catalog");
  const data = await resp.json();
  state.catalog = data.streams || [];

  const logStreamSel = document.getElementById("log-stream");
  const filterStreamSel = document.getElementById("filter-log-stream");

  const optionsHtml = state.catalog
    .map(
      (s) =>
        `<option value="${escapeHtml(s.id)}">[${escapeHtml(s.state)}] ${escapeHtml(s.name)}</option>`
    )
    .join("");

  logStreamSel.innerHTML = `<option value="">Select stream...</option>${optionsHtml}`;
  filterStreamSel.innerHTML = `<option value="">All Streams</option>${optionsHtml}`;
}

function populateAccessPointsDropdown(streamId, selectedApId = "") {
  const apSel = document.getElementById("log-access-point");
  const found = state.catalog.find((s) => s.id === streamId);
  if (!found || !found.access_points) {
    apSel.innerHTML = `<option value="">Select access point (optional)...</option>`;
    return;
  }
  const opts = found.access_points
    .map(
      (ap) =>
        `<option value="${escapeHtml(ap.id)}" ${ap.id === selectedApId ? "selected" : ""}>${escapeHtml(ap.name)}</option>`
    )
    .join("");
  apSel.innerHTML = `<option value="">Select access point (optional)...</option>${opts}`;
}

async function autoPopulateUsgsForStream(streamId, prefilledCfs = "", prefilledHt = "") {
  const flowInput = document.getElementById("log-flow-cfs");
  const htInput = document.getElementById("log-gauge-ft");
  const badge = document.getElementById("usgs-autofill-badge");

  if (prefilledCfs !== "" || prefilledHt !== "") {
    flowInput.value = prefilledCfs;
    htInput.value = prefilledHt;
    badge.textContent = "Auto-filled live USGS conditions";
    return;
  }

  const found = state.catalog.find((s) => s.id === streamId);
  if (!found || !found.usgs_site_id) {
    flowInput.value = "";
    htInput.value = "";
    badge.textContent = "Ungauged stream (enter manual estimate if desired)";
    return;
  }

  badge.textContent = `Fetching USGS #${found.usgs_site_id}...`;
  try {
    const resp = await fetch(`/api/usgs/${encodeURIComponent(found.usgs_site_id)}`);
    const data = await resp.json();
    const u = data.usgs || {};
    flowInput.value = u.flow_cfs ?? "";
    htInput.value = u.gauge_height_ft ?? "";
    if (u.flow_cfs !== null && u.flow_cfs !== undefined) {
      badge.textContent = `Live USGS: ${u.flow_cfs} CFS / ${u.gauge_height_ft ?? "—"} ft`;
    } else {
      badge.textContent = `USGS #${found.usgs_site_id} (${u.status_label || "No CFS"})`;
    }
  } catch {
    badge.textContent = "USGS lookup offline — manual entry available";
  }
}

function openLogFormForStream(streamId, apId, cfs, ht) {
  switchTab("logbook");
  const logStreamSel = document.getElementById("log-stream");
  logStreamSel.value = streamId;
  populateAccessPointsDropdown(streamId, apId);
  autoPopulateUsgsForStream(streamId, cfs, ht);
  document.getElementById("log-tackle").focus();
}

async function loadLogs() {
  const q = document.getElementById("filter-log-query").value.trim();
  const streamId = document.getElementById("filter-log-stream").value;
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (streamId) params.set("stream_id", streamId);

  const resp = await fetch(`/api/logs?${params.toString()}`);
  const data = await resp.json();
  state.logs = data.logs || [];

  document.getElementById("logbook-count-badge").textContent = String(state.logs.length);
  const backupLine = document.getElementById("backup-status-line");
  if (data.last_backup_at) {
    backupLine.textContent = `Auto-backed up to ${data.backup_dir} (${formatTimestamp(data.last_backup_at)})`;
  }

  const container = document.getElementById("logs-list");
  if (!state.logs.length) {
    container.innerHTML = `
      <div class="empty-card">
        No fishing trips match your current filter. Click <strong>+ Log Trip Here</strong> on any stream card or use the form to save your first entry!
      </div>
    `;
    return;
  }

  container.innerHTML = state.logs
    .map(
      (log) => `
      <article class="log-entry-card" data-log-id="${log.id}">
        <div class="log-entry-header">
          <div>
            <span class="state-tag state-${escapeHtml(log.state)}">${escapeHtml(log.state)}</span>
            <span class="log-entry-title">${escapeHtml(log.stream_name)}</span>
            ${log.access_point_name ? `<div class="meta-line">Access: ${escapeHtml(log.access_point_name)}</div>` : ""}
          </div>
          <div style="display:flex;align-items:center;gap:8px;">
            <span class="log-entry-date">${escapeHtml(log.trip_date)}</span>
            <button type="button" class="btn btn-danger-text delete-log-btn" data-id="${log.id}">Delete</button>
          </div>
        </div>
        <div class="log-chips">
          <span class="log-chip"><strong>Tackle:</strong> ${escapeHtml(log.tackle)}</span>
          <span class="log-chip"><strong>Catch:</strong> ${escapeHtml(log.fish_caught)}</span>
          <span class="log-chip"><strong>Flow:</strong> ${log.flow_cfs !== null && log.flow_cfs !== undefined ? `${log.flow_cfs} CFS` : "Ungauged"}</span>
          <span class="log-chip"><strong>Gauge:</strong> ${log.gauge_height_ft !== null && log.gauge_height_ft !== undefined ? `${log.gauge_height_ft} ft` : "—"}</span>
        </div>
        ${log.notes ? `<p class="log-notes">${escapeHtml(log.notes)}</p>` : ""}
      </article>
    `
    )
    .join("");

  container.querySelectorAll(".delete-log-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await fetch(`/api/logs/${btn.dataset.id}`, { method: "DELETE" });
      showToast("Trip entry deleted and backup updated.");
      loadLogs();
      performStreamSearch();
    });
  });
}

async function handleSaveTripLog(ev) {
  ev.preventDefault();
  const payload = {
    trip_date: document.getElementById("log-date").value,
    stream_id: document.getElementById("log-stream").value,
    access_point_id: document.getElementById("log-access-point").value,
    flow_cfs: document.getElementById("log-flow-cfs").value,
    gauge_height_ft: document.getElementById("log-gauge-ft").value,
    tackle: document.getElementById("log-tackle").value.trim(),
    fish_caught: document.getElementById("log-fish-caught").value.trim(),
    notes: document.getElementById("log-notes").value.trim(),
  };

  const resp = await fetch("/api/logs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await resp.json();
  if (!resp.ok) {
    showToast(data.error || "Could not save trip entry.");
    return;
  }

  document.getElementById("log-tackle").value = "";
  document.getElementById("log-fish-caught").value = "";
  document.getElementById("log-notes").value = "";
  showToast(
    data.sync && data.sync.backed_up
      ? "Trip saved to SQLite & backed up to synced folder!"
      : "Trip saved to SQLite logbook!"
  );
  await loadLogs();
  performStreamSearch();
}

/* ==================== AGENCIES & SYNC SETTINGS ==================== */
async function loadAgenciesAndSettings() {
  const [agResp, setResp] = await Promise.all([
    fetch("/api/agencies"),
    fetch("/api/settings"),
  ]);
  const agData = await agResp.json();
  const setData = await setResp.json();

  const agList = document.getElementById("agencies-status-list");
  agList.innerHTML = (agData.agencies || [])
    .map(
      (ag) => `
      <div class="agency-item">
        <div class="agency-item-top">
          <div>
            <span class="state-tag state-${escapeHtml(ag.state)}">${escapeHtml(ag.state)}</span>
            <strong>${escapeHtml(ag.agency_code)}</strong> — ${escapeHtml(ag.agency_name)}
          </div>
          <span class="status-dot status-${escapeHtml(ag.status)}">${escapeHtml(ag.status.replace("_", " ").toUpperCase())}</span>
        </div>
        <div class="meta-line">${escapeHtml(ag.message)}</div>
        <div class="meta-line" style="margin-top:4px;">
          Last Checked: <strong>${escapeHtml(formatTimestamp(ag.last_attempt_at))}</strong> •
          Cached Notices: <strong>${ag.records_found || 0}</strong> •
          <a class="official-link" href="${escapeHtml(ag.official_url)}" target="_blank" rel="noopener">Official ${escapeHtml(ag.agency_code)} Page ↗</a>
        </div>
      </div>
    `
    )
    .join("");

  const s = setData.settings || {};
  document.getElementById("setting-auto-backup").checked =
    s.auto_backup_enabled !== "false";
  document.getElementById("setting-backup-dir").value = s.backup_dir || "";
  document.getElementById("setting-gsheets-url").value =
    s.gsheets_webhook_url || "";

  document.getElementById("sync-timestamps-box").innerHTML = `
    <div><strong>Last Synced-Folder SQLite/JSON Backup:</strong> ${escapeHtml(formatTimestamp(s.last_backup_at))}</div>
    <div><strong>Last Google Sheets Webhook Sync:</strong> ${s.last_gsheets_sync_at ? escapeHtml(formatTimestamp(s.last_gsheets_sync_at)) : "Not configured"}</div>
  `;
}

/* ==================== INITIALIZATION ==================== */
document.addEventListener("DOMContentLoaded", async () => {
  const today = new Date().toISOString().slice(0, 10);
  document.getElementById("log-date").value = today;

  // Navigation tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // Search form
  document.getElementById("zip-search-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    switchTab("explore");
    performStreamSearch();
  });

  // State filter pills
  document.querySelectorAll("#state-filter-pills .pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.stateFilter = btn.dataset.state;
      performStreamSearch();
    });
  });

  // Logbook stream change -> populate access points + live USGS flow/height
  document.getElementById("log-stream").addEventListener("change", (ev) => {
    const sid = ev.target.value;
    populateAccessPointsDropdown(sid);
    if (sid) {
      autoPopulateUsgsForStream(sid);
    }
  });

  document.getElementById("trip-log-form").addEventListener("submit", handleSaveTripLog);
  document.getElementById("reset-log-btn").addEventListener("click", () => {
    document.getElementById("trip-log-form").reset();
    document.getElementById("log-date").value = today;
    document.getElementById("usgs-autofill-badge").textContent = "Select a stream for live USGS flow";
  });

  document.getElementById("filter-log-query").addEventListener("input", () => loadLogs());
  document.getElementById("filter-log-stream").addEventListener("change", () => loadLogs());

  // Import JSON backup
  document.getElementById("import-json-input").addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const resp = await fetch("/api/logs/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(parsed),
      });
      const res = await resp.json();
      if (resp.ok) {
        showToast(`Imported ${res.imported} new trip log entries!`);
        loadLogs();
        performStreamSearch();
      } else {
        showToast(res.error || "Import failed.");
      }
    } catch (err) {
      showToast(`Invalid JSON backup file: ${err.message}`);
    }
    ev.target.value = "";
  });

  // Refresh state DNR scraper cache
  document.getElementById("refresh-agencies-btn").addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    btn.textContent = "Refreshing 4 State Agencies...";
    try {
      await fetch("/api/agencies/refresh", { method: "POST" });
      showToast("Refreshed WVDNR, PFBC, MDDNR, and ODNR stocking cache!");
      await loadAgenciesAndSettings();
      await performStreamSearch();
    } finally {
      btn.disabled = false;
      btn.textContent = "Refresh Stocking Cache Now";
    }
  });

  // Save sync settings & manual backup
  document.getElementById("sync-settings-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const resp = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        auto_backup_enabled: document.getElementById("setting-auto-backup").checked,
        backup_dir: document.getElementById("setting-backup-dir").value.trim(),
        gsheets_webhook_url: document.getElementById("setting-gsheets-url").value.trim(),
      }),
    });
    if (resp.ok) {
      showToast("Backup & cross-device sync settings saved!");
      loadAgenciesAndSettings();
    }
  });

  document.getElementById("run-backup-now-btn").addEventListener("click", async () => {
    const resp = await fetch("/api/backup/run", { method: "POST" });
    const data = await resp.json();
    if (resp.ok && data.sync && data.sync.backed_up) {
      showToast(`Backed up SQLite + JSON/CSV to ${data.sync.backup_dir}`);
      loadAgenciesAndSettings();
    }
  });

  await Promise.all([loadCatalog(), loadLogs()]);
  await performStreamSearch();
});
