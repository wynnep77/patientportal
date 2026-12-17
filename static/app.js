/* Emerald PMS — single-page frontend */
"use strict";

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
const el = (id) => document.getElementById(id);

const state = {
  user: null,
  deid: false,
  route: "dashboard",
  patientsPage: 1,
  patientsQuery: "",
  patientsSex: "",
  drawer: { pid: null, tab: "overview", patient: null },
  chat: { messages: [], busy: false },
  quarantinePending: 0,
};

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

class ApiError extends Error {
  constructor(detail, status) {
    super(typeof detail === "string" ? detail : (detail && detail.message) || "Request failed");
    this.detail = detail;
    this.status = status;
  }
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function fmtDate(iso) {
  if (!iso) return "—";
  if (/^\d{4}$/.test(String(iso))) return `b. ${iso} (approx)`;
  const [y, m, d] = String(iso).split("T")[0].split("-");
  if (!y || !m || !d) return esc(iso);
  return `${MONTHS[+m - 1]} ${+d}, ${y}`;
}

function fmtDt(iso) {
  if (!iso) return "—";
  const [d, t] = String(iso).split("T");
  const [y, m, dd] = (d || "").split("-");
  if (!y || !m || !dd) return esc(iso);
  return `${MONTHS[+m - 1]} ${+dd}, ${y}${t ? " " + t.slice(0, 5) : ""}`;
}

function toast(msg, type) {
  const box = el("toasts");
  const t = document.createElement("div");
  t.className = "toast" + (type ? " " + type : "");
  t.textContent = msg;
  box.appendChild(t);
  setTimeout(() => t.remove(), type === "error" ? 6000 : 3500);
}

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers);
  if (opts.body !== undefined && !(opts.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    if (typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, Object.assign({ credentials: "same-origin", headers }, opts));
  let data = null;
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("json")) { try { data = await res.json(); } catch (e) { /* noop */ } }
  if (res.status === 401 && !path.includes("api/login")) {
    showLogin();
    throw new ApiError("Session expired — please sign in again", 401);
  }
  if (!res.ok) throw new ApiError((data && data.detail) || res.statusText, res.status);
  return data;
}

function can(roles) {
  return state.user && roles.includes(state.user.role);
}

/* ---------------- auth & shell ---------------- */

function showLogin() {
  el("app-view").classList.add("hidden");
  el("login-view").classList.remove("hidden");
  el("chat-fab").classList.add("hidden");
  closeDrawer();
}

function showApp() {
  el("login-view").classList.add("hidden");
  el("app-view").classList.remove("hidden");
  el("chat-fab").classList.remove("hidden");
  const u = state.user;
  $("#user-card").innerHTML =
    `<strong>${esc(u.full_name)}</strong><span class="role">${esc(u.role)}</span>`;
  $$("[data-admin]").forEach((a) => {
    a.classList.toggle("hidden", u.role !== "admin");
  });
  el("deid-banner").classList.toggle("hidden", !state.deid);
  el("brand-sub").textContent = state.deid ? "De-identified mode" : "Patient Management";
  refreshQuarantineBadge();
  refreshRequestsBadge();
  switchView(state.route);
}

async function boot() {
  if (!location.pathname.endsWith("/")) {
    history.replaceState(null, "", location.pathname + "/" + location.search);
  }
  try {
    state.user = await api("api/me");
    state.deid = !!state.user.deidentified_mode;
    showApp();
  } catch (e) {
    showLogin();
  }
}

el("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  const errBox = el("login-error");
  errBox.classList.add("hidden");
  try {
    state.user = await api("api/login", {
      method: "POST",
      body: { username: form.username.value.trim(), password: form.password.value },
    });
    state.deid = !!state.user.deidentified_mode;
    form.password.value = "";
    showApp();
  } catch (e) {
    errBox.textContent = e.message;
    errBox.classList.remove("hidden");
  }
});

$$(".demo-users button").forEach((b) =>
  b.addEventListener("click", () => {
    el("login-form").username.value = b.dataset.user;
    el("login-form").password.value = b.dataset.pass;
    el("login-form").requestSubmit();
  })
);

el("logout-btn").addEventListener("click", async () => {
  try { await api("api/logout", { method: "POST" }); } catch (e) { /* noop */ }
  state.user = null;
  showLogin();
});

$$("#nav a").forEach((a) =>
  a.addEventListener("click", (ev) => {
    ev.preventDefault();
    switchView(a.dataset.route);
  })
);

function switchView(route) {
  state.route = route;
  $$("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.route === route));
  const views = {
    dashboard: renderDashboard, patients: renderPatients, appointments: renderAppointments,
    requests: renderRequests, billing: renderBilling, imports: renderImports,
    quarantine: renderQuarantine, audit: renderAudit, users: renderUsers,
    settings: renderSettings,
  };
  (views[route] || renderDashboard)();
}

async function refreshQuarantineBadge() {
  try {
    const q = await api("api/quarantine?status=pending&limit=1");
    state.quarantinePending = q.counts.pending || 0;
    const badge = el("quarantine-badge");
    badge.textContent = state.quarantinePending;
    badge.classList.toggle("hidden", state.quarantinePending === 0 || !can(["admin"]));
  } catch (e) { /* noop */ }
}

/* ---------------- dashboard ---------------- */

async function renderDashboard() {
  const view = el("view");
  view.innerHTML = '<div class="loading">Loading dashboard…</div>';
  const today = new Date().toISOString().slice(0, 10);
  const [k, appts, quar] = await Promise.all([
    api("api/kpis"),
    api(`api/appointments?from=${today}&limit=8`),
    can(["admin"]) ? api("api/quarantine?status=pending&limit=5") : Promise.resolve(null),
  ]);
  const cards = [
    { label: "Total patients", value: k.total_patients, sub: "registered, not deleted" },
    { label: "Active (90 days)", value: k.active_90d, sub: "encounter or appointment activity" },
    { label: "Readmissions (90d)", value: k.readmissions_90d, sub: `${k.readmissions_total} all-time · inpatient ≤30d`, cls: k.readmissions_90d > 0 ? "alert" : "" },
    { label: "No-show rate", value: k.no_show_rate_pct + "%", sub: `${k.no_show_count} no-shows of ${k.appointment_total} appointments`, cls: k.no_show_rate_pct > 10 ? "alert" : "ok" },
    { label: "Missing-field rate", value: k.missing_field_rate_pct + "%", sub: "DOB · sex · phone · email · address" },
    { label: "Inpatients now", value: k.inpatients_now, sub: "current inpatient/ED occupancy" },
    { label: "Appointments (7d)", value: k.upcoming_7d, sub: "scheduled & checked-in ahead" },
    { label: "Patient requests", value: k.pending_requests, sub: "portal requests awaiting review", cls: k.pending_requests > 0 ? "alert" : "" },
    { label: "Abnormal labs", value: k.abnormal_labs, sub: "flagged results on file", cls: k.abnormal_labs > 0 ? "alert" : "" },
  ];
  view.innerHTML = `
    <div class="page-head">
      <div><h2>Dashboard</h2><div class="sub">Live KPIs computed from the loaded dataset · updated ${fmtDt(k.computed_at)}</div></div>
      <div>
        <button class="btn" id="dash-export">Export patients CSV</button>
        <a class="btn primary" href="api/export/patients.json" download>Export JSON</a>
      </div>
    </div>
    <div class="kpi-grid">
      ${cards.map((c) => `
        <div class="kpi ${c.cls || ""}">
          <div class="value">${esc(c.value)}</div>
          <div class="label">${esc(c.label)}</div>
          <div class="sub">${esc(c.sub || "")}</div>
        </div>`).join("")}
    </div>
    <div class="two-col">
      <div class="card">
        <div class="card-head">Upcoming appointments <button class="btn small ghost" onclick="switchView('appointments')">View all</button></div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>When</th><th>Patient</th><th>Provider</th><th>Status</th></tr></thead>
          <tbody>
            ${appts.items.length ? appts.items.map((a) => `
              <tr class="clickable" onclick="openDrawer(${a.patient_id})">
                <td>${fmtDt(a.scheduled_at)}</td>
                <td>${esc(a.patient_name || "")}</td>
                <td>${esc(a.provider || "—")}</td>
                <td>${statusPill(a.status)}</td>
              </tr>`).join("") : '<tr><td colspan="4" class="muted">Nothing scheduled</td></tr>'}
          </tbody>
        </table></div>
      </div>
      <div class="card">
        <div class="card-head">Data quality ${quar ? `<button class="btn small ghost" onclick="switchView('quarantine')">Review queue</button>` : ""}</div>
        <div class="card-body">
          ${quar ? `
            <p><strong>${quar.counts.pending}</strong> row(s) awaiting review in quarantine.</p>
            ${quar.items.length ? quar.items.slice(0, 5).map((qi) => `
              <div class="list-item">
                <div class="row1"><strong>${esc(qi.entity)}</strong><span class="muted small">#${qi.id} · ${esc(qi.source || "")}</span></div>
                <div class="row2">${qi.issues.map((i) => `<span class="issue-chip ${i.severity === "warning" ? "warning" : ""}">${esc(i.code)}</span>`).join("")}</div>
              </div>`).join("") : '<p class="muted">Queue is empty.</p>'}
          ` : `<p class="muted">ED visits (365d): <strong>${k.ed_visits_365d}</strong> · Active medications: <strong>${k.active_medications}</strong></p>`}
        </div>
      </div>
    </div>`;
  $("#dash-export").addEventListener("click", () => { window.location.href = "api/export/patients.csv"; });
}

function statusPill(status) {
  const map = {
    scheduled: "blue", checked_in: "amber", completed: "green", cancelled: "gray", no_show: "red",
    finished: "green", in_progress: "amber", active: "green", stopped: "gray", preliminary: "amber",
    final: "green", amended: "blue",
    pending: "amber", accepted: "blue", fulfilled: "green", rejected: "red",
    paid: "green", unpaid: "amber", partial: "blue", overdue: "red",
  };
  return `<span class="pill ${map[status] || "gray"}">${esc(String(status || "").replace(/_/g, " "))}</span>`;
}

/* ---------------- patients ---------------- */

async function renderPatients() {
  const view = el("view");
  view.innerHTML = `
    <div class="page-head">
      <div><h2>Patients</h2><div class="sub">Search, filter and open the patient record</div></div>
      ${can(["admin", "reception"]) ? '<button class="btn primary" id="new-patient">New patient</button>' : ""}
    </div>
    <div class="toolbar">
      <input type="search" id="p-q" placeholder="Search name, MRN, phone, email…" value="${esc(state.patientsQuery)}">
      <select id="p-sex">
        <option value="">All sexes</option>
        <option value="male">Male</option><option value="female">Female</option>
        <option value="other">Other</option><option value="unknown">Unknown</option>
      </select>
      <select id="p-sort">
        <option value="name">Sort: name</option><option value="dob">Sort: age</option><option value="created">Sort: added</option>
      </select>
      <div class="spacer"></div>
      <span class="muted small" id="p-count"></span>
    </div>
    <div class="card"><div class="table-wrap" id="p-table"><div class="loading">Loading…</div></div>
      <div class="pagination" id="p-pager"></div>
    </div>`;
  $("#p-sex").value = state.patientsSex;
  let deb;
  $("#p-q").addEventListener("input", (e) => {
    clearTimeout(deb);
    deb = setTimeout(() => { state.patientsQuery = e.target.value; state.patientsPage = 1; loadPatients(); }, 250);
  });
  $("#p-sex").addEventListener("change", (e) => { state.patientsSex = e.target.value; state.patientsPage = 1; loadPatients(); });
  $("#p-sort").addEventListener("change", () => { state.patientsPage = 1; loadPatients(); });
  if ($("#new-patient")) $("#new-patient").addEventListener("click", () => openPatientForm(null));
  loadPatients();
}

async function loadPatients() {
  const sort = $("#p-sort") ? $("#p-sort").value : "name";
  const params = new URLSearchParams({
    q: state.patientsQuery, sex: state.patientsSex, sort,
    page: state.patientsPage, size: 25,
  });
  let d;
  try { d = await api("api/patients?" + params); } catch (e) { toast(e.message, "error"); return; }
  const box = el("p-table");
  if (!d.items.length) {
    box.innerHTML = '<div class="loading">No patients match.</div>';
    el("p-pager").innerHTML = "";
    el("p-count").textContent = "";
    return;
  }
  box.innerHTML = `<table class="data">
    <thead><tr><th>MRN</th><th>Name</th><th>Age / sex</th><th>Phone</th><th>Last activity</th><th>Next appt</th><th></th></tr></thead>
    <tbody>
      ${d.items.map((p) => `
        <tr class="clickable" onclick="openDrawer(${p.id})">
          <td class="muted">${esc(p.mrn || "—")}</td>
          <td><strong>${esc(p.first_name || "")} ${esc(p.last_name || "")}</strong>
            ${p.synthetic ? ' <span class="pill blue">synthetic</span>' : ""}
            ${p.masked ? ' <span class="pill gray">masked</span>' : ""}</td>
          <td>${p.age != null ? p.age + "y" : "—"} · ${esc(p.sex || "—")}</td>
          <td>${esc(p.phone || "—")}</td>
          <td>${fmtDt(p.last_activity)}</td>
          <td>${p.next_appointment ? fmtDt(p.next_appointment) : "—"}</td>
          <td><button class="btn small ghost" onclick="event.stopPropagation(); openDrawer(${p.id})">Open</button></td>
        </tr>`).join("")}
    </tbody></table>`;
  const from = (d.page - 1) * d.size + 1;
  const to = Math.min(d.page * d.size, d.total);
  el("p-count").textContent = `${d.total} patients`;
  el("p-pager").innerHTML = `
    <span>${from}–${to} of ${d.total}</span>
    <button class="btn small" id="p-prev" ${d.page <= 1 ? "disabled" : ""}>Prev</button>
    <button class="btn small" id="p-next" ${to >= d.total ? "disabled" : ""}>Next</button>`;
  $("#p-prev").addEventListener("click", () => { state.patientsPage--; loadPatients(); });
  $("#p-next").addEventListener("click", () => { state.patientsPage++; loadPatients(); });
}

/* ---------------- patient drawer ---------------- */

async function openDrawer(pid, tab) {
  state.drawer.pid = pid;
  state.drawer.tab = tab || "overview";
  el("drawer-overlay").classList.remove("hidden");
  el("drawer").classList.remove("hidden");
  await loadDrawer();
}

function closeDrawer() {
  state.drawer.pid = null;
  el("drawer-overlay").classList.add("hidden");
  el("drawer").classList.add("hidden");
}
el("drawer-overlay").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { closeDrawer(); closeModal(); }
});

async function loadDrawer() {
  const pid = state.drawer.pid;
  const drawer = el("drawer");
  drawer.innerHTML = '<div class="loading">Loading…</div>';
  let p;
  try { p = await api(`api/patients/${pid}`); } catch (e) { drawer.innerHTML = `<div class="loading">${esc(e.message)}</div>`; return; }
  state.drawer.patient = p;
  const tabs = ["overview", "encounters", "diagnoses", "medications", "appointments", "labs", "documents", "history"];
  drawer.innerHTML = `
    <div class="drawer-head">
      <div class="title-row">
        <div style="flex:1">
          <h3>${esc(p.first_name || "")} ${esc(p.last_name || "")}
            ${p.synthetic ? ' <span class="pill blue">synthetic</span>' : ""}
            ${p.masked ? ' <span class="pill gray">masked</span>' : ""}</h3>
          <div class="meta">
            <span>MRN ${esc(p.mrn || "—")}</span>
            <span>${p.age != null ? p.age + "y" : "?"} · ${esc(p.sex || "—")}</span>
            <span>b. ${esc(p.dob || "?")}${p.dob_approx ? " (approx)" : ""}</span>
            ${p.blood_group ? `<span>${esc(p.blood_group)}</span>` : ""}
          </div>
        </div>
        <button class="icon-btn" onclick="closeDrawer()" aria-label="Close">&times;</button>
      </div>
      <div class="meta" style="margin-top:8px">
        ${p.phone ? `<span>${esc(p.phone)}</span>` : ""}
        ${p.email ? `<span>${esc(p.email)}</span>` : ""}
        ${p.address ? `<span>${esc(p.address)}</span>` : ""}
        ${p.primary_provider ? `<span>GP/PCP: ${esc(p.primary_provider)}</span>` : ""}
        ${p.insurance ? `<span>${esc(p.insurance)}</span>` : ""}
      </div>
      <div class="meta" style="margin-top:6px">
        ${can(["admin", "reception"]) ? `<button class="btn small" id="drawer-edit">Edit demographics</button>` : ""}
        ${can(["admin"]) ? `<button class="btn small danger" id="drawer-delete">Delete patient</button>` : ""}
      </div>
    </div>
    <div class="drawer-tabs">
      ${tabs.map((t) => `<button data-tab="${t}" class="${t === state.drawer.tab ? "active" : ""}">${t[0].toUpperCase() + t.slice(1)}${t === "labs" && p.counts.lab_results ? ` (${p.counts.lab_results})` : ""}</button>`).join("")}
    </div>
    <div class="drawer-body" id="drawer-body"><div class="loading">Loading…</div></div>`;
  $$(".drawer-tabs button", drawer).forEach((b) =>
    b.addEventListener("click", () => {
      state.drawer.tab = b.dataset.tab;
      $$(".drawer-tabs button", drawer).forEach((x) => x.classList.toggle("active", x === b));
      loadDrawerTab();
    })
  );
  if ($("#drawer-edit")) $("#drawer-edit").addEventListener("click", () => openPatientForm(p));
  if ($("#drawer-delete")) $("#drawer-delete").addEventListener("click", () => deletePatient(p));
  loadDrawerTab();
}

async function loadDrawerTab() {
  const body = el("drawer-body");
  const p = state.drawer.patient;
  const pid = p.id;
  const tab = state.drawer.tab;
  body.innerHTML = '<div class="loading">Loading…</div>';
  try {
    if (tab === "overview") {
      body.innerHTML = `
        <div class="kv">
          <div class="k">Patient id</div><div>#${pid} (external: ${esc(p.external_id || "—")})</div>
          <div class="k">Allergies</div><div>${p.allergies ? esc(p.allergies) : '<span class="muted">None recorded</span>'}</div>
          <div class="k">Insurance</div><div>${esc(p.insurance || "—")}</div>
          <div class="k">Registered</div><div>${fmtDate((p.created_at || "").slice(0, 10))}</div>
          <div class="k">Notes</div><div>${esc(p.notes || "—")}</div>
        </div>
        <div class="kpi-grid" style="margin-top:18px">
          ${Object.entries(p.counts).map(([k2, v]) => `
            <div class="kpi"><div class="value">${v}</div><div class="label">${esc(k2.replace(/_/g, " "))}</div></div>`).join("")}
        </div>`;
      return;
    }
    if (tab === "history") {
      const h = await api(`api/patients/${pid}/history?limit=200`);
      body.innerHTML = h.items.length ? h.items.map((a) => `
        <div class="audit-entry">
          <strong>${esc(a.action)}</strong> ${a.field ? `· <code>${esc(a.field)}</code>` : ""}
          <span class="muted">by ${esc(a.actor)} · ${fmtDt(a.at)}</span>
          ${a.old_value != null || a.new_value != null
            ? `<div class="chg">${esc(a.old_value ?? "∅")} → ${esc(a.new_value ?? "∅")}</div>` : ""}
          ${a.detail ? `<div class="chg muted">${esc(String(a.detail).slice(0, 300))}</div>` : ""}
        </div>`).join("") : '<p class="muted">No changes recorded for this patient yet.</p>';
      return;
    }
    if (tab === "documents") {
      const docs = await api(`api/patients/${pid}/documents`);
      body.innerHTML = `
        <div class="upload-zone" style="margin-bottom:14px">
          <p style="margin:0 0 8px">Attach a document (PDF, image, CSV, JSON, Office… max 20 MB)</p>
          <input type="file" id="doc-file" style="max-width:340px;margin:0 auto">
          <div style="margin-top:10px"><button class="btn primary small" id="doc-upload">Upload</button></div>
        </div>
        ${docs.items.length ? `<table class="data"><thead><tr><th>File</th><th>Size</th><th>Uploaded</th><th></th></tr></thead><tbody>
          ${docs.items.map((dfile) => `
            <tr>
              <td><a href="api/documents/${dfile.id}/download">${esc(dfile.filename)}</a></td>
              <td class="muted">${dfile.size_bytes ? Math.round(dfile.size_bytes / 1024) + " KB" : "—"}</td>
              <td class="muted">${fmtDt(dfile.created_at)} · ${esc(dfile.uploaded_by || "")}</td>
              <td>${can(["admin", "clinician"]) ? `<button class="btn small danger" onclick="deleteDoc(${dfile.id})">Remove</button>` : ""}</td>
            </tr>`).join("")}
        </tbody></table>` : '<p class="muted">No documents attached.</p>'}`;
      $("#doc-upload").addEventListener("click", async () => {
        const f = $("#doc-file").files[0];
        if (!f) return toast("Choose a file first", "error");
        const fd = new FormData();
        fd.append("file", f);
        try {
          await api(`api/patients/${pid}/documents`, { method: "POST", body: fd });
          toast("Document uploaded", "success");
          loadDrawerTab();
        } catch (e) { toast(e.message, "error"); }
      });
      return;
    }
    const entityMap = { encounters: "encounters", diagnoses: "diagnoses", medications: "medications", appointments: "appointments", labs: "lab_results" };
    const entity = entityMap[tab];
    const d = await api(`api/${entity}?patient_id=${pid}&limit=100`);
    body.innerHTML = `
      ${can(ENTITY_CONFIGS_UI[entity].write) ? `<div style="margin-bottom:12px"><button class="btn primary small" onclick="openEntityForm('${entity}', ${pid})">Add ${esc(ENTITY_CONFIGS_UI[entity].one)}</button></div>` : ""}
      ${d.items.length ? d.items.map((item) => drawerItemHtml(entity, item)).join("") : '<p class="muted">Nothing recorded.</p>'}`;
  } catch (e) {
    body.innerHTML = `<div class="loading">${esc(e.message)}</div>`;
  }
}

const ENTITY_CONFIGS_UI = {
  encounters: { one: "encounter", write: ["admin", "clinician"], label: (x) => `${x.encounter_type || "encounter"} · ${fmtDt(x.started_at)}` },
  diagnoses: { one: "diagnosis", write: ["admin", "clinician"], label: (x) => `${x.code ? x.code + " " : ""}${x.description || "diagnosis"}` },
  medications: { one: "medication", write: ["admin", "clinician"], label: (x) => `${x.name || "medication"}${x.dosage ? " " + x.dosage : ""}` },
  appointments: { one: "appointment", write: ["admin", "clinician", "reception"], label: (x) => `${fmtDt(x.scheduled_at)} · ${x.provider || "any provider"}` },
  lab_results: { one: "lab result", write: ["admin", "clinician"], label: (x) => `${x.test_name || "test"}` },
};

function drawerItemHtml(entity, x) {
  const canWrite = can(ENTITY_CONFIGS_UI[entity].write);
  let sub = "";
  if (entity === "encounters") sub = `${esc(x.provider || "")} ${x.department ? "· " + esc(x.department) : ""} ${x.reason ? "· " + esc(x.reason) : ""}`;
  if (entity === "diagnoses") sub = `${esc(x.diagnosed_on ? "dx " + fmtDate(x.diagnosed_on) : "")} ${x.recorded_by ? "· " + esc(x.recorded_by) : ""}`;
  if (entity === "medications") sub = `${esc(x.frequency || "")} ${x.started_on ? "· from " + fmtDate(x.started_on) : ""} ${x.ended_on ? "to " + fmtDate(x.ended_on) : ""} ${x.prescriber ? "· " + esc(x.prescriber) : ""}`;
  if (entity === "appointments") sub = `${esc(x.department || "")} ${x.reason ? "· " + esc(x.reason) : ""} ${x.wait_minutes != null ? "· waited " + x.wait_minutes + "min" : ""}`;
  if (entity === "lab_results") {
    const val = x.value != null ? `${x.value} ${x.unit || ""}` : (x.value_text || "");
    const range = x.ref_low != null && x.ref_high != null ? ` (ref ${x.ref_low}–${x.ref_high} ${x.unit || ""})` : "";
    sub = `${esc(val)}${esc(range)} · ${fmtDt(x.collected_at || x.resulted_at)}`;
  }
  const flag = entity === "lab_results"
    ? (x.abnormal === 1 ? '<span class="pill red">ABNORMAL</span>' : x.abnormal === 0 ? '<span class="pill green">normal</span>' : '<span class="pill gray">—</span>')
    : statusPill(x.status);
  const actions = canWrite ? `
    <div class="actions">
      <button class="btn small" onclick="openEntityForm('${entity}', ${x.patient_id}, ${x.id})">Edit</button>
      ${entity === "appointments" ? apptStatusButtons(x) : ""}
      <button class="btn small danger" onclick="deleteEntity('${entity}', ${x.id})">Delete</button>
    </div>` : (entity === "appointments" ? `<div class="actions">${apptStatusButtons(x)}</div>` : "");
  return `<div class="list-item">
    <div class="row1"><strong>${ENTITY_CONFIGS_UI[entity].label(x)}</strong>${flag}</div>
    <div class="row2">${sub}</div>
    ${x.notes ? `<div class="row2 muted">${esc(String(x.notes).slice(0, 220))}</div>` : ""}
    ${actions}
  </div>`;
}

function apptStatusButtons(a) {
  const btns = [];
  if (a.status === "scheduled") btns.push(`<button class="btn small" onclick="apptStatus(${a.id},'checked_in')">Check in</button>`);
  if (a.status === "scheduled" || a.status === "checked_in") {
    btns.push(`<button class="btn small" onclick="apptStatus(${a.id},'completed')">Complete</button>`);
    btns.push(`<button class="btn small" onclick="apptStatus(${a.id},'no_show')">No-show</button>`);
    btns.push(`<button class="btn small danger" onclick="apptStatus(${a.id},'cancelled')">Cancel</button>`);
  }
  return btns.join("");
}

async function apptStatus(id, status) {
  const ok = await openConfirm({
    title: "Change appointment",
    message: `Set appointment #${id} to "${status.replace(/_/g, " ")}"?`,
    confirmLabel: "Confirm",
  });
  if (!ok) return;
  try {
    await api(`api/appointments/${id}/status`, { method: "POST", body: { status } });
    toast("Appointment updated", "success");
    loadDrawerTab();
  } catch (e) { toast(e.message, "error"); }
}

async function deleteDoc(id) {
  const ok = await openConfirm({ title: "Remove document", message: "Remove this attachment?", confirmLabel: "Remove", danger: true });
  if (!ok) return;
  try { await api(`api/documents/${id}`, { method: "DELETE" }); toast("Removed", "success"); loadDrawerTab(); }
  catch (e) { toast(e.message, "error"); }
}

async function deletePatient(p) {
  const ok = await openConfirm({
    title: "Delete patient",
    message: `Soft-delete ${p.first_name} ${p.last_name} (MRN ${p.mrn})? Records are retained and can be restored by an admin.`,
    confirmLabel: "Delete", danger: true,
  });
  if (!ok) return;
  try {
    await api(`api/patients/${p.id}`, { method: "DELETE" });
    toast("Patient deleted", "success");
    closeDrawer();
    loadPatients();
  } catch (e) { toast(e.message, "error"); }
}

/* ---------------- patient form ---------------- */

function patientFieldSpecs() {
  return [
    { name: "mrn", label: "MRN", placeholder: "auto-generated if blank" },
    { name: "first_name", label: "First name" },
    { name: "last_name", label: "Last name" },
    { name: "dob", label: "Date of birth", type: "date" },
    { name: "sex", label: "Sex", type: "select", options: ["male", "female", "other", "unknown"] },
    { name: "phone", label: "Phone" },
    { name: "email", label: "Email", validate: "email" },
    { name: "blood_group", label: "Blood group", type: "select", options: ["O+", "O-", "A+", "A-", "B+", "B-", "AB+", "AB-", ""] },
    { name: "primary_provider", label: "GP / primary provider", full: true },
    { name: "insurance", label: "Insurance", full: true },
    { name: "address", label: "Address", type: "textarea", full: true },
    { name: "allergies", label: "Allergies", type: "textarea", full: true },
    { name: "notes", label: "Notes", type: "textarea", full: true },
  ];
}

function openPatientForm(p) {
  const isNew = !p;
  openFormModal({
    title: isNew ? "New patient" : `Edit ${p.first_name || ""} ${p.last_name || ""}`,
    sub: isNew ? "MRN is auto-generated when left blank" : `Patient #${p.id} · MRN ${p.mrn || "—"}`,
    fields: patientFieldSpecs(),
    values: p || {},
    submitLabel: isNew ? "Create patient" : "Save changes",
    onSubmit: async (values) => {
      if (isNew) return api("api/patients", { method: "POST", body: values });
      return api(`api/patients/${p.id}`, { method: "PUT", body: values });
    },
    onDone: (saved) => {
      toast(isNew ? "Patient created" : "Patient updated", "success");
      if (state.drawer.pid && (!isNew || saved.id === state.drawer.pid)) {
        if (!isNew) loadDrawer();
      }
      if (state.route === "patients") loadPatients();
    },
  });
}

/* ---------------- generic entity forms ---------------- */

const ENTITY_FORM_SPECS = {
  encounters: [
    { name: "encounter_type", label: "Type", type: "select", options: ["outpatient", "inpatient", "emergency", "telehealth", "wellness"] },
    { name: "status", label: "Status", type: "select", options: ["scheduled", "in_progress", "finished", "cancelled", "no_show"] },
    { name: "started_at", label: "Started", type: "datetime" },
    { name: "ended_at", label: "Ended", type: "datetime" },
    { name: "provider", label: "Provider" },
    { name: "department", label: "Department" },
    { name: "reason", label: "Reason / complaint", full: true },
    { name: "notes", label: "Notes", type: "textarea", full: true },
  ],
  diagnoses: [
    { name: "code", label: "ICD-10 code", placeholder: "e.g. I10" },
    { name: "description", label: "Description", required: true },
    { name: "diagnosed_on", label: "Diagnosed on", type: "date" },
    { name: "recorded_by", label: "Recorded by" },
  ],
  medications: [
    { name: "name", label: "Medication", required: true },
    { name: "dosage", label: "Dosage", placeholder: "e.g. 500 mg" },
    { name: "frequency", label: "Frequency", placeholder: "e.g. BD" },
    { name: "status", label: "Status", type: "select", options: ["active", "completed", "stopped"] },
    { name: "started_on", label: "Started", type: "date" },
    { name: "ended_on", label: "Ended", type: "date" },
    { name: "prescriber", label: "Prescriber", full: true },
  ],
  appointments: [
    { name: "patient", label: "Patient", type: "patient", required: true, full: true },
    { name: "provider", label: "Provider", placeholder: "e.g. Dr. Chen" },
    { name: "department", label: "Department / specialty" },
    { name: "scheduled_at", label: "Scheduled at", type: "datetime", required: true },
    { name: "duration_min", label: "Duration (min)", type: "number", validate: "int" },
    { name: "status", label: "Status", type: "select", options: ["scheduled", "checked_in", "completed", "cancelled", "no_show"] },
    { name: "reason", label: "Reason", full: true },
    { name: "notes", label: "Notes", type: "textarea", full: true },
  ],
  lab_results: [
    { name: "test_name", label: "Test name", required: true },
    { name: "test_code", label: "Test code" },
    { name: "value", label: "Numeric value", type: "number" },
    { name: "value_text", label: "Text result", placeholder: "e.g. positive" },
    { name: "unit", label: "Unit" },
    { name: "ref_low", label: "Reference low", type: "number" },
    { name: "ref_high", label: "Reference high", type: "number" },
    { name: "status", label: "Status", type: "select", options: ["preliminary", "final", "amended"] },
    { name: "collected_at", label: "Collected", type: "datetime" },
    { name: "resulted_at", label: "Resulted", type: "datetime" },
    { name: "note", label: "Note", type: "textarea", full: true },
  ],
};

function openEntityForm(entity, patientId, entityId) {
  const specs = ENTITY_FORM_SPECS[entity]
    .map((f) => Object.assign({}, f))
    .filter((f) => !(f.type === "patient" && patientId));
  const isNew = !entityId;
  openFormModal({
    title: `${isNew ? "New" : "Edit"} ${ENTITY_CONFIGS_UI[entity].one}`,
    sub: `Patient #${patientId}`,
    fields: specs,
    values: isNew ? { patient_id: patientId } : null,
    loadValues: isNew ? null : () => api(`${entity === "lab_results" ? "lab_results" : entity}?patient_id=${patientId}&limit=500`)
      .then((d) => d.items.find((x) => x.id === entityId)),
    fixedValues: { patient_id: patientId },
    submitLabel: isNew ? "Create" : "Save changes",
    onSubmit: async (values) => {
      delete values.patient;
      if (isNew) return api(`/${entity === "lab_results" ? "lab_results" : entity}`, { method: "POST", body: values });
      return api(`/${entity === "lab_results" ? "lab_results" : entity}/${entityId}`, { method: "PUT", body: values });
    },
    onDone: () => {
      toast(isNew ? "Created" : "Saved", "success");
      loadDrawerTab();
      if (state.route === "appointments") renderAppointments();
    },
  });
}

async function deleteEntity(entity, id) {
  const ok = await openConfirm({
    title: "Delete record",
    message: `Soft-delete this ${ENTITY_CONFIGS_UI[entity].one}? It can be restored from the database.`,
    confirmLabel: "Delete", danger: true,
  });
  if (!ok) return;
  try {
    await api(`/${entity}/${id}`, { method: "DELETE" });
    toast("Deleted", "success");
    loadDrawerTab();
  } catch (e) { toast(e.message, "error"); }
}

/* ---------------- modal system ---------------- */

let modalState = null;

function openFormModal({ title, sub, fields, values, loadValues, fixedValues, onSubmit, onDone, submitLabel }) {
  const overlay = el("modal-overlay");
  const modal = el("modal");
  modalState = { onSubmit, onDone };
  modal.innerHTML = `
    <h3>${esc(title)}</h3>
    ${sub ? `<div class="modal-sub">${esc(sub)}</div>` : ""}
    <form id="modal-form" autocomplete="off">
      <div class="form-grid">
        ${fields.map((f) => fieldHtml(f)).join("")}
      </div>
      <div id="modal-error" class="form-error hidden"></div>
      <div class="modal-actions">
        <button type="button" class="btn ghost" id="modal-cancel">Cancel</button>
        <button type="submit" class="btn primary" id="modal-submit">${esc(submitLabel || "Save")}</button>
      </div>
    </form>`;
  overlay.classList.remove("hidden");
  $("#modal-cancel").addEventListener("click", closeModal);
  $("#modal-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const errBox = $("#modal-error");
    errBox.classList.add("hidden");
    const valuesOut = {};
    let valid = true;
    $$(".field-error", modal).forEach((n) => n.remove());
    for (const f of fields) {
      const input = modal.querySelector(`[name="${f.name}"]`);
      if (!input) continue;
      let v = input.value;
      if (f.type === "patient") v = input.dataset.selectedId || "";
      if (f.required && !String(v).trim()) {
        valid = false;
        showFieldError(input, `${f.label} is required`);
        continue;
      }
      if (v && f.validate === "email" && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v)) {
        valid = false; showFieldError(input, "Invalid email address");
      }
      if (v && f.validate === "int" && !/^\d+$/.test(v)) {
        valid = false; showFieldError(input, "Must be a whole number");
      }
      if (f.type === "datetime" && v) {
        const dt = new Date(v);
        if (isNaN(dt)) { valid = false; showFieldError(input, "Invalid date/time"); }
      }
      valuesOut[f.name] = v === "" ? null : v;
    }
    if (!valid) return;
    if (fixedValues) Object.assign(valuesOut, fixedValues);
    const btn = $("#modal-submit");
    btn.disabled = true;
    btn.textContent = "Saving…";
    try {
      const saved = await onSubmit(valuesOut);
      closeModal();
      if (onDone) onDone(saved);
    } catch (e) {
      btn.disabled = false;
      btn.textContent = submitLabel || "Save";
      if (e.status === 422 && e.detail && e.detail.fields) {
        for (const [fname, msg] of Object.entries(e.detail.fields)) {
          const input = modal.querySelector(`[name="${fname}"]`);
          if (input) showFieldError(input, msg);
        }
        errBox.textContent = "Please fix the highlighted fields.";
      } else if (e.status === 409 && e.detail && e.detail.message) {
        errBox.textContent = e.detail.message;
      } else {
        errBox.textContent = e.message;
      }
      errBox.classList.remove("hidden");
    }
  });
  if (loadValues) {
    loadValues().then((v) => {
      if (!v) return;
      for (const f of fields) {
        const input = modal.querySelector(`[name="${f.name}"]`);
        if (!input) continue;
        let val = v[f.name];
        if (f.type === "datetime" && val) val = String(val).slice(0, 16);
        if (f.type === "patient") {
          input.value = v.patient_name ? `${v.patient_name} (${v.patient_mrn || ""})` : "";
          input.dataset.selectedId = v.patient_id;
          continue;
        }
        if (val != null) input.value = val;
      }
    }).catch(() => { /* noop */ });
  } else if (values) {
    for (const f of fields) {
      const input = modal.querySelector(`[name="${f.name}"]`);
      if (!input) continue;
      let val = values[f.name];
      if (f.type === "datetime" && val) val = String(val).slice(0, 16);
      if (val != null) input.value = val;
    }
  }
  const first = modal.querySelector("input, select, textarea");
  if (first) first.focus();
}

function fieldHtml(f) {
  const id = `fld-${f.name}`;
  const req = f.required ? " required" : "";
  let input;
  if (f.type === "select") {
    input = `<select name="${f.name}" id="${id}">${(f.options || []).map((o) =>
      `<option value="${esc(o)}">${esc(o ? o.replace(/_/g, " ") : "—")}</option>`).join("")}</select>`;
  } else if (f.type === "textarea") {
    input = `<textarea name="${f.name}" id="${id}" placeholder="${esc(f.placeholder || "")}"></textarea>`;
  } else if (f.type === "patient") {
    input = `<div class="patient-picker" data-field="${f.name}">
      <input type="text" name="${f.name}" id="${id}" placeholder="Type a name or MRN…" autocomplete="off">
      <div class="picker-list hidden"></div></div>`;
  } else {
    input = `<input type="${f.type === "datetime" ? "datetime-local" : f.type === "number" ? "number" : f.type === "date" ? "date" : "text"}"
      name="${f.name}" id="${id}" placeholder="${esc(f.placeholder || "")}"${req}>`;
  }
  return `<label class="${f.full ? "full" : ""}" for="${id}">${esc(f.label)}${f.required ? " *" : ""}${input}</label>`;
}

function showFieldError(input, msg) {
  const label = input.closest("label");
  if (!label) return;
  const div = document.createElement("div");
  div.className = "field-error";
  div.textContent = msg;
  label.appendChild(div);
}

function closeModal() {
  el("modal-overlay").classList.add("hidden");
  el("modal").innerHTML = "";
  modalState = null;
}
el("modal-overlay").addEventListener("click", (e) => {
  if (e.target === el("modal-overlay")) closeModal();
});

function openConfirm({ title, message, confirmLabel, danger }) {
  return new Promise((resolve) => {
    const overlay = el("modal-overlay");
    const modal = el("modal");
    modal.innerHTML = `
      <h3>${esc(title)}</h3>
      <div class="modal-sub" style="margin-bottom:8px">${esc(message)}</div>
      <div class="modal-actions">
        <button class="btn ghost" id="cf-no">Cancel</button>
        <button class="btn ${danger ? "danger" : "primary"}" id="cf-yes">${esc(confirmLabel || "Confirm")}</button>
      </div>`;
    overlay.classList.remove("hidden");
    $("#cf-no").addEventListener("click", () => { closeModal(); resolve(false); });
    $("#cf-yes").addEventListener("click", () => { closeModal(); resolve(true); });
  });
}

/* patient picker (used in appointment form) */
document.addEventListener("input", (e) => {
  const input = e.target.closest?.(".patient-picker input");
  if (!input) return;
  const wrap = input.closest(".patient-picker");
  const list = $(".picker-list", wrap);
  clearTimeout(wrap._deb);
  wrap._deb = setTimeout(async () => {
    const q = input.value.trim();
    if (q.length < 2) { list.classList.add("hidden"); return; }
    try {
      const d = await api(`api/patients?q=${encodeURIComponent(q)}&size=6`);
      if (!d.items.length) { list.innerHTML = '<div class="picker-item muted">No matches</div>'; list.classList.remove("hidden"); return; }
      list.innerHTML = d.items.map((p) =>
        `<div class="picker-item" data-id="${p.id}" data-label="${esc(p.first_name || "")} ${esc(p.last_name || "")} (${esc(p.mrn || "")})">
           <strong>${esc(p.first_name || "")} ${esc(p.last_name || "")}</strong>
           <span class="muted small"> ${esc(p.mrn || "")}${p.age != null ? " · " + p.age + "y" : ""}</span>
         </div>`).join("");
      list.classList.remove("hidden");
      $$(".picker-item", list).forEach((item) =>
        item.addEventListener("mousedown", () => {
          input.value = item.dataset.label;
          input.dataset.selectedId = item.dataset.id;
          list.classList.add("hidden");
        }));
    } catch (err) { /* noop */ }
  }, 250);
});
document.addEventListener("focusout", (e) => {
  setTimeout(() => {
    const wrap = e.target.closest?.(".patient-picker");
    if (wrap) $(".picker-list", wrap)?.classList.add("hidden");
  }, 150);
});

/* ---------------- appointments page ---------------- */

async function renderAppointments() {
  const view = el("view");
  view.innerHTML = `
    <div class="page-head">
      <div><h2>Appointments</h2><div class="sub">Scheduling with status workflow</div></div>
      <button class="btn primary" id="new-appt">New appointment</button>
    </div>
    <div class="toolbar">
      <input type="search" id="a-q" placeholder="Search patient, provider, reason…">
      <select id="a-status">
        <option value="">All statuses</option>
        <option>scheduled</option><option>checked_in</option><option>completed</option>
        <option>cancelled</option><option>no_show</option>
      </select>
      <label class="small" style="margin:0">From <input type="date" id="a-from" style="width:auto"></label>
      <label class="small" style="margin:0">To <input type="date" id="a-to" style="width:auto"></label>
      <div class="spacer"></div>
      <span class="muted small" id="a-count"></span>
    </div>
    <div class="card"><div class="table-wrap" id="a-table"><div class="loading">Loading…</div></div>
      <div class="pagination" id="a-pager"></div>
    </div>`;
  $("#new-appt").addEventListener("click", () => openAppointmentForm(null));
  let page = 0;
  const size = 50;
  async function load() {
    const params = new URLSearchParams({ limit: size, offset: page * size });
    if ($("#a-q").value.trim()) params.set("q", $("#a-q").value.trim());
    if ($("#a-status").value) params.set("status", $("#a-status").value);
    if ($("#a-from").value) params.set("from", $("#a-from").value);
    if ($("#a-to").value) params.set("to", $("#a-to").value + "T23:59");
    let d;
    try { d = await api("api/appointments?" + params); } catch (e) { toast(e.message, "error"); return; }
    const box = el("a-table");
    box.innerHTML = d.items.length ? `<table class="data">
      <thead><tr><th>When</th><th>Patient</th><th>Provider</th><th>Department</th><th>Reason</th><th>Status</th><th>Actions</th></tr></thead>
      <tbody>${d.items.map((a) => `
        <tr>
          <td>${fmtDt(a.scheduled_at)}<div class="muted small">${a.duration_min || 30} min</div></td>
          <td><a href="#" onclick="event.preventDefault(); openDrawer(${a.patient_id})">${esc(a.patient_name || "")}</a><div class="muted small">${esc(a.patient_mrn || "")}</div></td>
          <td>${esc(a.provider || "—")}</td>
          <td>${esc(a.department || "—")}</td>
          <td>${esc(String(a.reason || "").slice(0, 40))}</td>
          <td>${statusPill(a.status)}</td>
          <td style="white-space:nowrap">
            ${apptStatusButtons(a)}
            <button class="btn small" data-edit-appt="${a.id}">Edit</button>
          </td>
        </tr>`).join("")}</tbody></table>` : '<div class="loading">No appointments match.</div>';
    window._lastAppts = d.items;
    el("a-count").textContent = `${d.total} appointments`;
    el("a-pager").innerHTML = `
      <span>page ${page + 1}</span>
      <button class="btn small" id="a-prev" ${page === 0 ? "disabled" : ""}>Prev</button>
      <button class="btn small" id="a-next" ${(page + 1) * size >= d.total ? "disabled" : ""}>Next</button>`;
    $("#a-prev").addEventListener("click", () => { page--; load(); });
    $("#a-next").addEventListener("click", () => { page++; load(); });
  }
  let deb;
  ["#a-q", "#a-status", "#a-from", "#a-to"].forEach((s) =>
    $(s).addEventListener("input", () => { clearTimeout(deb); deb = setTimeout(() => { page = 0; load(); }, 300); }));
  window._apptReload = load;
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-edit-appt]");
    if (!btn) return;
    const a = (window._lastAppts || []).find((x) => x.id === +btn.dataset.editAppt);
    if (a) openAppointmentForm(a);
  });
  load();
}

function openAppointmentForm(a) {
  openEntityFormFromObject("appointments", a);
}

function openEntityFormFromObject(entity, a) {
  const isNew = !a || !a.id;
  const specs = ENTITY_FORM_SPECS[entity].map((f) => Object.assign({}, f));
  openFormModal({
    title: isNew ? "New appointment" : `Edit appointment #${a.id}`,
    sub: isNew ? "Pick a patient, then set date/time and provider" : `Patient: ${a.patient_name || "#" + a.patient_id}`,
    fields: specs,
    values: isNew ? null : a,
    fixedValues: isNew ? {} : { patient_id: a.patient_id },
    submitLabel: isNew ? "Book appointment" : "Save changes",
    onSubmit: async (values) => {
      if (isNew) {
        if (values.patient) values.patient_id = values.patient;
        delete values.patient;
        if (!values.patient_id) throw new ApiError("Choose a patient from the picker", 422);
        return api("/appointments", { method: "POST", body: values });
      }
      delete values.patient;
      return api(`/appointments/${a.id}`, { method: "PUT", body: values });
    },
    onDone: () => {
      toast(isNew ? "Appointment booked" : "Saved", "success");
      if (window._apptReload) window._apptReload();
      if (state.drawer.pid) loadDrawerTab();
    },
  });
}

/* ---------------- service requests (patient portal queue) ---------------- */

const REQUEST_TYPE_LABELS = {
  appointment: "Appointment", refill: "Refill", lab_test: "Lab test",
  document: "Document", transport: "Transport", other: "Other",
};

async function renderRequests() {
  const view = el("view");
  view.innerHTML = `
    <div class="page-head">
      <div><h2>Service requests</h2><div class="sub">Requests submitted by patients through the portal</div></div>
      <div class="toolbar" style="margin:0">
        <select id="req-status">
          <option value="">All statuses</option>
          <option value="pending">Pending</option>
          <option value="accepted">Accepted</option>
          <option value="scheduled">Scheduled</option>
          <option value="fulfilled">Fulfilled</option>
          <option value="rejected">Rejected</option>
          <option value="cancelled">Cancelled</option>
        </select>
        <select id="req-type">
          <option value="">All types</option>
          ${Object.entries(REQUEST_TYPE_LABELS).map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}
        </select>
      </div>
    </div>
    <div class="card"><div class="table-wrap" id="req-table"><div class="loading">Loading…</div></div></div>`;
  $("#req-status").addEventListener("change", loadRequests);
  $("#req-type").addEventListener("change", loadRequests);
  await loadRequests();
}

async function loadRequests() {
  const box = el("req-table");
  if (!box) return;
  const params = new URLSearchParams({ limit: 200 });
  if ($("#req-status").value) params.set("status", $("#req-status").value);
  if ($("#req-type").value) params.set("rtype", $("#req-type").value);
  let d;
  try { d = await api("api/requests?" + params); }
  catch (e) { box.innerHTML = `<div class="loading">${esc(e.message)}</div>`; return; }
  box.innerHTML = d.items.length ? `<table class="data">
    <thead><tr><th>Received</th><th>Patient</th><th>Type</th><th>Request</th><th>Preferred</th><th>Status</th><th>Actions</th></tr></thead>
    <tbody>${d.items.map((r) => `
      <tr>
        <td>${fmtDt(r.created_at)}</td>
        <td><a href="#" onclick="event.preventDefault(); openDrawer(${r.patient_id})">${esc(r.patient_name || "")}</a><div class="muted small">${esc(r.patient_mrn || "")}</div></td>
        <td>${esc(REQUEST_TYPE_LABELS[r.request_type] || r.request_type)}</td>
        <td><strong>${esc(r.title)}</strong>${r.details ? `<div class="muted small">${esc(String(r.details).slice(0, 80))}</div>` : ""}</td>
        <td>${r.preferred_date ? fmtDate(r.preferred_date) : "—"}${r.preferred_time ? `<div class="muted small">${esc(r.preferred_time)}</div>` : ""}</td>
        <td>${statusPill(r.status)}${r.staff_note ? `<div class="muted small">${esc(r.staff_note)}</div>` : ""}</td>
        <td style="white-space:nowrap">${requestActions(r)}</td>
      </tr>`).join("")}</tbody></table>` : '<div class="loading">No requests match.</div>';
  refreshRequestsBadge();
}

function requestActions(r) {
  const btns = [];
  if (r.status === "pending") {
    btns.push(`<button class="btn small primary" onclick="reviewRequest(${r.id},'accept')">Accept</button>`);
    if (r.request_type === "appointment") {
      btns.push(`<button class="btn small" onclick="openScheduleRequest(${r.id})">Schedule…</button>`);
    }
    btns.push(`<button class="btn small danger" onclick="reviewRequest(${r.id},'reject')">Reject</button>`);
  } else if (r.status === "accepted") {
    btns.push(`<button class="btn small primary" onclick="reviewRequest(${r.id},'fulfill')">Mark fulfilled</button>`);
    if (r.request_type === "appointment") {
      btns.push(`<button class="btn small" onclick="openScheduleRequest(${r.id})">Schedule…</button>`);
    }
    btns.push(`<button class="btn small danger" onclick="reviewRequest(${r.id},'reject')">Reject</button>`);
  } else if (r.status === "scheduled") {
    btns.push(`<button class="btn small primary" onclick="reviewRequest(${r.id},'fulfill')">Mark fulfilled</button>`);
  }
  return btns.join(" ") || '<span class="muted small">—</span>';
}

async function reviewRequest(id, action) {
  if (action === "reject") return openRejectRequest(id);
  try {
    await api(`api/requests/${id}/review`, { method: "POST", body: { action } });
    toast(action === "accept" ? "Request accepted" : "Marked fulfilled", "success");
    loadRequests();
  } catch (e) { toast(e.message, "error"); }
}

function openRejectRequest(id) {
  openFormModal({
    title: "Reject request",
    sub: `Request #${id}`,
    fields: [
      { name: "note", label: "Reason (optional, shown to the patient)", type: "textarea", full: true },
    ],
    submitLabel: "Reject request",
    onSubmit: async (values) => api(`api/requests/${id}/review`, { method: "POST", body: { action: "reject", note: values.note } }),
    onDone: () => { toast("Request rejected", "success"); loadRequests(); },
  });
}

function openScheduleRequest(id) {
  openFormModal({
    title: "Schedule appointment from request",
    sub: `Patient request #${id}`,
    fields: [
      { name: "scheduled_at", label: "When", type: "datetime", required: true },
      { name: "provider", label: "Provider", type: "text", placeholder: "Dr. …" },
      { name: "duration_min", label: "Duration (minutes)", type: "number", validate: "int" },
      { name: "reason", label: "Reason", type: "text", full: true },
    ],
    submitLabel: "Book appointment",
    onSubmit: async (values) => {
      if (values.duration_min === null || values.duration_min === "") delete values.duration_min;
      return api(`api/requests/${id}/schedule`, { method: "POST", body: values });
    },
    onDone: () => { toast("Appointment booked from request", "success"); loadRequests(); },
  });
}

async function refreshRequestsBadge() {
  try {
    const d = await api("api/requests?status=pending&limit=1");
    const badge = el("requests-badge");
    if (!badge) return;
    badge.textContent = d.total;
    badge.classList.toggle("hidden", !d.total);
  } catch (e) { /* noop */ }
}

/* ---------------- billing ---------------- */

async function renderBilling() {
  const view = el("view");
  view.innerHTML = `
    <div class="page-head">
      <div><h2>Billing</h2><div class="sub">Patient invoices and outstanding balances</div></div>
      <div class="toolbar" style="margin:0">
        <select id="inv-status">
          <option value="">All statuses</option>
          <option value="unpaid">Unpaid</option>
          <option value="overdue">Overdue</option>
          <option value="partial">Partially paid</option>
          <option value="paid">Paid</option>
        </select>
        <input type="search" id="inv-q" placeholder="Search invoice, patient, MRN…">
      </div>
    </div>
    <div class="kpi-grid" id="inv-kpis"></div>
    <div class="card"><div class="table-wrap" id="inv-table"><div class="loading">Loading…</div></div></div>`;
  $("#inv-status").addEventListener("change", loadInvoices);
  let deb = null;
  $("#inv-q").addEventListener("input", () => { clearTimeout(deb); deb = setTimeout(loadInvoices, 250); });
  await loadInvoices();
}

async function loadInvoices() {
  const box = el("inv-table");
  if (!box) return;
  const params = new URLSearchParams({ limit: 200 });
  if ($("#inv-status").value) params.set("status", $("#inv-status").value);
  const q = $("#inv-q").value.trim();
  if (q) params.set("q", q);
  let d;
  try { d = await api("api/invoices?" + params); }
  catch (e) { box.innerHTML = `<div class="loading">${esc(e.message)}</div>`; return; }
  const s = d.summary || {};
  el("inv-kpis").innerHTML = `
    <div class="kpi"><div class="value">€${Number(s.outstanding_eur || 0).toFixed(2)}</div><div class="label">outstanding total</div></div>
    <div class="kpi"><div class="value">${s.overdue_count || 0}</div><div class="label">overdue invoices</div></div>
    <div class="kpi"><div class="value">${s.paid_count || 0}</div><div class="label">paid invoices</div></div>
    <div class="kpi"><div class="value">${d.total}</div><div class="label">matching invoices</div></div>`;
  box.innerHTML = d.items.length ? `<table class="data">
    <thead><tr><th>Invoice</th><th>Patient</th><th>Description</th><th>Issued</th><th>Due</th>
      <th style="text-align:right">Amount</th><th style="text-align:right">Outstanding</th><th>Status</th><th>Actions</th></tr></thead>
    <tbody>${d.items.map((r) => `
      <tr>
        <td><strong>${esc(r.invoice_number)}</strong></td>
        <td><a href="#" onclick="event.preventDefault(); openDrawer(${r.patient_id})">${esc(r.patient_name || "")}</a><div class="muted small">${esc(r.patient_mrn || "")}</div></td>
        <td>${esc(r.description || "—")}</td>
        <td>${fmtDate(r.issued_at)}</td>
        <td>${fmtDate(r.due_at)}</td>
        <td style="text-align:right">€${Number(r.amount_eur).toFixed(2)}</td>
        <td style="text-align:right">${r.status === "paid" ? "—" : `<strong>€${Number(r.outstanding_eur).toFixed(2)}</strong>`}</td>
        <td>${r.is_overdue ? '<span class="pill red">overdue</span>' : statusPill(r.status)}</td>
        <td style="white-space:nowrap">${can(["admin", "reception"]) && r.status !== "paid"
          ? `<button class="btn small primary" onclick="payInvoice(${r.id})">Mark as paid</button>` : ""}</td>
      </tr>`).join("")}</tbody></table>` : '<div class="loading">No invoices match.</div>';
}

async function payInvoice(id) {
  try {
    await api(`api/invoices/${id}/pay`, { method: "POST" });
    toast("Invoice marked as paid", "success");
    await loadInvoices();
  } catch (e) { toast(e.message, "error"); }
}

/* ---------------- imports ---------------- */

async function renderImports() {
  const view = el("view");
  view.innerHTML = `
    <div class="page-head">
      <div><h2>Import data</h2><div class="sub">CSV, JSON, JSONL or FHIR Bundle — rows are validated; bad rows go to quarantine, never silently dropped</div></div>
    </div>
    <div class="two-col">
      <div class="card">
        <div class="card-head">Upload file</div>
        <div class="card-body">
          <div class="upload-zone">
            <input type="file" id="imp-file" accept=".csv,.json,.jsonl,.ndjson,.txt" style="margin-bottom:10px">
            <div class="radio-row" style="justify-content:center">
              <label><input type="radio" name="imp-mode" value="real" checked> Real data</label>
              <label><input type="radio" name="imp-mode" value="synthetic"> Synthetic / de-identified</label>
            </div>
            <p class="muted small" style="margin:4px 0 12px">Synthetic mode replaces names, contacts and shifts dates of birth — safe for demos and screenshots.</p>
            <button class="btn primary" id="imp-go">Import</button>
            <div id="imp-result" style="margin-top:12px"></div>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="card-head">Import history</div>
        <div class="table-wrap" id="imp-history"><div class="loading">Loading…</div></div>
      </div>
    </div>`;
  $("#imp-go").addEventListener("click", async () => {
    const f = $("#imp-file").files[0];
    if (!f) return toast("Choose a file first", "error");
    const mode = $$('input[name="imp-mode"]').find((r) => r.checked).value;
    const fd = new FormData();
    fd.append("file", f);
    fd.append("mode", mode);
    const btn = $("#imp-go");
    btn.disabled = true; btn.textContent = "Importing…";
    try {
      const s = await api("api/imports", { method: "POST", body: fd });
      $("#imp-result").innerHTML = `<div class="pill green">Imported ${s.imported}</div>
        ${s.quarantined ? `<div class="pill red" style="margin-left:6px">Quarantined ${s.quarantined}</div>` : ""}
        ${s.warnings ? `<div class="pill amber" style="margin-left:6px">Warnings ${s.warnings}</div>` : ""}
        <div class="muted small" style="margin-top:8px">batch ${esc(s.batch_id)} · format ${esc(s.format)} · mode ${esc(s.mode)}</div>`;
      toast(`Imported ${s.imported} rows`, "success");
      loadImportHistory();
      refreshQuarantineBadge();
    } catch (e) {
      $("#imp-result").innerHTML = `<div class="form-error">${esc(e.message)}</div>`;
    } finally {
      btn.disabled = false; btn.textContent = "Import";
    }
  });
  async function loadImportHistory() {
    try {
      const d = await api("api/imports?limit=30");
      el("imp-history").innerHTML = d.items.length ? `<table class="data">
        <thead><tr><th>When</th><th>Source</th><th>Format</th><th>Mode</th><th>Rows</th><th>OK</th><th>Quar.</th><th>By</th></tr></thead>
        <tbody>${d.items.map((b) => `
          <tr><td class="muted small">${fmtDt(b.created_at)}</td><td>${esc(b.source)}</td><td>${esc(b.format || "")}</td>
          <td>${b.mode === "synthetic" ? '<span class="pill blue">synthetic</span>' : "real"}</td>
          <td>${b.total_rows}</td><td>${b.ok_rows}</td><td>${b.quarantined || ""}</td><td>${esc(b.imported_by || "")}</td></tr>`).join("")}
        </tbody></table>` : '<div class="loading">No imports yet.</div>';
    } catch (e) { el("imp-history").innerHTML = `<div class="loading">${esc(e.message)}</div>`; }
  }
  loadImportHistory();
}

/* ---------------- quarantine ---------------- */

async function renderQuarantine() {
  const view = el("view");
  view.innerHTML = `
    <div class="page-head">
      <div><h2>Quarantine &amp; review</h2><div class="sub">Rows flagged during import — fix and admit, or dismiss</div></div>
      <div class="toolbar" style="margin:0">
        <select id="q-status">
          <option value="pending">Pending</option><option value="resolved">Resolved</option>
          <option value="rejected">Rejected</option><option value="">All</option>
        </select>
        <select id="q-sev"><option value="">All severities</option><option value="error">Errors</option><option value="warning">Warnings</option></select>
      </div>
    </div>
    <div id="q-list"><div class="loading">Loading…</div></div>`;
  async function load() {
    const params = new URLSearchParams({ status: $("#q-status").value, severity: $("#q-sev").value, limit: 200 });
    let d;
    try { d = await api("api/quarantine?" + params); } catch (e) { toast(e.message, "error"); return; }
    const box = el("q-list");
    if (!d.items.length) { box.innerHTML = '<div class="card"><div class="card-body muted">Queue is empty for this filter.</div></div>'; refreshQuarantineBadge(); return; }
    box.innerHTML = d.items.map((qi) => `
      <div class="quarantine-item ${qi.severity} ${qi.status}">
        <div class="row1" style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <div><strong>${esc(qi.entity)}</strong> <span class="muted">#${qi.id}</span>
            <span class="muted small">· from ${esc(qi.source || "?")} row ${qi.row_index ?? "?"} · ${fmtDt(qi.created_at)}</span></div>
          <div>${qi.status === "pending"
            ? `<span class="pill ${qi.severity === "error" ? "red" : "amber"}">${qi.severity}</span>`
            : `<span class="pill ${qi.status === "resolved" ? "green" : "gray"}">${esc(qi.status)}${qi.resolution ? " · " + esc(qi.resolution) : ""}</span>`}</div>
        </div>
        <div style="margin-top:6px">${qi.issues.map((i) =>
          `<span class="issue-chip ${i.severity === "warning" ? "warning" : ""}" title="${esc(i.message)}">${esc(i.code)}: ${esc(i.message)}</span>`).join("")}</div>
        <details class="raw"><summary>raw row</summary><pre>${esc(JSON.stringify(qi.raw, null, 2))}</pre></details>
        ${qi.status === "pending" ? `
          <div class="actions" style="margin-top:10px;display:flex;gap:8px">
            <button class="btn small primary" data-qfix="${qi.id}">Fix &amp; import</button>
            ${qi.severity === "warning" ? `<button class="btn small" data-qaction="import" data-qid="${qi.id}">Import as-is</button>` : ""}
            <button class="btn small danger" data-qaction="dismiss" data-qid="${qi.id}">Dismiss</button>
          </div>` : `<div class="muted small" style="margin-top:6px">resolved by ${esc(qi.resolved_by || "—")} ${qi.resolved_at ? "· " + fmtDt(qi.resolved_at) : ""}</div>`}
      </div>`).join("");
    refreshQuarantineBadge();
  }
  window._qReload = load;
  ["#q-status", "#q-sev"].forEach((s) => $(s).addEventListener("change", load));
  load();
}

function quarantineResolve(qid, action, corrections) {
  return api(`api/quarantine/${qid}/resolve`, { method: "POST", body: { action, corrections } });
}

async function quarantineFix(qid) {
  let qi;
  try {
    const d = await api("api/quarantine?status=pending&limit=500");
    qi = d.items.find((x) => x.id === qid);
  } catch (e) { return toast(e.message, "error"); }
  if (!qi) return toast("Item not found (maybe already resolved)", "error");
  if (qi.entity !== "patients") {
    const ok = await openConfirm({
      title: "Import row", message: `Import this ${qi.entity} row as-is? Only warnings were found.`, confirmLabel: "Import",
    });
    if (ok) { await doResolve(qi, null); }
    return;
  }
  const raw = qi.raw || {};
  openFormModal({
    title: `Fix & import ${qi.entity} row`,
    sub: `Quarantine #${qi.id} · ${qi.issues.map((i) => i.code).join(", ")}`,
    fields: patientFieldSpecs(),
    values: raw,
    submitLabel: "Validate & import",
    onSubmit: async (values) => {
      const corrections = {};
      for (const [k, v] of Object.entries(values)) if (v !== null && v !== "") corrections[k] = v;
      return quarantineResolve(qid, "import", corrections);
    },
    onDone: () => {
      toast("Row imported", "success");
      if (window._qReload) window._qReload();
      refreshQuarantineBadge();
    },
  });
}

async function doResolve(qi, corrections) {
  try {
    await quarantineResolve(qi.id, "import", corrections);
    toast("Row imported", "success");
    if (window._qReload) window._qReload();
    refreshQuarantineBadge();
  } catch (e) {
    toast(e.message + (e.detail && e.detail.fields_issues ? ": " + e.detail.fields_issues.map((x) => x.message).join("; ") : ""), "error");
  }
}

/* delegated handlers for quarantine buttons */
document.addEventListener("click", (e) => {
  const fix = e.target.closest("[data-qfix]");
  if (fix) { quarantineFix(+fix.dataset.qfix); return; }
  const btn = e.target.closest("[data-qaction]");
  if (btn) {
    const qid = +btn.dataset.qid;
    const action = btn.dataset.qaction;
    quarantineResolve(qid, action, null).then(() => {
      toast(action === "dismiss" ? "Dismissed" : "Imported", "success");
      if (window._qReload) window._qReload();
      refreshQuarantineBadge();
    }).catch((err) => toast(err.message, "error"));
  }
});

/* ---------------- audit ---------------- */

async function renderAudit() {
  const view = el("view");
  view.innerHTML = `
    <div class="page-head">
      <div><h2>Audit log</h2><div class="sub">Who changed what, when — field-level old → new values</div></div>
    </div>
    <div class="toolbar">
      <select id="au-entity">
        <option value="">All entities</option>
        <option>patient</option><option>encounter</option><option>diagnosis</option><option>medication</option>
        <option>appointment</option><option>lab_result</option><option>attachment</option><option>user</option>
        <option>settings</option><option>import</option><option>chat</option><option>quarantine</option>
      </select>
      <select id="au-action">
        <option value="">All actions</option>
        <option>create</option><option>update</option><option>delete</option><option>restore</option>
        <option>login</option><option>logout</option><option>import</option><option>settings</option><option>chat</option>
      </select>
      <input type="search" id="au-actor" placeholder="Actor username…">
    </div>
    <div class="card"><div class="table-wrap" id="au-table"><div class="loading">Loading…</div></div>
      <div class="pagination" id="au-pager"></div></div>`;
  let page = 0;
  const size = 50;
  async function load() {
    const params = new URLSearchParams({ limit: size, offset: page * size });
    if ($("#au-entity").value) params.set("entity", $("#au-entity").value);
    if ($("#au-action").value) params.set("action", $("#au-action").value);
    if ($("#au-actor").value.trim()) params.set("actor", $("#au-actor").value.trim());
    let d;
    try { d = await api("api/audit?" + params); } catch (e) { toast(e.message, "error"); return; }
    el("au-table").innerHTML = d.items.length ? `<table class="data">
      <thead><tr><th>When</th><th>Actor</th><th>Action</th><th>Entity</th><th>Change</th></tr></thead>
      <tbody>${d.items.map((a) => `
        <tr>
          <td class="muted small" style="white-space:nowrap">${fmtDt(a.at)}</td>
          <td>${esc(a.actor)}</td>
          <td><span class="pill ${a.action === "delete" ? "red" : a.action === "create" ? "green" : "blue"}">${esc(a.action)}</span></td>
          <td>${esc(a.entity)}${a.entity_id ? ` #${a.entity_id}` : ""}${a.field ? ` · <code>${esc(a.field)}</code>` : ""}</td>
          <td class="muted small" style="max-width:420px;word-break:break-all">
            ${a.old_value != null || a.new_value != null
              ? `${esc(String(a.old_value ?? "∅").slice(0, 80))} → ${esc(String(a.new_value ?? "∅").slice(0, 80))}`
              : esc(String(a.detail || "").slice(0, 120))}
          </td>
        </tr>`).join("")}</tbody></table>` : '<div class="loading">No audit entries.</div>';
    el("au-pager").innerHTML = `
      <span>${d.total} entries</span>
      <button class="btn small" id="au-prev" ${page === 0 ? "disabled" : ""}>Prev</button>
      <button class="btn small" id="au-next" ${(page + 1) * size >= d.total ? "disabled" : ""}>Next</button>`;
    $("#au-prev").addEventListener("click", () => { page--; load(); });
    $("#au-next").addEventListener("click", () => { page++; load(); });
  }
  ["#au-entity", "#au-action", "#au-actor"].forEach((s) =>
    $(s).addEventListener("input", () => { page = 0; load(); }));
  load();
}

/* ---------------- users & settings (admin) ---------------- */

async function renderUsers() {
  const view = el("view");
  view.innerHTML = `
    <div class="page-head">
      <div><h2>Users &amp; roles</h2><div class="sub">Admin: full access · Clinician: clinical records · Reception: demographics &amp; scheduling</div></div>
      <button class="btn primary" id="u-new">New user</button>
    </div>
    <div class="card"><div class="table-wrap" id="u-table"><div class="loading">Loading…</div></div></div>`;
  async function load() {
    const d = await api("api/users");
    el("u-table").innerHTML = `<table class="data">
      <thead><tr><th>User</th><th>Role</th><th>Active</th><th>Created</th><th>Actions</th></tr></thead>
      <tbody>${d.items.map((u) => `
        <tr>
          <td><strong>${esc(u.username)}</strong><div class="muted small">${esc(u.full_name)}</div></td>
          <td><span class="pill ${u.role === "admin" ? "red" : u.role === "clinician" ? "blue" : "green"}">${esc(u.role)}</span></td>
          <td>${u.active ? '<span class="pill green">active</span>' : '<span class="pill gray">disabled</span>'}</td>
          <td class="muted small">${fmtDate((u.created_at || "").slice(0, 10))}</td>
          <td style="white-space:nowrap">
            <button class="btn small" data-edit-user="${u.id}">Edit</button>
            <button class="btn small ${u.active ? "danger" : ""}" data-toggle-user="${u.id}" data-active="${u.active ? "1" : "0"}">${u.active ? "Disable" : "Enable"}</button>
          </td>
        </tr>`).join("")}</tbody></table>`;
    window._lastUsers = d.items;
  }
  window._usersReload = load;
  $("#u-new").addEventListener("click", () => userForm(null));
  document.addEventListener("click", (e) => {
    const eu = e.target.closest("[data-edit-user]");
    if (eu) {
      const u = (window._lastUsers || []).find((x) => x.id === +eu.dataset.editUser);
      if (u) userForm(u);
      return;
    }
    const tu = e.target.closest("[data-toggle-user]");
    if (tu) toggleUser(+tu.dataset.toggleUser, tu.dataset.active !== "1");
  });
  load();
}

function userForm(u) {
  const isNew = !u;
  openFormModal({
    title: isNew ? "New user" : `Edit ${u.username}`,
    fields: [
      { name: "username", label: "Username", required: true, placeholder: "lowercase, no spaces" },
      { name: "full_name", label: "Full name", required: true },
      { name: "role", label: "Role", type: "select", options: ["admin", "clinician", "reception"], required: true },
      { name: "password", label: isNew ? "Password (min 8 chars)" : "New password (blank = keep)", full: true },
    ],
    values: u || { role: "reception" },
    submitLabel: isNew ? "Create user" : "Save",
    onSubmit: async (values) => {
      if (isNew) return api("api/users", { method: "POST", body: values });
      const body = { full_name: values.full_name, role: values.role };
      if (values.password) body.password = values.password;
      return api(`/users/${u.id}`, { method: "PUT", body });
    },
    onDone: () => { toast("Saved", "success"); if (window._usersReload) window._usersReload(); },
  });
}

function editUser(u) { userForm(u); }

async function toggleUser(id, active) {
  const ok = await openConfirm({
    title: active ? "Enable user" : "Disable user",
    message: active ? "Re-enable this account?" : "Disable this account? They will be signed out at next request.",
    confirmLabel: active ? "Enable" : "Disable", danger: !active,
  });
  if (!ok) return;
  try {
    await api(`/users/${id}`, { method: "PUT", body: { active } });
    toast("Updated", "success");
    if (window._usersReload) window._usersReload();
  } catch (e) { toast(e.message, "error"); }
}

async function renderSettings() {
  const view = el("view");
  view.innerHTML = `
    <div class="page-head"><div><h2>Settings</h2><div class="sub">Privacy, assistant and data tools</div></div></div>
    <div class="two-col">
      <div class="card">
        <div class="card-head">Synthetic / de-identified mode</div>
        <div class="card-body">
          <label style="display:flex;gap:10px;align-items:center;font-weight:500;color:var(--text)">
            <input type="checkbox" id="deid-toggle" style="width:auto" ${state.deid ? "checked" : ""}>
            Mask patient PII across the UI and API
          </label>
          <p class="muted small">When on, names become stable pseudonyms, MRNs show only the last 4 characters,
          dates of birth reduce to the year, and contacts/addresses are redacted — server-side, so exports and the
          chat assistant are masked too.</p>
          <hr style="border:none;border-top:1px solid var(--border);margin:14px 0">
          <p class="muted small"><strong>Destructive option:</strong> permanently rewrite the database with pseudonyms
          (a backup file is kept under data/backups/).</p>
          <button class="btn danger" id="deid-now">De-identify dataset now…</button>
          <div id="deid-result" style="margin-top:10px"></div>
        </div>
      </div>
      <div class="card">
        <div class="card-head">Assistant &amp; exports</div>
        <div class="card-body">
          <p>Care Assist (chat) engine: <strong id="llm-status">…</strong></p>
          <p class="muted small">The assistant can book, reschedule, cancel and list appointments, find patients and
          explain lab results. Every action it takes is written to the audit log.</p>
          <hr style="border:none;border-top:1px solid var(--border);margin:14px 0">
          <p><strong>Export dataset</strong> (respects de-identified mode)</p>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            ${["patients", "appointments", "encounters", "diagnoses", "medications", "lab_results"].map((e2) =>
              `<a class="btn small" href="api/export/${e2}.csv" download>${e2.replace(/_/g, " ")} CSV</a>`).join("")}
            <a class="btn small" href="api/export/patients.json" download>patients JSON</a>
          </div>
        </div>
      </div>
    </div>`;
  try {
    const s = await api("api/settings");
    $("#llm-status").textContent = s.llm_enabled ? `LLM (${s.llm_model})` : "rule-based fallback (no LLM key)";
  } catch (e) { $("#llm-status").textContent = "unknown"; }
  $("#deid-toggle").addEventListener("change", async (e) => {
    try {
      const r = await api("api/settings", { method: "PUT", body: { deidentified_mode: e.target.checked } });
      state.deid = r.deidentified_mode;
      el("deid-banner").classList.toggle("hidden", !state.deid);
      el("brand-sub").textContent = state.deid ? "De-identified mode" : "Patient Management";
      toast(state.deid ? "De-identified mode ON" : "De-identified mode OFF", "success");
    } catch (err) { toast(err.message, "error"); e.target.checked = !e.target.checked; }
  });
  $("#deid-now").addEventListener("click", async () => {
    const typed = prompt("This permanently pseudonymizes all patient names, contacts and dates of birth.\nA backup is saved first.\n\nType DEIDENTIFY to confirm:");
    if (typed !== "DEIDENTIFY") return;
    try {
      const r = await api("api/settings/deidentify", { method: "POST" });
      $("#deid-result").innerHTML = `<div class="pill green">${r.patients_modified} patients pseudonymized</div>
        <div class="muted small" style="margin-top:6px">backup: ${esc(r.backup)}</div>`;
      state.deid = true;
      el("deid-banner").classList.remove("hidden");
      toast("Dataset de-identified", "success");
    } catch (e) { toast(e.message, "error"); }
  });
}

/* ---------------- chat widget ---------------- */

const chatFab = el("chat-fab");
const chatPanel = el("chat-panel");

chatFab.addEventListener("click", () => {
  chatPanel.classList.remove("hidden");
  chatFab.classList.add("hidden");
  if (!state.chat.messages.length) {
    pushChat("assistant", "Hi! I'm Care Assist. I can book, reschedule, cancel or list appointments, find patients, and explain lab results. What do you need?");
  }
  el("chat-input").focus();
});
el("chat-close").addEventListener("click", () => {
  chatPanel.classList.add("hidden");
  chatFab.classList.remove("hidden");
});

function pushChat(role, text, cls) {
  state.chat.messages.push({ role, text });
  const box = el("chat-messages");
  const div = document.createElement("div");
  div.className = "msg " + (cls || role);
  div.textContent = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function receiptChip(r) {
  const box = el("chat-messages");
  const div = document.createElement("div");
  div.className = "msg system";
  let txt = "";
  if (r.tool === "book_appointment") txt = r.ok ? `✓ Booked ${r.patient} · ${fmtDt(r.scheduled_at)}${r.provider ? " · " + r.provider : ""}` : `✗ Booking failed: ${r.error}`;
  else if (r.tool === "cancel_appointment") txt = r.ok ? `✓ Cancelled appointment #${r.appointment_id}` : `✗ ${r.error}`;
  else if (r.tool === "reschedule_appointment") txt = r.ok ? `✓ Moved #${r.appointment_id} to ${fmtDt(r.new)}` : `✗ ${r.error}`;
  else if (r.tool === "get_labs") txt = r.ok ? `${(r.results || []).length} result(s) for ${r.patient}` : `✗ ${r.error}`;
  else if (r.tool === "find_patient") txt = r.ok ? `${(r.matches || []).length} patient match(es)` : `✗ ${r.error}`;
  else if (r.tool === "list_appointments") txt = r.ok ? `${(r.appointments || []).length} appointment(s)` : `✗ ${r.error}`;
  else txt = r.ok ? "✓ done" : `✗ ${r.error || "failed"}`;
  if (!r.ok) div.style.background = "var(--red-bg)", div.style.color = "var(--red)";
  div.textContent = txt;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

el("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = el("chat-input");
  const msg = input.value.trim();
  if (!msg || state.chat.busy) return;
  input.value = "";
  pushChat("user", msg);
  state.chat.busy = true;
  const box = el("chat-messages");
  const typing = document.createElement("div");
  typing.className = "msg assistant typing";
  typing.textContent = "Care Assist is thinking…";
  box.appendChild(typing);
  box.scrollTop = box.scrollHeight;
  try {
    const history = state.chat.messages
      .filter((m) => m.role === "user" || m.role === "assistant")
      .slice(-8, -1)
      .map((m) => ({ role: m.role, content: m.text }));
    const r = await api("api/chat", { method: "POST", body: { message: msg, history } });
    typing.remove();
    pushChat("assistant", r.reply || "(no reply)");
    (r.receipts || []).forEach(receiptChip);
    if ((r.receipts || []).some((x) => x.tool === "book_appointment" && x.ok) && window._apptReload) {
      window._apptReload();
    }
  } catch (e2) {
    typing.remove();
    pushChat("assistant", "Sorry, something went wrong: " + e2.message);
  } finally {
    state.chat.busy = false;
  }
});

$$("#chat-chips button").forEach((b) =>
  b.addEventListener("click", () => {
    el("chat-input").value = b.textContent;
    el("chat-form").requestSubmit();
  })
);

/* ---------------- boot ---------------- */
boot();