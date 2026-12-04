/* GPUaaS Control Center — vanilla JS front end (no build step). */
"use strict";

const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const api = async (path, opts = {}) => {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const text = await r.text();
  let body; try { body = JSON.parse(text); } catch { body = text; }
  if (!r.ok) throw new Error((body && body.detail) || text || r.statusText);
  return body;
};

const TENANT_VAR = { inference: "--t-inference", datascience: "--t-datascience", research: "--t-research",
  training: "--t-training", sandbox: "--t-sandbox" };
const tcolor = (id) => `var(${TENANT_VAR[id] || "--text-secondary"})`;
const STATUS_ICON = { Admitted: "✓", Pending: "⏳", Evicted: "↺", Finished: "■" };

const S = { cat: null, state: null, scenarios: [], view: "overview", tenant: "inference",
  offering: null, scenario: null, step: 0, prevClaims: new Set(), prevWls: new Set(), results: [] };

/* ------------------------------------------------------------ helpers */
function tenantOfNs(ns) { return S.cat.tenants.find((t) => t.namespace === ns); }
function tenantOfClaim(key) {
  if (!key) return null;
  const t = tenantOfNs(key.split("/")[0]);
  return t ? t.id : null;
}
function fmtAge(s) { if (s == null) return ""; if (s < 60) return `${s}s`; if (s < 3600) return `${Math.floor(s / 60)}m`; return `${Math.floor(s / 3600)}h`; }
function fmtTime(ts) { return new Date(ts * 1000).toLocaleTimeString([], { hour12: false }); }
function pill(st) { return `<span class="pill ${esc(st)}">${STATUS_ICON[st] || ""} ${esc(st)}</span>`; }

/* tooltip */
const tip = $("#tip");
document.addEventListener("mousemove", (e) => {
  const el = e.target.closest("[data-tip]");
  if (!el) { tip.style.display = "none"; return; }
  tip.innerHTML = el.dataset.tip;
  tip.style.display = "block";
  const x = Math.min(e.clientX + 14, window.innerWidth - tip.offsetWidth - 10);
  const y = Math.min(e.clientY + 14, window.innerHeight - tip.offsetHeight - 10);
  tip.style.left = `${x}px`; tip.style.top = `${y}px`;
});
function deviceTip(d) {
  const a = d.attributes || {};
  const rows = [["device", d.name], ["node", d.node], ["driver", d.driver],
    ["productName", a.productName], ["memory", (d.capacity || {}).memory], ["profile", a.profile],
    ["architecture", a.architecture], ["cudaComputeCapability", a.cudaComputeCapability],
    ["driverVersion", a.driverVersion], ["claim", d.claim || "— free —"]].filter((r) => r[1] != null);
  return `<table>${rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td class="mono">${esc(v)}</td></tr>`).join("")}</table>`;
}

/* ------------------------------------------------------------ navigation */
function show(view) {
  S.view = view;
  if (location.hash !== `#${view}`) history.replaceState(null, "", `#${view}`);
  $$("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${view}`));
}
$("#nav").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) show(b.dataset.view); });
$("#btn-rail").addEventListener("click", () => {
  $("#app").classList.toggle("rail-hidden");
  $("#btn-rail").textContent = $("#app").classList.contains("rail-hidden") ? "◂ Presenter" : "Presenter ▸";
});
$$(".rail-tabs button").forEach((b) => b.addEventListener("click", () => {
  $$(".rail-tabs button").forEach((x) => x.classList.toggle("active", x === b));
  $("#rail-demo").style.display = b.dataset.rail === "demo" ? "" : "none";
  $("#rail-events").style.display = b.dataset.rail === "events" ? "" : "none";
}));
$("#btn-reset").addEventListener("click", async () => {
  if (!confirm("Delete all demo workloads?")) return;
  await api("/api/reset", { method: "POST" }); refresh();
});

/* ------------------------------------------------------------ overview */
function renderBadges() {
  const c = S.state.cluster;
  $("#badges").innerHTML = `
    <span class="badge mode-${esc(S.state.mode)}">${S.state.mode === "live" ? "● LIVE" : "◐ SIMULATION"}</span>
    <span class="badge">${esc(c.name)}</span>
    <span class="badge">OpenShift ${esc(c.ocpVersion)}</span>
    <span class="badge">OpenShift AI ${esc(c.rhoaiVersion)}</span>`;
}

function renderOverview() {
  const st = S.state;
  const used = st.devices.filter((d) => d.claim).length;
  const full = st.devices.filter((d) => d.kind === "gpu");
  const mig = st.devices.filter((d) => d.kind === "mig");
  const pending = st.workloads.filter((w) => w.status === "Pending").length;
  const borrowed = st.queues.reduce((n, q) => n + q.resources.reduce((m, r) => m + r.borrowed, 0), 0);
  const pct = st.devices.length ? Math.round((100 * used) / st.devices.length) : 0;
  $("#kpis").innerHTML = [
    ["DRA devices", `${st.devices.length}`, `${full.length} full GPUs · ${mig.length} MIG slices`],
    ["Allocated now", `${used}<small> / ${st.devices.length}</small>`, `${pct}% of devices claimed`],
    ["Live ResourceClaims", `${st.claims.length}`, "created at schedule time"],
    ["Queued workloads", `${pending}`, "waiting — not failed"],
    ["Borrowed devices", `${borrowed}`, "lent across the cohort"],
  ].map(([l, v, h]) => `<div class="kpi"><div class="label">${l}</div><div class="value">${v}</div><div class="hint">${h}</div></div>`).join("");

  $("#legend").innerHTML = S.cat.tenants.map((t) =>
    `<span><i style="background:${tcolor(t.id)}"></i>${esc(t.displayName)}</span>`).join("") +
    `<span><i class="free"></i>Free</span>`;

  const newly = new Set(st.claims.map((c) => `${c.namespace}/${c.name}`));
  const html = st.nodes.map((n) => {
    const devs = st.devices.filter((d) => d.node === n.name);
    const full = devs.filter((d) => d.kind === "gpu");
    const parents = {};
    devs.filter((d) => d.kind === "mig").forEach((d) => { (parents[d.parent] ||= []).push(d); });
    const fullHtml = full.map((d) => {
      const t = tenantOfClaim(d.claim);
      const fl = d.claim && !S.prevClaims.has(d.claim) ? " flash" : "";
      return `<div class="gpu ${d.claim ? "used" : ""}${fl}" style="${t ? `background:${tcolor(t)};border-color:${tcolor(t)}` : ""}" data-tip="${esc(deviceTip(d))}">
        <span class="n">${esc(d.name)}</span><span class="m">${esc(shortName(d.attributes.productName))}<br>${esc((d.capacity || {}).memory || "")}</span></div>`;
    }).join("");
    const migHtml = Object.entries(parents).map(([p, slices]) => `
      <div class="gpu migparent"><span class="n">${esc(p)} · MIG ${esc(slices[0].attributes.profile)}</span>
        <div class="slices">${slices.map((d) => {
          const t = tenantOfClaim(d.claim);
          const fl = d.claim && !S.prevClaims.has(d.claim) ? " flash" : "";
          return `<div class="slice ${d.claim ? "used" : ""}${fl}" style="${t ? `background:${tcolor(t)};border-color:${tcolor(t)}` : ""}" data-tip="${esc(deviceTip(d))}"></div>`;
        }).join("")}</div>
        <span class="m">${esc(shortName(slices[0].attributes.productName))}</span></div>`).join("");
    return `<div class="card node"><h3>${esc(n.name)} <span>${n.allocated}/${n.devices} allocated${n.instanceType ? " · " + esc(n.instanceType) : ""}</span></h3>
      <div class="gpus">${fullHtml}${migHtml}</div></div>`;
  }).join("");
  $("#nodes").innerHTML = html || `<div class="card muted">No ResourceSlices found. Is the NVIDIA DRA driver (GPUCluster) installed?</div>`;
  S.prevClaims = newly;
}
function shortName(p) { return String(p || "").replace(/^NVIDIA\s+/, "").replace(/\s+\d+GB.*$/, "").replace(/\s+HBM3$/, ""); }

/* ------------------------------------------------------------ portal */
function freeFor(offering) {
  const classes = offering.firstAvailable || [offering.deviceClass];
  const match = (d, dc) => {
    const m = (S.cat.deviceClasses.find((c) => c.name === dc) || {}).match || {};
    if (d.kind !== (m.kind || "gpu")) return false;
    const a = d.attributes || {};
    if (m.productNameContains && !m.productNameContains.some((s) => String(a.productName).toLowerCase().includes(s.toLowerCase()))) return false;
    if (m.profile && a.profile !== m.profile) return false;
    if (m.minMemoryGi && parseInt((d.capacity || {}).memory, 10) < m.minMemoryGi) return false;
    return true;
  };
  return S.state.devices.filter((d) => !d.claim && classes.some((c) => match(d, c))).length;
}

function renderPortal() {
  const t = S.cat.tenants.find((x) => x.id === S.tenant);
  $("#personas").innerHTML = S.cat.tenants.map((x) => `
    <button class="persona ${x.id === S.tenant ? "active" : ""}" data-tenant="${esc(x.id)}">
      <span class="dot" style="background:${tcolor(x.id)}"></span>${esc(x.displayName)} <span class="muted">· ${esc(x.owner)}</span></button>`).join("");
  if (!S.offering || !t.offerings.includes(S.offering)) S.offering = t.offerings[0];
  $("#offerings").innerHTML = S.cat.offerings.map((o) => {
    const ok = t.offerings.includes(o.id);
    const dc = o.firstAvailable ? `firstAvailable: ${o.firstAvailable.join(" → ")}` : `DeviceClass: ${o.deviceClass}`;
    return `<div class="card offering ${ok ? "" : "locked"} ${S.offering === o.id ? "selected" : ""}" data-offering="${esc(o.id)}" ${ok ? "" : "aria-disabled=true"}>
      ${ok ? "" : `<span class="lock">🔒 not entitled</span>`}
      <div class="tier">${esc(o.tier)}</div><div class="name">${esc(o.displayName)}</div>
      <div class="muted" style="font-size:12px">${esc(o.useCase)}</div>
      <div class="mono muted" style="font-size:11px;margin-top:6px">${esc(dc)}</div>
      <div class="free">${freeFor(o)} matching device(s) free</div></div>`;
  }).join("");
  $("#persona-name").textContent = `${t.displayName} (${t.namespace})`;
  renderWorkloadTable("#my-workloads", S.state.workloads.filter((w) => w.namespace === t.namespace), true);
}
$("#personas").addEventListener("click", (e) => { const b = e.target.closest("[data-tenant]"); if (b) { S.tenant = b.dataset.tenant; renderPortal(); } });
$("#offerings").addEventListener("click", (e) => {
  const c = e.target.closest("[data-offering]"); if (!c || c.classList.contains("locked")) return;
  S.offering = c.dataset.offering; renderPortal();
});
function formReq() {
  const kind = $("#f-kind").value;
  const req = { tenant: S.tenant, offering: S.offering, priority: $("#f-priority").value, kind,
    pods: kind === "notebook" ? 1 : (+$("#f-pods").value || 1), duration: +$("#f-duration").value || 120 };
  const name = $("#f-name").value.trim(); if (name) req.name = name;
  return req;
}
$("#f-kind").addEventListener("change", () => {
  const nb = $("#f-kind").value === "notebook";
  $("#l-pods").style.display = nb ? "none" : ""; $("#l-duration").style.display = nb ? "none" : "";
});
$("#btn-submit").addEventListener("click", async () => {
  const m = $("#f-msg");
  try {
    const r = await api("/api/workloads", { method: "POST", body: JSON.stringify(formReq()) });
    m.className = "msg ok"; m.textContent = `Submitted ${r.namespace}/${r.name} — watch it get admitted and a ResourceClaim appear.`;
    $("#f-name").value = ""; refresh();
  } catch (e) { m.className = "msg err"; m.textContent = e.message; }
});
$("#btn-preview").addEventListener("click", async () => {
  try {
    const y = await api("/api/preview", { method: "POST", body: JSON.stringify(formReq()) });
    openModal(`What the portal applies (ResourceClaimTemplate + ${$("#f-kind").value === "notebook" ? "StatefulSet" : "Job"})`, y);
  } catch (e) { $("#f-msg").className = "msg err"; $("#f-msg").textContent = e.message; }
});

function renderWorkloadTable(sel, wls, mine) {
  const rows = wls.map((w) => {
    const key = `${w.namespace}/${w.name}`;
    const isNew = !S.prevWls.has(key);
    const t = S.cat.tenants.find((x) => x.id === w.tenant);
    return `<tr class="${isNew ? "new" : ""}">
      ${mine ? "" : `<td><span class="tdot" style="background:${tcolor(w.tenant)}"></span>${esc(t ? t.displayName : w.namespace)}</td>`}
      <td class="mono">${w.kind === "notebook" ? `<span title="Notebook / workbench — holds its GPU until stopped">📓</span> ` : ""}${esc(w.name)}</td><td>${esc(w.offeringName)}${w.pods > 1 ? ` <b>×${w.pods}</b>` : ""}</td>
      <td>${esc((w.priority || "").replace("gpuaas-", ""))}</td>
      <td>${pill(w.status)}${w.borrowed ? ` <span class="pill" style="color:var(--text-secondary)">borrowed ${w.borrowed}</span>` : ""}${w.evictions ? ` <span class="pill Evicted">↺ ${w.evictions}</span>` : ""}</td>
      <td class="reason">${esc(w.reason)}${w.remaining != null ? ` · ${w.remaining}s left` : ""}</td>
      <td class="muted">${fmtAge(w.age)}</td>
      <td><button class="ghost" data-del="${esc(key)}" title="${w.kind === "notebook" ? "Stop workbench" : "Delete job"}">✕</button></td></tr>`;
  }).join("");
  $(sel).innerHTML = `<thead><tr>${mine ? "" : "<th>Tenant</th>"}<th>Workload</th><th>Offering</th><th>Priority</th><th>Status</th><th>Reason</th><th>Age</th><th></th></tr></thead>
    <tbody>${rows || `<tr><td colspan="8" class="muted">No workloads.</td></tr>`}</tbody>`;
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-del]"); if (!b) return;
  const [ns, name] = b.dataset.del.split("/");
  await api(`/api/workloads/${encodeURIComponent(ns)}/${encodeURIComponent(name)}`, { method: "DELETE" });
  refresh();
});

/* ------------------------------------------------------------ queues */
function renderQueues() {
  const offeringByRes = Object.fromEntries(S.cat.offerings.filter((o) => o.quotaResource).map((o) => [o.quotaResource, o]));
  $("#cohort").innerHTML = S.state.queues.map((q) => {
    const t = S.cat.tenants.find((x) => x.id === q.tenant);
    const meters = q.resources.map((r) => {
      const capTotal = r.borrowingLimit == null ? Math.max(r.nominal * 2, r.used, 1) : r.nominal + r.borrowingLimit;
      const scale = Math.max(capTotal, r.used, 1);
      const own = Math.min(r.used, r.nominal) - 0;
      const w = (n) => `${(100 * n) / scale}%`;
      const label = offeringByRes[r.resource] ? offeringByRes[r.resource].displayName : r.resource;
      const tipHtml = `<table><tr><td>resource</td><td class="mono">${esc(r.resource)}</td></tr>
        <tr><td>nominalQuota</td><td>${r.nominal}</td></tr><tr><td>borrowingLimit</td><td>${r.borrowingLimit ?? "unlimited"}</td></tr>
        <tr><td>in use</td><td>${r.used}</td></tr><tr><td>borrowed</td><td>${r.borrowed}</td></tr></table>`;
      return `<div class="meter" data-tip="${esc(tipHtml)}">
        <div class="lbl"><span>${esc(label)}</span><b>${r.used} / ${r.nominal}${r.borrowed ? ` <span class="muted">(+${r.borrowed} borrowed)</span>` : ""}</b></div>
        <div class="track">
          ${own > 0 ? `<div class="seg" style="width:${w(own)};background:${tcolor(q.tenant)}"></div>` : ""}
          ${r.borrowed > 0 ? `<div class="seg borrowed" style="width:${w(r.borrowed)};background-color:${tcolor(q.tenant)}"></div>` : ""}
          <div class="nominal-mark" style="left:calc(${w(r.nominal)} - 1px)"></div>
        </div>
        <div class="cap">borrowing limit: ${r.borrowingLimit == null ? "unlimited (cohort capacity)" : r.borrowingLimit}</div></div>`;
    }).join("");
    return `<div class="card cq"><h3><span><span class="tdot" style="background:${tcolor(q.tenant)}"></span>${esc(q.name)}
        <span class="muted" style="font-weight:400">· ${esc(t ? t.displayName : "")}</span></span>
        <span class="counts">${q.admitted} admitted · ${q.pending} pending</span></h3>
      ${q.missing ? `<div class="msg err">ClusterQueue not found on cluster — apply platform/ manifests.</div>` : ""}
      <div class="muted" style="font-size:12px">cohort <b>${esc(q.cohort)}</b> · preemption: ${esc(Object.entries(q.preemption || {}).map(([k, v]) => `${k}=${v}`).join(", ") || "none")}</div>
      ${meters}</div>`;
  }).join("");
  renderWorkloadTable("#all-workloads", S.state.workloads, false);
}

/* ------------------------------------------------------------ DRA */
function renderDra() {
  const st = S.state;
  $("#dclasses").innerHTML = st.deviceClasses.map((d) => `
    <div class="dclass"><div class="h"><b class="mono">${esc(d.name)}</b><span class="tierchip">${esc(d.tier)}</span></div>
      <div class="muted" style="font-size:12px">${esc(d.description)}</div><code>${esc((d.cel || "").replace(/ && /g, " &&\n"))}</code></div>`).join("");
  $("#claim-count").textContent = `(${st.claims.length})`;
  $("#claims").innerHTML = `<thead><tr><th>Namespace / claim</th><th>Pod</th><th>DeviceClass</th><th>Device @ node</th><th>State</th></tr></thead><tbody>` +
    (st.claims.map((c) => `<tr class="${S.prevClaimRows && !S.prevClaimRows.has(c.namespace + "/" + c.name) ? "new" : ""}">
      <td><span class="tdot" style="background:${tcolor((tenantOfNs(c.namespace) || {}).id)}"></span><span class="mono">${esc(c.name)}</span><br><span class="muted" style="font-size:11px">${esc(c.namespace)}</span></td>
      <td class="mono">${esc(c.pod || "—")}</td><td class="mono">${esc(c.deviceClass)}</td>
      <td class="mono">${esc(c.device || "—")}<br><span class="muted">${esc(c.node)}</span></td>
      <td><span class="pill ${c.state.includes("reserved") ? "Admitted" : "Pending"}">${esc(c.state)}</span></td></tr>`).join("") ||
      `<tr><td colspan="5" class="muted">No ResourceClaims — submit a workload from the portal.</td></tr>`) + "</tbody>";
  S.prevClaimRows = new Set(st.claims.map((c) => c.namespace + "/" + c.name));

  const sel = $("#slice-filter");
  const nodes = st.nodes.map((n) => n.name);
  if (sel.options.length !== nodes.length + 1) {
    const cur = sel.value;
    sel.innerHTML = `<option value="">all nodes</option>` + nodes.map((n) => `<option>${esc(n)}</option>`).join("");
    sel.value = cur;
  }
  const devs = st.devices.filter((d) => !sel.value || d.node === sel.value);
  $("#devices").innerHTML = `<thead><tr><th>Node</th><th>Device</th><th>productName</th><th>memory</th><th>profile</th><th>arch</th><th>CC</th><th>Allocated to</th></tr></thead><tbody>` +
    devs.map((d) => `<tr><td class="mono">${esc(d.node)}</td><td class="mono">${esc(d.name)}</td><td>${esc(d.attributes.productName)}</td>
      <td>${esc((d.capacity || {}).memory)}</td><td>${esc(d.attributes.profile || "—")}</td><td>${esc(d.attributes.architecture)}</td>
      <td>${esc(d.attributes.cudaComputeCapability)}</td>
      <td>${d.claim ? `<span class="tdot" style="background:${tcolor(tenantOfClaim(d.claim))}"></span><span class="mono">${esc(d.claim)}</span>` : `<span class="muted">free</span>`}</td></tr>`).join("") + "</tbody>";
}
$("#slice-filter").addEventListener("change", renderDra);

/* ------------------------------------------------------------ events */
function renderEvents() {
  $("#events").innerHTML = S.state.events.map((e) => `<div class="event ${esc(e.type)}">
    <span class="t">${fmtTime(e.ts)}</span><span class="r ${esc(e.reason)}">${esc(e.reason)}</span>${esc(e.message)}</div>`).join("") ||
    `<div class="muted">No events yet.</div>`;
}

/* ------------------------------------------------------------ presenter */
function renderRail() {
  const el = $("#rail-demo");
  if (!S.scenario) {
    el.innerHTML = `<p class="muted" style="margin-top:0">Pick a storyline. Each step switches the view, runs the actions against the ${S.state.mode === "live" ? "live cluster" : "simulator"}, and gives you the talk track.</p>
      <div class="scenario-list">${S.scenarios.map((s) => `<button data-sc="${esc(s.id)}"><b>${esc(s.title)}</b><small>${esc(s.tagline)}</small></button>`).join("")}</div>`;
    return;
  }
  const sc = S.scenarios.find((s) => s.id === S.scenario);
  const step = sc.steps[S.step];
  el.innerHTML = `<button class="ghost" data-back>← All storylines</button>
    <h3 style="margin:12px 0 2px">${esc(sc.title)}</h3><div class="muted" style="font-size:12px">${esc(sc.tagline)}</div>
    <div class="step-nav"><button data-prev ${S.step === 0 ? "disabled" : ""}>‹</button>
      <div class="dots">${sc.steps.map((_, i) => `<span class="${i < S.step ? "done" : i === S.step ? "cur" : ""}"></span>`).join("")}</div>
      <button data-next ${S.step >= sc.steps.length - 1 ? "disabled" : ""}>›</button></div>
    <h3>Step ${S.step + 1}: ${esc(step.title)}</h3>
    <div class="say">${esc(step.say)}</div>
    <div class="row" style="margin-top:12px">
      ${(step.actions || []).length ? `<button class="primary" data-run>▶ Run step</button>` : `<span class="muted">Talk-track only — nothing to run.</span>`}
      <button data-goto>Show view</button></div>
    <div class="results">${S.results.map((r) => `<div>${esc(r)}</div>`).join("")}</div>
    ${step.cli ? `<div class="muted" style="font-size:12px;margin-top:14px">CLI equivalent</div><pre class="cli">${esc(step.cli)}</pre>` : ""}`;
}
function gotoStepView() {
  const sc = S.scenarios.find((s) => s.id === S.scenario); const step = sc.steps[S.step];
  if (step.tenant) S.tenant = step.tenant;
  if (step.view) show(step.view);
  renderAll();
}
$("#rail-demo").addEventListener("click", async (e) => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.sc) { S.scenario = b.dataset.sc; S.step = 0; S.results = []; gotoStepView(); }
  else if ("back" in b.dataset) { S.scenario = null; S.results = []; }
  else if ("prev" in b.dataset) { S.step--; S.results = []; gotoStepView(); }
  else if ("next" in b.dataset) { S.step++; S.results = []; gotoStepView(); }
  else if ("goto" in b.dataset) gotoStepView();
  else if ("run" in b.dataset) {
    b.disabled = true; b.textContent = "Running…";
    try {
      const r = await api(`/api/scenarios/${S.scenario}/steps/${S.step}`, { method: "POST" });
      S.results = r.results;
    } catch (err) { S.results = [`Error: ${err.message}`]; }
    gotoStepView(); await refresh();
  }
  renderRail();
});

/* ------------------------------------------------------------ modal */
function openModal(title, body) { $("#modal-title").textContent = title; $("#modal-body").textContent = body; $("#modal").classList.add("open"); }
$("#modal-close").addEventListener("click", () => $("#modal").classList.remove("open"));
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("#modal").classList.remove("open"); });
$("#modal-copy").addEventListener("click", () => navigator.clipboard && navigator.clipboard.writeText($("#modal-body").textContent));

/* ------------------------------------------------------------ loop */
function renderAll() {
  if (!S.state) return;
  renderBadges(); renderOverview(); renderPortal(); renderQueues(); renderDra(); renderEvents();
  S.prevWls = new Set(S.state.workloads.map((w) => `${w.namespace}/${w.name}`));
}
async function refresh() {
  try { S.state = await api("/api/state"); renderAll(); }
  catch (e) { console.error(e); }
}
(async function init() {
  S.cat = await api("/api/catalog");
  S.scenarios = await api("/api/scenarios");
  $("#f-priority").innerHTML = S.cat.priorities.map((p) =>
    `<option value="${esc(p.name)}" ${p.name === "gpuaas-standard" ? "selected" : ""}>${esc(p.name)} (${p.value})</option>`).join("");
  $("#f-duration").value = S.cat.settings.defaultDurationSeconds || 120;
  const h = location.hash.replace("#", "");
  if (["overview", "portal", "queues", "dra"].includes(h)) show(h);
  await refresh();
  renderRail();
  setInterval(refresh, 1500);
})();
