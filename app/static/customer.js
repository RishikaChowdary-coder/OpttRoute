"use strict";
let token = null;
const $ = (selector) => document.querySelector(selector);
const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
async function loadOrders() {
  try {
    const response = await fetch(`/api/v1/customer/orders?delivery_date=${encodeURIComponent($("#delivery-date").value)}`, {headers:{Authorization:`Bearer ${token}`}});
    const data = await response.json(); if (!response.ok) throw new Error(data.detail || "Could not load orders");
    $("#hello").textContent = `Hello, ${data.customer}`;
    $("#orders").innerHTML = data.orders.length ? data.orders.map((order) => `<article class="card"><div class="route-head"><div><strong>Order #${order.order_id}</strong><small>${escapeHtml(order.delivery_date)} · ${escapeHtml(order.slot)}</small></div><span class="status-label ${escapeHtml(order.status)}">${escapeHtml(order.status.replaceAll("_", " "))}</span></div><p class="items">${order.items.map((item) => `${item.quantity} × ${escapeHtml(item.name)} (${escapeHtml(item.unit)})`).join(" · ")}</p>${order.eta_from ? `<p class="terminal">Estimated arrival: ${new Intl.DateTimeFormat("en-IN", {hour:"2-digit",minute:"2-digit",timeZone:data.timezone}).format(new Date(order.eta_from))}–${new Intl.DateTimeFormat("en-IN", {hour:"2-digit",minute:"2-digit",timeZone:data.timezone}).format(new Date(order.eta_to))}</p><p class="extra">${escapeHtml(order.eta_note)}</p>` : ""}</article>`).join("") : '<article class="card empty">No orders found for this date.</article>';
    $("#status").textContent = "";
  } catch (error) { $("#status").textContent = error.message; }
}
$("#login-form").addEventListener("submit", async (event) => {
  event.preventDefault(); $("#login-message").textContent = "Signing in…";
  try {
    const response = await fetch("/api/v1/auth/token", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({email:$("#email").value,password:$("#password").value})});
    const data = await response.json(); if (!response.ok) throw new Error(data.detail || "Sign in failed");
    if (data.user.role !== "customer") throw new Error("Sign in with a customer account.");
    token = data.access_token; $("#login").classList.add("hidden"); $("#workspace").classList.remove("hidden"); $("#signout").classList.remove("hidden");
    const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1); $("#delivery-date").value = tomorrow.toLocaleDateString("en-CA", {timeZone:"Asia/Kolkata"}); await loadOrders();
  } catch (error) { $("#login-message").textContent = error.message; }
});
$("#delivery-date").addEventListener("change", loadOrders);
$("#signout").addEventListener("click", () => { token = null; $("#workspace").classList.add("hidden"); $("#signout").classList.add("hidden"); $("#login").classList.remove("hidden"); $("#orders").replaceChildren(); });
