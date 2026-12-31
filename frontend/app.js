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
  if (tabName !== "explore" && !ownerAccess) { showToast("Owner login required"); return; }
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

  if (document.getElementById("search-mode").value === "directory") return browseDirectory();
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
    renderFiltered(data);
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

function temperatureGuidance(u) {
 const t=u.water_temp_f;
 if(t==null || !Number.isFinite(Number(t)) || u.water_temp_f_status!=='recent') return '<p class="temp-neutral">Current temperature unknown</p>';
 const n=Number(t), [cls,label]=n<65?['low','Lower thermal stress concern']:n<=67?['caution','Exercise caution']:n<=68?['elevated','Elevated caution']:['high','Consider avoiding trout fishing'];
 return `<p class="temp-${cls}">${label} — conservation guidance, not a safety guarantee.</p>`;
}

function renderFlowTrend(u) {
  const t = u.flow_trend;
  const names = {
    rising:"Rising",
    falling:"Falling",
    steady:"Relatively steady"
  };

  if (u.flow_cfs_status !== "recent" ||
      !t || !names[t.direction] ||
      !Number.isFinite(t.change_pct) ||
      !Number.isFinite(t.hours)) {
    return '<p class="meta-line">Recent flow trend unavailable</p>';
  }

  const sign = t.change_pct > 0 ? "+" : "";

  return `<p class="meta-line">
    <strong>Recent flow trend:</strong>
    ${escapeHtml(names[t.direction])}
    (${sign}${escapeHtml(t.change_pct)}% over
    ${escapeHtml(t.hours)} hours)
  </p>`;
}

function renderSeasonalFlow(u) {
  const s = u.seasonal_flow;
  const names = {
    below_typical: "Below typical seasonal flow",
    within_typical: "Within typical seasonal range",
    above_typical: "Above typical seasonal flow"
  };

  if (!s || !names[s.category] ||
      ![s.daily_mean_cfs, s.p25_cfs, s.median_cfs,
        s.p75_cfs, s.sample_count].every(Number.isFinite)) {
    return '<p class="meta-line">Seasonal comparison unavailable</p>';
  }

  const fmt = n => escapeHtml(
    n.toLocaleString("en-US", {maximumFractionDigits: 2})
  );

  return `<div class="stocking-event-item">
    <strong>${escapeHtml(names[s.category])}</strong>
    <p class="meta-line">Daily mean (${escapeHtml(s.date)}):
      ${fmt(s.daily_mean_cfs)} CFS —
      ${escapeHtml(s.approval_status)}</p>
    <p class="meta-line">Historical median:
      ${fmt(s.median_cfs)} CFS</p>
    <p class="meta-line">Typical range:
      ${fmt(s.p25_cfs)}–${fmt(s.p75_cfs)} CFS</p>
    <p class="meta-line">Based on ${fmt(s.sample_count)}
      historical daily observations for this calendar day.
      Range represents the 25th–75th percentiles.</p>
  </div>`;
}

function renderUsgsPanel(stream) {
 const u=stream.usgs || {};
 if (!u.has_gauge) return `<div class="info-box">No linked USGS gauge.</div>`;
 const metrics=[['flow_cfs','Discharge','CFS'],['gauge_height_ft','Gauge height','ft'],['water_temp_f','Water temperature','°F']];
 return `<div class="info-box"><div class="info-box-header"><span class="info-box-title">USGS conditions</span><span class="condition-chip">${escapeHtml(u.source || 'unknown')}</span></div><div class="usgs-metrics">${metrics.map(([key,label,unit])=>`<div class="metric"><span class="metric-val">${u[key]==null?'Unavailable':escapeHtml(u[key])+' '+unit}</span><span class="metric-lbl">${label}</span><span class="metric-lbl">${escapeHtml(u[key+'_status'] || 'timestamp unknown')} ${u[key+'_observed_at']?escapeHtml(formatTimestamp(u[key+'_observed_at'])):''}</span></div>`).join('')}</div>${temperatureGuidance(u)}${renderFlowTrend(u)}${renderSeasonalFlow(u)}<p class="meta-line">Gauge readings do not establish safe wading conditions.</p>${safeUrl(u.usgs_url)?`<a class="official-link" href="${escapeHtml(safeUrl(u.usgs_url))}" target="_blank" rel="noopener">USGS station ↗</a>`:''}</div>`;
}

function renderPaSchedule(stream) {
  if (stream.state !== 'PA') return '';
  const schedules = (stream.stocking || {}).scheduled_entries || [];
  const today = new Intl.DateTimeFormat('en-CA', {timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
  const datePart = type => (today.find(x=>x.type===type)||{}).value || '';
  const isoToday = datePart('year')+'-'+datePart('month')+'-'+datePart('day');
  if (!schedules.length) return '<p class="meta-line">No matched PFBC schedule for this stream section. See the official schedule.</p>';
  const sorted = [...schedules].sort((a,b)=>{
    const aFuture=a.scheduled_date>=isoToday, bFuture=b.scheduled_date>=isoToday;
    if(aFuture!==bFuture) return aFuture?-1:1;
    return aFuture?a.scheduled_date.localeCompare(b.scheduled_date):b.scheduled_date.localeCompare(a.scheduled_date);
  });
  const rows = sorted.map(r=>{
    const upcoming=r.scheduled_date>=isoToday;
    const status=r.date_precision==='week'?'Scheduled week of':'Scheduled date';
    const meetings=(r.meeting_details||[]).filter(m=>m.place||m.time||m.hatchery)
      .map(m=>'<div class="meta-line">'+escapeHtml([m.place,m.time,m.hatchery?'Hatchery: '+m.hatchery:''].filter(Boolean).join(' • '))+'</div>').join('');
    return `<div class="stocking-event-item"><strong>${status}: ${escapeHtml(r.scheduled_date)}</strong>
      <div class="meta-line">${upcoming?'On schedule; subject to change':'Schedule date listed; completion unverified'}</div>
      <div>${escapeHtml(r.species||'Species not specified')}</div>
      ${meetings?'<div class="meta-line"><strong>Stocking crew meeting information — not verified fishing access:</strong></div>'+meetings:''}
      ${(r.meeting_details||[]).length>1?'<div class="meta-line">Multiple agency listings; confirm details with PFBC.</div>':''}
      ${r.upper_limit?'<div class="meta-line">Upper limit: '+escapeHtml(r.upper_limit)+'</div>':''}
      ${r.lower_limit?'<div class="meta-line">Lower limit: '+escapeHtml(r.lower_limit)+'</div>':''}
      <div class="meta-line">Schedule retrieved: ${escapeHtml(formatTimestamp(r.fetched_at))}</div></div>`;
  }).join('');
  return `<details class="info-box"><summary><strong>PFBC stocking schedule (${schedules.length})</strong></summary>
    <p class="meta-line">Official planned stockings. Dates and weeks may change; no completed stockings are inferred.</p>
    ${rows}<a class="official-link" href="https://fbweb.pa.gov/TroutStocking/" target="_blank" rel="noopener">Official PFBC schedule ↗</a></details>`;
}

function renderOhioSummary(stream) {
  const records = (stream.stocking || {}).annual_summaries || [];
  const sorted = [...records].sort((a,b)=>(b.year||0)-(a.year||0));
  const rows = sorted.map(r => {
    const title = r.record_type === 'annual_target'
      ? escapeHtml(r.year) + ' annual target — completion unverified'
      : r.record_type === 'annual_reported'
        ? escapeHtml(r.year) + ' reported annual total'
        : 'Stocking program information';
    const amount = r.fish_count == null ? '' : ' — ' + escapeHtml(Number(r.fish_count).toLocaleString('en-US')) + ' fish';
    return `<div class="stocking-event-item"><strong>${title}${amount}</strong>
      <div>${escapeHtml(r.species)}</div>
      <div class="meta-line">${escapeHtml(r.notes)}</div>
      ${safeUrl(r.source_url)?`<a class="official-link" href="${escapeHtml(safeUrl(r.source_url))}" target="_blank" rel="noopener">Official ODNR source ↗</a>`:''}
      </div>`;
  }).join('');
  return `<div class="info-box">
    <div class="info-box-header"><span class="info-box-title">Ohio stocking reference (ODNR)</span><span class="meta-line">Annual / program records</span></div>
    <p class="meta-line">Individual release dates are not verified. Annual totals and targets do not establish when fish were stocked. No daily Ohio refresh is available.</p>
    ${rows || '<p class="stocking-text">No reviewed ODNR stocking summary for this stream.</p>'}
    </div>`;
}

function renderStockingPanel(stream) {
  if (stream.state === 'OH') return renderOhioSummary(stream);
  const st = stream.stocking || {};
  const events = st.stream_events && st.stream_events.length > 0 ? st.stream_events : [];
  const notices = !events.length && st.state_notices ? st.state_notices.slice(0, 1) : [];
  const refreshedLabel = st.last_refreshed_at
    ? `Cached ${formatTimestamp(st.last_refreshed_at)}`
    : "No refresh recorded";

  let eventsHtml = "";
  events.forEach((ev) => {
    eventsHtml += `
      <div class="stocking-event-item">
        <strong>${(stream.state==="WV"||(stream.state==="MD"&&ev.source==="MDDNR"&&/^MDDNR reported [\d,]+ trout stocked\./.test(ev.status_text||"")))?"Reported completed stocking":"Dated agency notice; completion unverified"} (${escapeHtml(ev.stocked_date)}):</strong> ${escapeHtml(ev.status_text)}
      </div>
    `;
  });
  notices.forEach((ev) => {
    eventsHtml += `
      <div class="stocking-event-item">
        <strong>${escapeHtml(st.agency_code)} Statewide notice, not stream confirmation (${escapeHtml(ev.stocked_date)}):</strong> ${escapeHtml(ev.status_text)}
      </div>
    `;
  });

  return `
    <div class="info-box">
      <div class="info-box-header">
        <span class="info-box-title">Stocking Schedule (${escapeHtml(st.agency_code)})</span>
        <span class="meta-line">${escapeHtml(refreshedLabel)}</span>
      </div>
      <p class="stocking-text">${escapeHtml(st.default_schedule || "No stream-specific stocking schedule available.")}</p>
      ${eventsHtml}
      ${renderPaSchedule(stream)}
      ${safeUrl(st.official_url)?`<a class="official-link" href="${escapeHtml(safeUrl(st.official_url))}" target="_blank" rel="noopener">Official ${escapeHtml(st.agency_code)} Stocking Page &amp; Live Schedule ↗</a>`:''}
    </div>
  `;
}

function renderStreamsList(data) {
  const listEl = document.getElementById("streams-list");
  if (!data.streams || data.streams.length === 0) {
    listEl.innerHTML = `
      <div class="empty-card">
        No trout streams match the selected filters.
        Try clearing filters or switching search mode.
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
              <span class="access-dist">${ap.distance_miles == null ? "Distance unavailable" : `${escapeHtml(ap.distance_miles)} mi • ~${escapeHtml(ap.drive_time_text)} drive`}</span>
            </div>
            ${renderAccessDetails(ap, stream)}

            <div class="access-actions">
              ${accessNavigationUrl(ap, stream) ? `<a
                href="${escapeHtml(accessNavigationUrl(ap, stream))}"
                target="_blank"
                rel="noopener"
                class="btn btn-maps btn-sm"
              >
                Navigate to access vicinity ↗
              </a>` : `<span class="meta-line">${isClosedFishingSection(stream) ? "Fishing closed — navigation disabled" : "No reliable GPS navigation — see access information above"}</span>`}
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
${stream.section_name ? `<div class="meta-line"><strong>Section:</strong> ${escapeHtml(stream.section_name)}</div>` : ""}
              <div class="meta-line">${escapeHtml(stream.county)} County • ${escapeHtml(stream.region)} • ${escapeHtml(stream.species)}</div>
            </div>
            <div class="distance-pill">
              <span class="miles">${stream.distance_miles == null ? "Distance unavailable" : `${escapeHtml(stream.distance_miles)} mi`}</span>
              <span class="drive">${stream.distance_miles == null ? "" : `~${escapeHtml(stream.drive_time_text)}`}</span>
            </div>
          </div>

          <p class="stream-desc">${escapeHtml(stream.description)}</p>
          ${isClosedFishingSection(stream)
      ? '<p class="access-notes"><strong>WARNING: CLOSED TO FISHING — Check official restrictions.</strong></p>'
      : ""}
    <div class="meta-line"><strong>Regulations:</strong> ${escapeHtml(displayRegulations(stream))}</div><div class="meta-line">${troutLabel(stream)} ${sourceLink(stream)}</div>
${renderMethodNote(stream)}

          ${renderStreamLocation(stream)}
          ${renderPublicLand(stream)}

          ${renderUsgsPanel(stream)}
          ${renderStockingPanel(stream)}

          <div>
            <h3 class="access-section-title">Reported Access Points — confirm permission (${(stream.access_points || []).length})</h3>
            <div class="access-list">${apsHtml || "No access information available."}</div>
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
    badge.textContent = "Auto-filled reported USGS conditions";
    return;
  }

  const found = state.catalog.find((s) => s.id === streamId);
  if (!found || !found.usgs_site_id) {
    flowInput.value = "";
    htInput.value = "";
    badge.textContent = "No linked gauge — manual entry available";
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
      badge.textContent = `USGS (${u.source || "unknown"}): ${u.flow_cfs} CFS / ${u.gauge_height_ft ?? "—"} ft`;
    } else {
      badge.textContent = `USGS #${found.usgs_site_id} (${u.status_label || "No CFS"})`;
    }
  } catch {
    badge.textContent = "USGS lookup offline — manual entry available";
  }
}

function openLogFormForStream(streamId, apId, cfs, ht) {
  if (!ownerAccess) return;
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
      if (!confirm("Delete this fishing trip?")) return;
      const response = await fetch(`/api/logs/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
      if (!response.ok) return showToast("Delete failed.");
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
          ${ag.state==="OH"?"Static reference •":`Last Checked: <strong>${escapeHtml(formatTimestamp(ag.last_attempt_at))}</strong> •`}
          ${ag.state==="PA"?"Cached schedule entries":ag.state==="OH"?"Cached annual / program records":"Cached notices"}: <strong>${ag.records_found || 0}</strong> •
          <a class="official-link" href="${escapeHtml(safeUrl(ag.official_url) || "#")}" target="_blank" rel="noopener">Official ${escapeHtml(ag.agency_code)} Page ↗</a>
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
    <div><strong>Last server SQLite/JSON backup:</strong> ${escapeHtml(formatTimestamp(s.last_backup_at))}</div>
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
    btn.textContent = "Checking WV and MD...";
    try {
      const response = await fetch("/api/agencies/refresh", { method: "POST" });
      if (!response.ok) return showToast("Stocking refresh failed.");
      showToast("WV and MD checked. PA schedules update separately; OH uses annual reference records.");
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

  document.getElementById('search-mode').addEventListener('change',()=>{
    const directory=document.getElementById('search-mode').value==='directory';
    document.getElementById('zip-input').disabled=directory;
    document.getElementById('radius-select').disabled=directory;
    performStreamSearch();
  });
  installAccessFilter();
  installPublicLandFilter();
  // Keep the existing filters, and apply access selection on every change.
  for (const id of ['water-query','trout-filter','species-filter','method-filter','reg-filter','access-filter','public-land-filter']) {
    const el = document.getElementById(id);
    if (!el) continue;
    el.addEventListener(el.tagName === 'SELECT' ? 'change' : 'input', () => {
      if (state.lastSearchPayload) renderFiltered(state.lastSearchPayload);
    });
  }
  await initOwner();
  await Promise.allSettled([loadCatalog(), ...(ownerAccess ? [loadLogs()] : [])]);
  await performStreamSearch();
});
function safeUrl(value){try{const u=new URL(value);return ['https:','http:'].includes(u.protocol)?u.href:'';}catch{return '';}}
function hasAccessCoordinates(ap) {
  return typeof ap.lat === "number" && typeof ap.lon === "number" &&
    Number.isFinite(ap.lat) && Number.isFinite(ap.lon) &&
    Math.abs(ap.lat) <= 90 && Math.abs(ap.lon) <= 180;
}

// A representative stream coordinate is not an access coordinate.
// Open a map pin for discovery, never a turn-by-turn driving route.
function streamLocationUrl(stream) {
  if (!hasAccessCoordinates(stream)) return "";
  // Regional directory covers PA, WV, MD and OH. Ignore out-of-region pins.
  if (stream.lat < 37 || stream.lat > 43 ||
      stream.lon < -85 || stream.lon > -74) return "";
  const params = new URLSearchParams({
    api: "1",
    query: `${stream.lat},${stream.lon}`
  });
  return "https://www.google.com/maps/search/?" + params.toString();
}

function renderStreamLocation(stream) {
  const url = streamLocationUrl(stream);
  if (!url) return "";
  return `<div class="access-item">
    <strong>Stream location — approximate</strong>
    <div class="meta-line">${stream.lat.toFixed(5)}, ${stream.lon.toFixed(5)}</div>
    <p class="meta-line">Reference pin for finding the stream or section. Not a parking location or verified public access. Confirm permission before entering.</p>
    <div class="access-actions">
      <a href="${escapeHtml(url)}" target="_blank" rel="noopener"
        class="btn btn-outline btn-sm">View Stream Location ↗</a>
    </div>
  </div>`;
}

// The search ZIP is only for filtering and estimates, never the navigation origin.
function isClosedFishingSection(stream) {
  if (!stream) return false;
  return [stream.regulations, stream.regulation_type]
    .some(value => /^closed to fishing/i.test(
      String(value || "").trim()
    ));
}

function hasNavigableAccess(ap) {
  if (!hasAccessCoordinates(ap)) return false;
  const status = String(
    ap.coordinate_status || ""
  ).trim().toLowerCase();
  return ["agency-reported", "approximate"].includes(status);
}

function accessNavigationUrl(ap, stream) {
  if (isClosedFishingSection(stream)) return "";
  if (!hasNavigableAccess(ap)) return "";
  const params = new URLSearchParams({
    api: "1",
    destination: `${ap.lat},${ap.lon}`,
    travelmode: "driving",
    dir_action: "navigate",
  });
  return "https://www.google.com/maps/dir/?" + params.toString();
}

function accessCoordinateLabel(ap) {
  if (!hasAccessCoordinates(ap)) return "GPS unavailable — written access information";
  const status = String(ap.coordinate_status || "").trim().toLowerCase();
  const label = status === "agency-reported" ? "Agency-reported access GPS"
    : status === "approximate" ? "Approximate access GPS"
    : "Access GPS — accuracy unverified";
  return label + ": " + ap.lat.toFixed(5) + ", " + ap.lon.toFixed(5);
}

function renderAccessDetails(ap, stream) {
  const gps = hasAccessCoordinates(ap);
  const legacyMad = stream.id === "oh-mad-river" &&
    ap.name === "US-36 / Pimtown Rd Public Bridge Access";
  const parking = legacyMad
    ? "US-36 / Pimtown Road vicinity. Designated parking and permission must be confirmed."
    : (ap.parking_notes || "Parking information unavailable");
  const ohioPermission = stream.state === "OH"
    ? '<p class="meta-line">Private streambeds require written landowner permission for wading and fishing. Respect posted boundaries. <a class="official-link" href="https://ohiodnr.gov/buy-and-apply/hunting-fishing-boating/fishing-resources/stream-fishing" target="_blank" rel="noopener">Ohio DNR access guidance ↗</a></p>'
    : "";
  return `<div class="access-coords">${escapeHtml(accessCoordinateLabel(ap))}</div>
    ${gps ? '<p class="meta-line">Map pin indicates the reported access vicinity, not confirmed parking or permission.</p>' : ""}
    <p class="access-notes"><strong>Parking:</strong> ${escapeHtml(parking)}</p>
    ${ap.directions ? `<p class="access-notes"><strong>Directions / restrictions:</strong> ${escapeHtml(ap.directions)}</p>` : ""}
    ${ap.amenities ? `<p class="access-notes"><strong>Site information:</strong> ${escapeHtml(ap.amenities)}</p>` : ""}
    <div class="meta-line">${escapeHtml(ap.access_type || "Access status unknown")}</div>
    <div class="meta-line">${sourceLink(ap)}</div>
    ${ohioPermission}`;
}

function sourceLink(s) {
  const link = safeUrl(s.source_url) ? `<a class="official-link" href="${escapeHtml(safeUrl(s.source_url))}" target="_blank" rel="noopener">Source ↗</a>` : "Source unavailable";
  return link + (s.last_verified ? " · Record review date: " + escapeHtml(s.last_verified) : " · Review date unavailable");
}
function troutLabel(s){return 'Stocked: '+(s.is_stocked===1?'yes':s.is_stocked===0?'no':'unknown')+' · Wild: '+(s.is_wild===1?'yes':s.is_wild===0?'no':'unknown');}
// Added at startup so the existing index.html and styles.css remain compatible.
function installAccessFilter() {
  if (document.getElementById('access-filter')) return;
  const panel = document.querySelector('.directory-filters');
  if (!panel) return;
  const field = document.createElement('div');
  field.className = 'field';
  field.innerHTML = `<label for="access-filter">Fishing access</label>
    <select id="access-filter">
      <option value="all">All streams</option>
      <option value="documented">Documented access only</option>
      <option value="mapped">Mapped access (any GPS)</option>
      <option value="agency">Agency-reported GPS</option>
      <option value="written">Written access only (no map)</option>
    </select>`;
  panel.appendChild(field);
}

function matchesAccessFilter(stream, mode) {
  const points = Array.isArray(stream.access_points)
    ? stream.access_points.filter(ap => ap && typeof ap === 'object')
    : [];
  if (mode === 'documented') return points.length > 0;
  if (mode === 'mapped') return points.some(hasAccessCoordinates);
  if (mode === 'agency') return points.some(ap => hasAccessCoordinates(ap) &&
    String(ap.coordinate_status || '').trim().toLowerCase() === 'agency-reported');
  if (mode === 'written') return !points.some(hasAccessCoordinates) &&
    points.some(ap => Boolean(String(ap.directions || '').trim() ||
      String(ap.parking_notes || '').trim()));
  return true;
}

// Public-land notes use the existing stream description field. No access
// record is created for a road crossing or a public ownership percentage.
function publicOwnership(stream) {
  if (stream.state !== 'PA') return null;
  const m = String(stream.description || '').match(/(?:^|\|\s*)PFBC-reported public land ownership:\s*(\d+(?:\.\d+)?)%\./);
  if (!m) return null;
  const n = Number(m[1]);
  return Number.isFinite(n) && n >= 0 && n <= 100 ? n : null;
}

function publicRoadCrossings(stream) {
  if (!(publicOwnership(stream) > 0)) return [];
  const desc = String(stream.description || '');
  // Only consume the explicitly reviewed crossing list, not arbitrary coordinates.
 const m = desc.match(/Mapped stream crossings:\s*(.*?)\.\s*(?:(?:Both crossings|Crossings) are within the mapped state forest boundary|Crossings are within mapped public land)\./); 
  if (!m) return [];
  const points = [];
  for (const item of m[1].split(';')) {
    const p = item.trim().match(/^([A-Za-z0-9][A-Za-z0-9 /'&-]{0,100})\s*\((-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)\)$/);
    if (!p) return [];
    const point = { name: p[1].trim(), lat: Number(p[2]), lon: Number(p[3]) };
    if (!streamLocationUrl(point)) return [];
    if (!points.some(x => x.lat === point.lat && x.lon === point.lon)) points.push(point);
  }
  return points;
}

// Mapped trail intersections are walking references, never driving destinations.
function publicTrailCrossings(stream) {
  if (!(publicOwnership(stream) > 0)) return [];
  const m = String(stream.description || '').match(/(?:^|\|\s*)Mapped hiking trail crossings:\s*(.*?)\.\s*Trail crossings are within mapped public land\./);
  if (!m) return [];
  const points = [];
  for (const item of m[1].split(';')) {
    const p = item.trim().match(/^([A-Za-z0-9][A-Za-z0-9 /'&-]{0,100})\s*\((-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)\)$/);
    if (!p) return [];
    const point = {name: p[1].trim(), lat: Number(p[2]), lon: Number(p[3])};
    if (!streamLocationUrl(point)) return [];
    if (!points.some(x => x.lat === point.lat && x.lon === point.lon && x.name === point.name)) points.push(point);
  }
  return points;
}

function renderTrailCrossings(stream) {
  const points = publicTrailCrossings(stream);
  if (!points.length) return '';
  return `<h3 class="access-section-title">Public land hiking trail crossings (${points.length})</h3>
    <p class="meta-line">Mapped trail–stream intersections for walking and trip planning. Not driving destinations, verified bridges, trailheads, parking or fishing access. Confirm open trails, safe crossings and legal access before travel.</p>
    ${points.map(p => `<div class="access-item"><strong>${escapeHtml(p.name)}</strong>
      <div class="meta-line">${p.lat.toFixed(6)}, ${p.lon.toFixed(6)}</div>
      <div class="access-actions"><a class="btn btn-sm" style="background:#9a3412;color:#fff;border:1px solid #9a3412" href="${escapeHtml(streamLocationUrl(p))}" target="_blank" rel="noopener">Map Trail Crossing ↗</a></div></div>`).join('')}
    <p class="meta-line"><a class="official-link" href="https://www.gis.dcnr.pa.gov/agsprod/rest/services/BOF/State_Forests/MapServer/2" target="_blank" rel="noopener">DCNR hiking trail data ↗</a></p>`;
}

function renderPublicLand(stream) {
  const pct = publicOwnership(stream);
  if (pct === null) return '';
  const crossings = publicRoadCrossings(stream);
  return `<div class="info-box">
    <div class="info-box-header"><span class="info-box-title">Public land ownership (PFBC)</span><strong>${String(pct)}%</strong></div>
    <p class="meta-line">Percentage of this stream section within public land, not proof of legal access, parking or permission. Confirm posted boundaries.</p>
    ${pct === 0 ? '<p class="meta-line">No public ownership reported; this does not rule out an easement or other authorized access.</p>' : ''}
    ${crossings.length ? `<h3 class="access-section-title">Public land road crossings (${crossings.length})</h3>
    <p class="meta-line">Mapped road–stream intersections within the state forest boundary. These are exploration references, not verified fishing access or parking. Confirm road conditions and permission before traveling.</p>
    ${crossings.map(p => `<div class="access-item"><strong>${escapeHtml(p.name)}</strong>
      <div class="meta-line">${p.lat.toFixed(6)}, ${p.lon.toFixed(6)}</div>
      <div class="access-actions"><a class="btn btn-sm" style="background:#166534;color:#fff;border:1px solid #166534" href="${escapeHtml(streamLocationUrl(p))}" target="_blank" rel="noopener">Map Road Crossing ↗</a></div></div>`).join('')}` : ''}
    ${renderTrailCrossings(stream)}
  </div>`;
}

function installPublicLandFilter() {
  if (document.getElementById('public-land-filter')) return;
  const panel = document.querySelector('.directory-filters');
  if (!panel) return;
  const field = document.createElement('div');
  field.className = 'field';
  field.innerHTML = `<label for="public-land-filter">Public land (PA Class A)</label>
    <select id="public-land-filter">
      <option value="all">Any / unknown</option>
      <option value="positive">Some public land (&gt;0%)</option>
      <option value="half">50% or more</option>
      <option value="full">100% public land</option>
      <option value="crossings">Mapped public-land road crossings</option>
      <option value="trails">Mapped public-land trail crossings</option>
      <option value="zero">0% reported public ownership</option>
      <option value="known">Ownership percentage available</option>
    </select>`;
  panel.appendChild(field);
}

function matchesPublicLandFilter(stream, mode) {
  if (!mode || mode === 'all') return true;
  const pct = publicOwnership(stream);
  if (pct === null) return false;
  if (mode === 'positive') return pct > 0;
  if (mode === 'half') return pct >= 50;
  if (mode === 'full') return pct === 100;
  if (mode === 'zero') return pct === 0;
  if (mode === 'known') return true;
  if (mode === 'crossings') return publicRoadCrossings(stream).length > 0;
  if (mode === 'trails') return publicTrailCrossings(stream).length > 0;
  return true;
}


function displayRegulations(s) {
  const rule = String(s.regulations || "").trim();
  const type = String(s.regulation_type || "").trim();
  const normalize = x => x.toLowerCase().replace(/\s+/g, " ");
  if (!rule) return type || "Unknown";
  return !type || normalize(rule).includes(normalize(type))
    ? rule : rule + " — " + type;
}

function fishingMethodStatus(s) {
  if (typeof isClosedFishingSection === "function" && isClosedFishingSection(s))
    return "closed";
  if (s.fly_fishing_only === 1) return "fly";
  if (s.artificial_lures_allowed === 0) return "not_spin";
  if (s.fly_fishing_only === 0 && s.artificial_lures_allowed === 1)
    return "confirmed";
  return "unknown";
}

function matchesFishingMethod(s, mode) {
  const status = fishingMethodStatus(s);
  if (mode === "fly") return s.fly_fishing_only === 1;
  if (mode === "spin") return status === "confirmed";
  if (mode === "spin_review")
    return status === "confirmed" || status === "unknown";
  return true;
}

function renderMethodNote(s) {
  const notes = {
    confirmed: "Artificial lures documented; check current restrictions.",
    unknown: "Not classified — verify current tackle regulations before fishing.",
    fly: "Fly-fishing only.",
    not_spin: "Artificial lures marked not allowed; verify current rules.",
    closed: "Fishing closed — check official restrictions."
  };
  return `<div class="meta-line"><strong>Fishing method:</strong> ${notes[fishingMethodStatus(s)]}</div>`;
}

const SEARCH_PAGE_SIZE = 25;

function renderFiltered(data, requestedPage = 1, moveToTop = false) {
  const val = id => String(document.getElementById(id)?.value || "").toLowerCase().trim();

  const t = val("trout-filter"), m = val("method-filter");
  const land = val("public-land-filter"), access = val("access-filter");
  const water = val("water-query"), species = val("species-filter"), reg = val("reg-filter");

  const all = data.streams || [];

  const streams = all.filter(s =>
    matchesPublicLandFilter(s, land) &&
    matchesAccessFilter(s, access) &&
    (!water || [s.name, s.county, s.section_name].join(" ").toLowerCase().includes(water)) &&
    (!species || String(s.species || "").toLowerCase().includes(species)) &&
    (!reg || [s.regulations, s.regulation_type].join(" ").toLowerCase().includes(reg)) &&
    (t === "all" || t === "stocked" && s.is_stocked === 1 ||
      t === "wild" && s.is_wild === 1 ||
      t === "both" && s.is_stocked === 1 && s.is_wild === 1) &&
    matchesFishingMethod(s, m)
  );

  const total = streams.length;
  const pages = Math.max(1, Math.ceil(total / SEARCH_PAGE_SIZE));
  const page = Math.max(1, Math.min(pages, requestedPage));
  const offset = (page - 1) * SEARCH_PAGE_SIZE;
  const shown = streams.slice(offset, offset + SEARCH_PAGE_SIZE);

  document.getElementById("explore-count-badge").textContent = total;

  const summary = document.getElementById("origin-summary");
  const context = data.origin
    ? `within ${data.radius_miles} mi of ${data.origin.city}, ${data.origin.state} ${data.origin.zip}`
    : "in the statewide directory";

  summary.textContent = total
    ? `Showing ${offset + 1}–${offset + shown.length} of ${total.toLocaleString()} matching stream records ${context} (${all.length.toLocaleString()} before filters).`
    : `No matching stream records ${context} (${all.length.toLocaleString()} before filters).`;

  if (!data.origin)
    summary.textContent += " Live readings are available in radius search or via the USGS station link.";

  if (m === "spin_review")
    summary.textContent += " Includes unclassified waters; verify rules before fishing.";

  renderStreamsList({...data, streams: shown});

  const list = document.getElementById("streams-list");

  for (const position of ["top", "bottom"]) {
    const id = "search-pager-" + position;
    let bar = document.getElementById(id);

    if (!bar) {
      bar = document.createElement("div");
      bar.id = id;
      bar.setAttribute("role", "group");
      bar.setAttribute("aria-label", position + " search result navigation");
      bar.style.cssText = "display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:10px;margin:12px 0";

      if (position === "top") list.before(bar);
      else list.after(bar);
    }

    bar.style.display = pages > 1 ? "flex" : "none";

    bar.innerHTML = `
      <button type="button" class="btn btn-outline btn-sm" data-page="prev" ${page === 1 ? "disabled" : ""}>Previous</button>
      <span class="meta-line">Page ${page} of ${pages}</span>
      <button type="button" class="btn btn-outline btn-sm" data-page="next" ${page === pages ? "disabled" : ""}>Next</button>
    `;

    bar.querySelector('[data-page="prev"]').onclick =
      () => renderFiltered(data, page - 1, true);

    bar.querySelector('[data-page="next"]').onclick =
      () => renderFiltered(data, page + 1, true);
  }

  if (moveToTop) {
    summary.tabIndex = -1;
    summary.focus({preventScroll:true});
    summary.scrollIntoView({block:"start"});
  }
}
async function browseDirectory(){
 const err=document.getElementById('streams-error'),loading=document.getElementById('streams-loading');err.classList.add('hidden');loading.classList.remove('hidden');
 try{const r=await fetch('/api/streams/catalog');if(!r.ok)throw Error('Catalog unavailable');const d=await r.json();state.catalog=d.streams||[];
 const streams=state.catalog.filter(s=>state.stateFilter==='ALL'||s.state===state.stateFilter).map(s=>({...s,access_points:(s.access_points||[]).map(a=>({...a,coordinates_text:a.lat!=null&&a.lon!=null?`${a.lat}, ${a.lon}`:'Unavailable',google_maps_url:accessNavigationUrl(a,s)})),usgs:{has_gauge:!!s.usgs_site_id,source:'not fetched in directory',usgs_url:s.usgs_site_id?'https://waterdata.usgs.gov/monitoring-location/USGS-'+encodeURIComponent(s.usgs_site_id)+'/':''},stocking:s.stocking||{agency_code:s.state,default_schedule:s.default_stocking_schedule}}));
 state.lastSearchPayload={streams};document.getElementById('origin-summary').textContent='Statewide directory — '+streams.length+' records, including waters without GPS. Cached stocking events are shown where available. Live readings are available in radius search or via the USGS station link.';
 document.querySelectorAll('#state-filter-pills .pill').forEach(b=>{b.classList.toggle('active',b.dataset.state===state.stateFilter);b.textContent=(b.dataset.state==='ALL'?'All States':b.dataset.state)+' ('+state.catalog.filter(s=>b.dataset.state==='ALL'||s.state===b.dataset.state).length+')';});renderFiltered(state.lastSearchPayload);
 }catch(e){err.textContent=e.message;err.classList.remove('hidden');}finally{loading.classList.add('hidden');}
}

let ownerAccess = false;
const originalFetch = window.fetch.bind(window);
window.fetch = (url, options = {}) => {
  if (typeof url === 'string' && url.startsWith('/api/') && options.method && options.method !== 'GET') {
    options = {...options, headers: {...options.headers, 'X-RTF-Request': '1'}};
  }
  return originalFetch(url, options);
};
async function initOwner() {
  try { const r = await fetch('/api/auth/status'); ownerAccess = r.ok && (await r.json()).owner === true; } catch { ownerAccess = false; }
  document.body.classList.toggle('public-view', !ownerAccess);
  const btn = document.createElement('button'); btn.type='button'; btn.className='tab-btn'; btn.textContent=ownerAccess?'Owner Logout':'Owner Login';
  document.querySelector('.tabs-inner').append(btn);
  btn.onclick=async()=>{
    try {
      const password=ownerAccess?null:prompt('Owner password'); if(!ownerAccess && password===null)return;
      const r=await fetch('/api/auth/'+(ownerAccess?'logout':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password})});
      const d=await r.json(); if(!r.ok){showToast(d.error||'Login failed');return;} location.reload();
    } catch {showToast('Owner access unavailable');}
  };
}
