"use strict";
let token = null;
let routes = [];
let configuredTimeZone = "Asia/Kolkata";
const $ = (selector) => document.querySelector(selector);
const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("Authorization", `Bearer ${token}`);
  if (options.body) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers });
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Request failed");
  return data;
}

function render() {
  if (!routes.length) { $("#routes").innerHTML = '<article class="route empty">No approved route is assigned to you for this date.</article>'; return; }
  $("#routes").innerHTML = routes.map((route) => `<article class="route"><div class="route-head"><div><strong>${escapeHtml(route.slot)} · ${escapeHtml(route.delivery_date)}</strong><small>Plan version ${route.plan_version} · ${escapeHtml(route.departure)} to ${escapeHtml(route.return)}</small></div></div><p class="warehouse">Start at ${escapeHtml(route.warehouse)} · ${escapeHtml(route.warehouse_address)}</p>${route.stops.map((stop) => {
    const terminal = stop.status === "completed" || stop.status === "failed";
    const items = stop.items.map((item) => `${item.quantity} × ${escapeHtml(item.name)} (${escapeHtml(item.unit)})`).join(" · ");
    return `<section class="stop"><div class="stop-title"><span class="number">${stop.sequence}</span><strong>Order #${stop.order_id}</strong><span class="arrival">${new Intl.DateTimeFormat("en-IN", {hour:"2-digit",minute:"2-digit",timeZone:configuredTimeZone}).format(new Date(stop.planned_arrival))}</span></div><p class="address">${escapeHtml(stop.address)}</p>${stop.landmark ? `<p class="extra">Landmark: ${escapeHtml(stop.landmark)}</p>` : ""}${stop.instructions ? `<p class="extra">Instructions: ${escapeHtml(stop.instructions)}</p>` : ""}<p class="items">${items}</p>${terminal ? `<p class="terminal ${stop.status === "failed" ? "bad" : ""}">${stop.status === "completed" ? "Delivered" : `Delivery failed${stop.note ? ` · ${escapeHtml(stop.note)}` : ""}`}</p>` : `<label class="note">Failure note (required if delivery fails)<input data-note-for="${stop.stop_id}" maxlength="500" placeholder="Reason for failed delivery"></label><div class="actions"><a class="navigate" href="${escapeHtml(stop.navigation_url)}" target="_blank" rel="noopener noreferrer">Navigate</a><button class="complete" data-stop="${stop.stop_id}" data-outcome="completed">Delivered</button><button class="failed" data-stop="${stop.stop_id}" data-outcome="failed">Failed</button></div>`}</section>`;
  }).join("")}</article>`).join("");
}

async function loadRoutes() {
  const day = $("#delivery-date").value;
  try { const result = await api(`/api/v1/rider/route?delivery_date=${encodeURIComponent(day)}`); routes = result.routes; configuredTimeZone = result.timezone || configuredTimeZone; $("#hello").textContent = `Hello, ${result.rider}`; render(); $("#status").textContent = ""; }
  catch (error) { $("#status").textContent = error.message; }
}

async function submitOutcome(button) {
  const stopId = Number(button.dataset.stop);
  const outcome = button.dataset.outcome;
  const note = document.querySelector(`[data-note-for="${stopId}"]`).value.trim();
  if (outcome === "failed" && !note) { $("#status").textContent = "Add a short reason before marking a delivery failed."; return; }
  const storageKey = `optroute-pending-event-${stopId}`;
  let pending;
  try { pending = JSON.parse(localStorage.getItem(storageKey) || "null"); } catch { pending = null; }
  if (!pending || pending.outcome !== outcome || pending.note !== (note || null)) {
    pending = { client_event_id: crypto.randomUUID(), outcome, note: note || null, occurred_at: new Date().toISOString() };
    localStorage.setItem(storageKey, JSON.stringify(pending));
  }
  button.disabled = true;
  try { await api(`/api/v1/rider/stops/${stopId}/events`, {method:"POST", body:JSON.stringify(pending)}); localStorage.removeItem(storageKey); await loadRoutes(); }
  catch (error) { button.disabled = false; $("#status").textContent = `${error.message}. Retry the same action to safely resend.`; }
}

$("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault(); $("#login-message").textContent = "Signing in…";
  try {
    const response = await fetch("/api/v1/auth/token", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({email:$("#email").value,password:$("#password").value})});
    const data = await response.json(); if (!response.ok) throw new Error(data.detail || "Sign in failed");
    if (data.user.role !== "rider") throw new Error("Sign in with a rider account.");
    token = data.access_token; $("#login").classList.add("hidden"); $("#workspace").classList.remove("hidden"); $("#signout").classList.remove("hidden");
    const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1); $("#delivery-date").value = tomorrow.toLocaleDateString("en-CA", {timeZone:"Asia/Kolkata"}); await loadRoutes();
  } catch (error) { $("#login-message").textContent = error.message; }
});
$("#delivery-date").addEventListener("change", loadRoutes);
$("#routes").addEventListener("click", (event) => { const button = event.target.closest("button[data-stop]"); if (button) submitOutcome(button); });
$("#signout").addEventListener("click", () => { token = null; routes = []; $("#workspace").classList.add("hidden"); $("#signout").classList.add("hidden"); $("#login").classList.remove("hidden"); $("#routes").replaceChildren(); });
