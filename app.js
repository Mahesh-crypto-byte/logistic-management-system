"use strict";

const state = {
  user: null,
  constants: null,
  demoAccounts: [],
  currentView: "overview",
  currentShipmentId: null,
  shipmentTab: "activities",
  directoryFilters: {
    q: "",
    category: "",
    location: "",
    trade_lane: "",
    cargo_type: "",
    verification_status: "",
  },
  shipmentFilters: {
    q: "",
    status: "",
  },
  providers: [],
  shipments: [],
  notifications: [],
  unreadCount: 0,
  lastImportResult: null,
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return esc(iso);
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatBytes(bytes) {
  if (!bytes && bytes !== 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function showToast(message, isError = false) {
  const el = $("#global-toast");
  el.textContent = message;
  el.className = isError ? "toast error" : "toast";
  el.hidden = false;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    el.hidden = true;
  }, 4200);
}

async function api(path, options = {}) {
  const opts = {
    credentials: "same-origin",
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
    ...options,
  };
  const res = await fetch(path, opts);
  const contentType = res.headers.get("Content-Type") || "";
  const data = contentType.includes("application/json") ? await res.json() : null;
  if (!res.ok) {
    const errMsg = (data && data.error) || `Request failed (${res.status})`;
    const err = new Error(errMsg);
    err.status = res.status;
    throw err;
  }
  return data;
}

function statusBadge(status) {
  const s = String(status || "");
  if (["Completed", "Accepted", "Active"].includes(s)) {
    return `<span class="badge badge-verified">${esc(s)}</span>`;
  }
  if (["Clarification Needed", "Pending", "Requested", "Draft", "Limited Capacity"].includes(s)) {
    return `<span class="badge badge-unverified">${esc(s)}</span>`;
  }
  if (["Declined", "Exception", "Customs Hold", "Withdrawn"].includes(s)) {
    return `<span class="badge badge-danger">${esc(s)}</span>`;
  }
  return `<span class="badge badge-info">${esc(s)}</span>`;
}

function verificationBadge(status) {
  if (status === "verified_demo") {
    return `<span class="badge badge-verified" title="Identity &amp; registration checked in XportPRO sample registry"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg> Verified (Demo Registry)</span>`;
  }
  return `<span class="badge badge-unverified" title="Entered by provider; not independently verified">Self-Declared (Unverified)</span>`;
}

/* Modal & Drawer Controls */
let lastFocusedBeforeModal = null;

function openModal(title, htmlContent) {
  lastFocusedBeforeModal = document.activeElement;
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = htmlContent;
  $("#modal-backdrop").hidden = false;
  $("#modal-close-btn").focus();
}

function closeModal() {
  $("#modal-backdrop").hidden = true;
  $("#modal-body").innerHTML = "";
  if (lastFocusedBeforeModal && typeof lastFocusedBeforeModal.focus === "function") {
    lastFocusedBeforeModal.focus();
  }
}

function openNotifDrawer() {
  $("#notif-drawer").hidden = false;
  $("#notif-toggle-btn").setAttribute("aria-expanded", "true");
  $("#notif-close-btn").focus();
  loadNotifications();
}

function closeNotifDrawer() {
  $("#notif-drawer").hidden = true;
  $("#notif-toggle-btn").setAttribute("aria-expanded", "false");
}

/* Initialization & Auth */
async function bootstrap() {
  try {
    const [meRes, demoRes] = await Promise.all([
      api("/api/auth/me"),
      api("/api/demo/accounts"),
    ]);
    state.constants = meRes.constants;
    state.demoAccounts = demoRes.accounts;
    state.user = meRes.user;
    renderDemoSwitcher();
    if (state.user) {
      showAppShell();
    } else {
      showAuthScreen();
    }
  } catch (err) {
    showToast(`Startup error: ${err.message}`, true);
  }
}

function showAuthScreen() {
  $("#app-shell").hidden = true;
  $("#auth-screen").hidden = false;
  const listEl = $("#demo-accounts-list");
  listEl.innerHTML = state.demoAccounts
    .map(
      (acc) => `
      <button type="button" class="demo-account-btn" data-demo-email="${esc(acc.email)}">
        <div>
          <div class="strong-text">${esc(acc.organization_name)}</div>
          <div class="muted small">${esc(acc.name)} · ${esc(acc.title)}</div>
        </div>
        <div class="row-actions">
          <span class="badge ${acc.role === "exporter" ? "badge-info" : "badge-neutral"}">${esc(acc.role.toUpperCase())}</span>
          ${acc.verification_status ? verificationBadge(acc.verification_status) : ""}
        </div>
      </button>
    `
    )
    .join("");

  $$(".demo-account-btn", listEl).forEach((btn) => {
    btn.addEventListener("click", async () => {
      await performLogin(btn.dataset.demoEmail, "demo1234");
    });
  });
}

function showAppShell() {
  $("#auth-screen").hidden = true;
  $("#app-shell").hidden = false;
  updateUserHeader();
  refreshNotificationsBadge();
  const hashView = window.location.hash.replace("#", "");
  if (hashView && ["overview", "directory", "shipments", "requests", "connectivity"].includes(hashView)) {
    navigate(hashView);
  } else {
    navigate("overview");
  }
}

function updateUserHeader() {
  const u = state.user;
  $("#current-role-chip").textContent = `${u.role === "exporter" ? "Exporter" : "Logistics Partner"}: ${u.organization_name}`;
  $("#sidebar-user-name").textContent = u.name;
  $("#sidebar-user-org").textContent = u.organization_name;
  $("#sidebar-user-role").innerHTML = `${u.role === "exporter" ? "MSME Exporter" : "Service Provider"} · ${esc(u.title)}`;
  renderDemoSwitcher();
}

function renderDemoSwitcher() {
  const sel = $("#quick-role-select");
  if (!sel) return;
  sel.innerHTML = `<option value="">Switch demo account…</option>` +
    state.demoAccounts
      .map(
        (acc) =>
          `<option value="${esc(acc.email)}" ${state.user && state.user.email === acc.email ? "selected" : ""}>
            ${esc(acc.role === "exporter" ? "Exporter" : "Partner")}: ${esc(acc.organization_name)}
          </option>`
      )
      .join("");
}

async function performLogin(email, password) {
  const errBox = $("#login-error");
  if (errBox) errBox.hidden = true;
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    state.user = res.user;
    state.currentShipmentId = null;
    showToast(`Signed in as ${res.user.organization_name}`);
    showAppShell();
  } catch (err) {
    if (errBox && !$("#auth-screen").hidden) {
      errBox.textContent = err.message;
      errBox.hidden = false;
    } else {
      showToast(err.message, true);
    }
  }
}

async function logout() {
  try {
    await api("/api/auth/logout", { method: "POST", body: "{}" });
  } catch (_) {
    // ignore
  }
  state.user = null;
  state.currentShipmentId = null;
  closeNotifDrawer();
  showAuthScreen();
}

/* Navigation */
function navigate(viewName, shipmentId = null) {
  state.currentView = viewName;
  if (shipmentId !== null) {
    state.currentShipmentId = shipmentId;
  }

  $$(".nav-item").forEach((btn) => {
    const target = viewName === "shipment-detail" ? "shipments" : viewName;
    btn.classList.toggle("active", btn.dataset.nav === target);
  });

  $$(".view-section").forEach((sec) => {
    sec.hidden = sec.id !== `view-${viewName}`;
  });

  // Close mobile sidebar after navigation
  $("#sidebar-nav").classList.remove("open");
  $("#mobile-nav-toggle").setAttribute("aria-expanded", "false");

  if (viewName !== "shipment-detail") {
    window.location.hash = viewName;
  }

  if (viewName === "overview") renderOverview();
  else if (viewName === "directory") renderDirectory();
  else if (viewName === "shipments") renderShipmentsList();
  else if (viewName === "shipment-detail") renderShipmentDetail(state.currentShipmentId);
  else if (viewName === "requests") renderRequestsView();
  else if (viewName === "connectivity") renderConnectivityView();
}

/* Notifications */
async function refreshNotificationsBadge() {
  if (!state.user) return;
  try {
    const res = await api("/api/notifications");
    state.notifications = res.notifications;
    state.unreadCount = res.unread_count;
    const badge = $("#notif-badge");
    if (res.unread_count > 0) {
      badge.textContent = String(res.unread_count);
      badge.hidden = false;
    } else {
      badge.hidden = true;
    }
  } catch (_) {
    // ignore background error
  }
}

async function loadNotifications() {
  const list = $("#notif-list");
  list.innerHTML = `<p class="muted">Loading notifications…</p>`;
  try {
    const res = await api("/api/notifications");
    state.notifications = res.notifications;
    state.unreadCount = res.unread_count;
    const badge = $("#notif-badge");
    badge.textContent = String(res.unread_count);
    badge.hidden = res.unread_count === 0;

    if (!res.notifications.length) {
      list.innerHTML = `<div class="empty-state">No in-app notifications yet.</div>`;
      return;
    }
    list.innerHTML = res.notifications
      .map(
        (n) => `
      <div class="card" style="margin-bottom:10px; ${n.is_read ? "opacity:0.78;" : "border-left:4px solid var(--teal);"}">
        <div class="row-actions" style="justify-content:space-between; margin-bottom:4px;">
          <span class="badge ${n.category === "exception" ? "badge-danger" : "badge-info"}">${esc(n.category)}</span>
          <span class="muted small">${formatDate(n.created_at)}</span>
        </div>
        <div class="strong-text">${esc(n.title)}</div>
        <p class="small muted">${esc(n.body)}</p>
        <div class="row-actions">
          ${n.shipment_id ? `<button type="button" class="btn btn-outline btn-sm notif-open-shp" data-shp="${n.shipment_id}" data-id="${n.id}">Open Shipment</button>` : ""}
          ${!n.is_read ? `<button type="button" class="btn btn-ghost btn-sm notif-mark-read" data-id="${n.id}">Mark read</button>` : `<span class="small muted">Read</span>`}
        </div>
      </div>
    `
      )
      .join("");

    $$(".notif-open-shp", list).forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/notifications/read", {
          method: "POST",
          body: JSON.stringify({ notification_id: Number(btn.dataset.id) }),
        });
        closeNotifDrawer();
        refreshNotificationsBadge();
        navigate("shipment-detail", Number(btn.dataset.shp));
      });
    });
    $$(".notif-mark-read", list).forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/notifications/read", {
          method: "POST",
          body: JSON.stringify({ notification_id: Number(btn.dataset.id) }),
        });
        loadNotifications();
      });
    });
  } catch (err) {
    list.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

/* View: Overview */
async function renderOverview() {
  const root = $("#view-overview");
  root.innerHTML = `<div class="card">Loading overview…</div>`;
  try {
    const data = await api("/api/dashboard");
    const m = data.metrics;
    const isExporter = state.user.role === "exporter";

    root.innerHTML = `
      <div class="hero-card">
        <div>
          <div class="section-kicker" style="color:#7dd3fc;">${isExporter ? "Exporter Control Tower" : "Logistics Partner Workspace"}</div>
          <h1>Welcome back, ${esc(state.user.name)}</h1>
          <p>
            ${isExporter
              ? "Discover verified and self-declared logistics partners, compare quotes, assign shipment tasks, and exchange documents in one shared workspace."
              : "Review incoming service requests, respond with quotations, update assigned activities, and share shipment documents securely."}
          </p>
        </div>
        <div class="row-actions">
          ${isExporter
            ? `<button type="button" class="btn btn-light" id="ov-browse-dir">Find &amp; Match Partners</button>
               <button type="button" class="btn btn-teal" id="ov-new-shipment">+ New Export Shipment</button>`
            : `<button type="button" class="btn btn-teal" id="ov-open-requests">Review Service Requests</button>
               <button type="button" class="btn btn-light" id="ov-edit-profile">Manage My Profile</button>`}
        </div>
      </div>

      <div class="kpi-grid">
        <div class="kpi-card">
          <div class="muted small">Accessible Shipments</div>
          <div class="kpi-value">${m.accessible_shipments}</div>
          <div class="small muted">${isExporter ? "Owned by your exporter org" : "Only shipments you participate in"}</div>
        </div>
        <div class="kpi-card accent-teal">
          <div class="muted small">Open Service Requests</div>
          <div class="kpi-value">${m.open_service_requests}</div>
          <div class="small muted">Requested, Clarification, or Quoted</div>
        </div>
        <div class="kpi-card accent-amber">
          <div class="muted small">Active Activities</div>
          <div class="kpi-value">${m.active_activities}</div>
          <div class="small muted">Tasks requiring coordination</div>
        </div>
        <div class="kpi-card accent-green">
          <div class="muted small">Unread In-App Alerts</div>
          <div class="kpi-value">${m.unread_notifications}</div>
          <div class="small muted">In-app only (no email/SMS)</div>
        </div>
      </div>

      ${data.attention_activities.length
        ? `<div class="card" style="margin-bottom:18px;">
             <div class="row-actions" style="justify-content:space-between; margin-bottom:10px;">
               <h2>Open Activities Requiring Attention</h2>
               <span class="badge badge-info">${data.attention_activities.length} active</span>
             </div>
             <div class="card-grid">
               ${data.attention_activities
                 .map(
                   (act) => `
                 <div class="timeline-item">
                   <div class="row-actions" style="justify-content:space-between;">
                     <span class="ref-code">${esc(act.reference_code)}</span>
                     ${statusBadge(act.status)}
                   </div>
                   <div class="strong-text" style="margin:6px 0 3px;">${esc(act.title)}</div>
                   <div class="small muted">${esc(act.assigned_org_name)} · Due ${esc(act.due_date)}</div>
                   <div style="margin-top:8px;">
                     <button type="button" class="btn btn-outline btn-sm ov-open-shp" data-id="${act.shipment_id}">Open Workspace</button>
                   </div>
                 </div>
               `
                 )
                 .join("")}
             </div>
           </div>`
        : ""}

      <div class="two-col">
        <div class="card">
          <div class="row-actions" style="justify-content:space-between; margin-bottom:10px;">
            <h2>Accessible Shipments</h2>
            <button type="button" class="btn btn-outline btn-sm" id="ov-all-shipments">View all</button>
          </div>
          ${data.recent_shipments.length
            ? `<div class="timeline-list">
                ${data.recent_shipments
                  .map(
                    (s) => `
                  <div class="timeline-item">
                    <div class="row-actions" style="justify-content:space-between;">
                      <div><span class="ref-code">${esc(s.reference_code)}</span> <strong>${esc(s.title)}</strong></div>
                      ${statusBadge(s.status)}
                    </div>
                    <div class="small muted" style="margin:6px 0 8px;">${esc(s.trade_lane)} · Target dispatch: ${esc(s.target_dispatch_date)}</div>
                    <button type="button" class="btn btn-outline btn-sm ov-open-shp" data-id="${s.id}">Open Workspace</button>
                  </div>
                `
                  )
                  .join("")}
               </div>`
            : `<div class="empty-state">No shipments accessible to your organization yet.</div>`}
        </div>

        <div class="card">
          <h2>Recent Audit Activity</h2>
          ${data.recent_audit.length
            ? `<div class="timeline-list">
                ${data.recent_audit
                  .map(
                    (a) => `
                  <div class="timeline-item">
                    <div class="row-actions" style="justify-content:space-between;">
                      <span class="strong-text small">${esc(a.actor_org_name)}</span>
                      <span class="muted small">${formatDate(a.created_at)}</span>
                    </div>
                    <div class="small" style="margin-top:3px;">${esc(a.summary)}</div>
                    ${a.reference_code ? `<span class="badge badge-neutral" style="margin-top:6px;">${esc(a.reference_code)}</span>` : ""}
                  </div>
                `
                  )
                  .join("")}
               </div>`
            : `<div class="empty-state">No recent audit events.</div>`}
        </div>
      </div>
    `;

    $$(".ov-open-shp", root).forEach((btn) => {
      btn.addEventListener("click", () => navigate("shipment-detail", Number(btn.dataset.id)));
    });
    $("#ov-all-shipments", root)?.addEventListener("click", () => navigate("shipments"));
    $("#ov-browse-dir", root)?.addEventListener("click", () => navigate("directory"));
    $("#ov-open-requests", root)?.addEventListener("click", () => navigate("requests"));
    $("#ov-new-shipment", root)?.addEventListener("click", openCreateShipmentModal);
    $("#ov-edit-profile", root)?.addEventListener("click", openEditMyProviderProfileModal);
  } catch (err) {
    root.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

/* View: Partner Directory */
async function renderDirectory() {
  const root = $("#view-directory");
  const f = state.directoryFilters;
  const cats = state.constants.service_categories;

  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>Logistics Partner Directory</h1>
        <p class="muted">Search freight forwarders, customs brokers, transporters, shipping lines, and warehouses. Verification badges strictly reflect sample registry checks vs. self-declared profiles.</p>
      </div>
      <div class="row-actions">
        ${state.user.role === "exporter"
          ? `<button type="button" class="btn btn-teal" id="dir-match-btn">Match Partners by Requirements</button>`
          : `<button type="button" class="btn btn-primary" id="dir-edit-my-profile">Edit My Provider Profile</button>`}
      </div>
    </div>

    <div class="card" style="margin-bottom:16px;">
      <form id="dir-filter-form" class="filter-bar">
        <div class="field">
          <label for="dir-q">Search</label>
          <input id="dir-q" type="search" placeholder="Name, city, cargo, lane…" value="${esc(f.q)}" />
        </div>
        <div class="field">
          <label for="dir-category">Service Category</label>
          <select id="dir-category">
            <option value="">All categories</option>
            ${cats.map((c) => `<option value="${esc(c)}" ${f.category === c ? "selected" : ""}>${esc(c)}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <label for="dir-location">Operating Location</label>
          <input id="dir-location" type="text" placeholder="e.g. Nhava Sheva" value="${esc(f.location)}" />
        </div>
        <div class="field">
          <label for="dir-lane">Trade Lane</label>
          <input id="dir-lane" type="text" placeholder="e.g. India -> EU" value="${esc(f.trade_lane)}" />
        </div>
        <div class="field">
          <label for="dir-cargo">Cargo Type</label>
          <input id="dir-cargo" type="text" placeholder="e.g. Textiles" value="${esc(f.cargo_type)}" />
        </div>
        <div class="field">
          <label for="dir-ver">Verification State</label>
          <select id="dir-ver">
            <option value="">All states</option>
            <option value="verified_demo" ${f.verification_status === "verified_demo" ? "selected" : ""}>Verified (Demo Registry)</option>
            <option value="unverified_self_declared" ${f.verification_status === "unverified_self_declared" ? "selected" : ""}>Self-Declared (Unverified)</option>
          </select>
        </div>
      </form>
      <div class="row-actions">
        <button type="button" class="btn btn-primary btn-sm" id="dir-apply-btn">Apply Filters</button>
        <button type="button" class="btn btn-outline btn-sm" id="dir-reset-btn">Reset</button>
      </div>
    </div>

    <div id="dir-results"><div class="card">Loading providers…</div></div>
  `;

  $("#dir-edit-my-profile", root)?.addEventListener("click", openEditMyProviderProfileModal);
  $("#dir-match-btn", root)?.addEventListener("click", () => openExplainableMatchModal(null));
  const applyFilters = () => {
    state.directoryFilters = {
      q: $("#dir-q").value.trim(),
      category: $("#dir-category").value,
      location: $("#dir-location").value.trim(),
      trade_lane: $("#dir-lane").value.trim(),
      cargo_type: $("#dir-cargo").value.trim(),
      verification_status: $("#dir-ver").value,
    };
    fetchAndRenderDirectoryCards();
  };
  $("#dir-apply-btn", root).addEventListener("click", applyFilters);
  $("#dir-filter-form", root).addEventListener("submit", (e) => {
    e.preventDefault();
    applyFilters();
  });
  $("#dir-reset-btn", root).addEventListener("click", () => {
    state.directoryFilters = { q: "", category: "", location: "", trade_lane: "", cargo_type: "", verification_status: "" };
    renderDirectory();
  });

  await fetchAndRenderDirectoryCards();
}

async function fetchAndRenderDirectoryCards() {
  const container = $("#dir-results");
  const params = new URLSearchParams();
  Object.entries(state.directoryFilters).forEach(([k, v]) => {
    if (v) params.set(k, v);
  });

  try {
    const res = await api(`/api/providers?${params.toString()}`);
    state.providers = res.providers;
    if (!res.providers.length) {
      container.innerHTML = `<div class="empty-state">No logistics providers matched those filters. Try broadening your search criteria.</div>`;
      return;
    }

    container.innerHTML = `
      <p class="muted small" style="margin-bottom:10px;">Showing ${res.providers.length} demo provider profile(s)</p>
      <div class="card-grid">
        ${res.providers
          .map(
            (p) => `
          <article class="card card-hover">
            <div class="row-actions" style="justify-content:space-between; margin-bottom:8px;">
              <span class="badge badge-neutral">${esc(p.primary_category)}</span>
              ${verificationBadge(p.verification_status)}
            </div>
            <h3>${esc(p.display_name)}</h3>
            <p class="small muted">${esc(p.summary)}</p>
            <div class="provider-meta-list">
              <div class="provider-meta-row"><strong>Locations:</strong><span>${esc(p.operating_locations.join(", "))}</span></div>
              <div class="provider-meta-row"><strong>Trade Lanes:</strong><span>${esc(p.trade_lanes.join(", "))}</span></div>
            </div>
            <div class="tag-list">
              ${p.cargo_types.map((c) => `<span class="tag">${esc(c)}</span>`).join("")}
            </div>
            <div class="row-actions" style="margin-top:12px; justify-content:space-between;">
              ${statusBadge(p.profile_status)}
              <div class="row-actions">
                <button type="button" class="btn btn-outline btn-sm view-provider-btn" data-id="${p.id}">View Profile</button>
                ${state.user.role === "exporter"
                  ? `<button type="button" class="btn btn-teal btn-sm req-provider-btn" data-org="${p.organization_id}" data-name="${esc(p.display_name)}" data-cat="${esc(p.primary_category)}">Request Quote</button>`
                  : ""}
              </div>
            </div>
          </article>
        `
          )
          .join("")}
      </div>
    `;

    $$(".view-provider-btn", container).forEach((btn) => {
      btn.addEventListener("click", () => openProviderProfileModal(Number(btn.dataset.id)));
    });
    $$(".req-provider-btn", container).forEach((btn) => {
      btn.addEventListener("click", () =>
        openCreateRequestModal({
          provider_org_id: Number(btn.dataset.org),
          provider_name: btn.dataset.name,
          primary_category: btn.dataset.cat,
        })
      );
    });
  } catch (err) {
    container.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

async function openProviderProfileModal(providerId) {
  openModal("Provider Profile", `<p class="muted">Loading profile…</p>`);
  try {
    const res = await api(`/api/providers/${providerId}`);
    const p = res.provider;
    const verifiedSet = new Set(p.verified_fields || []);
    const fieldTag = (fieldKey) =>
      verifiedSet.has(fieldKey)
        ? `<span class="badge badge-verified">Registry-Checked (Demo)</span>`
        : `<span class="badge badge-unverified">Self-Declared</span>`;

    $("#modal-title").textContent = p.display_name;
    $("#modal-body").innerHTML = `
      <div class="row-actions" style="margin-bottom:12px;">
        ${verificationBadge(p.verification_status)}
        ${statusBadge(p.profile_status)}
        <span class="badge badge-neutral">Demo Record</span>
      </div>
      <div class="alert ${p.verification_status === "verified_demo" ? "alert-info" : "alert-warn"}" style="margin-bottom:14px;">
        ${esc(p.verification_note)}
      </div>
      <p>${esc(p.summary)}</p>
      <div class="table-wrap" style="margin:12px 0;">
        <table>
          <tbody>
            <tr><th>Service Categories</th><td>${esc(p.service_categories.join(", "))} ${fieldTag("primary_category")}</td></tr>
            <tr><th>Operating Locations</th><td>${esc(p.operating_locations.join(", "))} ${fieldTag("operating_locations")}</td></tr>
            <tr><th>Trade Lanes</th><td>${esc(p.trade_lanes.join(", "))} ${fieldTag("trade_lanes")}</td></tr>
            <tr><th>Cargo Types</th><td>${esc(p.cargo_types.join(", "))} ${fieldTag("cargo_types")}</td></tr>
            <tr><th>Contact</th><td>${esc(p.contact_name)} · ${esc(p.contact_email)} · ${esc(p.contact_phone)}</td></tr>
            <tr><th>Last Updated</th><td>${formatDate(p.updated_at)}</td></tr>
          </tbody>
        </table>
      </div>
      ${state.user.role === "exporter"
        ? `<div class="row-actions" style="justify-content:flex-end;">
             <button type="button" class="btn btn-primary" id="modal-req-quote-btn">Request Service / Quote</button>
           </div>`
        : ""}
    `;
    $("#modal-req-quote-btn")?.addEventListener("click", () => {
      closeModal();
      openCreateRequestModal({
        provider_org_id: p.organization_id,
        provider_name: p.display_name,
        primary_category: p.primary_category,
      });
    });
  } catch (err) {
    $("#modal-body").innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

async function openEditMyProviderProfileModal() {
  openModal("Manage My Provider Profile", `<p class="muted">Loading your profile…</p>`);
  try {
    const dir = await api("/api/providers");
    const mine = dir.providers.find((p) => p.organization_id === state.user.organization_id);
    if (!mine) {
      $("#modal-body").innerHTML = `<div class="alert alert-error">Provider profile not found.</div>`;
      return;
    }
    $("#modal-body").innerHTML = `
      <div class="alert alert-info" style="margin-bottom:12px;">
        Changes update your self-declared profile details. Registry verification status cannot be self-modified.
      </div>
      <form id="edit-provider-form" class="stack-form">
        <div class="field">
          <label for="ep-status">Profile Availability Status</label>
          <select id="ep-status">
            <option value="Active" ${mine.profile_status === "Active" ? "selected" : ""}>Active</option>
            <option value="Limited Capacity" ${mine.profile_status === "Limited Capacity" ? "selected" : ""}>Limited Capacity</option>
          </select>
        </div>
        <div class="field">
          <label for="ep-summary">Capability Summary</label>
          <textarea id="ep-summary" required>${esc(mine.summary)}</textarea>
        </div>
        <div class="form-grid">
          <div class="field">
            <label for="ep-cname">Contact Name</label>
            <input id="ep-cname" type="text" value="${esc(mine.contact_name)}" required />
          </div>
          <div class="field">
            <label for="ep-cphone">Contact Phone</label>
            <input id="ep-cphone" type="text" value="${esc(mine.contact_phone)}" required />
          </div>
        </div>
        <div class="field">
          <label for="ep-locs">Operating Locations (comma-separated)</label>
          <input id="ep-locs" type="text" value="${esc(mine.operating_locations.join(", "))}" required />
        </div>
        <div class="field">
          <label for="ep-lanes">Trade Lanes (comma-separated)</label>
          <input id="ep-lanes" type="text" value="${esc(mine.trade_lanes.join(", "))}" required />
        </div>
        <div class="field">
          <label for="ep-cargo">Cargo Types (comma-separated)</label>
          <input id="ep-cargo" type="text" value="${esc(mine.cargo_types.join(", "))}" required />
        </div>
        <div id="ep-error" class="alert alert-error" hidden></div>
        <div class="row-actions" style="justify-content:flex-end;">
          <button type="button" class="btn btn-outline" id="ep-cancel">Cancel</button>
          <button type="submit" class="btn btn-primary">Save Profile</button>
        </div>
      </form>
    `;
    $("#ep-cancel").addEventListener("click", closeModal);
    $("#edit-provider-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = $("#ep-error");
      errEl.hidden = true;
      const splitList = (val) => val.split(",").map((s) => s.trim()).filter(Boolean);
      try {
        await api("/api/providers/me", {
          method: "PATCH",
          body: JSON.stringify({
            profile_status: $("#ep-status").value,
            summary: $("#ep-summary").value.trim(),
            contact_name: $("#ep-cname").value.trim(),
            contact_phone: $("#ep-cphone").value.trim(),
            operating_locations: splitList($("#ep-locs").value),
            trade_lanes: splitList($("#ep-lanes").value),
            cargo_types: splitList($("#ep-cargo").value),
          }),
        });
        closeModal();
        showToast("Provider profile updated.");
        if (state.currentView === "directory") renderDirectory();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.hidden = false;
      }
    });
  } catch (err) {
    $("#modal-body").innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

/* View: Shipments List */
async function renderShipmentsList() {
  const root = $("#view-shipments");
  const isExporter = state.user.role === "exporter";
  const f = state.shipmentFilters;

  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>Export Shipments &amp; Workspaces</h1>
        <p class="muted">${isExporter
          ? "Manage shipment workspaces, invite logistics partners, assign activities, and track manual milestones."
          : "Showing only shipments where your organization is an authorized participant."}</p>
      </div>
      ${isExporter
        ? `<button type="button" class="btn btn-primary" id="shp-create-btn">+ New Export Shipment</button>`
        : ""}
    </div>

    <div class="card" style="margin-bottom:16px;">
      <div class="filter-bar">
        <div class="field">
          <label for="shp-search">Search Shipments</label>
          <input id="shp-search" type="search" placeholder="Reference, title, buyer, lane…" value="${esc(f.q)}" />
        </div>
        <div class="field">
          <label for="shp-status-filter">Status</label>
          <select id="shp-status-filter">
            <option value="">All statuses</option>
            ${state.constants.shipment_statuses.map((st) => `<option value="${esc(st)}" ${f.status === st ? "selected" : ""}>${esc(st)}</option>`).join("")}
          </select>
        </div>
      </div>
    </div>

    <div id="shipments-table-wrap"><div class="card">Loading shipments…</div></div>
  `;

  $("#shp-create-btn", root)?.addEventListener("click", openCreateShipmentModal);
  const reload = () => {
    state.shipmentFilters.q = $("#shp-search").value.trim();
    state.shipmentFilters.status = $("#shp-status-filter").value;
    fetchAndRenderShipments();
  };
  $("#shp-search", root).addEventListener("input", reload);
  $("#shp-status-filter", root).addEventListener("change", reload);

  await fetchAndRenderShipments();
}

async function fetchAndRenderShipments() {
  const wrap = $("#shipments-table-wrap");
  const params = new URLSearchParams();
  if (state.shipmentFilters.q) params.set("q", state.shipmentFilters.q);
  if (state.shipmentFilters.status) params.set("status", state.shipmentFilters.status);

  try {
    const res = await api(`/api/shipments?${params.toString()}`);
    state.shipments = res.shipments;
    if (!res.shipments.length) {
      wrap.innerHTML = `<div class="empty-state">No accessible shipments found. ${state.user.role === "exporter" ? "Create a shipment to begin coordinating partners." : "Shipments appear here once an exporter accepts your quote or adds you as a participant."}</div>`;
      return;
    }

    wrap.innerHTML = `
      <div class="card table-wrap">
        <table>
          <thead>
            <tr>
              <th>Reference &amp; Cargo</th>
              <th>Lane &amp; Incoterm</th>
              <th>Dispatch Date</th>
              <th>Progress</th>
              <th>Status</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            ${res.shipments
              .map(
                (s) => `
              <tr>
                <td>
                  <div class="strong-text">${esc(s.reference_code)}</div>
                  <div>${esc(s.title)}</div>
                  <div class="muted small">Buyer: ${esc(s.buyer_name)}</div>
                </td>
                <td>
                  <div>${esc(s.origin_location)} → ${esc(s.destination_location)}</div>
                  <div class="muted small">${esc(s.trade_lane)} · ${esc(s.incoterm)} · ${esc(s.weight_kg)} kg</div>
                </td>
                <td>${esc(s.target_dispatch_date)}</td>
                <td class="small">
                  <div>${s.completed_milestones}/${s.total_milestones} milestones</div>
                  <div class="muted">${s.participant_count} participants · ${s.pending_activities} open tasks · ${s.document_count} docs</div>
                </td>
                <td>${statusBadge(s.status)}</td>
                <td><button type="button" class="btn btn-primary btn-sm open-shp-btn" data-id="${s.id}">Open Workspace</button></td>
              </tr>
            `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `;
    $$(".open-shp-btn", wrap).forEach((btn) => {
      btn.addEventListener("click", () => navigate("shipment-detail", Number(btn.dataset.id)));
    });
  } catch (err) {
    wrap.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

function openCreateShipmentModal() {
  const defaultDate = new Date(Date.now() + 7 * 86400000).toISOString().slice(0, 10);
  openModal(
    "Create Export Shipment",
    `
    <form id="create-shipment-form" class="stack-form">
      <div class="form-grid">
        <div class="field">
          <label for="cs-title">Shipment Title *</label>
          <input id="cs-title" type="text" placeholder="e.g. Organic Cotton Towels — Lot B" required />
        </div>
        <div class="field">
          <label for="cs-buyer">Buyer Name *</label>
          <input id="cs-buyer" type="text" placeholder="e.g. Baltic Home GmbH" required />
        </div>
      </div>
      <div class="form-grid">
        <div class="field">
          <label for="cs-origin">Origin Port / City *</label>
          <input id="cs-origin" type="text" value="Mumbai / Nhava Sheva" required />
        </div>
        <div class="field">
          <label for="cs-dest">Destination *</label>
          <input id="cs-dest" type="text" placeholder="e.g. Hamburg, Germany" required />
        </div>
      </div>
      <div class="form-grid">
        <div class="field">
          <label for="cs-lane">Trade Lane *</label>
          <input id="cs-lane" type="text" value="India -> EU" required />
        </div>
        <div class="field">
          <label for="cs-cargo">Cargo Type *</label>
          <input id="cs-cargo" type="text" value="Textiles & Apparel" required />
        </div>
      </div>
      <div class="form-grid">
        <div class="field">
          <label for="cs-incoterm">Incoterm *</label>
          <input id="cs-incoterm" type="text" value="FOB Nhava Sheva" required />
        </div>
        <div class="field">
          <label for="cs-weight">Weight (kg) *</label>
          <input id="cs-weight" type="number" min="1" step="0.1" value="3200" required />
        </div>
        <div class="field">
          <label for="cs-date">Target Dispatch Date *</label>
          <input id="cs-date" type="date" value="${defaultDate}" required />
        </div>
      </div>
      <div class="field">
        <label for="cs-notes">Coordination Notes</label>
        <textarea id="cs-notes" placeholder="Packaging, container, or clearance requirements…"></textarea>
      </div>
      <div id="cs-error" class="alert alert-error" hidden></div>
      <div class="row-actions" style="justify-content:flex-end;">
        <button type="button" class="btn btn-outline" id="cs-cancel">Cancel</button>
        <button type="submit" class="btn btn-primary">Create Shipment</button>
      </div>
    </form>
  `
  );
  $("#cs-cancel").addEventListener("click", closeModal);
  $("#create-shipment-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("#cs-error");
    errEl.hidden = true;
    try {
      const res = await api("/api/shipments", {
        method: "POST",
        body: JSON.stringify({
          title: $("#cs-title").value.trim(),
          buyer_name: $("#cs-buyer").value.trim(),
          origin_location: $("#cs-origin").value.trim(),
          destination_location: $("#cs-dest").value.trim(),
          trade_lane: $("#cs-lane").value.trim(),
          cargo_type: $("#cs-cargo").value.trim(),
          incoterm: $("#cs-incoterm").value.trim(),
          weight_kg: Number($("#cs-weight").value),
          target_dispatch_date: $("#cs-date").value,
          notes: $("#cs-notes").value.trim(),
        }),
      });
      closeModal();
      showToast(`Created shipment ${res.shipment.reference_code}`);
      navigate("shipment-detail", res.shipment.id);
    } catch (err) {
      errEl.textContent = err.message;
      errEl.hidden = false;
    }
  });
}

/* View: Shipment Detail Workspace */
async function renderShipmentDetail(shipmentId) {
  const root = $("#view-shipment-detail");
  if (!shipmentId) {
    navigate("shipments");
    return;
  }
  root.innerHTML = `<div class="card">Loading shipment workspace…</div>`;
  try {
    const data = await api(`/api/shipments/${shipmentId}`);
    const s = data.shipment;
    const isExporter = state.user.role === "exporter" && state.user.organization_id === s.exporter_org_id;

    root.innerHTML = `
      <div class="workspace-hero">
        <div class="page-header" style="margin-bottom:0;">
          <div>
            <button type="button" class="btn btn-outline btn-sm" id="sd-back-btn" style="margin-bottom:10px;">← Back to Shipments</button>
            <div class="row-actions">
              <span class="ref-code">${esc(s.reference_code)}</span>
              <h1 style="margin:0;">${esc(s.title)}</h1>
              ${statusBadge(s.status)}
            </div>
            <p class="muted small" style="margin-top:6px;">
              Exporter: <strong>${esc(s.exporter_org_name)}</strong> · Buyer: <strong>${esc(s.buyer_name)}</strong> ·
              ${esc(s.origin_location)} → ${esc(s.destination_location)} (${esc(s.trade_lane)}) ·
              ${esc(s.cargo_type)} · ${esc(s.incoterm)} · ${esc(s.weight_kg)} kg
            </p>
            ${s.notes ? `<p class="small" style="margin:6px 0 0;">${esc(s.notes)}</p>` : ""}
          </div>
          ${isExporter
            ? `<div class="row-actions">
                 <button type="button" class="btn btn-teal" id="sd-match-btn">Find Matching Partners</button>
                 <button type="button" class="btn btn-primary" id="sd-req-btn">+ Request Service / Quote</button>
               </div>`
            : ""}
        </div>

        <div class="milestone-stepper" aria-label="Shipment milestone progress">
          ${data.milestones
            .map(
              (m, idx) => `
            <div class="stepper-item ${m.status === "Completed" ? "is-completed" : m.status === "Exception" ? "is-exception" : ""}">
              <span class="stepper-dot">${idx + 1}. ${m.status === "Completed" ? "Done" : m.status === "Exception" ? "Alert" : "Pending"}</span>
              <span class="strong-text">${esc(m.stage_name)}</span>
            </div>
          `
            )
            .join("")}
        </div>
      </div>

      <div class="tablist" role="tablist" aria-label="Shipment workspace sections">
        <button type="button" role="tab" class="tab-btn" data-tab="activities" aria-selected="${state.shipmentTab === "activities"}">
          Activities &amp; Participants (${data.activities.length})
        </button>
        <button type="button" role="tab" class="tab-btn" data-tab="milestones" aria-selected="${state.shipmentTab === "milestones"}">
          Milestones (${s.completed_milestones}/${s.total_milestones})
        </button>
        <button type="button" role="tab" class="tab-btn" data-tab="documents" aria-selected="${state.shipmentTab === "documents"}">
          Documents (${data.documents.length})
        </button>
        <button type="button" role="tab" class="tab-btn" data-tab="messages" aria-selected="${state.shipmentTab === "messages"}">
          Messages &amp; Queries (${data.messages.length})
        </button>
        <button type="button" role="tab" class="tab-btn" data-tab="requests" aria-selected="${state.shipmentTab === "requests"}">
          Service Requests (${data.service_requests.length})
        </button>
        <button type="button" role="tab" class="tab-btn" data-tab="audit" aria-selected="${state.shipmentTab === "audit"}">
          Audit History (${data.audit_events.length})
        </button>
      </div>

      <div id="sd-tab-panel"></div>
    `;

    $("#sd-back-btn", root).addEventListener("click", () => navigate("shipments"));
    $("#sd-match-btn", root)?.addEventListener("click", () => openExplainableMatchModal(s));
    $("#sd-req-btn", root)?.addEventListener("click", () => openCreateRequestModal({ shipment_id: s.id }));

    $$(".tab-btn", root).forEach((btn) => {
      btn.addEventListener("click", () => {
        state.shipmentTab = btn.dataset.tab;
        $$(".tab-btn", root).forEach((b) => b.setAttribute("aria-selected", String(b === btn)));
        renderShipmentTabPanel(data, isExporter);
      });
    });

    renderShipmentTabPanel(data, isExporter);
  } catch (err) {
    root.innerHTML = `
      <div class="card">
        <div class="alert alert-error">${esc(err.message)}</div>
        <button type="button" class="btn btn-outline" style="margin-top:12px;" id="sd-err-back">Back to Shipments</button>
      </div>
    `;
    $("#sd-err-back")?.addEventListener("click", () => navigate("shipments"));
  }
}

function renderShipmentTabPanel(data, isExporter) {
  const panel = $("#sd-tab-panel");
  const s = data.shipment;
  const tab = state.shipmentTab;

  if (tab === "activities") {
    panel.innerHTML = `
      <div class="two-col">
        <div class="card">
          <div class="row-actions" style="justify-content:space-between; margin-bottom:10px;">
            <h2>Assigned Activities</h2>
            ${isExporter ? `<button type="button" class="btn btn-primary btn-sm" id="act-assign-btn">+ Assign Activity</button>` : ""}
          </div>
          ${data.activities.length
            ? `<div class="timeline-list">
                ${data.activities
                  .map((a) => {
                    const canAct = state.user.organization_id === a.assigned_org_id || isExporter;
                    return `
                    <div class="timeline-item ${a.status === "Completed" ? "completed" : ["Declined", "Clarification Needed"].includes(a.status) ? "exception" : ""}">
                      <div class="row-actions" style="justify-content:space-between;">
                        <strong>${esc(a.title)}</strong>
                        ${statusBadge(a.status)}
                      </div>
                      <div class="small muted" style="margin:4px 0;">
                        Owner: <strong>${esc(a.assigned_org_name)}</strong> (${esc(a.service_category)}) · Due: ${esc(a.due_date)}
                      </div>
                      ${a.notes ? `<p class="small">${esc(a.notes)}</p>` : ""}
                      ${canAct
                        ? `<div class="row-actions" style="margin-top:8px;">
                             ${a.status === "Pending" ? `<button type="button" class="btn btn-outline btn-sm act-status-btn" data-id="${a.id}" data-status="Acknowledged">Acknowledge</button>` : ""}
                             ${["Pending", "Acknowledged", "Clarification Needed"].includes(a.status) ? `<button type="button" class="btn btn-teal btn-sm act-status-btn" data-id="${a.id}" data-status="In Progress">Start Work</button>` : ""}
                             ${a.status !== "Completed" && a.status !== "Declined" ? `<button type="button" class="btn btn-primary btn-sm act-status-btn" data-id="${a.id}" data-status="Completed">Mark Completed</button>` : ""}
                             ${a.status !== "Completed" && a.status !== "Declined" ? `<button type="button" class="btn btn-outline btn-sm act-note-btn" data-id="${a.id}" data-status="Clarification Needed">Ask Clarification</button>` : ""}
                             ${isExporter && a.status !== "Completed" && a.status !== "Declined" ? `<button type="button" class="btn btn-ghost btn-sm act-remind-btn" data-id="${a.id}">Send Reminder</button>` : ""}
                             ${state.user.organization_id === a.assigned_org_id && a.status === "Pending" ? `<button type="button" class="btn btn-danger-outline btn-sm act-note-btn" data-id="${a.id}" data-status="Declined">Decline</button>` : ""}
                           </div>`
                        : ""}
                    </div>
                  `;
                  })
                  .join("")}
               </div>`
            : `<div class="empty-state">No activities assigned yet. ${isExporter ? "Invite a partner or accept a quote, then assign tasks here." : ""}</div>`}
        </div>

        <div class="card">
          <div class="row-actions" style="justify-content:space-between; margin-bottom:10px;">
            <h2>Authorized Participants</h2>
            ${isExporter ? `<button type="button" class="btn btn-outline btn-sm" id="part-invite-btn">+ Add Participant</button>` : ""}
          </div>
          <p class="muted small">Only listed organizations can view this shipment, post updates, or download its documents.</p>
          <div class="timeline-list">
            ${data.participants
              .map(
                (p) => `
              <div class="timeline-item">
                <div class="row-actions" style="justify-content:space-between;">
                  <strong>${esc(p.organization_name)}</strong>
                  <span class="badge badge-neutral">${esc(p.participant_role)}</span>
                </div>
                <div class="row-actions" style="margin-top:6px;">
                  ${p.org_type === "provider" && p.verification_status ? verificationBadge(p.verification_status) : `<span class="badge badge-info">Shipment Owner</span>`}
                  <span class="muted small">Added ${formatDate(p.added_at)}</span>
                </div>
              </div>
            `
              )
              .join("")}
          </div>
        </div>
      </div>
    `;

    $("#act-assign-btn", panel)?.addEventListener("click", () => openAssignActivityModal(s, data.participants));
    $("#part-invite-btn", panel)?.addEventListener("click", () => openAddParticipantModal(s, data.participants));

    $$(".act-status-btn", panel).forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/activities/${btn.dataset.id}/status`, {
            method: "POST",
            body: JSON.stringify({ status: btn.dataset.status }),
          });
          showToast(`Activity updated to ${btn.dataset.status}`);
          renderShipmentDetail(s.id);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    $$(".act-note-btn", panel).forEach((btn) => {
      btn.addEventListener("click", () => openActivityNoteModal(Number(btn.dataset.id), btn.dataset.status, s.id));
    });
    $$(".act-remind-btn", panel).forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/activities/${btn.dataset.id}/remind`, { method: "POST", body: "{}" });
          showToast("In-app task reminder sent to partner.");
          renderShipmentDetail(s.id);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });
  } else if (tab === "milestones") {
    panel.innerHTML = `
      <div class="card">
        <div class="row-actions" style="justify-content:space-between; margin-bottom:10px;">
          <div>
            <h2>Shipment Milestones</h2>
            <p class="muted small">Milestones reflect manual participant updates or controlled CSV imports — live carrier GPS/AIS tracking is not connected.</p>
          </div>
        </div>
        <div class="timeline-list">
          ${data.milestones
            .map(
              (m) => `
            <div class="timeline-item ${m.status === "Completed" ? "completed" : m.status === "Exception" ? "exception" : ""}">
              <div class="row-actions" style="justify-content:space-between;">
                <div class="row-actions">
                  <strong>${esc(m.stage_name)}</strong>
                  ${statusBadge(m.status)}
                  <span class="badge badge-neutral">${m.source_type === "csv_import" ? "Controlled CSV Import" : "Manual Update"}</span>
                </div>
                <button type="button" class="btn btn-outline btn-sm mile-update-btn" data-id="${m.id}" data-stage="${esc(m.stage_name)}" data-status="${esc(m.status)}" data-notes="${esc(m.notes)}">Update Milestone</button>
              </div>
              <div class="small muted" style="margin-top:5px;">
                ${m.updated_by_org_name ? `Updated by <strong>${esc(m.updated_by_name)}</strong> (${esc(m.updated_by_org_name)}) · ${formatDate(m.updated_at)}` : "Not yet updated"}
              </div>
              ${m.notes ? `<div class="small" style="margin-top:4px;">${esc(m.notes)}</div>` : ""}
            </div>
          `
            )
            .join("")}
        </div>
      </div>
    `;
    $$(".mile-update-btn", panel).forEach((btn) => {
      btn.addEventListener("click", () =>
        openMilestoneUpdateModal(s.id, Number(btn.dataset.id), btn.dataset.stage, btn.dataset.status, btn.dataset.notes)
      );
    });
  } else if (tab === "documents") {
    const allowedExts = state.constants.allowed_upload_extensions.join(",");
    panel.innerHTML = `
      <div class="two-col">
        <div class="card">
          <h2>Upload Shipment Document</h2>
          <p class="muted small">
            Files are stored privately on the server and accessible only to authorized participants of <strong>${esc(s.reference_code)}</strong>. Allowed: ${esc(state.constants.allowed_upload_extensions.join(", "))} (max ${formatBytes(state.constants.max_upload_bytes)}).
          </p>
          <form id="doc-upload-form" class="stack-form">
            <div class="field">
              <label for="doc-type">Document Type *</label>
              <select id="doc-type" required>
                ${state.constants.document_types.map((dt) => `<option value="${esc(dt)}">${esc(dt)}</option>`).join("")}
              </select>
            </div>
            <div class="field">
              <label for="doc-file">Select File *</label>
              <input id="doc-file" type="file" accept="${esc(allowedExts)}" required />
            </div>
            <div class="field">
              <label for="doc-notes">Notes (optional)</label>
              <input id="doc-notes" type="text" placeholder="e.g. Final signed copy for customs filing" />
            </div>
            <div id="doc-upload-error" class="alert alert-error" hidden></div>
            <button type="submit" class="btn btn-primary" id="doc-upload-btn">Upload Document</button>
          </form>
        </div>

        <div class="card">
          <h2>Shared Shipment Documents</h2>
          ${data.documents.length
            ? `<div class="timeline-list">
                ${data.documents
                  .map(
                    (d) => `
                  <div class="timeline-item">
                    <div class="row-actions" style="justify-content:space-between;">
                      <div>
                        <div class="strong-text">${esc(d.original_filename)}</div>
                        <div class="small muted">${esc(d.doc_type)} · ${formatBytes(d.size_bytes)}</div>
                      </div>
                      <a class="btn btn-outline btn-sm" href="/api/documents/${d.id}/download">Download</a>
                    </div>
                    <div class="small muted" style="margin-top:5px;">
                      Uploaded by ${esc(d.uploaded_by_name)} (${esc(d.uploaded_by_org_name)}) · ${formatDate(d.created_at)}
                    </div>
                    ${d.notes ? `<div class="small" style="margin-top:4px;">${esc(d.notes)}</div>` : ""}
                  </div>
                `
                  )
                  .join("")}
               </div>`
            : `<div class="empty-state">No documents shared on this shipment yet.</div>`}
        </div>
      </div>
    `;

    $("#doc-upload-form", panel).addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = $("#doc-upload-error", panel);
      const btn = $("#doc-upload-btn", panel);
      errEl.hidden = true;
      const file = $("#doc-file", panel).files[0];
      if (!file) {
        errEl.textContent = "Please choose a file to upload.";
        errEl.hidden = false;
        return;
      }
      if (file.size > state.constants.max_upload_bytes) {
        errEl.textContent = `File is too large (${formatBytes(file.size)}). Max allowed is ${formatBytes(state.constants.max_upload_bytes)}.`;
        errEl.hidden = false;
        return;
      }
      btn.disabled = true;
      btn.textContent = "Uploading…";
      try {
        const b64 = await readFileAsBase64(file);
        await api(`/api/shipments/${s.id}/documents`, {
          method: "POST",
          body: JSON.stringify({
            doc_type: $("#doc-type", panel).value,
            filename: file.name,
            mime_type: file.type || "application/octet-stream",
            content_base64: b64,
            notes: $("#doc-notes", panel).value.trim(),
          }),
        });
        showToast(`Uploaded ${file.name}`);
        refreshNotificationsBadge();
        renderShipmentDetail(s.id);
      } catch (err) {
        errEl.textContent = err.message;
        errEl.hidden = false;
        btn.disabled = false;
        btn.textContent = "Upload Document";
      }
    });
  } else if (tab === "messages") {
    panel.innerHTML = `
      <div class="card">
        <div class="row-actions" style="justify-content:space-between; margin-bottom:10px;">
          <div>
            <h2>Shipment Communication &amp; Queries</h2>
            <p class="muted small">Messages trigger in-app notifications for other shipment participants (email/SMS delivery not connected).</p>
          </div>
        </div>
        <div class="message-list">
          ${data.messages.length
            ? data.messages
                .map(
                  (m) => `
                <div class="message-bubble ${esc(m.message_kind)}">
                  <div class="row-actions" style="justify-content:space-between; margin-bottom:4px;">
                    <div>
                      <strong>${esc(m.sender_name)}</strong>
                      <span class="muted small">(${esc(m.sender_org_name)})</span>
                      ${m.message_kind !== "message" ? `<span class="badge ${m.message_kind === "exception" ? "badge-danger" : "badge-unverified"}">${esc(m.message_kind.toUpperCase())}</span>` : ""}
                    </div>
                    <span class="muted small">${formatDate(m.created_at)}</span>
                  </div>
                  <div>${esc(m.body)}</div>
                </div>
              `
                )
                .join("")
            : `<div class="empty-state">No messages yet. Start a shipment-scoped conversation or raise a query below.</div>`}
        </div>

        <form id="msg-post-form" class="stack-form">
          <div class="form-grid">
            <div class="field">
              <label for="msg-kind">Message Type</label>
              <select id="msg-kind">
                <option value="message">Standard Update / Message</option>
                <option value="query">Clarification Query</option>
                <option value="exception">Exception Alert</option>
              </select>
            </div>
          </div>
          <div class="field">
            <label for="msg-body">Message *</label>
            <textarea id="msg-body" placeholder="Write your message, query, or exception note for shipment participants…" required></textarea>
          </div>
          <div id="msg-err" class="alert alert-error" hidden></div>
          <div><button type="submit" class="btn btn-primary">Send to Shipment Participants</button></div>
        </form>
      </div>
    `;

    $("#msg-post-form", panel).addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = $("#msg-err", panel);
      errEl.hidden = true;
      try {
        await api(`/api/shipments/${s.id}/messages`, {
          method: "POST",
          body: JSON.stringify({
            message_kind: $("#msg-kind", panel).value,
            body: $("#msg-body", panel).value.trim(),
          }),
        });
        showToast("Message posted to shipment thread.");
        renderShipmentDetail(s.id);
      } catch (err) {
        errEl.textContent = err.message;
        errEl.hidden = false;
      }
    });
  } else if (tab === "requests") {
    panel.innerHTML = `
      <div class="card">
        <div class="row-actions" style="justify-content:space-between; margin-bottom:12px;">
          <h2>Shipment Service Requests</h2>
          ${isExporter ? `<button type="button" class="btn btn-primary btn-sm" id="sr-tab-new">+ Request Service / Quote</button>` : ""}
        </div>
        ${renderRequestsCardsHtml(data.service_requests)}
      </div>
    `;
    $("#sr-tab-new", panel)?.addEventListener("click", () => openCreateRequestModal({ shipment_id: s.id }));
    wireRequestActionButtons(panel, () => renderShipmentDetail(s.id));
  } else if (tab === "audit") {
    panel.innerHTML = `
      <div class="card">
        <h2>Audit History</h2>
        <p class="muted small">Chronological record of assignments, request responses, documents, and milestone updates.</p>
        <div class="timeline-list">
          ${data.audit_events
            .map(
              (a) => `
            <div class="timeline-item">
              <div class="row-actions" style="justify-content:space-between;">
                <strong>${esc(a.actor_name)} · ${esc(a.actor_org_name)}</strong>
                <span class="muted small">${formatDate(a.created_at)}</span>
              </div>
              <div class="small" style="margin-top:4px;">${esc(a.summary)}</div>
            </div>
          `
            )
            .join("")}
        </div>
      </div>
    `;
  }
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("Failed to read selected file."));
    reader.readAsDataURL(file);
  });
}

/* Explainable Deterministic Partner Match Modal */
async function openExplainableMatchModal(shipment = null) {
  const titleSuffix = shipment ? ` — ${shipment.reference_code}` : " by Requirements";
  openModal(
    `Explainable Partner Match${titleSuffix}`,
    `
    <div class="alert alert-info" style="margin-bottom:12px;">
      <strong>Deterministic Rule-Based Matching (Not AI):</strong> Ranks directory partners by matching service category, operating location, trade lane, cargo type, and profile status.
    </div>
    <div class="form-grid" style="margin-bottom:12px;">
      <div class="field">
        <label for="match-service">Service Needed</label>
        <select id="match-service">
          <option value="">Any service</option>
          ${state.constants.request_services.map((sv) => `<option value="${esc(sv)}">${esc(sv)}</option>`).join("")}
        </select>
      </div>
      ${!shipment
        ? `<div class="field">
             <label for="match-location">Origin / Hub Location</label>
             <input id="match-location" type="text" value="Mumbai / Nhava Sheva" placeholder="e.g. Nhava Sheva, Chennai" />
           </div>`
        : ""}
      <div class="field">
        <label for="match-lane">Trade Lane</label>
        <input id="match-lane" type="text" value="${esc(shipment ? shipment.trade_lane : "India -> EU")}" />
      </div>
      <div class="field">
        <label for="match-cargo">Cargo Type</label>
        <input id="match-cargo" type="text" value="${esc(shipment ? shipment.cargo_type : "Textiles & Apparel")}" />
      </div>
    </div>
    <button type="button" class="btn btn-primary btn-sm" id="run-match-btn" style="margin-bottom:14px;">Run Criteria Match</button>
    <div id="match-results-area"><p class="muted">Computing criteria matches…</p></div>
  `
  );

  const runMatch = async () => {
    const area = $("#match-results-area");
    area.innerHTML = `<p class="muted">Matching against directory…</p>`;
    const params = new URLSearchParams({
      service_category: $("#match-service").value,
      trade_lane: $("#match-lane").value.trim(),
      cargo_type: $("#match-cargo").value.trim(),
    });
    if (shipment) {
      params.set("shipment_id", String(shipment.id));
    } else if ($("#match-location")?.value.trim()) {
      params.set("location", $("#match-location").value.trim());
    }
    try {
      const res = await api(`/api/providers/match?${params.toString()}`);
      area.innerHTML = res.matches
        .map(
          (m) => `
        <div class="card" style="margin-bottom:10px;">
          <div class="row-actions" style="justify-content:space-between;">
            <div>
              <strong>${esc(m.display_name)}</strong>
              <span class="badge badge-neutral">${esc(m.primary_category)}</span>
              ${verificationBadge(m.verification_status)}
            </div>
            <span class="badge badge-info">${m.match_score}% criteria match</span>
          </div>
          <div class="tag-list" style="margin-top:8px;">
            ${m.matched_reasons.map((r) => `<span class="badge badge-verified">✓ ${esc(r)}</span>`).join("")}
            ${m.unmatched_reasons.map((r) => `<span class="badge badge-unverified">• ${esc(r)}</span>`).join("")}
          </div>
          ${state.user.role === "exporter"
            ? `<div class="row-actions" style="justify-content:flex-end; margin-top:8px;">
                 <button type="button" class="btn btn-teal btn-sm match-req-btn" data-org="${m.organization_id}" data-cat="${esc($("#match-service").value || m.primary_category)}">Request Quote</button>
               </div>`
            : ""}
        </div>
      `
        )
        .join("");

      $$(".match-req-btn", area).forEach((btn) => {
        btn.addEventListener("click", () => {
          closeModal();
          openCreateRequestModal({
            ...(shipment ? { shipment_id: shipment.id } : {}),
            provider_org_id: Number(btn.dataset.org),
            service_type: state.constants.request_services.includes(btn.dataset.cat) ? btn.dataset.cat : "",
          });
        });
      });
    } catch (err) {
      area.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
    }
  };

  $("#run-match-btn").addEventListener("click", runMatch);
  await runMatch();
}

/* Modals for Shipment Coordination */
async function openAddParticipantModal(shipment, currentParticipants) {
  openModal("Add Logistics Partner to Shipment", `<p class="muted">Loading providers…</p>`);
  try {
    const res = await api("/api/providers");
    const existingIds = new Set(currentParticipants.map((p) => p.organization_id));
    const candidates = res.providers.filter((p) => !existingIds.has(p.organization_id));
    if (!candidates.length) {
      $("#modal-body").innerHTML = `<div class="empty-state">All directory providers are already participants on this shipment.</div>`;
      return;
    }
    $("#modal-body").innerHTML = `
      <form id="add-part-form" class="stack-form">
        <div class="field">
          <label for="ap-provider">Select Provider Organization *</label>
          <select id="ap-provider" required>
            ${candidates
              .map(
                (p) =>
                  `<option value="${p.organization_id}" data-cat="${esc(p.primary_category)}">${esc(p.display_name)} (${esc(p.primary_category)} — ${p.verification_status === "verified_demo" ? "Verified Demo" : "Self-Declared"})</option>`
              )
              .join("")}
          </select>
        </div>
        <div class="field">
          <label for="ap-role">Role on Shipment *</label>
          <input id="ap-role" type="text" value="${esc(candidates[0].primary_category)}" required />
        </div>
        <div id="ap-err" class="alert alert-error" hidden></div>
        <div class="row-actions" style="justify-content:flex-end;">
          <button type="button" class="btn btn-outline" id="ap-cancel">Cancel</button>
          <button type="submit" class="btn btn-primary">Grant Workspace Access</button>
        </div>
      </form>
    `;
    $("#ap-provider").addEventListener("change", (e) => {
      const opt = e.target.selectedOptions[0];
      if (opt) $("#ap-role").value = opt.dataset.cat;
    });
    $("#ap-cancel").addEventListener("click", closeModal);
    $("#add-part-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api(`/api/shipments/${shipment.id}/participants`, {
          method: "POST",
          body: JSON.stringify({
            organization_id: Number($("#ap-provider").value),
            participant_role: $("#ap-role").value.trim(),
          }),
        });
        closeModal();
        showToast("Participant added to shipment workspace.");
        renderShipmentDetail(shipment.id);
      } catch (err) {
        $("#ap-err").textContent = err.message;
        $("#ap-err").hidden = false;
      }
    });
  } catch (err) {
    $("#modal-body").innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

function openAssignActivityModal(shipment, participants) {
  const providerParts = participants.filter((p) => p.org_type === "provider");
  if (!providerParts.length) {
    openModal(
      "Assign Shipment Activity",
      `<div class="alert alert-warn">No logistics partners are participants on this shipment yet. Accept a quote or add a participant first so they can receive assigned activities.</div>`
    );
    return;
  }
  const defaultDue = new Date(Date.now() + 3 * 86400000).toISOString().slice(0, 10);
  openModal(
    `Assign Activity — ${shipment.reference_code}`,
    `
    <form id="assign-act-form" class="stack-form">
      <div class="field">
        <label for="aa-title">Activity Title *</label>
        <input id="aa-title" type="text" placeholder="e.g. Arrange Factory Container Pickup" required />
      </div>
      <div class="form-grid">
        <div class="field">
          <label for="aa-org">Assign To Participant *</label>
          <select id="aa-org" required>
            ${providerParts
              .map((p) => `<option value="${p.organization_id}">${esc(p.organization_name)} (${esc(p.participant_role)})</option>`)
              .join("")}
          </select>
        </div>
        <div class="field">
          <label for="aa-cat">Service Category *</label>
          <select id="aa-cat" required>
            ${state.constants.request_services.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <label for="aa-due">Due Date *</label>
          <input id="aa-due" type="date" value="${defaultDue}" required />
        </div>
      </div>
      <div class="field">
        <label for="aa-notes">Instructions</label>
        <textarea id="aa-notes" placeholder="Dock timings, gate pass, or documentation checklist…"></textarea>
      </div>
      <div id="aa-err" class="alert alert-error" hidden></div>
      <div class="row-actions" style="justify-content:flex-end;">
        <button type="button" class="btn btn-outline" id="aa-cancel">Cancel</button>
        <button type="submit" class="btn btn-primary">Assign Activity</button>
      </div>
    </form>
  `
  );
  $("#aa-cancel").addEventListener("click", closeModal);
  $("#assign-act-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api(`/api/shipments/${shipment.id}/activities`, {
        method: "POST",
        body: JSON.stringify({
          title: $("#aa-title").value.trim(),
          assigned_org_id: Number($("#aa-org").value),
          service_category: $("#aa-cat").value,
          due_date: $("#aa-due").value,
          notes: $("#aa-notes").value.trim(),
        }),
      });
      closeModal();
      showToast("Activity assigned.");
      renderShipmentDetail(shipment.id);
    } catch (err) {
      $("#aa-err").textContent = err.message;
      $("#aa-err").hidden = false;
    }
  });
}

function openActivityNoteModal(activityId, targetStatus, shipmentId) {
  openModal(
    `Update Activity -> ${targetStatus}`,
    `
    <form id="act-note-form" class="stack-form">
      <div class="field">
        <label for="an-notes">Reason / Clarification Details *</label>
        <textarea id="an-notes" required placeholder="Explain what is needed or why this activity is declined…"></textarea>
      </div>
      <div id="an-err" class="alert alert-error" hidden></div>
      <div class="row-actions" style="justify-content:flex-end;">
        <button type="button" class="btn btn-outline" id="an-cancel">Cancel</button>
        <button type="submit" class="btn btn-primary">Submit Update</button>
      </div>
    </form>
  `
  );
  $("#an-cancel").addEventListener("click", closeModal);
  $("#act-note-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api(`/api/activities/${activityId}/status`, {
        method: "POST",
        body: JSON.stringify({ status: targetStatus, notes: $("#an-notes").value.trim() }),
      });
      closeModal();
      showToast(`Activity updated to ${targetStatus}`);
      renderShipmentDetail(shipmentId);
    } catch (err) {
      $("#an-err").textContent = err.message;
      $("#an-err").hidden = false;
    }
  });
}

function openMilestoneUpdateModal(shipmentId, milestoneId, stageName, currentStatus, currentNotes) {
  openModal(
    `Manual Milestone Update — ${stageName}`,
    `
    <div class="alert alert-info" style="margin-bottom:12px;">
      This update will be recorded as a <strong>[Manual Update]</strong> with your name, organization, and timestamp.
    </div>
    <form id="mile-form" class="stack-form">
      <div class="field">
        <label for="mu-status">Milestone Status *</label>
        <select id="mu-status" required>
          <option value="Pending" ${currentStatus === "Pending" ? "selected" : ""}>Pending</option>
          <option value="Completed" ${currentStatus === "Completed" ? "selected" : ""}>Completed</option>
          <option value="Exception" ${currentStatus === "Exception" ? "selected" : ""}>Exception (Triggers In-App Alert)</option>
        </select>
      </div>
      <div class="field">
        <label for="mu-notes">Update Notes</label>
        <textarea id="mu-notes" placeholder="e.g. Gate-in receipt #4412 confirmed at Nhava Sheva">${esc(currentNotes)}</textarea>
      </div>
      <div id="mu-err" class="alert alert-error" hidden></div>
      <div class="row-actions" style="justify-content:flex-end;">
        <button type="button" class="btn btn-outline" id="mu-cancel">Cancel</button>
        <button type="submit" class="btn btn-primary">Save Manual Update</button>
      </div>
    </form>
  `
  );
  $("#mu-cancel").addEventListener("click", closeModal);
  $("#mile-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api(`/api/milestones/${milestoneId}/update`, {
        method: "POST",
        body: JSON.stringify({
          status: $("#mu-status").value,
          notes: $("#mu-notes").value.trim(),
        }),
      });
      closeModal();
      showToast(`Milestone '${stageName}' updated.`);
      refreshNotificationsBadge();
      renderShipmentDetail(shipmentId);
    } catch (err) {
      $("#mu-err").textContent = err.message;
      $("#mu-err").hidden = false;
    }
  });
}

/* Service Requests & Quotations */
async function openCreateRequestModal(prefill = {}) {
  openModal("Create Service / Quotation Request", `<p class="muted">Loading shipments &amp; providers…</p>`);
  try {
    const [shpRes, provRes] = await Promise.all([api("/api/shipments"), api("/api/providers")]);
    if (!shpRes.shipments.length) {
      $("#modal-body").innerHTML = `<div class="alert alert-warn">Create an export shipment first before requesting a logistics service.</div>`;
      return;
    }

    const mapCatToReqService = {
      "Freight Forwarder": "Freight Forwarding",
      "Shipping Line": "Freight Forwarding",
      "Customs Broker": "Customs Clearance",
      "Transporter": "Transportation",
      "Warehouse": "Warehousing",
    };
    const defaultService = prefill.service_type || mapCatToReqService[prefill.primary_category] || "Freight Forwarding";
    const defaultDate = new Date(Date.now() + 4 * 86400000).toISOString().slice(0, 10);

    $("#modal-body").innerHTML = `
      <form id="create-req-form" class="stack-form">
        <div class="form-grid">
          <div class="field">
            <label for="cr-shipment">Shipment *</label>
            <select id="cr-shipment" required>
              ${shpRes.shipments
                .map(
                  (s) =>
                    `<option value="${s.id}" ${prefill.shipment_id === s.id ? "selected" : ""}>${esc(s.reference_code)} — ${esc(s.title)}</option>`
                )
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="cr-provider">Logistics Partner *</label>
            <select id="cr-provider" required>
              ${provRes.providers
                .map(
                  (p) =>
                    `<option value="${p.organization_id}" ${prefill.provider_org_id === p.organization_id ? "selected" : ""}>${esc(p.display_name)} (${esc(p.primary_category)})</option>`
                )
                .join("")}
            </select>
          </div>
        </div>
        <div class="form-grid">
          <div class="field">
            <label for="cr-service">Service Type *</label>
            <select id="cr-service" required>
              ${state.constants.request_services
                .map((sv) => `<option value="${esc(sv)}" ${defaultService === sv ? "selected" : ""}>${esc(sv)}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="cr-date">Required By Date *</label>
            <input id="cr-date" type="date" value="${defaultDate}" required />
          </div>
        </div>
        <div id="cr-dynamic-fields" class="form-grid"></div>
        <div class="field">
          <label for="cr-notes">Additional Service Notes</label>
          <textarea id="cr-notes" placeholder="Special handling, stuffing window, or customs checklist details…"></textarea>
        </div>
        <div id="cr-err" class="alert alert-error" hidden></div>
        <div class="row-actions" style="justify-content:flex-end;">
          <button type="button" class="btn btn-outline" id="cr-cancel">Cancel</button>
          <button type="submit" class="btn btn-primary">Send Service Request</button>
        </div>
      </form>
    `;

    const renderServiceSpecificFields = () => {
      const sv = $("#cr-service").value;
      const box = $("#cr-dynamic-fields");
      if (sv === "Freight Forwarding") {
        box.innerHTML = `
          <div class="field"><label for="cr-f1">Container / Mode</label><input id="cr-f1" type="text" value="20ft FCL Sea Freight" /></div>
          <div class="field"><label for="cr-f2">Stuffing Type</label><input id="cr-f2" type="text" value="Factory / CFS Stuffing" /></div>
        `;
      } else if (sv === "Customs Clearance") {
        box.innerHTML = `
          <div class="field"><label for="cr-f1">Port / ICD</label><input id="cr-f1" type="text" value="Nhava Sheva (INNSA1)" /></div>
          <div class="field"><label for="cr-f2">Filing Scope</label><input id="cr-f2" type="text" value="Export Shipping Bill + LEO" /></div>
        `;
      } else if (sv === "Transportation") {
        box.innerHTML = `
          <div class="field"><label for="cr-f1">Pickup Location</label><input id="cr-f1" type="text" value="Bhiwandi Industrial Hub" /></div>
          <div class="field"><label for="cr-f2">Truck Type</label><input id="cr-f2" type="text" value="Closed Container Truck" /></div>
        `;
      } else {
        box.innerHTML = `
          <div class="field"><label for="cr-f1">Storage Duration</label><input id="cr-f1" type="text" value="7 days pre-stuffing" /></div>
          <div class="field"><label for="cr-f2">Handling Needed</label><input id="cr-f2" type="text" value="Palletization & shrink wrap" /></div>
        `;
      }
    };

    renderServiceSpecificFields();
    $("#cr-service").addEventListener("change", renderServiceSpecificFields);
    $("#cr-cancel").addEventListener("click", closeModal);
    $("#create-req-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = $("#cr-err");
      errEl.hidden = true;
      try {
        await api("/api/requests", {
          method: "POST",
          body: JSON.stringify({
            shipment_id: Number($("#cr-shipment").value),
            provider_org_id: Number($("#cr-provider").value),
            service_type: $("#cr-service").value,
            required_by_date: $("#cr-date").value,
            requirements: {
              detail_1: $("#cr-f1")?.value.trim() || "",
              detail_2: $("#cr-f2")?.value.trim() || "",
              notes: $("#cr-notes").value.trim(),
            },
          }),
        });
        closeModal();
        showToast("Service request sent to logistics partner.");
        if (state.currentView === "shipment-detail") renderShipmentDetail(state.currentShipmentId);
        else if (state.currentView === "requests") renderRequestsView();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.hidden = false;
      }
    });
  } catch (err) {
    $("#modal-body").innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

async function renderRequestsView() {
  const root = $("#view-requests");
  const isExporter = state.user.role === "exporter";
  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>Service Requests &amp; Quotations</h1>
        <p class="muted">${isExporter
          ? "Track outgoing freight, customs, transport, and warehousing requests and accept or clarify provider quotes."
          : "Review incoming exporter service requests addressed to your organization and submit quotes or ask clarifications."}</p>
      </div>
      ${isExporter ? `<button type="button" class="btn btn-primary" id="rq-new-btn">+ New Service Request</button>` : ""}
    </div>
    <div id="rq-list-container"><div class="card">Loading service requests…</div></div>
  `;

  $("#rq-new-btn", root)?.addEventListener("click", () => openCreateRequestModal());
  try {
    const res = await api("/api/requests");
    const box = $("#rq-list-container", root);
    box.innerHTML = renderRequestsCardsHtml(res.requests);
    wireRequestActionButtons(box, renderRequestsView);
  } catch (err) {
    $("#rq-list-container", root).innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

function renderRequestsCardsHtml(requests) {
  if (!requests.length) {
    return `<div class="empty-state">No service requests found for your organization.</div>`;
  }
  return `
    <div class="timeline-list">
      ${requests
        .map((r) => {
          const isProvider = state.user.role === "provider" && state.user.organization_id === r.provider_org_id;
          const isExporter = state.user.role === "exporter" && state.user.organization_id === r.requester_org_id;
          const reqDetails = Object.entries(r.requirements || {})
            .filter(([, v]) => Boolean(v))
            .map(([k, v]) => `<span class="tag">${esc(k.replace(/_/g, " "))}: ${esc(v)}</span>`)
            .join("");

          return `
          <article class="card">
            <div class="row-actions" style="justify-content:space-between; margin-bottom:8px;">
              <div>
                <strong>${esc(r.service_type)}</strong> ·
                <span>${esc(r.shipment_reference)} (${esc(r.shipment_title)})</span>
              </div>
              ${statusBadge(r.status)}
            </div>
            <div class="small muted" style="margin-bottom:8px;">
              Requester: <strong>${esc(r.requester_org_name)}</strong> → Provider: <strong>${esc(r.provider_org_name)}</strong> ·
              Lane: ${esc(r.trade_lane)} · Required by: ${esc(r.required_by_date)}
            </div>
            <div class="tag-list">${reqDetails}</div>

            ${r.quoted_amount
              ? `<div class="alert alert-info" style="margin:10px 0;">
                   <strong>Submitted Quote:</strong> ${esc(r.quoted_currency)} ${esc(r.quoted_amount)} ·
                   Est. Transit: ${esc(r.estimated_transit_days)} days
                   ${r.provider_notes ? `<div class="small" style="margin-top:4px;">${esc(r.provider_notes)}</div>` : ""}
                 </div>`
              : r.provider_notes
                ? `<div class="alert alert-warn" style="margin:10px 0;"><strong>Provider Note:</strong> ${esc(r.provider_notes)}</div>`
                : ""}

            <details style="margin:8px 0;">
              <summary class="small strong-text" style="cursor:pointer;">Request History (${r.events.length} event(s))</summary>
              <div class="timeline-list" style="margin-top:8px;">
                ${r.events
                  .map(
                    (ev) => `
                  <div class="timeline-item">
                    <div class="row-actions" style="justify-content:space-between;">
                      <span class="strong-text small">${esc(ev.event_type)} — ${esc(ev.actor_org_name)}</span>
                      <span class="muted small">${formatDate(ev.created_at)}</span>
                    </div>
                    <div class="small">${esc(ev.message)}</div>
                  </div>
                `
                  )
                  .join("")}
              </div>
            </details>

            <div class="row-actions" style="margin-top:10px;">
              ${r.status === "Accepted" ? `<button type="button" class="btn btn-outline btn-sm req-open-shp" data-id="${r.shipment_id}">Open Shipment Workspace</button>` : ""}
              ${isProvider && ["Requested", "Clarification Needed", "Quoted"].includes(r.status)
                ? `<button type="button" class="btn btn-primary btn-sm req-quote-btn" data-id="${r.id}">Submit Quote</button>
                   <button type="button" class="btn btn-outline btn-sm req-clarify-btn" data-id="${r.id}">Ask Clarification</button>
                   <button type="button" class="btn btn-danger-outline btn-sm req-decline-btn" data-id="${r.id}">Decline</button>`
                : ""}
              ${isExporter && r.status === "Quoted"
                ? `<button type="button" class="btn btn-primary btn-sm req-accept-btn" data-id="${r.id}">Accept Quote &amp; Grant Access</button>
                   <button type="button" class="btn btn-danger-outline btn-sm req-decline-btn" data-id="${r.id}">Decline Quote</button>`
                : ""}
              ${isExporter && r.status === "Clarification Needed"
                ? `<button type="button" class="btn btn-teal btn-sm req-reply-btn" data-id="${r.id}">Reply to Clarification</button>`
                : ""}
              ${isExporter && ["Requested", "Clarification Needed"].includes(r.status)
                ? `<button type="button" class="btn btn-danger-outline btn-sm req-withdraw-btn" data-id="${r.id}">Withdraw Request</button>`
                : ""}
            </div>
          </article>
        `;
        })
        .join("")}
    </div>
  `;
}

function wireRequestActionButtons(container, onDone) {
  $$(".req-open-shp", container).forEach((btn) => {
    btn.addEventListener("click", () => navigate("shipment-detail", Number(btn.dataset.id)));
  });

  $$(".req-quote-btn", container).forEach((btn) => {
    btn.addEventListener("click", () => {
      const reqId = Number(btn.dataset.id);
      openModal(
        "Submit Quotation",
        `
        <form id="quote-submit-form" class="stack-form">
          <div class="form-grid">
            <div class="field">
              <label for="qs-amount">Quoted Amount *</label>
              <input id="qs-amount" type="number" min="1" step="0.01" placeholder="e.g. 420" required />
            </div>
            <div class="field">
              <label for="qs-curr">Currency *</label>
              <select id="qs-curr">
                <option value="USD">USD</option>
                <option value="INR">INR</option>
                <option value="EUR">EUR</option>
              </select>
            </div>
            <div class="field">
              <label for="qs-days">Est. Transit / Turnaround (Days) *</label>
              <input id="qs-days" type="number" min="1" step="1" value="2" required />
            </div>
          </div>
          <div class="field">
            <label for="qs-notes">Inclusions, Validity &amp; Notes</label>
            <textarea id="qs-notes" placeholder="Specify port charges, exclusions, or schedule assumptions…"></textarea>
          </div>
          <div id="qs-err" class="alert alert-error" hidden></div>
          <div class="row-actions" style="justify-content:flex-end;">
            <button type="button" class="btn btn-outline" id="qs-cancel">Cancel</button>
            <button type="submit" class="btn btn-primary">Send Quotation</button>
          </div>
        </form>
      `
      );
      $("#qs-cancel").addEventListener("click", closeModal);
      $("#quote-submit-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api(`/api/requests/${reqId}/respond`, {
            method: "POST",
            body: JSON.stringify({
              action: "submit_quote",
              quoted_amount: $("#qs-amount").value,
              quoted_currency: $("#qs-curr").value,
              estimated_transit_days: Number($("#qs-days").value),
              notes: $("#qs-notes").value.trim(),
            }),
          });
          closeModal();
          showToast("Quotation submitted.");
          refreshNotificationsBadge();
          onDone();
        } catch (err) {
          $("#qs-err").textContent = err.message;
          $("#qs-err").hidden = false;
        }
      });
    });
  });

  $$(".req-clarify-btn, .req-reply-btn, .req-decline-btn, .req-withdraw-btn", container).forEach((btn) => {
    btn.addEventListener("click", () => {
      const reqId = Number(btn.dataset.id);
      const action = btn.classList.contains("req-clarify-btn")
        ? "request_clarification"
        : btn.classList.contains("req-reply-btn")
          ? "reply_clarification"
          : btn.classList.contains("req-withdraw-btn")
            ? "withdraw"
            : "decline";
      const label =
        action === "request_clarification"
          ? "Ask Clarification"
          : action === "reply_clarification"
            ? "Reply to Clarification"
            : action === "withdraw"
              ? "Withdraw Request"
              : "Decline Request";
      openModal(
        label,
        `
        <form id="req-msg-form" class="stack-form">
          <div class="field">
            <label for="rm-notes">Message *</label>
            <textarea id="rm-notes" required placeholder="Enter your note or clarification…"></textarea>
          </div>
          <div id="rm-err" class="alert alert-error" hidden></div>
          <div class="row-actions" style="justify-content:flex-end;">
            <button type="button" class="btn btn-outline" id="rm-cancel">Cancel</button>
            <button type="submit" class="btn btn-primary">${label}</button>
          </div>
        </form>
      `
      );
      $("#rm-cancel").addEventListener("click", closeModal);
      $("#req-msg-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api(`/api/requests/${reqId}/respond`, {
            method: "POST",
            body: JSON.stringify({ action, notes: $("#rm-notes").value.trim() }),
          });
          closeModal();
          showToast("Response recorded.");
          refreshNotificationsBadge();
          onDone();
        } catch (err) {
          $("#rm-err").textContent = err.message;
          $("#rm-err").hidden = false;
        }
      });
    });
  });

  $$(".req-accept-btn", container).forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/requests/${btn.dataset.id}/respond`, {
          method: "POST",
          body: JSON.stringify({ action: "accept" }),
        });
        showToast("Quote accepted! Provider now has shipment workspace access.");
        refreshNotificationsBadge();
        onDone();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

/* View: Connectivity & Controlled CSV Import */
async function renderConnectivityView() {
  const root = $("#view-connectivity");
  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>Connectivity &amp; Controlled File Imports</h1>
        <p class="muted">Honest integration status for external partner systems, paired with a controlled CSV import workflow when partner APIs are unavailable.</p>
      </div>
      <a class="btn btn-outline" href="/api/imports/template">Download CSV Template</a>
    </div>

    <div class="card" style="margin-bottom:18px;">
      <h2>External Partner API &amp; ERP Integration Status</h2>
      <div class="table-wrap" style="margin-top:10px;">
        <table>
          <thead>
            <tr><th>Connector</th><th>Scope</th><th>Connection State</th><th>Fallback Workflow</th></tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Carrier &amp; Container Tracking API</strong></td>
              <td>Automated ocean vessel milestones</td>
              <td><span class="badge badge-unverified">Not Connected (No API Credentials)</span></td>
              <td>Manual milestone updates or controlled CSV import</td>
            </tr>
            <tr>
              <td><strong>Customs / ICEGATE / Partner ERP Sync</strong></td>
              <td>Shipping Bill &amp; clearance status</td>
              <td><span class="badge badge-unverified">Not Connected (No Partner Endpoint)</span></td>
              <td>Broker manual update + private document upload</td>
            </tr>
            <tr>
              <td><strong>In-App Notifications</strong></td>
              <td>Task, query &amp; exception alerts</td>
              <td><span class="badge badge-verified">Active (In-App Only)</span></td>
              <td>Email / SMS webhooks require SMTP or SMS provider config</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="two-col">
      <div class="card">
        <h2>Controlled Milestone CSV Import</h2>
        <p class="muted small">
          Partners or exporters without ERP APIs can import milestone updates in bulk. Every row is validated against shipment permissions and allowed stage names before saving.
        </p>
        <form id="csv-import-form" class="stack-form">
          <div class="field">
            <label for="csv-file">Load CSV File (optional)</label>
            <input id="csv-file" type="file" accept=".csv,text/csv" />
          </div>
          <div class="field">
            <label for="csv-text">CSV Content (<code>shipment_reference,stage_name,status,notes</code>)</label>
            <textarea id="csv-text" rows="6">shipment_reference,stage_name,status,notes
EXP-2026-104,Factory Pickup,Completed,Container loaded at Bhiwandi (Controlled CSV Import)
EXP-2026-105,Factory Pickup,Completed,Should be rejected if current user lacks access to EXP-2026-105</textarea>
          </div>
          <div id="csv-err" class="alert alert-error" hidden></div>
          <div class="row-actions">
            <button type="submit" class="btn btn-primary" id="csv-run-btn">Validate &amp; Apply Import</button>
          </div>
        </form>
        <div id="csv-result-box" style="margin-top:14px;"></div>
      </div>

      <div class="card">
        <h2>Recent Controlled Import Jobs</h2>
        <div id="csv-history-box"><p class="muted">Loading import history…</p></div>
      </div>
    </div>
  `;

  $("#csv-file", root).addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const text = await file.text();
    $("#csv-text", root).value = text;
  });

  $("#csv-import-form", root).addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("#csv-err", root);
    const resBox = $("#csv-result-box", root);
    errEl.hidden = true;
    const fileInput = $("#csv-file", root);
    const filename = fileInput.files[0]?.name || "manual_batch.csv";
    try {
      const res = await api("/api/imports/milestones", {
        method: "POST",
        body: JSON.stringify({
          filename,
          csv_text: $("#csv-text", root).value,
        }),
      });
      resBox.innerHTML = `
        <div class="alert ${res.rejected_rows > 0 ? "alert-warn" : "alert-success"}">
          <strong>Import complete:</strong> ${res.applied_rows} applied, ${res.rejected_rows} rejected out of ${res.total_rows} row(s).
        </div>
        <div class="table-wrap" style="margin-top:10px;">
          <table>
            <thead><tr><th>Line</th><th>Shipment</th><th>Stage</th><th>Outcome</th><th>Details</th></tr></thead>
            <tbody>
              ${res.results
                .map(
                  (r) => `
                <tr>
                  <td>${r.line}</td>
                  <td>${esc(r.shipment_reference)}</td>
                  <td>${esc(r.stage_name)}</td>
                  <td>${r.outcome === "applied" ? `<span class="badge badge-verified">Applied</span>` : `<span class="badge badge-danger">Rejected</span>`}</td>
                  <td class="small">${esc(r.reason)}</td>
                </tr>
              `
                )
                .join("")}
            </tbody>
          </table>
        </div>
      `;
      loadImportHistory();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.hidden = false;
    }
  });

  loadImportHistory();
}

async function loadImportHistory() {
  const box = $("#csv-history-box");
  if (!box) return;
  try {
    const res = await api("/api/imports/history");
    if (!res.jobs.length) {
      box.innerHTML = `<div class="empty-state">No CSV import batches run by your organization yet.</div>`;
      return;
    }
    box.innerHTML = `
      <div class="timeline-list">
        ${res.jobs
          .map(
            (j) => `
          <div class="timeline-item">
            <div class="row-actions" style="justify-content:space-between;">
              <strong>${esc(j.filename)}</strong>
              <span class="muted small">${formatDate(j.created_at)}</span>
            </div>
            <div class="small muted" style="margin-top:4px;">
              By ${esc(j.actor_name)} · Applied: <strong>${j.applied_rows}</strong> · Rejected: <strong>${j.rejected_rows}</strong> (of ${j.total_rows})
            </div>
          </div>
        `
          )
          .join("")}
      </div>
    `;
  } catch (err) {
    box.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

/* Global Event Wiring */
document.addEventListener("DOMContentLoaded", () => {
  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await performLogin($("#login-email").value.trim(), $("#login-password").value);
  });

  $("#quick-role-select").addEventListener("change", async (e) => {
    const email = e.target.value;
    if (!email || (state.user && state.user.email === email)) return;
    await performLogin(email, "demo1234");
  });

  $("#logout-btn").addEventListener("click", logout);

  $$("[data-nav]").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.preventDefault();
      navigate(el.dataset.nav);
    });
  });

  $("#mobile-nav-toggle").addEventListener("click", () => {
    const sidebar = $("#sidebar-nav");
    const open = sidebar.classList.toggle("open");
    $("#mobile-nav-toggle").setAttribute("aria-expanded", String(open));
  });

  $("#notif-toggle-btn").addEventListener("click", () => {
    if ($("#notif-drawer").hidden) openNotifDrawer();
    else closeNotifDrawer();
  });
  $("#notif-close-btn").addEventListener("click", closeNotifDrawer);
  $("#mark-all-read-btn").addEventListener("click", async () => {
    await api("/api/notifications/read", { method: "POST", body: "{}" });
    loadNotifications();
  });

  $("#modal-close-btn").addEventListener("click", closeModal);
  $("#modal-backdrop").addEventListener("click", (e) => {
    if (e.target === $("#modal-backdrop")) closeModal();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("#modal-backdrop").hidden) closeModal();
      else if (!$("#notif-drawer").hidden) closeNotifDrawer();
    }
  });

  bootstrap();
});
