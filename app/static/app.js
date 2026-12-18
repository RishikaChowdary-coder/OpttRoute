"use strict";

let accessToken = null;
let configuredTimeZone = "Asia/Kolkata";
let cached = { areas: [], warehouses: [], products: [], inventory: [], riders: [], slots: [], orders: [], plans: [] };
let selectedPlanId = null;
let pollTimer = null;

const $ = (selector) => document.querySelector(selector);
const loginPanel = $("#login-panel");
const appPanel = $("#dispatcher-app");
const dateInput = $("#delivery-date");

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function dateInTimeZone(offsetDays = 0) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: configuredTimeZone, year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date());
  const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return new Date(Date.UTC(Number(values.year), Number(values.month) - 1, Number(values.day) + offsetDays))
    .toISOString().slice(0, 10);
}

function formatLocalTime(value) {
  return new Intl.DateTimeFormat("en-IN", {
    hour: "2-digit", minute: "2-digit", timeZone: configuredTimeZone,
  }).format(new Date(value));
}

function showToast(message, isError = false) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.style.background = isError ? "#7e322e" : "#203e32";
  toast.classList.add("show");
  window.setTimeout(() => toast.classList.remove("show"), 3200);
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  if (options.body !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers });
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) {
    const message = typeof payload === "object" ? payload.detail || JSON.stringify(payload) : payload;
    if (response.status === 401) signOut("Session expired. Sign in again.");
    throw new Error(message || `Request failed (${response.status})`);
  }
  return payload;
}

function signOut(message = "") {
  accessToken = null;
  cached = { areas: [], warehouses: [], products: [], inventory: [], riders: [], slots: [], orders: [], plans: [] };
  appPanel.classList.add("hidden");
  $("#logout-button").classList.add("hidden");
  loginPanel.classList.remove("hidden");
  if (message) $("#login-message").textContent = message;
}

function setPlanningState(label, message = "", busy = false) {
  $("#planning-status").textContent = label;
  $("#planning-message").textContent = message;
  $("#planning-progress").classList.toggle("hidden", !busy);
  $("#plan-button").disabled = busy;
}

function weekdayIndex(dateString) {
  const [year, month, day] = dateString.split("-").map(Number);
  const value = new Date(Date.UTC(year, month - 1, day));
  return Number.isNaN(value.getTime()) ? null : (value.getUTCDay() + 6) % 7;
}

function statusPill(status) {
  return `<span class="status-label ${escapeHtml(status)}">${escapeHtml(String(status).replaceAll("_", " "))}</span>`;
}

async function loadDashboard() {
  if (!accessToken) return;
  const deliveryDate = dateInput.value;
  try {
    const [areas, warehouses, riders, slots, inventory, orders, plans, products] = await Promise.all([
      api("/api/v1/areas"), api("/api/v1/warehouses"), api("/api/v1/riders"),
      api("/api/v1/delivery-slots"), api("/api/v1/inventory"),
      api(`/api/v1/orders?delivery_date=${encodeURIComponent(deliveryDate)}`),
      api(`/api/v1/planning/plans?delivery_date=${encodeURIComponent(deliveryDate)}`),
      api("/api/v1/products"),
    ]);
    cached = { areas, warehouses, riders, slots, inventory, orders, plans, products };
    renderSummary();
    renderCoverage();
    renderRiders();
    renderOrders();
    renderVersions();
    if (selectedPlanId && plans.some((plan) => plan.id === selectedPlanId)) await loadPlan(selectedPlanId);
    else if (plans.length) await loadPlan(plans[0].id);
    else {
      selectedPlanId = null;
      $("#plan-detail-panel").classList.add("hidden");
    }
  } catch (error) {
    showToast(error.message, true);
  }
}

function renderSummary() {
  const latest = cached.plans[0];
  const weekday = weekdayIndex(dateInput.value);
  const registered = new Set(cached.riders.filter((rider) => rider.active && rider.availability.some(
    (availability) => availability.available && availability.weekday === weekday)).map((rider) => rider.id));
  $("#metric-orders").textContent = cached.orders.length;
  $("#metric-order-note").textContent = `${cached.orders.filter((order) => order.status === "locked").length} locked · ${cached.orders.filter((order) => order.status === "draft").length} draft`;
  $("#metric-riders").textContent = registered.size;
  $("#metric-warehouses").textContent = cached.warehouses.filter((warehouse) => warehouse.active).length;
  $("#metric-attention").textContent = latest ? latest.unassigned_orders : "—";
}

function renderCoverage() {
  $("#coverage-count").textContent = `${cached.areas.length} areas`;
  if (!cached.areas.length) {
    $("#coverage-table").innerHTML = '<p class="empty-state">No operating areas configured.</p>';
    return;
  }
  const rows = cached.areas.map((area) => {
    const serving = cached.warehouses.filter((warehouse) => warehouse.active && warehouse.area_ids.includes(area.id));
    const stock = serving.flatMap((warehouse) => cached.inventory.filter((row) => row.warehouse_id === warehouse.id)
      .map((row) => `${cached.products.find((product) => product.id === row.product_id)?.name || "SKU"}: ${row.available} available`));
    return `<tr><td><strong>${escapeHtml(area.name)}</strong><span class="subline">${escapeHtml(area.city)}</span></td><td>${serving.length ? serving.map((warehouse) => `<span class="slot-tag">${escapeHtml(warehouse.name)}</span>`).join(" ") : '<span class="status-label failed">No warehouse</span>'}<span class="subline">${escapeHtml(stock.join(" · ") || "No inventory recorded")}</span></td></tr>`;
  }).join("");
  $("#coverage-table").innerHTML = `<table class="data-table"><thead><tr><th>Delivery area</th><th>Warehouse coverage · available stock</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderRiders() {
  const weekday = weekdayIndex(dateInput.value);
  const active = cached.riders.filter((rider) => rider.active);
  $("#rider-count").textContent = `${active.length} active`;
  if (!active.length) {
    $("#rider-list").innerHTML = '<p class="empty-state">No riders configured.</p>';
    return;
  }
  $("#rider-list").innerHTML = active.map((rider) => {
    const avail = rider.availability.filter((row) => row.weekday === weekday);
    const tags = avail.length ? avail.map((row) => {
      const slot = cached.slots.find((item) => item.id === row.slot_id);
      return `<span class="slot-tag ${row.available ? "" : "unavailable"}">${escapeHtml(slot?.name || "Slot")}${row.available ? "" : " · away"}</span>`;
    }).join("") : '<span class="slot-tag unavailable">No registered slots</span>';
    return `<article class="rider-row"><div><div class="rider-name">${escapeHtml(rider.display_name)}</div><div class="rider-meta">${(rider.max_weight_grams / 1000).toFixed(1)} kg · ${(rider.max_volume_ml / 1000).toFixed(1)} L capacity</div></div><div class="rider-slots">${tags}</div></article>`;
  }).join("");
}

function renderOrders() {
  $("#queue-count").textContent = `${cached.orders.length} orders`;
  if (!cached.orders.length) {
    $("#orders-table").innerHTML = '<p class="empty-state">No orders for this date. Generate orders from active subscriptions first.</p>';
    return;
  }
  const rows = cached.orders.map((order) => {
    const items = order.lines.map((line) => `${line.quantity} × ${line.product_name}`).join(", ");
    const warehouse = cached.warehouses.find((item) => item.id === order.assigned_warehouse_id)?.name || "Unassigned";
    return `<tr><td><strong>#${order.id}</strong><span class="subline">${escapeHtml(order.area_name || "Area pending")}</span></td><td>${escapeHtml(order.address_text)}${order.landmark ? `<span class="subline">${escapeHtml(order.landmark)}</span>` : ""}</td><td>${escapeHtml(items)}</td><td>${escapeHtml(cached.slots.find((slot) => slot.id === order.slot_id)?.name || "Slot")}</td><td>${escapeHtml(warehouse)}</td><td>${statusPill(order.status)}</td></tr>`;
  }).join("");
  $("#orders-table").innerHTML = `<table class="data-table"><thead><tr><th>Order</th><th>Delivery address</th><th>Items</th><th>Slot</th><th>Warehouse</th><th>Status</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderVersions() {
  if (!cached.plans.length) {
    $("#versions-table").innerHTML = '<p class="empty-state">No saved plan versions. Generate a plan after the cutoff.</p>';
    return;
  }
  const rows = cached.plans.map((plan) => `<tr><td><strong>Version ${plan.version_number}</strong><span class="subline">${escapeHtml(plan.solver_status)}</span></td><td>${statusPill(plan.status)}</td><td>${plan.assigned_orders} / ${plan.total_orders}<span class="subline">${plan.unassigned_orders} need attention</span></td><td>${plan.total_distance_units.toLocaleString("en-IN")} ${escapeHtml(plan.distance_unit)}<span class="subline">${plan.total_route_minutes} route minutes</span></td><td><button class="button button-secondary" type="button" data-plan-id="${plan.id}">Inspect</button></td></tr>`).join("");
  $("#versions-table").innerHTML = `<table class="data-table versions-table"><thead><tr><th>Version</th><th>State</th><th>Assigned</th><th>Plan objective metrics</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
}

async function loadPlan(planId) {
  const plan = await api(`/api/v1/planning/plans/${planId}`);
  selectedPlanId = plan.id;
  renderPlan(plan);
}

function renderPlan(plan) {
  $("#plan-detail-panel").classList.remove("hidden");
  $("#plan-title").textContent = `Version ${plan.version_number} · ${plan.delivery_date}`;
  $("#plan-subtitle").textContent = `${plan.travel_provider} · ${plan.solver_status}`;
  $("#plan-state").textContent = plan.status;
  const metrics = [
    ["Orders", `${plan.assigned_orders} / ${plan.total_orders}`],
    ["Unassigned", String(plan.unassigned_orders)],
    ["Route distance", `${plan.total_distance_units.toLocaleString("en-IN")} ${plan.distance_unit}`],
    ["Route duration", `${plan.total_route_minutes} min`],
    ["Routes", String(plan.routes.length)],
  ];
  $("#plan-metrics").innerHTML = metrics.map(([label, value]) => `<div class="plan-metric"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`).join("");
  const exceptions = plan.unassigned.map((entry) => `<article class="exception-card"><div><strong>Order #${entry.order_id} · ${escapeHtml(entry.explanation)}</strong><p>Review inventory, area coverage, rider availability, and slot constraints, then regenerate the plan.</p><div class="exception-code">${escapeHtml(entry.reason_code)} · ${escapeHtml(JSON.stringify(entry.details))}</div></div></article>`).join("");
  $("#unassigned-list").innerHTML = exceptions;
  const canApprove = plan.status === "draft" && plan.unassigned_orders === 0 && plan.total_orders > 0;
  $("#approve-button").classList.toggle("hidden", !canApprove);
  const activeRiders = cached.riders.filter((rider) => rider.active);
  $("#route-list").innerHTML = plan.routes.length ? plan.routes.map((route) => {
    const riderOptions = activeRiders.map((rider) => `<option value="${rider.id}" ${rider.id === route.rider_id ? "selected" : ""}>${escapeHtml(rider.display_name)} · ${rider.max_weight_grams / 1000} kg</option>`).join("");
    const stops = route.stops.map((stop) => `<li class="stop-row"><span class="stop-number">${stop.sequence}</span><div class="stop-main"><strong>Order #${stop.order_id} · ${escapeHtml(stop.area || "Area")}</strong><p>${escapeHtml(stop.address)}${stop.landmark ? ` · ${escapeHtml(stop.landmark)}` : ""}</p><div class="stop-items">${stop.items.map((item) => `${item.quantity} × ${escapeHtml(item.name)}`).join(" · ")}</div></div><span class="stop-time">${formatLocalTime(stop.planned_arrival)}</span></li>`).join("");
    const absenceRiderOptions = activeRiders.filter((rider) => rider.id !== route.rider_id).map((rider) => `<option value="${rider.id}">${escapeHtml(rider.display_name)} · ${rider.max_weight_grams / 1000} kg</option>`).join("");
    const override = plan.status === "draft" ? `<form class="route-control" data-route-id="${route.id}"><select name="rider_id" aria-label="Replacement rider">${riderOptions}</select><input name="reason" minlength="5" maxlength="500" placeholder="Override reason (required)" required><button class="button button-secondary" type="submit">Override rider</button></form>` : plan.status === "approved" || plan.status === "published" ? `<form class="route-control" data-absence-route-id="${route.id}"><select name="replacement_rider_id" aria-label="Replacement rider" required>${absenceRiderOptions}</select><input name="reason" minlength="5" maxlength="500" placeholder="Absence reason (required)" required><button class="button button-secondary" type="submit">Create replacement version</button></form>` : "";
    return `<article class="route-card"><header class="route-card-header"><div><div class="route-heading">${escapeHtml(route.slot_name)} · ${escapeHtml(route.warehouse_name)}<small>${escapeHtml(route.rider_name)} · ${formatLocalTime(route.departure_local)}–${formatLocalTime(route.return_local)}</small></div>${override}</div><div class="route-stats"><span>${route.stop_count} stops</span><span>${route.total_distance_units.toLocaleString("en-IN")} ${escapeHtml(plan.distance_unit)}</span><span>${route.total_weight_grams.toLocaleString("en-IN")} g</span><span>${route.total_volume_ml.toLocaleString("en-IN")} ml</span></div></header><ol class="stops-list">${stops}</ol></article>`;
  }).join("") : '<p class="empty-state">This plan contains no feasible routes. Review the unassigned diagnostics.</p>';
}

async function runPlanning() {
  const deliveryDate = dateInput.value;
  setPlanningState("Locking", "Checking cutoff and locking draft orders…", true);
  try {
    let lockResult;
    try {
      lockResult = await api(`/api/v1/orders/lock?delivery_date=${encodeURIComponent(deliveryDate)}`, { method: "POST" });
    } catch (error) {
      throw new Error(`Could not lock orders: ${error.message}`);
    }
    setPlanningState("Queued", `${lockResult.locked} draft order(s) locked. Starting optimizer…`, true);
    const job = await api("/api/v1/planning/jobs", { method: "POST", body: JSON.stringify({ delivery_date: deliveryDate }) });
    setPlanningState("Optimizing", `Planning job #${job.id} is running.`, true);
    let result = job;
    for (let attempt = 0; attempt < 45 && ["pending", "running"].includes(result.status); attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 900));
      result = await api(`/api/v1/planning/jobs/${job.id}`);
    }
    if (result.status !== "succeeded") throw new Error(result.error_detail || `Planning job ended with status ${result.status}`);
    setPlanningState("Plan ready", "Inspect the saved route version and resolve any exceptions.", false);
    selectedPlanId = result.result_plan_version_id;
    await loadDashboard();
    await loadPlan(selectedPlanId);
    showToast("Planning job completed.");
  } catch (error) {
    setPlanningState("Needs attention", error.message, false);
    showToast(error.message, true);
  }
}

async function approveSelectedPlan() {
  if (!selectedPlanId) return;
  try {
    const plan = await api(`/api/v1/planning/plans/${selectedPlanId}/approve`, { method: "POST" });
    renderPlan(plan);
    await loadDashboard();
    await loadPlan(plan.id);
    showToast("Plan approved.");
  } catch (error) {
    showToast(error.message, true);
  }
}

async function handleRouteOverride(event) {
  const form = event.target.closest("form[data-route-id]");
  if (!form) return;
  event.preventDefault();
  const values = new FormData(form);
  try {
    const plan = await api(`/api/v1/planning/routes/${form.dataset.routeId}/rider-override`, {
      method: "POST",
      body: JSON.stringify({ rider_id: Number(values.get("rider_id")), reason: values.get("reason") }),
    });
    renderPlan(plan);
    showToast("Rider assignment updated and audited.");
  } catch (error) {
    showToast(error.message, true);
  }
}

async function handleAbsenceImpact(event) {
  const form = event.target.closest("form[data-absence-route-id]");
  if (!form) return;
  event.preventDefault();
  const reason = new FormData(form).get("reason");
  try {
    const plan = await api(`/api/v1/planning/routes/${form.dataset.absenceRouteId}/replan`, {
      method: "POST", body: JSON.stringify({ replacement_rider_id: Number(new FormData(form).get("replacement_rider_id")), reason }),
    });
    selectedPlanId = plan.id;
    await loadDashboard();
    await loadPlan(plan.id);
    showToast(`Replacement version ${plan.version_number} created as a draft. Completed stops are preserved.`);
  } catch (error) { showToast(error.message, true); }
}

async function login(event) {
  event.preventDefault();
  const message = $("#login-message");
  message.textContent = "Signing in…";
  try {
    const response = await fetch("/api/v1/auth/token", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: $("#email-input").value, password: $("#password-input").value }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Sign in failed");
    if (result.user.role !== "dispatcher") throw new Error("This workspace requires a dispatcher account.");
    accessToken = result.access_token;
    const health = await api("/health");
    configuredTimeZone = health.timezone || configuredTimeZone;
    setTodayAndHeader();
    loginPanel.classList.add("hidden");
    appPanel.classList.remove("hidden");
    $("#logout-button").classList.remove("hidden");
    $("#welcome-copy").textContent = `Welcome, ${result.user.display_name}. Review capacity, generate a plan, and resolve exceptions.`;
    message.textContent = "";
    await loadDashboard();
  } catch (error) {
    message.textContent = error.message;
  }
}

function setTodayAndHeader() {
  dateInput.value = dateInTimeZone(1);
  $("#header-date").textContent = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeZone: configuredTimeZone }).format(new Date());
}

document.addEventListener("DOMContentLoaded", () => {
  setTodayAndHeader();
  $("#login-form").addEventListener("submit", login);
  $("#logout-button").addEventListener("click", () => signOut());
  $("#refresh-button").addEventListener("click", loadDashboard);
  $("#delivery-date").addEventListener("change", () => { selectedPlanId = null; loadDashboard(); });
  $("#plan-button").addEventListener("click", runPlanning);
  $("#approve-button").addEventListener("click", approveSelectedPlan);
  $("#versions-table").addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-plan-id]");
    if (!button) return;
    try { await loadPlan(Number(button.dataset.planId)); }
    catch (error) { showToast(error.message, true); }
  });
  $("#route-list").addEventListener("submit", handleRouteOverride);
  $("#route-list").addEventListener("submit", handleAbsenceImpact);
});
