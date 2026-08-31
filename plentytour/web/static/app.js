/* PlentyTour - Weboberflaeche */
"use strict";

const DAY_NAMES = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
const COLORS = { A: "#d64545", B: "#e08b1f", C: "#3f9142", D: "#7a8794" };
const ROUTE_COLORS = ["#1f6feb", "#c2410c", "#0f766e", "#7c3aed", "#b91c1c", "#065f46", "#a16207"];

const state = {
  settings: null,
  routing: null,
  customers: [],
  plan: null,
  activeDay: 0,
  markers: new Map(),
  routeLayer: null,
  routeToken: 0,
  customerLayer: null,
  map: null,
};

/* ------------------------------------------------------------------ Helfer */
async function api(path, options = {}) {
  const opts = Object.assign({ headers: {} }, options);
  if (opts.body && !(opts.body instanceof FormData)) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const response = await fetch(path, opts);
  if (!response.ok) {
    let detail = response.statusText;
    try { detail = (await response.json()).detail || detail; } catch (_) {}
    throw new Error(detail);
  }
  return response.status === 204 ? null : response.json();
}

function toast(message, ms = 2600) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => { el.hidden = true; }, ms);
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key === "html") node.innerHTML = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== null && value !== undefined) node.setAttribute(key, value);
  }
  for (const child of [].concat(children)) if (child) node.append(child);
  return node;
}

function hours(minutes) {
  const m = Math.round(minutes || 0);
  return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")} h`;
}

function openModal(content) {
  document.getElementById("modal-content").replaceChildren(content);
  document.getElementById("modal").hidden = false;
}
function closeModal() { document.getElementById("modal").hidden = true; }

/* -------------------------------------------------------------------- Karte */
function initMap() {
  if (typeof L === "undefined") {   // Karte optional: Listen funktionieren auch ohne
    document.getElementById("map").innerHTML =
      '<p class="small" style="padding:16px">Kartenbibliothek nicht geladen.</p>';
    return false;
  }
  state.map = L.map("map", { zoomControl: true }).setView([48.21, 16.37], 8);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap",
  }).addTo(state.map);
  state.customerLayer = L.layerGroup().addTo(state.map);
  state.routeLayer = L.layerGroup().addTo(state.map);
  return true;
}

function drawCustomers() {
  if (!state.map) return;
  state.customerLayer.clearLayers();
  state.markers.clear();
  for (const customer of state.customers) {
    if (customer.lat === null || customer.lon === null) continue;
    const marker = L.circleMarker([customer.lat, customer.lon], {
      radius: customer.rating === "A" ? 7 : 5,
      color: "#fff", weight: 1,
      fillColor: COLORS[customer.rating] || COLORS.D,
      fillOpacity: 0.9,
    });
    marker.bindPopup(
      `<b>${customer.name}</b><br>${customer.address || ""}<br>` +
      `Einstufung ${customer.rating} &middot; Intervall ${customer.visit_interval_days} Tage<br>` +
      `Letzter Besuch: ${customer.last_visit || "nie"}`
    );
    marker.on("click", () => showCustomer(customer.id));
    marker.addTo(state.customerLayer);
    state.markers.set(customer.id, marker);
  }
}

async function drawRoute(dayIndex) {
  if (!state.map) return;
  // Mehrfachaufrufe (Plan gerendert + Tag aufgeklappt) duerfen sich nicht ueberlagern
  const token = ++state.routeToken;
  state.routeLayer.clearLayers();
  if (!state.plan || !state.plan.days[dayIndex]) return;
  const day = state.plan.days[dayIndex];
  const stops = day.stops.filter((s) => s.lat !== null);
  if (stops.length < 2) return;
  const color = ROUTE_COLORS[dayIndex % ROUTE_COLORS.length];
  const direct = stops.map((s) => [s.lat, s.lon]);

  // Zuerst die direkte Verbindung zeichnen, damit sofort etwas zu sehen ist,
  // danach - falls ein Routing-Dienst da ist - durch den Strassenverlauf ersetzen.
  let line = L.polyline(direct, { color, weight: 3, opacity: 0.5, dashArray: "6 6" }).addTo(state.routeLayer);
  try {
    const geo = await api(`/api/plan/${state.plan.id}/days/${day.id}/geometry`);
    if (token !== state.routeToken) return;   // inzwischen anderer Tag gewaehlt
    if (geo.source === "route" && geo.coordinates.length > 1) {
      state.routeLayer.removeLayer(line);
      line = L.polyline(geo.coordinates, { color, weight: 4, opacity: 0.85 }).addTo(state.routeLayer);
    }
  } catch (_) { /* Karte bleibt bei der direkten Verbindung */ }
  if (token !== state.routeToken) return;

  stops.forEach((stop, index) => {
    L.marker([stop.lat, stop.lon], {
      icon: L.divIcon({
        className: "",
        html: `<div style="background:${color};color:#fff;border-radius:50%;width:22px;height:22px;
               display:grid;place-items:center;font:700 11px sans-serif;border:2px solid #fff">${index}</div>`,
        iconSize: [22, 22], iconAnchor: [11, 11],
      }),
    }).bindPopup(`<b>${stop.label}</b><br>${stop.arrival}-${stop.departure}<br>${stop.address || ""}`)
      .addTo(state.routeLayer);
  });
  state.map.fitBounds(line.getBounds(), { padding: [30, 30] });
}

/* --------------------------------------------------------------- Tourenplan */
function renderPlan(data, unplanned) {
  state.plan = data;
  const list = document.getElementById("plan-days-list");
  list.replaceChildren();
  const csv = document.getElementById("link-csv");
  const ics = document.getElementById("link-ics");
  if (!data) {
    list.append(el("p", { class: "small", text: "Noch kein Plan berechnet." }));
    csv.hidden = ics.hidden = true;
    return;
  }
  csv.href = `/api/plan/${data.id}/export.csv`; csv.hidden = false;
  ics.href = `/api/plan/${data.id}/export.ics`; ics.hidden = false;

  const stats = data.stats || {};
  const routing = state.routing || {};
  const source = routing.configured
    ? `Fahrzeiten via ${routing.provider.toUpperCase()}`
    : "Fahrzeiten geschaetzt (kein Routing-Dienst)";
  document.getElementById("plan-stats").textContent =
    `${stats.visits || 0} Besuche an ${stats.days || 0} Tagen · ` +
    `${hours(stats.drive_minutes)} Fahrt (${stats.drive_km || 0} km) · ` +
    `Fahrtanteil ${Math.round((stats.drive_share || 0) * 100)} % · ` +
    `Ø ${stats.avg_visits_per_day || 0} Besuche/Tag · ${source}`;

  data.days.forEach((day, index) => {
    const box = el("details", { class: "day", open: index === 0 ? "" : null });
    const date = new Date(day.date + "T00:00:00");
    box.append(el("summary", {}, [
      el("span", { text: `${DAY_NAMES[(date.getDay() + 6) % 7]}, ${date.toLocaleDateString("de-AT")}`,
                   style: "font-weight:600;color:var(--text)" }),
      el("span", { text: `${day.visit_count} Besuche · ${hours(day.drive_minutes)} / ${day.drive_km} km` }),
    ]));
    box.addEventListener("toggle", () => { if (box.open) { state.activeDay = index; drawRoute(index); } });
    for (const stop of day.stops) {
      const rating = stop.customer_id
        ? (state.customers.find((c) => c.id === stop.customer_id) || {}).rating || "x"
        : "x";
      const meta = stop.kind === "visit" || stop.kind === "appointment"
        ? `${stop.drive_minutes} min / ${stop.drive_km} km` + (stop.urgency_days > 0 ? ` · +${stop.urgency_days} T` : "")
        : "";
      const row = el("div", { class: "stop", onclick: () => {
        if (stop.customer_id) showCustomer(stop.customer_id);
        if (stop.lat && state.map) state.map.setView([stop.lat, stop.lon], 13);
      } }, [
        el("div", { class: "time", text: `${stop.arrival}–${stop.departure}` }),
        el("div", { class: `badge ${["A", "B", "C", "D"].includes(rating) ? rating : "x"}`,
                    text: stop.kind === "visit" ? rating : (stop.kind === "appointment" ? "T" : "·") }),
        el("div", {}, [
          el("div", { class: "name", text: stop.label }),
          el("div", { class: "meta", text: stop.address || "" }),
        ]),
        el("div", { class: "meta", text: meta }),
      ]);
      box.append(row);
    }
    list.append(box);
  });

  const box = document.getElementById("unplanned-box");
  const target = document.getElementById("unplanned-list");
  target.replaceChildren();
  if (unplanned && unplanned.length) {
    box.hidden = false;
    document.getElementById("unplanned-count").textContent = unplanned.length;
    for (const item of unplanned.slice(0, 100)) {
      target.append(el("div", { class: "list-row", onclick: () => showCustomer(item.customer_id) }, [
        el("div", {}, [el("div", { text: item.name }), el("div", { class: "sub", text: item.reason })]),
        el("div", { class: "sub", text: `faellig ${item.due_date}` }),
      ]));
    }
  } else {
    box.hidden = true;
  }
  drawRoute(0);
}

async function generatePlan() {
  const button = document.getElementById("btn-plan");
  button.disabled = true;
  button.textContent = "berechne …";
  try {
    const payload = {
      start_date: document.getElementById("plan-start").value || null,
      days: Number(document.getElementById("plan-days").value) || 10,
      max_stops_per_day: Number(document.getElementById("plan-stops").value) || 12,
      territory: document.getElementById("plan-territory").value || null,
    };
    const data = await api("/api/plan", { method: "POST", body: payload });
    renderPlan(data.plan, data.unplanned);
    if (data.conflicts && data.conflicts.length) {
      toast(`${data.conflicts.length} Fixtermin(e) nicht erreichbar: ` +
            data.conflicts.map((c) => `${c.date} ${c.start_time} ${c.title}`).join(", "), 8000);
    } else {
      toast(data.plan ? "Tourenplan erstellt" : (data.stats.error || "Kein Plan moeglich"));
    }
    loadStats();
  } catch (error) {
    toast("Fehler: " + error.message, 5000);
  } finally {
    button.disabled = false;
    button.textContent = "Route berechnen";
  }
}

/* ------------------------------------------------------------------- Kunden */
async function loadCustomers(query = "") {
  state.customers = await api("/api/customers?limit=2000" + (query ? `&q=${encodeURIComponent(query)}` : ""));
  drawCustomers();
  const list = document.getElementById("cust-list");
  list.replaceChildren();
  for (const customer of state.customers) {
    list.append(el("div", { class: "list-row", onclick: () => showCustomer(customer.id) }, [
      el("div", {}, [
        el("div", { text: customer.name }),
        el("div", { class: "sub", text: `${customer.zip} ${customer.city} · ${customer.rating} · ${customer.visit_interval_days} T` }),
      ]),
      el("div", { class: "sub", text: customer.last_visit ? `zuletzt ${customer.last_visit}` : "nie besucht" }),
    ]));
  }
}

const CUSTOMER_FIELDS = [
  ["name", "Name", "text"], ["external_id", "Kundennummer", "text"],
  ["contact", "Ansprechpartner", "text"], ["phone", "Telefon", "text"],
  ["email", "E-Mail", "text"], ["street", "Strasse", "text"],
  ["zip", "PLZ", "text"], ["city", "Ort", "text"], ["country", "Land", "text"],
  ["lat", "Breitengrad", "number"], ["lon", "Laengengrad", "number"],
  ["rating", "Einstufung (A-D)", "text"], ["potential", "Potenzial", "number"],
  ["visit_interval_days", "Besuchsintervall (Tage)", "number"],
  ["min_interval_days", "Mindestabstand (Tage)", "number"],
  ["visit_minutes", "Besuchsdauer (min)", "number"],
  ["last_visit", "Letzter Besuch", "date"],
  ["not_before", "Nicht vor", "date"], ["not_after", "Nicht nach", "date"],
  ["territory", "Gebiet", "text"], ["tags", "Tags", "text"],
];

function customerForm(customer) {
  const form = el("form", { class: "form" });
  form.append(el("h3", { text: customer.id ? customer.name : "Neuer Kunde" }));
  for (const [key, label, type] of CUSTOMER_FIELDS) {
    const value = customer[key] === null || customer[key] === undefined ? "" : customer[key];
    form.append(el("label", { text: label }, [el("input", { name: key, type, value, step: type === "number" ? "any" : null })]));
  }
  for (const [key, label] of [["active", "aktiv"], ["plannable", "planbar"], ["must_visit", "Pflichtbesuch"], ["one_time", "Einmalbesuch"]]) {
    const input = el("input", { type: "checkbox", name: key });
    input.checked = Boolean(customer[key]);
    form.append(el("label", { class: "inline" }, [input, el("span", { text: label })]));
  }
  form.append(el("label", { text: "Notizen" }, [el("textarea", { name: "notes", rows: 3 }, customer.notes || "")]));
  const buttons = el("div", { class: "toolbar" }, [
    el("button", { class: "primary", type: "submit", text: "Speichern" }),
  ]);
  if (customer.id) {
    buttons.append(el("button", { type: "button", text: "Besuch erfassen", onclick: () => visitForm(customer) }));
    buttons.append(el("button", { type: "button", text: "Loeschen", onclick: async () => {
      if (!confirm(`${customer.name} wirklich loeschen?`)) return;
      await api(`/api/customers/${customer.id}`, { method: "DELETE" });
      closeModal(); loadCustomers(); loadStats(); toast("Kunde geloescht");
    } }));
  }
  form.append(buttons);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = {};
    for (const [key, , type] of CUSTOMER_FIELDS) {
      const raw = form.elements[key].value.trim();
      data[key] = raw === "" ? null : (type === "number" ? Number(raw) : raw);
    }
    for (const key of ["active", "plannable", "must_visit", "one_time"]) data[key] = form.elements[key].checked;
    data.notes = form.elements.notes.value;
    if (data.name === null) { toast("Name fehlt"); return; }
    try {
      if (customer.id) await api(`/api/customers/${customer.id}`, { method: "PUT", body: data });
      else await api("/api/customers", { method: "POST", body: data });
      closeModal(); loadCustomers(); loadStats(); toast("Gespeichert");
    } catch (error) { toast("Fehler: " + error.message, 5000); }
  });
  return form;
}

function visitForm(customer) {
  const form = el("form", { class: "form" }, [
    el("h3", { text: `Besuch bei ${customer.name}` }),
    el("label", { text: "Datum" }, [el("input", { name: "date", type: "date", value: new Date().toISOString().slice(0, 10) })]),
    el("label", { text: "Dauer (min)" }, [el("input", { name: "duration_minutes", type: "number", value: customer.visit_minutes })]),
    el("label", { text: "Ergebnis" }, [el("input", { name: "result", placeholder: "Angebot, Auftrag, …" })]),
    el("label", { text: "Bericht" }, [el("textarea", { name: "report", rows: 4 })]),
    el("div", { class: "toolbar" }, [
      el("button", { class: "primary", type: "submit", text: "Speichern" }),
      el("button", { type: "button", text: "Nicht angetroffen", onclick: () => submit("no_show") }),
    ]),
  ]);
  async function submit(status) {
    await api("/api/visits", { method: "POST", body: {
      customer_id: customer.id,
      date: form.elements.date.value,
      duration_minutes: Number(form.elements.duration_minutes.value) || 0,
      status,
      result: form.elements.result.value,
      report: form.elements.report.value,
    } });
    closeModal(); loadCustomers(); loadStats(); loadDue(); toast("Besuch erfasst");
  }
  form.addEventListener("submit", (event) => { event.preventDefault(); submit("done"); });
  openModal(form);
}

async function showCustomer(id) {
  const customer = await api(`/api/customers/${id}`);
  const visits = await api(`/api/customers/${id}/visits`);
  const wrapper = el("div", {}, [customerForm(customer)]);
  if (visits.length) {
    const table = el("table", { class: "grid" }, [
      el("tr", {}, [el("th", { text: "Datum" }), el("th", { text: "Status" }), el("th", { text: "Ergebnis" })]),
    ]);
    for (const visit of visits.slice(0, 12)) {
      table.append(el("tr", {}, [
        el("td", { text: visit.date }), el("td", { text: visit.status }), el("td", { text: visit.result || "" }),
      ]));
    }
    wrapper.append(el("h3", { text: "Besuchshistorie" }), table);
  }
  openModal(wrapper);
}

/* ------------------------------------------------------------------ Faellig */
async function loadDue() {
  const rows = await api("/api/customers/due?limit=80");
  const list = document.getElementById("due-list");
  list.replaceChildren();
  for (const row of rows) {
    list.append(el("div", { class: "list-row", onclick: () => showCustomer(row.id) }, [
      el("div", {}, [
        el("div", { text: row.name }),
        el("div", { class: "sub", text: `${row.city} · ${row.rating} · zuletzt ${row.last_visit || "nie"}` }),
      ]),
      el("div", { class: row.overdue_days > 0 ? "overdue" : "sub",
                  text: row.overdue_days >= 0 ? `+${row.overdue_days} Tage` : `in ${-row.overdue_days} T` }),
    ]));
  }
}

function nearMe() {
  if (!navigator.geolocation) { toast("Standort nicht verfuegbar"); return; }
  navigator.geolocation.getCurrentPosition(async (position) => {
    const radius = Number(document.getElementById("near-radius").value) || 25;
    const rows = await api(`/api/customers/near?lat=${position.coords.latitude}&lon=${position.coords.longitude}&radius_km=${radius}`);
    const list = document.getElementById("due-list");
    list.replaceChildren();
    for (const row of rows) {
      list.append(el("div", { class: "list-row", onclick: () => showCustomer(row.id) }, [
        el("div", {}, [el("div", { text: row.name }), el("div", { class: "sub", text: row.address })]),
        el("div", { class: "sub", text: `${row.distance_km} km` }),
      ]));
    }
    toast(`${rows.length} Kunden im Umkreis`);
  }, () => toast("Standort konnte nicht ermittelt werden"));
}

/* ------------------------------------------------------------- Einstellungen */
function renderWorkHours(workHours) {
  const box = document.getElementById("workhours");
  box.replaceChildren();
  for (let day = 0; day < 7; day++) {
    const windows = (workHours || {})[String(day)] || [];
    const value = windows.map((w) => `${w[0]}-${w[1]}`).join(", ");
    box.append(el("div", { class: "wh-row" }, [
      el("span", { class: "small", text: DAY_NAMES[day] }),
      el("input", { "data-day": day, value, placeholder: "08:00-17:00, 18:00-20:00" }),
    ]));
  }
}

function collectWorkHours() {
  const result = {};
  for (const input of document.querySelectorAll("#workhours input")) {
    const windows = [];
    for (const part of input.value.split(",")) {
      const [from, to] = part.split("-").map((s) => s.trim());
      if (from && to) windows.push([from, to]);
    }
    result[input.dataset.day] = windows;
  }
  return result;
}

async function loadSettings() {
  state.settings = await api("/api/settings");
  const form = document.getElementById("settings-form");
  for (const [key, value] of Object.entries(state.settings)) {
    if (form.elements[key] && typeof value !== "object") form.elements[key].value = value ?? "";
  }
  form.elements.routing_provider.value = state.settings.routing_provider || "";
  form.elements.holidays.value = (state.settings.holidays || []).join(", ");
  renderWorkHours(state.settings.work_hours);
  if (state.settings.start_lat && state.map) {
    state.map.setView([state.settings.start_lat, state.settings.start_lon], 9);
  }
}

async function saveSettings(event) {
  event.preventDefault();
  const form = event.target;
  const payload = { work_hours: collectWorkHours() };
  const numeric = ["start_lat", "start_lon", "break_minutes", "max_drive_minutes_per_day",
    "max_work_minutes_per_day", "default_visit_minutes", "planning_horizon_days",
    "urgency_weight", "potential_weight", "earliness_penalty"];
  for (const field of ["name", "start_address", "break_start", "routing_provider",
                       "routing_url", "routing_api_key"]) {
    payload[field] = form.elements[field].value;
  }
  for (const field of numeric) {
    const raw = form.elements[field].value;
    if (raw !== "") payload[field] = Number(raw);
  }
  payload.holidays = form.elements.holidays.value.split(",").map((s) => s.trim()).filter(Boolean);
  await api("/api/settings", { method: "PUT", body: payload });
  toast("Einstellungen gespeichert");
  await Promise.all([loadSettings(), loadRouting()]);
}

/* --------------------------------------------------------------- Kennzahlen */
async function loadRouting() {
  try {
    state.routing = await api("/api/routing/status");
  } catch (_) {
    state.routing = null;
  }
}

async function loadStats() {
  const data = await api("/api/stats");
  const c = data.customers;
  document.getElementById("kpis").innerHTML =
    `<div>Kunden <b>${c.total}</b></div><div>faellig <b>${c.due}</b></div>` +
    `<div>&gt;30 T ueberfaellig <b>${c.overdue_30}</b></div>` +
    `<div>nie besucht <b>${c.never_visited}</b></div>` +
    `<div>ohne Koordinaten <b>${c.missing_geo}</b></div>`;
}

/* ---------------------------------------------------------------- Bootstrap */
function setupTabs() {
  for (const tab of document.querySelectorAll(".tab")) {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
      document.querySelectorAll(".panel").forEach((p) => {
        p.classList.toggle("active", p.id === `panel-${tab.dataset.tab}`);
      });
      if (tab.dataset.tab === "due") loadDue();
      if (tab.dataset.tab === "customers") loadCustomers(document.getElementById("cust-search").value);
    });
  }
}

async function boot() {
  initMap();
  setupTabs();
  document.getElementById("plan-start").value = new Date().toISOString().slice(0, 10);
  document.getElementById("btn-plan").addEventListener("click", generatePlan);
  document.getElementById("btn-due-reload").addEventListener("click", loadDue);
  document.getElementById("btn-near").addEventListener("click", nearMe);
  document.getElementById("btn-cust-new").addEventListener("click", () =>
    openModal(customerForm({ rating: "B", visit_interval_days: 42, visit_minutes: 45, active: true, plannable: true })));
  document.getElementById("cust-search").addEventListener("input", (event) => {
    clearTimeout(boot._search);
    boot._search = setTimeout(() => loadCustomers(event.target.value), 250);
  });
  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("settings-form").addEventListener("submit", saveSettings);
  document.getElementById("btn-demo").addEventListener("click", async () => {
    const info = await api("/api/demo", { method: "POST" });
    toast(`${info.customers_created} Demokunden angelegt`);
    await Promise.all([loadCustomers(), loadSettings(), loadStats()]);
  });
  document.getElementById("btn-geocode").addEventListener("click", async () => {
    toast("Geokodierung laeuft …", 8000);
    const info = await api("/api/customers/geocode?limit=25", { method: "POST" });
    toast(info.enabled ? `${info.geocoded}/${info.processed} geokodiert` : "Geocoding deaktiviert");
    loadCustomers(); loadStats();
  });
  document.getElementById("btn-import").addEventListener("click", async () => {
    const input = document.getElementById("import-file");
    if (!input.files.length) { toast("Bitte Datei waehlen"); return; }
    const body = new FormData();
    body.append("file", input.files[0]);
    const info = await api("/api/import", { method: "POST", body });
    toast(`${info.created} neu, ${info.updated} aktualisiert, ${info.skipped} uebersprungen`);
    loadCustomers(); loadStats();
  });
  document.getElementById("btn-routing-test").addEventListener("click", async () => {
    const form = document.getElementById("settings-form");
    const box = document.getElementById("routing-test-result");
    box.textContent = "teste …";
    const query = new URLSearchParams({
      provider: form.elements.routing_provider.value,
      url: form.elements.routing_url.value,
      api_key: form.elements.routing_api_key.value,
    });
    try {
      const result = await api(`/api/routing/test?${query}`, { method: "POST" });
      box.textContent = (result.ok ? "OK - " : "Fehlgeschlagen: ") + result.message;
      box.style.color = result.ok ? "var(--c)" : "var(--a)";
    } catch (error) {
      box.textContent = "Fehler: " + error.message;
      box.style.color = "var(--a)";
    }
  });
  document.getElementById("btn-terr").addEventListener("click", async () => {
    const count = Number(document.getElementById("terr-count").value) || 3;
    const apply = document.getElementById("terr-apply").checked;
    const data = await api(`/api/territories/optimize?count=${count}&apply=${apply}`, { method: "POST" });
    const box = document.getElementById("terr-result");
    box.replaceChildren();
    for (const territory of data.territories) {
      box.append(el("div", { text: `${territory.name}: ${territory.customers} Kunden, ` +
        `${territory.workload_hours_per_year} h/Jahr` }));
    }
    if (apply) loadCustomers();
  });

  await Promise.all([loadSettings(), loadCustomers(), loadStats(), loadRouting()]);
  try {
    const current = await api("/api/plan");
    if (current.plan) renderPlan(current.plan, []);
  } catch (_) {}
}

document.addEventListener("DOMContentLoaded", boot);
