/* Emerald PMS — patient portal (service requests) */
"use strict";

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
const el = (id) => document.getElementById(id);

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const TYPE_LABELS = {
  appointment: "Appointment", refill: "Refill", lab_test: "Lab test",
  document: "Document", transport: "Transport", other: "Other",
};
const STATUS_PILLS = {
  pending: "amber", accepted: "blue", scheduled: "blue",
  fulfilled: "green", rejected: "red", cancelled: "gray",
  paid: "green", unpaid: "amber", partial: "blue", overdue: "red",
};

// Sample patient for the "Patient" demo login (portal?demo=1).
// Keep mrn/dob in sync with DEMO_PATIENT in scripts/seed.py.
const DEMO_PATIENT = { mrn: "DEMO-0001", dob: "1985-03-15" };

// Care Assist chat widget state (patient-scoped).
const chatState = { messages: [], busy: false };

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function fmtDate(iso) {
  if (!iso) return "—";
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
  if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    if (typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, Object.assign({ credentials: "same-origin", headers }, opts));
  let data = null;
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("json")) { try { data = await res.json(); } catch (e) { /* noop */ } }
  if (!res.ok) {
    const detail = data && data.detail;
    const err = new Error(
      (detail && (detail.message || (typeof detail === "string" ? detail : ""))) || res.statusText);
    err.status = res.status;
    err.detail = detail;
    throw err;
  }
  return data;
}

/* ---------- views ---------- */

function showVerify() {
  el("portal-view").classList.add("hidden");
  el("verify-view").classList.remove("hidden");
  el("chat-fab").classList.add("hidden");
  el("chat-panel").classList.add("hidden");
  chatState.messages = [];
  chatState.busy = false;
  const box = el("chat-messages");
  if (box) box.innerHTML = "";
}

function showPortal() {
  el("verify-view").classList.add("hidden");
  el("portal-view").classList.remove("hidden");
  el("chat-fab").classList.remove("hidden");
}

async function refresh() {
  const me = await api("api/portal/me");
  el("portal-name").textContent =
    `${me.patient.first_name || ""} ${me.patient.last_name || ""}`.trim() || "Patient";
  el("portal-sub").textContent = me.patient.mrn ? `MRN ${me.patient.mrn}` : "";
  el("deid-note").classList.toggle("hidden", !me.deidentified_mode);

  const appts = me.upcoming_appointments || [];
  el("my-appointments").innerHTML = appts.length ? appts.map((a) => `
    <div class="req-item">
      <div class="row1">
        <strong>${fmtDt(a.scheduled_at)}</strong>
        <span class="pill ${a.status === "checked_in" ? "amber" : "blue"}">${esc(String(a.status).replace(/_/g, " "))}</span>
      </div>
      <div class="row2">${esc(a.provider || "Any provider")}${a.department ? " · " + esc(a.department) : ""}${a.reason ? " — " + esc(a.reason) : ""}</div>
      ${a.status === "scheduled"
        ? `<div style="margin-top:8px"><button class="btn small danger" data-cancel-appt="${a.id}">Cancel appointment</button></div>`
        : ""}
    </div>`).join("") : '<p class="muted">No upcoming appointments.</p>';

  const reqs = await api("api/portal/requests");
  el("req-summary").textContent = reqs.items.length ? `(${reqs.items.length})` : "";
  el("my-requests").innerHTML = reqs.items.length ? reqs.items.map((r) => `
    <div class="req-item">
      <div class="row1">
        <strong>${esc(r.title)}</strong>
        <span class="pill ${STATUS_PILLS[r.status] || "gray"}">${esc(r.status)}</span>
      </div>
      <div class="row2">
        ${esc(TYPE_LABELS[r.request_type] || r.request_type)} · submitted ${fmtDate(r.created_at)}
        ${r.preferred_date ? " · prefers " + fmtDate(r.preferred_date) + (r.preferred_time ? " " + esc(r.preferred_time) : "") : ""}
      </div>
      ${r.details ? `<div class="row2">${esc(r.details)}</div>` : ""}
      ${r.staff_note ? `<div class="row2"><em>Staff note: ${esc(r.staff_note)}</em></div>` : ""}
      ${["pending", "accepted"].includes(r.status)
        ? `<div style="margin-top:8px"><button class="btn small danger" data-cancel="${r.id}">Cancel request</button></div>`
        : ""}
    </div>`).join("") : '<p class="muted">You haven\'t submitted any requests yet.</p>';

  $$("[data-cancel]", el("my-requests")).forEach((b) =>
    b.addEventListener("click", async () => {
      try {
        await api(`api/portal/requests/${b.dataset.cancel}/cancel`, { method: "POST" });
        toast("Request cancelled", "success");
        await refreshSafe();
      } catch (e) { toast(e.message, "error"); }
    }));

  $$("[data-cancel-appt]", el("my-appointments")).forEach((b) =>
    b.addEventListener("click", async () => {
      try {
        await api(`api/portal/appointments/${b.dataset.cancelAppt}/cancel`, { method: "POST" });
        toast("Appointment cancelled", "success");
        await refreshSafe();
      } catch (e) { toast(e.message, "error"); }
    }));

  const inv = await api("api/portal/invoices");
  el("inv-summary").textContent = inv.items.length ? `(${inv.items.length})` : "";
  el("my-invoices").innerHTML = inv.items.length ? `
    ${inv.outstanding_eur > 0
      ? `<div class="row2" style="margin-bottom:10px"><strong style="color:var(--red)">€${Number(inv.outstanding_eur).toFixed(2)} outstanding</strong>${inv.overdue_count ? ` · ${inv.overdue_count} overdue` : ""} — contact reception to arrange payment.</div>`
      : '<div class="row2" style="margin-bottom:10px">All invoices paid — nothing outstanding.</div>'}
    ${inv.items.map((i) => `
      <div class="req-item">
        <div class="row1">
          <strong>${esc(i.description || "Invoice")}</strong>
          <span class="pill ${STATUS_PILLS[i.is_overdue ? "overdue" : i.status] || "gray"}">${i.is_overdue ? "overdue" : esc(i.status === "partial" ? "partially paid" : i.status)}</span>
        </div>
        <div class="row2">${esc(i.invoice_number)} · issued ${fmtDate(i.issued_at)} · due ${fmtDate(i.due_at)}</div>
        <div class="row2">€${Number(i.amount_eur).toFixed(2)}${i.status !== "paid" ? ` · <strong>€${Number(i.outstanding_eur).toFixed(2)} outstanding</strong>` : " · paid"}${i.is_overdue ? " · <em>past the due date</em>" : ""}</div>
      </div>`).join("")}` : '<p class="muted">No invoices on file.</p>';
}

async function refreshSafe() {
  try {
    await refresh();
  } catch (e) {
    if (e.status === 401) showVerify();
    else toast(e.message, "error");
  }
}

/* ---------- wiring ---------- */

el("verify-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  const errBox = el("verify-error");
  errBox.classList.add("hidden");
  try {
    await api("api/portal/verify", {
      method: "POST",
      body: { mrn: form.mrn.value.trim(), dob: form.dob.value },
    });
    form.reset();
    showPortal();
    await refreshSafe();
  } catch (e) {
    errBox.textContent = e.message;
    errBox.classList.remove("hidden");
  }
});

el("request-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  const errBox = el("request-error");
  errBox.classList.add("hidden");
  const body = {
    request_type: form.request_type.value,
    title: form.title.value.trim(),
    details: form.details.value.trim() || null,
    preferred_date: form.preferred_date.value || null,
    preferred_time: form.preferred_time.value || null,
  };
  try {
    await api("api/portal/requests", { method: "POST", body });
    form.reset();
    toast("Request submitted — the care team will review it", "success");
    await refreshSafe();
  } catch (e) {
    errBox.textContent = (e.status === 422 && e.detail && e.detail.fields)
      ? Object.values(e.detail.fields).join(" · ")
      : e.message;
    errBox.classList.remove("hidden");
  }
});

el("portal-logout").addEventListener("click", async () => {
  try { await api("api/portal/logout", { method: "POST" }); } catch (e) { /* noop */ }
  showVerify();
});

/* ---------- Care Assist chat widget ---------- */

function pushChat(role, text, cls) {
  chatState.messages.push({ role, text });
  const box = el("chat-messages");
  const div = document.createElement("div");
  div.className = "msg " + (cls || role);
  div.textContent = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function portalReceiptChip(r) {
  const box = el("chat-messages");
  const div = document.createElement("div");
  div.className = "msg system";
  let txt;
  if (r.tool === "create_request") txt = r.ok ? `✓ Request submitted: ${r.title} (${r.status})` : `✗ Could not submit: ${r.error}`;
  else if (r.tool === "cancel_request") txt = r.ok ? `✓ Cancelled request #${r.request_id}` : `✗ ${r.error}`;
  else if (r.tool === "cancel_appointment") txt = r.ok ? `✓ Cancelled appointment of ${r.scheduled_at}` : `✗ ${r.error}`;
  else if (r.tool === "list_my_requests") txt = r.ok ? `${(r.requests || []).length} request(s) on file` : `✗ ${r.error}`;
  else if (r.tool === "my_appointments") txt = r.ok ? `${(r.appointments || []).length} upcoming appointment(s)` : `✗ ${r.error}`;
  else if (r.tool === "list_services") txt = r.ok ? `${(r.services || []).length} services available` : `✗ ${r.error}`;
  else txt = r.ok ? "✓ done" : `✗ ${r.error || "failed"}`;
  if (!r.ok) { div.style.background = "var(--red-bg)"; div.style.color = "var(--red)"; }
  div.textContent = txt;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

el("chat-fab").addEventListener("click", () => {
  el("chat-panel").classList.remove("hidden");
  el("chat-fab").classList.add("hidden");
  if (!chatState.messages.length) {
    pushChat("assistant", "Hi! I'm Care Assist. I can help you request services — appointments, refills, lab tests, documents or transport — and check, track or cancel your requests. What do you need?");
  }
  el("chat-input").focus();
});

el("chat-close").addEventListener("click", () => {
  el("chat-panel").classList.add("hidden");
  el("chat-fab").classList.remove("hidden");
});

el("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = el("chat-input");
  const msg = input.value.trim();
  if (!msg || chatState.busy) return;
  input.value = "";
  pushChat("user", msg);
  chatState.busy = true;
  const box = el("chat-messages");
  const typing = document.createElement("div");
  typing.className = "msg assistant typing";
  typing.textContent = "Care Assist is thinking…";
  box.appendChild(typing);
  box.scrollTop = box.scrollHeight;
  try {
    const history = chatState.messages
      .filter((m) => m.role === "user" || m.role === "assistant")
      .slice(-8, -1)
      .map((m) => ({ role: m.role, content: m.text }));
    const r = await api("api/portal/chat", { method: "POST", body: { message: msg, history } });
    typing.remove();
    pushChat("assistant", r.reply || "(no reply)");
    (r.receipts || []).forEach(portalReceiptChip);
    if ((r.receipts || []).some((x) => (x.tool === "create_request" || x.tool === "cancel_request" || x.tool === "cancel_appointment") && x.ok)) {
      await refreshSafe();
    }
  } catch (e2) {
    typing.remove();
    pushChat("assistant", "Sorry, something went wrong: " + e2.message);
  } finally {
    chatState.busy = false;
  }
});

$$("#chat-chips button").forEach((b) =>
  b.addEventListener("click", () => {
    el("chat-input").value = b.textContent;
    el("chat-form").requestSubmit();
  }));

/* relative links that work under any mount point (e.g. /preview/PORT/) */
(function fixLinks() {
  const base = location.pathname.replace(/portal\/?(\?.*)?$/, "") || "/";
  ["staff-link", "staff-link-2"].forEach((id) => {
    const a = el(id);
    if (a) a.href = base;
  });
})();

/* ---------- boot ---------- */

(async function boot() {
  const demo = new URLSearchParams(location.search).get("demo") === "1";
  if (demo) {
    let isDemo = false;
    try {
      const me = await api("api/portal/me");
      isDemo = me.patient && me.patient.mrn === DEMO_PATIENT.mrn;
    } catch (e) { /* not authenticated yet */ }
    if (!isDemo) {
      try {
        await api("api/portal/verify", { method: "POST", body: DEMO_PATIENT });
      } catch (e) { /* sample patient unavailable — fall back to the verify form */ }
    }
  }
  try {
    await api("api/portal/me");
    showPortal();
    await refreshSafe();
  } catch (e) {
    showVerify();
  }
})();