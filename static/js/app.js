"use strict";

/* ==========================================================
   Pharmacy Medicine Reminder – browser code

   All data comes from the Flask API (/api/...). This file:
   1. draws the dashboard, reminders and table from that data
   2. checks the form for quick feedback (Flask checks again)
   3. sends add / edit / archive requests
   ========================================================== */

const UPCOMING_DAYS = Number(document.body.dataset.upcomingDays || 7);
const REMINDER_DAYS = Number(document.body.dataset.reminderDays || 2);
const MS_PER_DAY = 86400000;

const state = {
  records: [],
  editingId: null,
  search: "",
  showArchived: false,
};

const $ = (id) => document.getElementById(id);
const form = $("record-form");

/* ---------------- Small helpers ---------------- */

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function icon(name) {
  return `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

const pad = (n) => String(n).padStart(2, "0");

/* Dates travel as "YYYY-MM-DD". They are handled in UTC so the
   computer's time zone can never shift a date by one day. */
function parseIsoDate(iso) {
  if (!iso || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return null;
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d));
}
function toIso(d) { return d.toISOString().slice(0, 10); }
function todayIso() {
  const n = new Date();
  return `${n.getFullYear()}-${pad(n.getMonth() + 1)}-${pad(n.getDate())}`;
}
function addDays(iso, days) {
  const d = parseIsoDate(iso);
  d.setUTCDate(d.getUTCDate() + days);
  return toIso(d);
}
function daysFromToday(iso) {
  return Math.round((parseIsoDate(iso) - parseIsoDate(todayIso())) / MS_PER_DAY);
}

function formatDate(iso) {                       // 05/11/2026
  const d = parseIsoDate(iso);
  if (!d) return "—";
  return `${pad(d.getUTCDate())}/${pad(d.getUTCMonth() + 1)}/${d.getUTCFullYear()}`;
}
function formatDateLong(iso) {                   // Thu, 05/11/2026
  const d = parseIsoDate(iso);
  if (!d) return "—";
  const weekday = d.toLocaleDateString("en-GB", { weekday: "short", timeZone: "UTC" });
  return `${weekday}, ${formatDate(iso)}`;
}
function formatDateTime(value) {                 // 02/11/2026 09:00
  if (!value) return "—";
  const [day, time] = value.split("T");
  return `${formatDate(day)} ${time ? time.slice(0, 5) : ""}`.trim();
}

function daysLabel(days) {
  if (days < 0) return `${Math.abs(days)} day${days === -1 ? "" : "s"} overdue`;
  if (days === 0) return "Today";
  if (days === 1) return "Tomorrow";
  return `In ${days} days`;
}
function quantityLabel(r) { return `${r.quantity} ${r.quantity_unit}`; }
function isNotified(r) { return !!r.notification_sent_for && r.notification_sent_for === r.next_pickup_date; }

/* ---------------- API ---------------- */

class ApiError extends Error {
  constructor(message, errors = {}, status = 0, code = null, details = null) {
    super(message);
    this.errors = errors;
    this.status = status;
    this.code = code;          // e.g. "customer_confirmation_required"
    this.details = details;
  }
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-Requested-With": "fetch",    // Flask only accepts changes sent by this page
      },
      ...options,
    });
  } catch {
    throw new ApiError("Cannot reach the pharmacy server. Is the Flask app running?");
  }
  if (response.status === 401) {          // session expired or PIN changed
    window.location.href = "/login";
    throw new ApiError("Please log in again.", {}, 401);
  }
  let body = null;
  try { body = await response.json(); } catch { /* not JSON */ }
  if (!response.ok || !body || body.success !== true) {
    throw new ApiError(body?.error || `Request failed (HTTP ${response.status}).`,
                       body?.errors || {}, response.status, body?.code, body?.details);
  }
  return body;
}

async function loadRecords() {
  try {
    const body = await api("/api/records?status=all");
    state.records = body.data;
    renderSummary(body.summary);
    renderReminders();
    renderTable();
    $("load-error").hidden = true;
  } catch (err) {
    $("load-error").textContent = err.message;
    $("load-error").hidden = false;
  }
}

/* ---------------- Header clock ---------------- */

function updateClock() {
  const now = new Date();
  $("clock-date").textContent = now.toLocaleDateString("en-US",
    { weekday: "short", month: "short", day: "numeric", year: "numeric" });
  $("clock-time").textContent = now.toLocaleTimeString("en-US",
    { hour: "numeric", minute: "2-digit" });
}

/* ---------------- Dashboard ---------------- */

function renderSummary(s) {
  $("stat-customers").textContent = s.total_customers;
  $("stat-active").textContent = s.active_records;
  $("stat-upcoming").textContent = s.upcoming_reminders;
  $("stat-due2").textContent = s.due_in_2_days;
  $("stat-overdue").textContent = s.overdue_pickups;
}

function renderReminders() {
  const items = state.records
    .filter((r) => r.record_status === "Active"
                && r.days_remaining >= 0 && r.days_remaining <= UPCOMING_DAYS)
    .sort((a, b) => a.days_remaining - b.days_remaining
                 || a.customer_name.localeCompare(b.customer_name));

  const list = $("reminder-list");
  if (!items.length) {
    list.innerHTML = `<li class="empty">No pickups due in the next ${UPCOMING_DAYS} days.</li>`;
    return;
  }
  list.innerHTML = items.map((r) => {
    const reminderDay = r.days_remaining === REMINDER_DAYS;
    const badge = r.days_remaining <= 1 ? "badge-urgent"
                : reminderDay ? "badge-reminder" : "badge-soon";
    let chip = "";
    if (isNotified(r)) chip = `<span class="chip chip-success" title="Reminder email already sent">Notified</span>`;
    else if (reminderDay) chip = `<span class="chip chip-purple" title="Reminder email goes out today">Reminder</span>`;

    return `
      <li class="reminder ${reminderDay ? "is-reminder-day" : ""}">
        <span class="badge ${badge}">${escapeHtml(daysLabel(r.days_remaining))}</span>
        <div class="person">
          <span class="avatar">${icon("user")}</span>
          <div class="min0">
            <div class="name">${escapeHtml(r.customer_name)}</div>
            <div class="sub">${escapeHtml(r.phone_number || "No phone")}</div>
          </div>
        </div>
        <div class="med">
          ${icon("pill")}
          <div class="min0">
            <div class="name">${escapeHtml(r.medicine_name)}</div>
            <div class="sub">Qty: ${escapeHtml(quantityLabel(r))}</div>
          </div>
        </div>
        <div class="when">${icon("calendar")}<span>${formatDate(r.next_pickup_date)}</span>${chip}</div>
      </li>`;
  }).join("");
}

function matchesSearch(r, query) {
  if (!query) return true;
  const q = query.toLowerCase();
  // Text made only of digits/+/spaces/dashes is treated as a phone search
  if (/^[+\d\s-]+$/.test(q)) {
    const digits = q.replace(/\D/g, "").replace(/^20(?=1)/, "0");
    return digits.length > 0 && r.phone_number.includes(digits);
  }
  return r.customer_name.toLowerCase().includes(q)
      || r.medicine_name.toLowerCase().includes(q);
}

function statusChip(r) {
  if (r.record_status !== "Active") return `<span class="chip chip-muted">Archived</span>`;
  if (r.days_remaining < 0) return `<span class="chip chip-danger">Overdue</span>`;
  if (r.days_remaining <= REMINDER_DAYS) return `<span class="chip chip-warn">Due soon</span>`;
  return `<span class="chip chip-success">Active</span>`;
}

function renderTable() {
  const pool = state.records.filter((r) => state.showArchived || r.record_status === "Active");
  const rows = pool.filter((r) => matchesSearch(r, state.search.trim()));
  const body = $("records-body");

  if (!rows.length) {
    const msg = pool.length ? "No records match your search." : "No medicine records yet.";
    body.innerHTML = `<tr><td colspan="6" class="empty">${msg}</td></tr>`;
  } else {
    body.innerHTML = rows.map((r) => {
      const archived = r.record_status !== "Active";
      const when = archived ? "" : `<div class="sub">${escapeHtml(daysLabel(r.days_remaining))}</div>`;
      const id = escapeHtml(r.record_id);
      return `
        <tr class="${archived ? "row-archived" : ""}">
          <td data-label="Customer"><div><div class="name">${escapeHtml(r.customer_name)}</div><div class="sub">${escapeHtml(r.phone_number || "No phone")}</div></div></td>
          <td data-label="Medicine">${escapeHtml(r.medicine_name)}</td>
          <td data-label="Quantity" class="nowrap">${escapeHtml(quantityLabel(r))}</td>
          <td data-label="Next pickup" class="nowrap"><div>${formatDate(r.next_pickup_date)}${when}</div></td>
          <td data-label="Status">${statusChip(r)}</td>
          <td data-label="Actions" class="actions">
            <button type="button" class="btn-sm" data-action="view" data-id="${id}">${icon("eye")}View</button>
            <button type="button" class="btn-sm" data-action="edit" data-id="${id}" ${archived ? "disabled" : ""}>${icon("edit")}Edit</button>
            <button type="button" class="btn-sm danger" data-action="archive" data-id="${id}" ${archived ? "disabled" : ""}>${icon("archive")}Archive</button>
          </td>
        </tr>`;
    }).join("");
  }
  $("records-count").textContent = `Showing ${rows.length} of ${pool.length} ${state.showArchived ? "" : "active "}records`;
}

/* ---------------- Form ---------------- */

const FIELD_NAMES = ["customer_name", "phone_number", "medicine_name", "quantity",
  "quantity_unit", "pickup_method", "next_pickup_date", "last_pickup_date",
  "medicine_duration_days", "notes"];

function currentMethod() {
  return form.querySelector('input[name="pickup_method"]:checked').value;
}

function syncMethod() {
  const manual = currentMethod() === "manual";
  $("manual-fields").classList.toggle("is-off", !manual);
  $("calc-fields").classList.toggle("is-off", manual);
  form.elements.next_pickup_date.disabled = !manual;
  form.elements.last_pickup_date.disabled = manual;
  form.elements.medicine_duration_days.disabled = manual;
  updatePreview();
}

/* Shows "Next pickup date = last pickup + duration" before saving */
function updatePreview() {
  const box = $("calc-preview");
  if (currentMethod() !== "calculate") { box.textContent = ""; return; }
  const last = form.elements.last_pickup_date.value;
  const duration = Number(form.elements.medicine_duration_days.value);
  if (parseIsoDate(last) && Number.isInteger(duration) && duration >= 1 && duration <= 365) {
    const next = addDays(last, duration);
    box.innerHTML = `Next pickup date: <strong>${formatDateLong(next)}</strong> (${escapeHtml(daysLabel(daysFromToday(next)))})`;
  } else {
    box.textContent = "Enter the last pickup date and duration to see the next pickup date.";
  }
}

function collectPayload() {
  const f = form.elements;
  const payload = {
    customer_name: f.customer_name.value,
    phone_number: f.phone_number.value,
    medicine_name: f.medicine_name.value,
    quantity: f.quantity.value,
    quantity_unit: f.quantity_unit.value,
    pickup_method: currentMethod(),
    notes: f.notes.value,
  };
  if (payload.pickup_method === "manual") {
    payload.next_pickup_date = f.next_pickup_date.value;
  } else {
    payload.last_pickup_date = f.last_pickup_date.value;
    payload.medicine_duration_days = f.medicine_duration_days.value;
  }
  return payload;
}

/* Same rules as validation.py, for instant feedback */
function validate(p) {
  const e = {};
  const name = p.customer_name.trim();
  if (!name) e.customer_name = "Customer name is required.";
  else if (name.length < 2) e.customer_name = "Customer name is too short.";

  const phone = p.phone_number.replace(/[\s\-().]/g, "").replace(/^(\+20|0020)/, "0");
  if (phone && !/^01[0125]\d{8}$/.test(phone)) {
    e.phone_number = "Enter a valid Egyptian mobile number: 01012345678 or +201012345678.";
  }

  if (!p.medicine_name.trim()) e.medicine_name = "Medicine name is required.";

  if (p.quantity === "") e.quantity = "Quantity is required.";
  else if (!(Number(p.quantity) > 0)) e.quantity = "Quantity must be greater than zero.";

  if (!p.quantity_unit) e.quantity_unit = "Choose a unit.";

  if (p.pickup_method === "manual") {
    if (!p.next_pickup_date) e.next_pickup_date = "Next pickup date is required.";
  } else {
    if (!p.last_pickup_date) e.last_pickup_date = "Last pickup date is required.";
    else if (p.last_pickup_date > todayIso()) e.last_pickup_date = "Last pickup date cannot be in the future.";
    const d = Number(p.medicine_duration_days);
    if (p.medicine_duration_days === "") e.medicine_duration_days = "Medicine duration is required.";
    else if (!Number.isInteger(d) || d < 1 || d > 365) e.medicine_duration_days = "Duration must be between 1 and 365 days.";
  }
  return e;
}

function showErrors(errors) {
  FIELD_NAMES.forEach((name) => {
    const holder = form.querySelector(`[data-error-for="${name}"]`);
    if (holder) holder.textContent = errors[name] || "";
    const field = form.querySelector(`[data-field="${name}"]`);
    if (field) field.classList.toggle("invalid", !!errors[name]);
  });
  const first = FIELD_NAMES.find((n) => errors[n]);
  if (first && form.elements[first]?.focus) form.elements[first].focus?.();
}

function setFormAlert(message) {
  $("form-alert").textContent = message || "";
  $("form-alert").hidden = !message;
}

function resetForm() {
  form.reset();
  state.editingId = null;
  $("form-title").textContent = "Add New Medicine Record";
  $("save-label").textContent = "Save Record";
  $("cancel-edit").hidden = true;
  $("edit-banner").hidden = true;
  showErrors({});
  setFormAlert("");
  form.elements.last_pickup_date.max = todayIso();
  syncMethod();
}

function startEdit(id) {
  const r = state.records.find((x) => x.record_id === id);
  if (!r || r.record_status !== "Active") return;
  resetForm();
  state.editingId = id;
  const f = form.elements;
  f.customer_name.value = r.customer_name;
  f.phone_number.value = r.phone_number;
  f.medicine_name.value = r.medicine_name;
  f.quantity.value = r.quantity;
  f.quantity_unit.value = r.quantity_unit;
  f.notes.value = r.notes;

  const calculated = r.last_pickup_date && r.medicine_duration_days;
  form.querySelector(`input[name="pickup_method"][value="${calculated ? "calculate" : "manual"}"]`).checked = true;
  if (calculated) {
    f.last_pickup_date.value = r.last_pickup_date;
    f.medicine_duration_days.value = r.medicine_duration_days;
  } else {
    f.next_pickup_date.value = r.next_pickup_date;
  }
  syncMethod();

  $("form-title").textContent = "Edit Medicine Record";
  $("save-label").textContent = "Update Record";
  $("cancel-edit").hidden = false;
  $("edit-banner").textContent = `Editing ${r.record_id}. Changes to the customer name or phone apply to all of ${r.customer_name}'s records (and no other customer).`;
  $("edit-banner").hidden = false;
  $("form-card").scrollIntoView({ behavior: "smooth", block: "start" });
  f.medicine_name.focus({ preventScroll: true });
}

async function submitForm(event) {
  event.preventDefault();
  setFormAlert("");
  const payload = collectPayload();
  const errors = validate(payload);
  showErrors(errors);
  if (Object.keys(errors).length) return;
  await sendRecord(payload);
}

/* Sends the form. For a NEW record whose phone is already registered,
   Flask answers "customer_confirmation_required" and nothing is saved;
   staff then choose in the dialog and the form is sent again with
   their decision (customer_id OR create_new_customer). */
async function sendRecord(payload) {
  const button = $("save-btn");
  button.disabled = true;
  try {
    const body = state.editingId
      ? await api(`/api/records/${encodeURIComponent(state.editingId)}`,
                  { method: "PUT", body: JSON.stringify(payload) })
      : await api("/api/records", { method: "POST", body: JSON.stringify(payload) });
    showToast(body.message || "Record saved successfully!");
    resetForm();
    await loadRecords();
  } catch (err) {
    if (err.code === "customer_confirmation_required") {
      openMatchDialog(payload, err.details);
      return;
    }
    showErrors(err.errors || {});
    const fieldErrors = Object.keys(err.errors || {}).some((k) => FIELD_NAMES.includes(k));
    if (!fieldErrors) setFormAlert(err.message);
  } finally {
    button.disabled = false;
  }
}

/* ---------------- Existing-customer confirmation ---------------- */

let pendingPayload = null;

function openMatchDialog(payload, details) {
  pendingPayload = payload;
  const several = details.candidates.length > 1;
  $("match-intro").textContent =
    `${details.phone_number} is already registered to ${several ? "these customers" : "this customer"}. ` +
    `You entered the name "${details.entered_name}". Is this medicine for ` +
    `${several ? "one of them" : "the same person"}?`;
  $("match-list").innerHTML = details.candidates.map((c) => {
    const meds = c.active_medicines.length
      ? c.active_medicines.map(escapeHtml).join(", ")
      : "No active medicines";
    return `
      <div class="match-item">
        <span class="avatar">${icon("user")}</span>
        <div class="min0">
          <div class="name">${escapeHtml(c.customer_name)} <span class="muted small">${escapeHtml(c.customer_id)}</span></div>
          <div class="sub">${escapeHtml(c.phone_number)} · ${meds}</div>
        </div>
        <button type="button" class="btn-sm" data-link="${escapeHtml(c.customer_id)}">${icon("link")}Same person</button>
      </div>`;
  }).join("");
  $("match-dialog").showModal();
}

async function resolveMatch(extra) {
  $("match-dialog").close();
  if (!pendingPayload) return;
  const payload = { ...pendingPayload, ...extra };
  pendingPayload = null;
  await sendRecord(payload);
}

/* ---------------- View / Archive ---------------- */

function openView(id) {
  const r = state.records.find((x) => x.record_id === id);
  if (!r) return;
  const rows = [
    ["Record ID", r.record_id],
    ["Customer", `${r.customer_name} (${r.customer_id})`],
    ["Phone", r.phone_number || "—"],
    ["Medicine", r.medicine_name],
    ["Quantity", quantityLabel(r)],
    ["Last pickup", r.last_pickup_date ? formatDate(r.last_pickup_date) : "—"],
    ["Duration", r.medicine_duration_days ? `${r.medicine_duration_days} days` : "—"],
    ["Next pickup", `${formatDateLong(r.next_pickup_date)}${r.record_status === "Active" ? ` · ${daysLabel(r.days_remaining)}` : ""}`],
    ["Status", r.record_status],
    ["Reminder sent", isNotified(r) ? formatDateTime(r.notification_sent_at) : "Not yet for this pickup date"],
    ["Notes", r.notes || "—"],
    ["Created", formatDateTime(r.created_at)],
    ["Last updated", formatDateTime(r.updated_at)],
  ];
  $("view-body").innerHTML = rows
    .map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd>`).join("");
  $("view-dialog").showModal();
}

let archiveTarget = null;

function openArchive(id) {
  const r = state.records.find((x) => x.record_id === id);
  if (!r) return;
  archiveTarget = id;
  $("archive-text").textContent =
    `Archive ${r.medicine_name} for ${r.customer_name}? The record stays in the workbook ` +
    `but will no longer generate reminders. Archived records cannot be edited.`;
  $("archive-dialog").showModal();
}

async function confirmArchive() {
  const id = archiveTarget;
  $("archive-dialog").close();
  if (!id) return;
  try {
    const body = await api(`/api/records/${encodeURIComponent(id)}/archive`, { method: "POST" });
    if (state.editingId === id) resetForm();
    showToast(body.message);
    await loadRecords();
  } catch (err) {
    showToast(err.message, true);
  }
}

/* ---------------- Toast ---------------- */

let toastTimer = null;
function showToast(message, isError = false) {
  const t = $("toast");
  $("toast-text").textContent = message;
  t.classList.toggle("error", isError);
  t.querySelector("use").setAttribute("href", isError ? "#i-alert" : "#i-check");
  t.hidden = false;
  t.classList.remove("run");
  void t.offsetWidth;            // restart the progress-bar animation
  t.classList.add("run");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 4000);
}

/* ---------------- Wire everything up ---------------- */

function init() {
  updateClock();
  setInterval(updateClock, 15000);

  form.addEventListener("submit", submitForm);
  form.querySelectorAll('input[name="pickup_method"]').forEach((r) => r.addEventListener("change", syncMethod));
  form.elements.last_pickup_date.addEventListener("input", updatePreview);
  form.elements.medicine_duration_days.addEventListener("input", updatePreview);
  $("cancel-edit").addEventListener("click", resetForm);

  $("search-input").addEventListener("input", (e) => { state.search = e.target.value; renderTable(); });
  $("show-archived").addEventListener("change", (e) => { state.showArchived = e.target.checked; renderTable(); });

  $("records-body").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-action]");
    if (!btn || btn.disabled) return;
    const { action, id } = btn.dataset;
    if (action === "view") openView(id);
    if (action === "edit") startEdit(id);
    if (action === "archive") openArchive(id);
  });

  document.querySelectorAll("dialog [data-close]").forEach((b) =>
    b.addEventListener("click", () => b.closest("dialog").close()));
  $("archive-confirm").addEventListener("click", confirmArchive);
  $("match-list").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-link]");
    if (btn) resolveMatch({ customer_id: btn.dataset.link });
  });
  $("match-new").addEventListener("click", () => resolveMatch({ create_new_customer: true }));
  $("toast-close").addEventListener("click", () => { $("toast").hidden = true; });

  $("qa-add").addEventListener("click", () => {
    resetForm();
    $("form-card").scrollIntoView({ behavior: "smooth", block: "start" });
    form.elements.customer_name.focus({ preventScroll: true });
  });
  $("qa-search").addEventListener("click", () => {
    $("records-panel").scrollIntoView({ behavior: "smooth", block: "start" });
    $("search-input").focus({ preventScroll: true });
  });
  $("qa-all").addEventListener("click", () => {
    state.search = "";
    $("search-input").value = "";
    renderTable();
    $("records-panel").scrollIntoView({ behavior: "smooth", block: "start" });
  });

  resetForm();
  loadRecords();
  setInterval(loadRecords, 60000);   // pick up changes made from other devices
}

init();
