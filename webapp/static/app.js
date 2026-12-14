/* ==========================================================================
   Osservatorio Farmaci Innovativi — SPA Controller & ECharts Visualizations
   ========================================================================== */

const state = {
  view: "overview",
  area: "Tutte",
  theme: localStorage.getItem("health_theme") || "dark",
  meta: null,
  charts: [],
  complianceTab: "expiring",
  simMode: "prescrivibilita",
  lastAiResult: null,
};

const VIEW_LABELS = {
  overview: "Panoramica",
  spending: "Spesa e farmaci",
  compliance: "Conformità e scadenze",
  regulatory: "Regolatorio e simulatore",
  followup: "Pazienti e follow-up",
};

const CONTEXT_CHIPS = {
  overview: [
    "Confronta le ASL per numero di pazienti e spesa media",
    "Quali strutture hanno la spesa più alta?",
    "Quanti pazienti stanno assumendo ibrutinib?",
  ],
  spending: [
    "Quali sono i principi attivi più costosi?",
    "Qual è la spesa per area terapeutica?",
    "Quanti pazienti stanno assumendo darolutamide?",
  ],
  compliance: [
    "Quali piani terapeutici scadono nei prossimi 30 giorni?",
    "Mostra le erogazioni storiche non conformi",
    "Perché non posso prescrivere donanemab?",
  ],
  regulatory: [
    "Quanti giorni passano in media tra Gazzetta Ufficiale e atto regionale?",
    "La nostra struttura è autorizzata a prescrivere darolutamide?",
    "Elenca gli atti regionali più recenti",
  ],
  followup: [
    "Mostra le visite di follow-up per scala clinica",
    "Mostra le visite del paziente PAZ00002",
    "Il dott. X è abilitato al registro AIFA?",
  ],
};

// --------------------------------------------------------------------------
// Helpers
// --------------------------------------------------------------------------
function escapeHtml(val) {
  if (val === null || val === undefined) return "";
  return String(val)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtInt(n) {
  return Number(n || 0).toLocaleString("it-IT");
}

function fmtEuro(n) {
  return Number(n || 0).toLocaleString("it-IT", {
    style: "currency",
    currency: "EUR",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function fmtCompactEuro(n) {
  const num = Number(n || 0);
  if (num >= 1e9) return `€ ${(num / 1e9).toFixed(2)} Mld`;
  if (num >= 1e6) return `€ ${(num / 1e6).toFixed(1)} M`;
  return fmtEuro(num);
}

async function apiGet(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Errore HTTP ${res.status}`);
  return res.json();
}

async function apiPost(url, payload) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
  });
  const data = await res.json();
  if (!res.ok && data && data.error) {
    return { ...data, httpStatus: res.status };
  }
  return data;
}

function exportCsv(filename, columns, rows) {
  const esc = (v) => `"${String(v ?? "").replaceAll('"', '""')}"`;
  const lines = [columns.map(esc).join(",")];
  for (const r of rows) {
    lines.push(columns.map((c) => esc(r[c])).join(","));
  }
  const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

function clearCharts() {
  for (const ch of state.charts) {
    try {
      ch.dispose();
    } catch (_) {}
  }
  state.charts = [];
}

function getThemeTokens() {
  const isDark = state.theme === "dark";
  return {
    isDark,
    text: isDark ? "#CBD5E1" : "#334155",
    muted: isDark ? "#94A3B8" : "#475569",
    gridLine: isDark ? "rgba(255,255,255,0.08)" : "#E2E8F0",
    accent: isDark ? "#2DD4BF" : "#0E7490",
    secondary: isDark ? "#38BDF8" : "#0F766E",
    warn: isDark ? "#FCD34D" : "#B45309",
    err: isDark ? "#FCA5A5" : "#B91C1C",
    ok: isDark ? "#6EE7B7" : "#15803D",
    tooltipBg: isDark ? "#242A31" : "#FFFFFF",
    tooltipBorder: isDark ? "rgba(255,255,255,0.16)" : "#CBD5E1",
    palette: isDark
      ? ["#2DD4BF", "#38BDF8", "#94A3B8", "#FCD34D", "#6EE7B7", "#FB923C"]
      : ["#0E7490", "#0F766E", "#334155", "#B45309", "#15803D", "#0369A1"],
  };
}

function initChart(el, option) {
  if (!el || typeof echarts === "undefined") return null;
  const t = getThemeTokens();
  const baseOption = {
    backgroundColor: "transparent",
    color: t.palette,
    textStyle: { color: t.text, fontFamily: "Inter, system-ui, sans-serif", fontSize: 12 },
    tooltip: {
      backgroundColor: t.tooltipBg,
      borderColor: t.tooltipBorder,
      textStyle: { color: t.text, fontSize: 12 },
    },
    ...option,
  };
  const chart = echarts.init(el);
  chart.setOption(baseOption);
  state.charts.push(chart);
  return chart;
}

window.addEventListener("resize", () => {
  for (const ch of state.charts) {
    try {
      ch.resize();
    } catch (_) {}
  }
});

// --------------------------------------------------------------------------
// Theme & Navigation
// --------------------------------------------------------------------------
function applyTheme(theme) {
  state.theme = theme;
  localStorage.setItem("health_theme", theme);
  document.documentElement.setAttribute("data-theme", theme);
  const sun = document.getElementById("theme-icon-sun");
  const moon = document.getElementById("theme-icon-moon");
  const btn = document.getElementById("theme-toggle-btn");
  if (theme === "dark") {
    sun.classList.remove("hidden");
    moon.classList.add("hidden");
    btn.setAttribute("aria-label", "Attiva tema chiaro");
  } else {
    sun.classList.add("hidden");
    moon.classList.remove("hidden");
    btn.setAttribute("aria-label", "Attiva tema scuro");
  }
}

function setActiveNav(view) {
  state.view = view;
  document.getElementById("breadcrumb-current").textContent = VIEW_LABELS[view] || view;
  document.querySelectorAll(".nav-item[data-view]").forEach((b) => {
    const active = b.getAttribute("data-view") === view;
    b.classList.toggle("active", active);
    if (active) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  renderAiChips();
}

function renderStatusBadge(stato) {
  const s = String(stato || "");
  if (s === "CONFORME" || s === "ATTIVA" || s === "Ammesso alla rimborsabilità" || s === "Positivo") {
    return `<span class="badge badge-ok">${escapeHtml(s)}</span>`;
  }
  if (s.includes("SCADUTO") || s.includes("PARZIALE") || s === "CHIUSA") {
    return `<span class="badge badge-warn">${escapeHtml(s)}</span>`;
  }
  if (s.includes("NON_CONFORME") || s.includes("Non ammesso") || s.includes("Negativo")) {
    return `<span class="badge badge-err">${escapeHtml(s)}</span>`;
  }
  return `<span class="badge badge-neutral">${escapeHtml(s)}</span>`;
}

// --------------------------------------------------------------------------
// Drawer (Native <dialog>)
// --------------------------------------------------------------------------
const drawerEl = document.getElementById("detail-drawer");
const drawerBody = document.getElementById("drawer-body");
const drawerTitle = document.getElementById("drawer-title");
const drawerKicker = document.getElementById("drawer-kicker");

function openDrawer(kicker, title, htmlContent) {
  drawerKicker.textContent = kicker;
  drawerTitle.textContent = title;
  drawerBody.innerHTML = htmlContent;
  if (!drawerEl.open) drawerEl.showModal();
}

document.getElementById("drawer-close-btn").addEventListener("click", () => drawerEl.close());
drawerEl.addEventListener("click", (e) => {
  if (e.target === drawerEl) drawerEl.close();
});

async function openStrutturaDrawer(codice) {
  openDrawer("Struttura Sanitaria", codice, `<p class="page-subtitle">Caricamento dettagli...</p>`);
  try {
    const data = await apiGet(`/api/struttura/${encodeURIComponent(codice)}`);
    const s = data.struttura;
    const k = data.kpi;
    openDrawer(
      `${s.codice_struttura} · ${s.tipo_struttura || "Struttura"}`,
      s.denominazione,
      `
      <div class="grid-2">
        <div class="kpi-card">
          <p class="kpi-label">Pazienti / Piani</p>
          <p class="kpi-value">${fmtInt(k.pazienti)} <span style="font-size:0.9rem;color:var(--text-muted)">(${fmtInt(k.piani)} piani)</span></p>
          <p class="kpi-meta">${escapeHtml(s.azienda_sanitaria || "")} · ${escapeHtml(s.comune || "")} (${escapeHtml(s.provincia || "")})</p>
        </div>
        <div class="kpi-card">
          <p class="kpi-label">Spesa erogata associata</p>
          <p class="kpi-value">${fmtCompactEuro(k.spesa_totale)}</p>
          <p class="kpi-meta">${fmtInt(data.medici.length)} medici · ${fmtInt(data.registri_aifa.length)} registri AIFA</p>
        </div>
      </div>

      <section>
        <h3 class="card-title" style="margin-bottom:0.5rem">Autorizzazioni regionali (${data.autorizzazioni.length})</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Principio attivo</th><th>Indicazione</th><th>Area</th><th>Inizio</th><th>Stato</th></tr></thead>
            <tbody>
              ${data.autorizzazioni.slice(0, 60).map((a) => `
                <tr>
                  <td>${escapeHtml(a.principio_attivo)}</td>
                  <td class="mono">${escapeHtml(a.codice_indicazione)}</td>
                  <td>${escapeHtml(a.area_terapeutica)}</td>
                  <td class="mono">${escapeHtml(a.data_inizio)}</td>
                  <td>${renderStatusBadge(a.stato)}</td>
                </tr>`).join("") || '<tr><td colspan="5">Nessuna autorizzazione censita</td></tr>'}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h3 class="card-title" style="margin-bottom:0.5rem">Medici prescrittori (${data.medici.length})</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Codice</th><th>Medico</th><th>Specializzazione</th><th>Registri</th></tr></thead>
            <tbody>
              ${data.medici.map((m) => `
                <tr>
                  <td class="mono">${escapeHtml(m.codice_medico)}</td>
                  <td>${escapeHtml(m.cognome)} ${escapeHtml(m.nome)}</td>
                  <td>${escapeHtml(m.specializzazione)}</td>
                  <td class="mono">${fmtInt(m.num_registri)}</td>
                </tr>`).join("") || '<tr><td colspan="4">Nessun medico censito</td></tr>'}
            </tbody>
          </table>
        </div>
      </section>
      `
    );
  } catch (err) {
    openDrawer("Errore", codice, `<p>${escapeHtml(err.message)}</p>`);
  }
}

async function openPrincipioDrawer(nome) {
  openDrawer("Principio Attivo", nome, `<p class="page-subtitle">Caricamento dossier regolatorio...</p>`);
  try {
    const data = await apiGet(`/api/principio/${encodeURIComponent(nome)}`);
    openDrawer(
      `Dossier Regolatorio · ATC ${data.codice_atc || "N/D"}`,
      data.principio_attivo,
      `
      <div class="grid-2">
        <div class="kpi-card">
          <p class="kpi-label">Spesa regionale erogata</p>
          <p class="kpi-value">${fmtCompactEuro(data.spesa.spesa_totale)}</p>
          <p class="kpi-meta">${fmtInt(data.spesa.erogazioni)} erogazioni registrate</p>
        </div>
        <div class="kpi-card">
          <p class="kpi-label">Centri autorizzati attivi</p>
          <p class="kpi-value">${fmtInt(data.strutture_autorizzate)}</p>
          <p class="kpi-meta">${fmtInt(data.confezioni_aic.length)} confezioni AIC · ${fmtInt(data.indicazioni.length)} indicazioni</p>
        </div>
      </div>

      <section>
        <h3 class="card-title" style="margin-bottom:0.5rem">Determine AIFA (${data.determine_aifa.length})</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Determina</th><th>Data</th><th>Provvedimento</th><th>Esito</th></tr></thead>
            <tbody>
              ${data.determine_aifa.map((d) => `
                <tr>
                  <td class="mono">${escapeHtml(d.numero_determina || "CSE (No num.)")}</td>
                  <td class="mono">${escapeHtml(d.data_determina)}</td>
                  <td>${escapeHtml(d.tipo_provvedimento)}</td>
                  <td>${renderStatusBadge(d.esito)}</td>
                </tr>`).join("") || '<tr><td colspan="4">Nessuna determina</td></tr>'}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h3 class="card-title" style="margin-bottom:0.5rem">Autorizzazioni UE (EMA)</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Procedura EMA</th><th>Medicinale</th><th>Decisione CE</th><th>Esito</th></tr></thead>
            <tbody>
              ${data.autorizzazioni_ue.map((u) => `
                <tr>
                  <td class="mono">${escapeHtml(u.numero_procedura_ema)}</td>
                  <td>${escapeHtml(u.medicinale)}</td>
                  <td class="mono">${escapeHtml(u.data_decisione_ce || "-")}</td>
                  <td>${renderStatusBadge(u.esito_parere)}</td>
                </tr>`).join("") || '<tr><td colspan="4">Nessuna procedura EMA</td></tr>'}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h3 class="card-title" style="margin-bottom:0.5rem">Confezioni AIC (${data.confezioni_aic.length})</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>AIC</th><th>Medicinale</th><th>Confezione</th><th>Classe</th></tr></thead>
            <tbody>
              ${data.confezioni_aic.map((c) => `
                <tr>
                  <td class="mono">${escapeHtml(c.codice_aic)}</td>
                  <td>${escapeHtml(c.medicinale)}</td>
                  <td>${escapeHtml(c.confezione)}</td>
                  <td><span class="badge badge-neutral">${escapeHtml(c.classe)}</span></td>
                </tr>`).join("") || '<tr><td colspan="4">Nessuna confezione AIC</td></tr>'}
            </tbody>
          </table>
        </div>
      </section>
      `
    );
  } catch (err) {
    openDrawer("Errore", nome, `<p>${escapeHtml(err.message)}</p>`);
  }
}

async function openAttoDrawer(idAtto) {
  openDrawer("Atto Regionale", `ID ${idAtto}`, `<p class="page-subtitle">Caricamento testo integrale...</p>`);
  try {
    const data = await apiGet(`/api/atto/${idAtto}`);
    const a = data.atto;
    const pagesHtml = data.pagine.length
      ? data.pagine.map((p) => `
          <div>
            <p class="card-subtitle" style="margin-bottom:0.35rem">Pagina ${p.pagina}</p>
            <div class="delibera-page">${escapeHtml(p.testo)}</div>
          </div>`).join("")
      : `<div class="sim-result partial"><strong>Documento scansionato o privo di testo estratto.</strong><br/>File di origine: <span class="mono">${escapeHtml(a.file_origine || "N/D")}</span></div>`;

    openDrawer(
      `${a.tipo_atto} · ${a.protocollo || "Senza protocollo"}`,
      a.oggetto,
      `
      <div class="grid-2">
        <div class="kpi-card">
          <p class="kpi-label">Estremi Atto</p>
          <p class="kpi-meta">Data atto: <strong class="mono">${escapeHtml(a.data_atto || "N/D")}</strong></p>
          <p class="kpi-meta">Determina AIFA: <strong class="mono">${escapeHtml(a.numero_determina || "N/D")}</strong> ${a.gu_numero ? `(GU n.${a.gu_numero} del ${escapeHtml(a.gu_data)})` : ""}</p>
        </div>
        <div class="kpi-card">
          <p class="kpi-label">Collegamenti & Centri</p>
          <p class="kpi-meta">Sostituisce: <strong class="mono">${escapeHtml(a.protocollo_sostituito || "-")}</strong></p>
          <p class="kpi-meta">Centri autorizzati: <strong>${fmtInt(data.centri_autorizzati.length)}</strong> · Pagine testo: <strong>${fmtInt(data.pagine.length)}</strong></p>
        </div>
      </div>

      ${data.centri_autorizzati.length ? `
      <section>
        <h3 class="card-title" style="margin-bottom:0.5rem">Centri autorizzati dall'atto</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Struttura</th><th>Principio attivo</th><th>Indicazione</th><th>Stato</th></tr></thead>
            <tbody>
              ${data.centri_autorizzati.slice(0, 40).map((c) => `
                <tr>
                  <td>${escapeHtml(c.struttura)}</td>
                  <td>${escapeHtml(c.principio_attivo)}</td>
                  <td class="mono">${escapeHtml(c.codice_indicazione)}</td>
                  <td>${renderStatusBadge(c.stato)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </section>` : ""}

      <section style="display:flex;flex-direction:column;gap:0.75rem">
        <h3 class="card-title">Testo integrale della delibera / nota</h3>
        ${pagesHtml}
      </section>
      `
    );
  } catch (err) {
    openDrawer("Errore", `Atto ${idAtto}`, `<p>${escapeHtml(err.message)}</p>`);
  }
}

async function openPazienteDrawer(codice) {
  openDrawer("Cartella Paziente", codice, `<p class="page-subtitle">Caricamento percorso clinico...</p>`);
  try {
    const data = await apiGet(`/api/paziente/${encodeURIComponent(codice)}`);
    const pz = data.paziente;
    openDrawer(
      `Cartella Clinica · ${pz.asl}`,
      `${pz.codice_paziente} (${pz.sesso})`,
      `
      <div class="grid-2">
        <div class="kpi-card">
          <p class="kpi-label">Anagrafica</p>
          <p class="kpi-meta">Nascita: <strong class="mono">${escapeHtml(pz.data_nascita)}</strong></p>
          <p class="kpi-meta">Comune: <strong>${escapeHtml(pz.comune_residenza)}</strong></p>
        </div>
        <div class="kpi-card">
          <p class="kpi-label">Sintesi clinica</p>
          <p class="kpi-meta">Diagnosi ICD: <strong>${fmtInt(data.diagnosi.length)}</strong> · Piani: <strong>${fmtInt(data.piani.length)}</strong></p>
          <p class="kpi-meta">Visite follow-up: <strong>${fmtInt(data.visite.length)}</strong></p>
        </div>
      </div>

      <section>
        <h3 class="card-title" style="margin-bottom:0.5rem">Diagnosi registrate</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Data</th><th>ICD</th><th>Descrizione</th><th>Area</th></tr></thead>
            <tbody>
              ${data.diagnosi.map((d) => `
                <tr>
                  <td class="mono">${escapeHtml(d.data_diagnosi)}</td>
                  <td class="mono">${escapeHtml(d.codice_icd)}</td>
                  <td>${escapeHtml(d.descrizione)}</td>
                  <td>${escapeHtml(d.area_terapeutica || "Comorbidità")}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h3 class="card-title" style="margin-bottom:0.5rem">Piani terapeutici</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Piano</th><th>Principio attivo</th><th>Struttura</th><th>Validità</th><th>Stato</th></tr></thead>
            <tbody>
              ${data.piani.map((p) => `
                <tr>
                  <td class="mono">${escapeHtml(p.codice_piano)}</td>
                  <td>${escapeHtml(p.principio_attivo)}</td>
                  <td>${escapeHtml(p.struttura_denominazione)}</td>
                  <td class="mono">${escapeHtml(p.data_emissione)} → ${escapeHtml(p.data_scadenza)}</td>
                  <td>${renderStatusBadge(p.stato_conformita)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </section>

      <div id="drawer-patient-chart-wrap" class="hidden">
        <h3 class="card-title" style="margin-bottom:0.5rem">Andamento scala clinica nel tempo</h3>
        <div id="drawer-patient-chart" style="width:100%;height:210px"></div>
      </div>

      <section>
        <h3 class="card-title" style="margin-bottom:0.5rem">Visite di follow-up e note cliniche</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Data</th><th>Principio</th><th>Scala</th><th>Valore</th><th>Nota clinica</th></tr></thead>
            <tbody>
              ${data.visite.map((v) => `
                <tr>
                  <td class="mono">${escapeHtml(v.data_visita)}</td>
                  <td>${escapeHtml(v.principio_attivo)}</td>
                  <td>${escapeHtml(v.scala)}</td>
                  <td class="mono">${escapeHtml(v.valore)}</td>
                  <td>${escapeHtml(v.nota_clinica || "-")}</td>
                </tr>`).join("") || '<tr><td colspan="5">Nessuna visita registrata</td></tr>'}
            </tbody>
          </table>
        </div>
      </section>
      `
    );

    const numVisits = data.visite.filter((v) => v.valore !== null && !Number.isNaN(Number(String(v.valore).replace(",", "."))));
    if (numVisits.length >= 2) {
      const wrap = document.getElementById("drawer-patient-chart-wrap");
      wrap.classList.remove("hidden");
      initChart(document.getElementById("drawer-patient-chart"), {
        tooltip: { trigger: "axis" },
        grid: { left: 10, right: 16, top: 18, bottom: 24, containLabel: true },
        xAxis: { type: "category", data: numVisits.map((v) => v.data_visita) },
        yAxis: { type: "value", name: numVisits[0].scala },
        series: [{ type: "line", smooth: true, name: numVisits[0].scala, data: numVisits.map((v) => Number(String(v.valore).replace(",", "."))) }],
      });
    }
  } catch (err) {
    openDrawer("Errore", codice, `<p>${escapeHtml(err.message)}</p>`);
  }
}

// --------------------------------------------------------------------------
// Views Rendering
// --------------------------------------------------------------------------
async function renderOverview() {
  const container = document.getElementById("view-container");
  container.innerHTML = `<p class="page-subtitle">Caricamento panoramica...</p>`;
  const data = await apiGet(`/api/overview?area=${encodeURIComponent(state.area)}`);
  const k = data.kpis;
  const sp = k.sparkline_spesa_mensile || [];

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1 class="page-title">Panoramica regionale</h1>
        <p class="page-subtitle">Confronto territoriale per ASL di residenza e strutture prescrittrici · Area: ${escapeHtml(data.area)}</p>
      </div>
    </div>

    <section class="kpi-grid" aria-label="Indicatori chiave">
      <article class="kpi-card kpi-hero">
        <p class="kpi-label">Spesa farmaceutica erogata</p>
        <p class="kpi-value">${fmtCompactEuro(k.spesa_totale)}</p>
        <p class="kpi-meta">${fmtInt(k.totale_erogazioni)} erogazioni · ${fmtEuro(k.spesa_totale)}</p>
        <div id="kpi-sparkline" class="kpi-spark" role="img" aria-label="Andamento mensile spesa ultimi 12 mesi"></div>
      </article>
      <article class="kpi-card">
        <p class="kpi-label">Pazienti in terapia</p>
        <p class="kpi-value">${fmtInt(k.pazienti_terapia)}</p>
        <p class="kpi-meta">${fmtInt(k.totale_piani)} piani terapeutici totali</p>
      </article>
      <article class="kpi-card">
        <p class="kpi-label">Piani in scadenza (30 gg)</p>
        <p class="kpi-value">${fmtInt(k.piani_scad_30g)}</p>
        <p class="kpi-meta"><span class="badge badge-warn">Finestra al 30/10/2026</span></p>
      </article>
      <article class="kpi-card">
        <p class="kpi-label">Anomalie storiche rilevate</p>
        <p class="kpi-value">${fmtInt(k.piani_non_conformi)} <span style="font-size:0.9rem;color:var(--text-muted)">piani</span></p>
        <p class="kpi-meta"><span class="badge badge-err">${fmtInt(k.erogazioni_non_conformi)} erogazioni NC</span></p>
      </article>
    </section>

    <div class="grid-asym">
      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Spesa e pazienti per ASL</h2>
            <p class="card-subtitle">Spesa erogata (M€) vs assistiti in terapia</p>
          </div>
        </div>
        <div class="card-body">
          <div id="chart-asl" class="chart-box" role="img" aria-label="Spesa farmaceutica e numero pazienti per ASL"></div>
        </div>
      </article>

      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Top 12 strutture prescrittrici</h2>
            <p class="card-subtitle">Ordinamento decrescente per spesa associata</p>
          </div>
        </div>
        <div class="card-body">
          <div id="chart-top-str" class="chart-box" role="img" aria-label="Prime dodici strutture prescrittrici per spesa"></div>
        </div>
      </article>
    </div>

    <article class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Dettaglio strutture prescrittrici (${data.top_strutture.length})</h2>
          <p class="card-subtitle">Seleziona una struttura per aprire autorizzazioni, medici e registri AIFA</p>
        </div>
        <div style="display:flex;gap:0.5rem;align-items:center">
          <label for="str-search" class="sr-only">Cerca struttura</label>
          <input id="str-search" class="input-control" type="search" placeholder="Filtra per nome o codice..." />
          <button type="button" id="str-export-btn" class="btn btn-secondary">Esporta CSV</button>
        </div>
      </div>
      <div class="card-body">
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr><th>Codice</th><th>Struttura</th><th>Azienda</th><th>Comune</th><th>Pazienti</th><th>Piani</th><th>Spesa totale</th><th>Media / paz.</th></tr>
            </thead>
            <tbody id="str-table-body"></tbody>
          </table>
        </div>
      </div>
    </article>
  `;

  if (sp.length) {
    const t = getThemeTokens();
    initChart(document.getElementById("kpi-sparkline"), {
      grid: { left: 0, right: 0, top: 4, bottom: 2 },
      tooltip: { trigger: "axis", formatter: (p) => `${p[0].name}: ${fmtCompactEuro(p[0].value)}` },
      xAxis: { type: "category", show: false, data: sp.map((x) => x.mese) },
      yAxis: { type: "value", show: false },
      series: [{ type: "line", smooth: true, showSymbol: false, lineStyle: { width: 2, color: t.accent }, areaStyle: { opacity: 0.18, color: t.accent }, data: sp.map((x) => x.spesa_euro) }],
    });
  }

  initChart(document.getElementById("chart-asl"), {
    tooltip: { trigger: "axis" },
    legend: { top: 0 },
    grid: { left: 10, right: 16, top: 34, bottom: 38, containLabel: true },
    xAxis: { type: "category", data: data.asl_summary.map((a) => a.asl_residenza), axisLabel: { rotate: 18 } },
    yAxis: [{ type: "value", name: "M€" }, { type: "value", name: "Pazienti" }],
    series: [
      { type: "bar", name: "Spesa (M€)", data: data.asl_summary.map((a) => Number((a.spesa_totale_euro / 1e6).toFixed(2))) },
      { type: "line", name: "Pazienti", yAxisIndex: 1, data: data.asl_summary.map((a) => a.pazienti_in_terapia) },
    ],
  });

  const top12 = [...data.top_strutture].slice(0, 12).reverse();
  initChart(document.getElementById("chart-top-str"), {
    tooltip: { trigger: "axis" },
    grid: { left: 10, right: 24, top: 12, bottom: 16, containLabel: true },
    xAxis: { type: "value", name: "M€" },
    yAxis: { type: "category", data: top12.map((s) => s.denominazione), axisLabel: { width: 170, overflow: "truncate" } },
    series: [{ type: "bar", name: "Spesa (M€)", data: top12.map((s) => Number((s.spesa_totale_euro / 1e6).toFixed(2))) }],
  });

  const tbody = document.getElementById("str-table-body");
  const drawRows = (rows) => {
    tbody.innerHTML = rows.map((s) => `
      <tr>
        <td class="mono">${escapeHtml(s.codice_struttura)}</td>
        <td><button type="button" class="row-link-btn" data-open-str="${escapeHtml(s.codice_struttura)}">${escapeHtml(s.denominazione)}</button></td>
        <td>${escapeHtml(s.azienda_sanitaria || "-")}</td>
        <td>${escapeHtml(s.comune || "-")}</td>
        <td>${fmtInt(s.pazienti_in_terapia)}</td>
        <td>${fmtInt(s.totale_piani)}</td>
        <td>${fmtEuro(s.spesa_totale_euro)}</td>
        <td>${fmtEuro(s.spesa_media_paziente)}</td>
      </tr>`).join("");
    tbody.querySelectorAll("[data-open-str]").forEach((btn) => {
      btn.addEventListener("click", () => openStrutturaDrawer(btn.getAttribute("data-open-str")));
    });
  };
  drawRows(data.top_strutture);

  document.getElementById("str-search").addEventListener("input", (e) => {
    const q = e.target.value.toLowerCase().trim();
    const filtered = !q ? data.top_strutture : data.top_strutture.filter((s) =>
      s.denominazione.toLowerCase().includes(q) || s.codice_struttura.toLowerCase().includes(q) || (s.comune || "").toLowerCase().includes(q)
    );
    drawRows(filtered);
  });

  document.getElementById("str-export-btn").addEventListener("click", () => {
    exportCsv("strutture_spesa.csv", ["codice_struttura", "denominazione", "azienda_sanitaria", "comune", "pazienti_in_terapia", "totale_piani", "spesa_totale_euro", "spesa_media_paziente"], data.top_strutture);
  });
}

async function renderSpending() {
  const container = document.getElementById("view-container");
  container.innerHTML = `<p class="page-subtitle">Caricamento analisi economica...</p>`;
  const data = await apiGet(`/api/spending?area=${encodeURIComponent(state.area)}`);
  const top10Share = data.pareto_principi.slice(0, 10).reduce((acc, x) => acc + Number(x.quota_pct || 0), 0);

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1 class="page-title">Spesa e principi attivi</h1>
        <p class="page-subtitle">Concentrazione della spesa per area terapeutica, curva di Pareto e trend mensile per canale · Area: ${escapeHtml(data.area)}</p>
      </div>
    </div>

    <div class="grid-asym">
      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Spesa per area terapeutica</h2>
            <p class="card-subtitle">Quote sul totale erogato regionale</p>
          </div>
        </div>
        <div class="card-body">
          <div id="chart-area-pie" class="chart-box" role="img" aria-label="Distribuzione spesa per area terapeutica"></div>
        </div>
      </article>

      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Analisi Pareto principi attivi</h2>
            <p class="card-subtitle">I primi 10 principi attivi concentrano il ${top10Share.toFixed(1)}% della spesa filtrata</p>
          </div>
        </div>
        <div class="card-body">
          <div id="chart-pareto" class="chart-box" role="img" aria-label="Curva di Pareto dei 15 principi attivi più costosi"></div>
        </div>
      </article>
    </div>

    <article class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Andamento temporale mensile per canale</h2>
          <p class="card-subtitle">Distribuzione diretta vs Distribuzione per conto (con zoom interattivo)</p>
        </div>
      </div>
      <div class="card-body">
        <div id="chart-trend" class="chart-box" role="img" aria-label="Andamento mensile della spesa per canale"></div>
      </div>
    </article>

    <article class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Classifica principi attivi (${data.pareto_principi.length})</h2>
          <p class="card-subtitle">Seleziona un principio attivo per aprire il dossier EMA / AIFA / AIC</p>
        </div>
        <button type="button" id="pa-export-btn" class="btn btn-secondary">Esporta CSV</button>
      </div>
      <div class="card-body">
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>#</th><th>Principio attivo</th><th>Erogazioni</th><th>Confezioni</th><th>Spesa totale</th><th>Quota %</th><th>Cumulata %</th></tr></thead>
            <tbody id="pa-table-body">
              ${data.pareto_principi.map((p, idx) => `
                <tr>
                  <td class="mono">${idx + 1}</td>
                  <td><button type="button" class="row-link-btn" data-open-pa="${escapeHtml(p.principio_attivo)}">${escapeHtml(p.principio_attivo)}</button></td>
                  <td>${fmtInt(p.num_erogazioni)}</td>
                  <td>${fmtInt(p.totale_confezioni)}</td>
                  <td>${fmtEuro(p.spesa_totale_euro)}</td>
                  <td class="mono">${Number(p.quota_pct).toFixed(2)}%</td>
                  <td class="mono">${Number(p.quota_cumulativa_pct).toFixed(2)}%</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </div>
    </article>
  `;

  initChart(document.getElementById("chart-area-pie"), {
    tooltip: { trigger: "item", formatter: (p) => `${p.name}: ${fmtEuro(p.value)} (${p.percent}%)` },
    legend: { bottom: 0 },
    series: [{
      type: "pie",
      radius: ["46%", "72%"],
      center: ["50%", "44%"],
      label: { formatter: "{b}: {d}%" },
      data: data.by_area.map((a) => ({ name: a.area_terapeutica, value: a.spesa_totale_euro })),
    }],
  });

  const top15 = data.pareto_principi.slice(0, 15);
  initChart(document.getElementById("chart-pareto"), {
    tooltip: { trigger: "axis" },
    legend: { top: 0 },
    grid: { left: 10, right: 16, top: 32, bottom: 48, containLabel: true },
    xAxis: { type: "category", data: top15.map((p) => p.principio_attivo), axisLabel: { rotate: 28 } },
    yAxis: [{ type: "value", name: "M€" }, { type: "value", name: "% Cum.", min: 0, max: 100 }],
    series: [
      { type: "bar", name: "Spesa (M€)", data: top15.map((p) => Number((p.spesa_totale_euro / 1e6).toFixed(2))) },
      { type: "line", name: "% Cumulativa", yAxisIndex: 1, data: top15.map((p) => p.quota_cumulativa_pct) },
    ],
  });

  initChart(document.getElementById("chart-trend"), {
    tooltip: { trigger: "axis" },
    legend: { top: 0 },
    grid: { left: 10, right: 16, top: 32, bottom: 54, containLabel: true },
    dataZoom: [{ type: "inside" }, { type: "slider" }],
    xAxis: { type: "category", data: data.monthly_trend.map((m) => m.anno_mese) },
    yAxis: { type: "value", name: "M€" },
    series: [
      { type: "line", name: "Distribuzione diretta", stack: "tot", areaStyle: { opacity: 0.25 }, showSymbol: false, data: data.monthly_trend.map((m) => Number((m.distribuzione_diretta / 1e6).toFixed(2))) },
      { type: "line", name: "Distribuzione per conto", stack: "tot", areaStyle: { opacity: 0.25 }, showSymbol: false, data: data.monthly_trend.map((m) => Number((m.distribuzione_per_conto / 1e6).toFixed(2))) },
    ],
  });

  document.querySelectorAll("[data-open-pa]").forEach((btn) => {
    btn.addEventListener("click", () => openPrincipioDrawer(btn.getAttribute("data-open-pa")));
  });
  document.getElementById("pa-export-btn").addEventListener("click", () => {
    exportCsv("principi_attivi_spesa.csv", ["principio_attivo", "num_erogazioni", "totale_confezioni", "spesa_totale_euro", "quota_pct", "quota_cumulativa_pct"], data.pareto_principi);
  });
}

async function renderCompliance() {
  const container = document.getElementById("view-container");
  container.innerHTML = `<p class="page-subtitle">Caricamento audit conformità...</p>`;
  const data = await apiGet(`/api/compliance?area=${encodeURIComponent(state.area)}`);
  const t = getThemeTokens();

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1 class="page-title">Conformità e scadenze</h1>
        <p class="page-subtitle">Scadenze piani al 30/09/2026 e audit delle anomalie storiche per ASL e struttura · Area: ${escapeHtml(data.area)}</p>
      </div>
    </div>

    <div class="grid-2">
      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Piani terapeutici in scadenza</h2>
            <p class="card-subtitle">Finestra 90 giorni dal 30/09/2026</p>
          </div>
        </div>
        <div class="card-body">
          <div id="chart-scadenze" class="chart-box" role="img" aria-label="Piani terapeutici in scadenza entro 30, 60 e 90 giorni"></div>
        </div>
      </article>

      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Piani storici non conformi per ASL (%)</h2>
            <p class="card-subtitle">Emessi da strutture prive di autorizzazione regionale alla data</p>
          </div>
        </div>
        <div class="card-body">
          <div id="chart-nc-asl" class="chart-box" role="img" aria-label="Percentuale piani non conformi per ASL"></div>
        </div>
      </article>
    </div>

    <article class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Registri di dettaglio</h2>
          <p class="card-subtitle">Esplora piani in scadenza e anomalie storiche</p>
        </div>
        <div class="segmented" role="tablist" aria-label="Tabelle conformità">
          <button type="button" role="tab" class="seg-btn ${state.complianceTab === "expiring" ? "active" : ""}" data-ctab="expiring">In scadenza 30gg (${data.expiring_30d_list.length})</button>
          <button type="button" role="tab" class="seg-btn ${state.complianceTab === "piani" ? "active" : ""}" data-ctab="piani">Piani non conformi (${data.non_compliant_piani.length})</button>
          <button type="button" role="tab" class="seg-btn ${state.complianceTab === "erogazioni" ? "active" : ""}" data-ctab="erogazioni">Erogazioni anomale (${data.anomalous_erogazioni.length})</button>
        </div>
      </div>
      <div class="card-body" id="compliance-table-host"></div>
    </article>
  `;

  initChart(document.getElementById("chart-scadenze"), {
    tooltip: { trigger: "axis" },
    legend: { top: 0 },
    grid: { left: 10, right: 16, top: 32, bottom: 20, containLabel: true },
    xAxis: { type: "category", data: data.expiring_buckets.map((b) => b.fascia_scadenza) },
    yAxis: { type: "value", name: "Conteggio" },
    series: [
      { type: "bar", name: "Piani", data: data.expiring_buckets.map((b) => b.num_piani) },
      { type: "bar", name: "Pazienti", data: data.expiring_buckets.map((b) => b.pazienti_coinvolti) },
    ],
  });

  initChart(document.getElementById("chart-nc-asl"), {
    tooltip: { trigger: "axis" },
    grid: { left: 10, right: 16, top: 18, bottom: 38, containLabel: true },
    xAxis: { type: "category", data: data.non_compliant_by_asl.map((a) => a.asl_residenza), axisLabel: { rotate: 18 } },
    yAxis: { type: "value", name: "% NC" },
    series: [{ type: "bar", name: "% Piani non conformi", itemStyle: { color: t.warn }, data: data.non_compliant_by_asl.map((a) => a.pct_non_conformi) }],
  });

  const drawCompTab = () => {
    const host = document.getElementById("compliance-table-host");
    if (state.complianceTab === "expiring") {
      host.innerHTML = `
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Piano</th><th>Paziente</th><th>Principio attivo</th><th>Struttura</th><th>Emissione</th><th>Scadenza</th></tr></thead>
          <tbody>
            ${data.expiring_30d_list.map((r) => `
              <tr>
                <td class="mono">${escapeHtml(r.codice_piano)}</td>
                <td><button type="button" class="row-link-btn" data-open-paz="${escapeHtml(r.codice_paziente)}">${escapeHtml(r.codice_paziente)}</button></td>
                <td>${escapeHtml(r.principio_attivo)}</td>
                <td>${escapeHtml(r.struttura)}</td>
                <td class="mono">${escapeHtml(r.data_emissione)}</td>
                <td class="mono">${escapeHtml(r.data_scadenza)}</td>
              </tr>`).join("") || '<tr><td colspan="6">Nessun piano in scadenza nei prossimi 30 giorni</td></tr>'}
          </tbody>
        </table></div>`;
    } else if (state.complianceTab === "piani") {
      host.innerHTML = `
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Piano</th><th>Paziente</th><th>Struttura</th><th>Principio attivo</th><th>Indicazione</th><th>Stato</th></tr></thead>
          <tbody>
            ${data.non_compliant_piani.map((r) => `
              <tr>
                <td class="mono">${escapeHtml(r.codice_piano)}</td>
                <td><button type="button" class="row-link-btn" data-open-paz="${escapeHtml(r.codice_paziente)}">${escapeHtml(r.codice_paziente)}</button></td>
                <td>${escapeHtml(r.struttura_denominazione)}</td>
                <td>${escapeHtml(r.principio_attivo)}</td>
                <td class="mono">${escapeHtml(r.codice_indicazione)}</td>
                <td>${renderStatusBadge(r.stato_conformita)}</td>
              </tr>`).join("") || '<tr><td colspan="6">Nessun piano non conforme</td></tr>'}
          </tbody>
        </table></div>`;
    } else {
      host.innerHTML = `
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Erogazione</th><th>Rif. Prescrizione</th><th>Data</th><th>Principio attivo</th><th>Costo</th><th>Farmacia</th><th>Esito Audit</th></tr></thead>
          <tbody>
            ${data.anomalous_erogazioni.map((r) => `
              <tr>
                <td class="mono">${escapeHtml(r.codice_erogazione)}</td>
                <td class="mono">${escapeHtml(r.codice_prescrizione_raw)}</td>
                <td class="mono">${escapeHtml(r.data_erogazione)}</td>
                <td>${escapeHtml(r.principio_attivo)}</td>
                <td>${fmtEuro(r.costo_euro)}</td>
                <td>${escapeHtml(r.nome_farmacia)}</td>
                <td>${renderStatusBadge(r.stato_conformita)}</td>
              </tr>`).join("") || '<tr><td colspan="7">Nessuna erogazione anomala</td></tr>'}
          </tbody>
        </table></div>`;
    }
    host.querySelectorAll("[data-open-paz]").forEach((b) => {
      b.addEventListener("click", () => openPazienteDrawer(b.getAttribute("data-open-paz")));
    });
  };
  drawCompTab();

  document.querySelectorAll("[data-ctab]").forEach((b) => {
    b.addEventListener("click", () => {
      state.complianceTab = b.getAttribute("data-ctab");
      document.querySelectorAll("[data-ctab]").forEach((x) => x.classList.toggle("active", x === b));
      drawCompTab();
    });
  });
}

async function renderRegulatory() {
  const container = document.getElementById("view-container");
  container.innerHTML = `<p class="page-subtitle">Caricamento flussi regolatori e simulatore...</p>`;
  const [data, meta] = await Promise.all([
    apiGet(`/api/regulatory?area=${encodeURIComponent(state.area)}`),
    state.meta ? Promise.resolve(state.meta) : apiGet("/api/meta"),
  ]);
  state.meta = meta;

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1 class="page-title">Regolatorio, delibere e simulatore</h1>
        <p class="page-subtitle">Tempi di recepimento regionale, allineamento registri AIFA, lettura atti e simulatore dry-run delle regole Oracle</p>
      </div>
    </div>

    <div class="grid-2">
      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Tempo medio GU → Atto regionale</h2>
            <p class="card-subtitle">Giorni medi tra pubblicazione in Gazzetta Ufficiale e recepimento</p>
          </div>
        </div>
        <div class="card-body">
          <div id="chart-tempi" class="chart-box" role="img" aria-label="Tempo medio in giorni tra Gazzetta Ufficiale e atto regionale"></div>
        </div>
      </article>

      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Allineamento Regione vs Registri AIFA</h2>
            <p class="card-subtitle">Confronto tra centri autorizzati e abilitazioni ai registri</p>
          </div>
        </div>
        <div class="card-body">
          <div id="chart-align" class="chart-box" role="img" aria-label="Allineamento tra autorizzazioni regionali e registri AIFA"></div>
        </div>
      </article>
    </div>

    <!-- Simulatore Operativo 4-in-1 -->
    <article class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Simulatore operativo & Trigger Oracle (Dry-Run)</h2>
          <p class="card-subtitle">Verifica prescrivibilità e regole dei trigger PL/SQL senza alterare i dati</p>
        </div>
        <div class="segmented" role="tablist" aria-label="Modalità simulatore">
          <button type="button" role="tab" class="seg-btn ${state.simMode === "prescrivibilita" ? "active" : ""}" data-smode="prescrivibilita">Prescrivibilità</button>
          <button type="button" role="tab" class="seg-btn ${state.simMode === "trigger_piano" ? "active" : ""}" data-smode="trigger_piano">Trigger Piano</button>
          <button type="button" role="tab" class="seg-btn ${state.simMode === "trigger_prescrizione" ? "active" : ""}" data-smode="trigger_prescrizione">Trigger Prescrizione</button>
          <button type="button" role="tab" class="seg-btn ${state.simMode === "trigger_atto_sostitutivo" ? "active" : ""}" data-smode="trigger_atto_sostitutivo">Atto Sostitutivo</button>
        </div>
      </div>
      <div class="card-body" id="simulator-host"></div>
    </article>

    <!-- Archivio Atti e Delibere Regionali -->
    <article class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Archivio atti e delibere regionali (${data.atti_regionali.length})</h2>
          <p class="card-subtitle">Seleziona un protocollo per leggere il testo integrale della delibera e i centri autorizzati</p>
        </div>
        <div>
          <label for="atto-search" class="sr-only">Cerca atto regionale</label>
          <input id="atto-search" class="input-control" type="search" placeholder="Cerca protocollo, determina o farmaco..." />
        </div>
      </div>
      <div class="card-body">
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Protocollo</th><th>Data</th><th>Tipo</th><th>Oggetto</th><th>Determina</th><th>Pagine</th><th>Centri</th></tr></thead>
            <tbody id="atti-table-body"></tbody>
          </table>
        </div>
      </div>
    </article>
  `;

  initChart(document.getElementById("chart-tempi"), {
    tooltip: { trigger: "axis" },
    grid: { left: 10, right: 16, top: 24, bottom: 24, containLabel: true },
    xAxis: { type: "category", data: data.reception_times.map((r) => r.area_terapeutica) },
    yAxis: { type: "value", name: "Giorni medi" },
    series: [{ type: "bar", name: "Giorni medi", label: { show: true, position: "top" }, data: data.reception_times.map((r) => r.media_giorni) }],
  });

  initChart(document.getElementById("chart-align"), {
    tooltip: { trigger: "item", formatter: "{b}: {c} ({d}%)" },
    legend: { bottom: 0 },
    series: [{
      type: "pie",
      radius: ["45%", "72%"],
      center: ["50%", "44%"],
      label: { formatter: "{b}: {d}%" },
      data: data.registry_alignment.map((a) => ({ name: a.stato, value: a.coppie })),
    }],
  });

  // Render simulator host
  const drawSimulator = async () => {
    const host = document.getElementById("simulator-host");
    const strOpts = meta.strutture.map((s) => `<option value="${escapeHtml(s.codice_struttura)}">${escapeHtml(s.codice_struttura)} - ${escapeHtml(s.denominazione)}</option>`).join("");
    const paOpts = meta.principi_attivi.map((p) => `<option value="${escapeHtml(p.principio_attivo)}" ${p.principio_attivo === "ibrutinib" ? "selected" : ""}>${escapeHtml(p.principio_attivo)}</option>`).join("");
    const medOpts = meta.medici.map((m) => `<option value="${escapeHtml(m.codice_medico)}">${escapeHtml(m.codice_medico)} - ${escapeHtml(m.cognome)} ${escapeHtml(m.nome)} (${escapeHtml(m.codice_struttura)})</option>`).join("");

    if (state.simMode === "prescrivibilita") {
      host.innerHTML = `
        <div class="form-grid">
          <div class="field"><label for="sim-str">Struttura sanitaria</label><select id="sim-str" class="select-control">${strOpts}</select></div>
          <div class="field"><label for="sim-pa">Principio attivo</label><select id="sim-pa" class="select-control">${paOpts}</select></div>
          <div class="field"><label for="sim-ind">Indicazione terapeutica</label><select id="sim-ind" class="select-control"><option value="">Tutte le indicazioni</option></select></div>
          <div class="field"><label for="sim-dt">Data verifica</label><input id="sim-dt" type="date" class="input-control" value="2026-09-30" /></div>
          <button type="button" id="sim-run-btn" class="btn btn-primary">Verifica prescrivibilità</button>
        </div>
        <div id="sim-output"></div>`;

      const loadInds = async () => {
        const res = await apiGet(`/api/indicazioni?principio_attivo=${encodeURIComponent(document.getElementById("sim-pa").value)}`);
        document.getElementById("sim-ind").innerHTML = `<option value="">Tutte le indicazioni</option>` + res.indicazioni.map((i) => `<option value="${escapeHtml(i.codice_indicazione)}">${escapeHtml(i.codice_indicazione)} - ${escapeHtml(i.descrizione.slice(0, 55))}...</option>`).join("");
      };
      await loadInds();
      document.getElementById("sim-pa").addEventListener("change", loadInds);
      document.getElementById("sim-run-btn").addEventListener("click", async () => {
        const out = await apiPost("/api/simulate", {
          mode: "prescrivibilita",
          codice_struttura: document.getElementById("sim-str").value,
          principio_attivo: document.getElementById("sim-pa").value,
          codice_indicazione: document.getElementById("sim-ind").value || null,
          data_rif: document.getElementById("sim-dt").value,
        });
        renderSimOutput(out);
      });
    } else if (state.simMode === "trigger_piano") {
      host.innerHTML = `
        <div class="form-grid">
          <div class="field"><label for="sim-med">Medico prescrittore</label><select id="sim-med" class="select-control">${medOpts}</select></div>
          <div class="field"><label for="sim-str">Struttura emissione</label><select id="sim-str" class="select-control">${strOpts}</select></div>
          <div class="field"><label for="sim-pa">Principio attivo</label><select id="sim-pa" class="select-control">${paOpts}</select></div>
          <div class="field"><label for="sim-ind">Indicazione</label><select id="sim-ind" class="select-control"></select></div>
          <div class="field"><label for="sim-dt">Data emissione</label><input id="sim-dt" type="date" class="input-control" value="2026-09-30" /></div>
          <button type="button" id="sim-run-btn" class="btn btn-primary">Simula TRG_PIANO</button>
        </div>
        <div id="sim-output"></div>`;

      const loadInds = async () => {
        const res = await apiGet(`/api/indicazioni?principio_attivo=${encodeURIComponent(document.getElementById("sim-pa").value)}`);
        document.getElementById("sim-ind").innerHTML = res.indicazioni.map((i) => `<option value="${escapeHtml(i.codice_indicazione)}">${escapeHtml(i.codice_indicazione)} (${escapeHtml(i.area_terapeutica)})</option>`).join("") || '<option value="">Nessuna indicazione</option>';
      };
      await loadInds();
      document.getElementById("sim-pa").addEventListener("change", loadInds);
      document.getElementById("sim-run-btn").addEventListener("click", async () => {
        const out = await apiPost("/api/simulate", {
          mode: "trigger_piano",
          codice_medico: document.getElementById("sim-med").value,
          codice_struttura: document.getElementById("sim-str").value,
          principio_attivo: document.getElementById("sim-pa").value,
          codice_indicazione: document.getElementById("sim-ind").value,
          data_emissione: document.getElementById("sim-dt").value,
        });
        renderSimOutput(out);
      });
    } else if (state.simMode === "trigger_prescrizione") {
      host.innerHTML = `
        <div class="form-grid">
          <div class="field"><label for="sim-piano">Codice Piano (es. PT000001)</label><input id="sim-piano" class="input-control mono" value="PT000001" /></div>
          <div class="field"><label for="sim-dt-pr">Data prescrizione</label><input id="sim-dt-pr" type="date" class="input-control" value="2026-09-30" /></div>
          <div class="field"><label for="sim-aic">Codice AIC erogato (es. 043693100)</label><input id="sim-aic" class="input-control mono" value="043693100" /></div>
          <div class="field"><label for="sim-dt-er">Data erogazione</label><input id="sim-dt-er" type="date" class="input-control" value="2026-09-30" /></div>
          <button type="button" id="sim-run-btn" class="btn btn-primary">Simula Trigger</button>
        </div>
        <div id="sim-output"></div>`;
      document.getElementById("sim-run-btn").addEventListener("click", async () => {
        const out = await apiPost("/api/simulate", {
          mode: "trigger_prescrizione",
          codice_piano: document.getElementById("sim-piano").value.trim(),
          data_prescrizione: document.getElementById("sim-dt-pr").value,
          codice_aic: document.getElementById("sim-aic").value.trim() || null,
          data_erogazione: document.getElementById("sim-dt-er").value,
        });
        renderSimOutput(out);
      });
    } else {
      const attiConCentri = data.atti_regionali.filter((a) => a.num_centri_autorizzati > 0);
      host.innerHTML = `
        <div class="form-grid">
          <div class="field"><label for="sim-atto">Atto regionale da sostituire</label>
            <select id="sim-atto" class="select-control">
              ${attiConCentri.map((a) => `<option value="${a.id_atto}">${escapeHtml(a.protocollo || "ID " + a.id_atto)} (${a.num_centri_autorizzati} centri) — ${escapeHtml(a.oggetto.slice(0, 50))}...</option>`).join("")}
            </select>
          </div>
          <div class="field"><label for="sim-dt-nuovo">Data nuovo atto sostitutivo</label><input id="sim-dt-nuovo" type="date" class="input-control" value="2026-09-30" /></div>
          <button type="button" id="sim-run-btn" class="btn btn-primary">Anteprima Chiusura Automatica</button>
        </div>
        <div id="sim-output"></div>`;
      document.getElementById("sim-run-btn").addEventListener("click", async () => {
        const out = await apiPost("/api/simulate", {
          mode: "trigger_atto_sostitutivo",
          id_atto_sostituito: Number(document.getElementById("sim-atto").value),
          data_nuovo_atto: document.getElementById("sim-dt-nuovo").value,
        });
        renderSimOutput(out);
      });
    }
  };

  function renderSimOutput(out) {
    const el = document.getElementById("sim-output");
    const cls = out.status === "ok" ? "ok" : out.status === "partial" ? "partial" : "blocked";
    const checksHtml = (out.checks || []).map((c) => `
      <li>
        <span class="badge ${c.passed ? "badge-ok" : "badge-err"}">${c.passed ? "PASS" : "BLOCCO"}</span>
        <span><strong>${escapeHtml(c.step)}:</strong> ${escapeHtml(c.detail)}</span>
      </li>`).join("");
    el.innerHTML = `
      <div class="sim-result ${cls}">
        <strong>${escapeHtml(out.message)}</strong>
        ${out.oracle_code ? ` <span class="badge badge-err mono">${escapeHtml(out.oracle_code)}</span>` : ""}
        <ul class="checklist">${checksHtml}</ul>
      </div>`;
  }

  await drawSimulator();
  document.querySelectorAll("[data-smode]").forEach((b) => {
    b.addEventListener("click", async () => {
      state.simMode = b.getAttribute("data-smode");
      document.querySelectorAll("[data-smode]").forEach((x) => x.classList.toggle("active", x === b));
      await drawSimulator();
    });
  });

  // Render Atti table
  const attiBody = document.getElementById("atti-table-body");
  const drawAtti = (rows) => {
    attiBody.innerHTML = rows.slice(0, 120).map((a) => `
      <tr>
        <td class="mono"><button type="button" class="row-link-btn" data-open-atto="${a.id_atto}">${escapeHtml(a.protocollo || "Nota #" + a.id_atto)}</button></td>
        <td class="mono">${escapeHtml(a.data_atto || "-")}</td>
        <td><span class="badge badge-neutral">${escapeHtml(a.tipo_atto)}</span></td>
        <td>${escapeHtml(a.oggetto)}</td>
        <td class="mono">${escapeHtml(a.numero_determina || "-")}</td>
        <td class="mono">${fmtInt(a.num_pagine_testo)}</td>
        <td class="mono">${fmtInt(a.num_centri_autorizzati)}</td>
      </tr>`).join("");
    attiBody.querySelectorAll("[data-open-atto]").forEach((b) => {
      b.addEventListener("click", () => openAttoDrawer(Number(b.getAttribute("data-open-atto"))));
    });
  };
  drawAtti(data.atti_regionali);

  document.getElementById("atto-search").addEventListener("input", (e) => {
    const q = e.target.value.toLowerCase().trim();
    const filtered = !q ? data.atti_regionali : data.atti_regionali.filter((a) =>
      (a.protocollo || "").toLowerCase().includes(q) ||
      a.oggetto.toLowerCase().includes(q) ||
      (a.numero_determina || "").toLowerCase().includes(q)
    );
    drawAtti(filtered);
  });
}

async function renderFollowup() {
  const container = document.getElementById("view-container");
  container.innerHTML = `<p class="page-subtitle">Caricamento follow-up clinico...</p>`;
  const data = await apiGet(`/api/followup?area=${encodeURIComponent(state.area)}`);

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1 class="page-title">Pazienti e follow-up clinico</h1>
        <p class="page-subtitle">Distribuzione delle scale cliniche e cartella individuale del paziente · Area: ${escapeHtml(data.area)}</p>
      </div>
    </div>

    <div class="grid-asym">
      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Scale cliniche di monitoraggio</h2>
            <p class="card-subtitle">Visite di controllo registrate per scala</p>
          </div>
        </div>
        <div class="card-body">
          <div id="chart-scales" class="chart-box-tall" role="img" aria-label="Distribuzione visite di follow-up per scala clinica"></div>
        </div>
      </article>

      <article class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Ricerca cartella paziente</h2>
            <p class="card-subtitle">Seleziona un paziente per visualizzare diagnosi, piani e note cliniche</p>
          </div>
          <div>
            <label for="paz-search" class="sr-only">Cerca paziente</label>
            <input id="paz-search" class="input-control" type="search" placeholder="Codice PAZ, comune o ASL..." />
          </div>
        </div>
        <div class="card-body">
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Codice</th><th>Sesso</th><th>Comune</th><th>ASL</th><th>Piani</th><th>Visite</th></tr></thead>
              <tbody id="paz-table-body"></tbody>
            </table>
          </div>
        </div>
      </article>
    </div>
  `;

  const sc = [...data.scales].reverse();
  initChart(document.getElementById("chart-scales"), {
    tooltip: { trigger: "axis" },
    grid: { left: 10, right: 24, top: 12, bottom: 16, containLabel: true },
    xAxis: { type: "value", name: "Visite" },
    yAxis: { type: "category", data: sc.map((s) => s.scala) },
    series: [{ type: "bar", name: "Visite", data: sc.map((s) => s.num_visite) }],
  });

  const drawPatients = (rows) => {
    const tbody = document.getElementById("paz-table-body");
    tbody.innerHTML = rows.map((p) => `
      <tr>
        <td class="mono"><button type="button" class="row-link-btn" data-open-paz="${escapeHtml(p.codice_paziente)}">${escapeHtml(p.codice_paziente)}</button></td>
        <td>${escapeHtml(p.sesso)}</td>
        <td>${escapeHtml(p.comune_residenza)}</td>
        <td>${escapeHtml(p.asl)}</td>
        <td class="mono">${fmtInt(p.num_piani)}</td>
        <td class="mono">${fmtInt(p.num_visite)}</td>
      </tr>`).join("") || '<tr><td colspan="6">Nessun paziente trovato</td></tr>';
    tbody.querySelectorAll("[data-open-paz]").forEach((b) => {
      b.addEventListener("click", () => openPazienteDrawer(b.getAttribute("data-open-paz")));
    });
  };
  drawPatients(data.patients);

  let timer = null;
  document.getElementById("paz-search").addEventListener("input", (e) => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const res = await apiGet(`/api/followup?area=${encodeURIComponent(state.area)}&q=${encodeURIComponent(e.target.value)}`);
      drawPatients(res.patients);
    }, 220);
  });
}

async function renderCurrentView() {
  clearCharts();
  try {
    if (state.view === "overview") await renderOverview();
    else if (state.view === "spending") await renderSpending();
    else if (state.view === "compliance") await renderCompliance();
    else if (state.view === "regulatory") await renderRegulatory();
    else if (state.view === "followup") await renderFollowup();
  } catch (err) {
    document.getElementById("view-container").innerHTML = `
      <div class="sim-result blocked" role="alert">
        <strong>Errore di caricamento vista:</strong> ${escapeHtml(err.message)}
      </div>`;
  }
}

// --------------------------------------------------------------------------
// Spotlight AI Dock (Sempre Presente in Basso su Ogni Schermata)
// --------------------------------------------------------------------------
const aiPanel = document.getElementById("ai-panel");
const aiInput = document.getElementById("ai-spotlight-input");
const aiToggleBtn = document.getElementById("ai-toggle-panel-btn");
const aiResultBody = document.getElementById("ai-result-body");
const aiExportBtn = document.getElementById("ai-export-btn");

function setAiPanelOpen(open) {
  aiPanel.classList.toggle("hidden", !open);
  aiToggleBtn.setAttribute("aria-expanded", String(open));
}

function renderAiChips() {
  const row = document.getElementById("ai-chips-row");
  const chips = CONTEXT_CHIPS[state.view] || CONTEXT_CHIPS.overview;
  row.innerHTML = chips.map((c) => `<button type="button" class="ai-chip">${escapeHtml(c)}</button>`).join("");
  row.querySelectorAll(".ai-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      aiInput.value = btn.textContent;
      submitAiQuestion(btn.textContent);
    });
  });
}

async function submitAiQuestion(question) {
  setAiPanelOpen(true);
  aiExportBtn.classList.add("hidden");
  aiResultBody.innerHTML = `<p class="page-subtitle">Traduzione in SQL ed esecuzione in sola lettura...</p>`;

  const res = await apiPost("/api/assistant", { question });
  if (!res.ok) {
    aiResultBody.innerHTML = `
      <div class="sim-result blocked" role="alert">
        <strong>Richiesta bloccata o non valida:</strong> ${escapeHtml(res.error)}
      </div>
      ${res.sql ? `<pre class="sql-box">${escapeHtml(res.sql)}</pre>` : ""}`;
    return;
  }

  state.lastAiResult = res;
  if (res.rows.length > 0) aiExportBtn.classList.remove("hidden");

  const tableHtml = res.rows.length
    ? `<div class="table-wrap" style="max-height:240px">
         <table class="data-table">
           <thead><tr>${res.columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("")}</tr></thead>
           <tbody>
             ${res.rows.slice(0, 60).map((r) => `<tr>${res.columns.map((c) => `<td>${escapeHtml(r[c])}</td>`).join("")}</tr>`).join("")}
           </tbody>
         </table>
       </div>`
    : `<p class="page-subtitle">La query non ha restituito record.</p>`;

  aiResultBody.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem">
      <span class="card-subtitle">${fmtInt(res.row_count)} righe restituite su <strong class="mono">${escapeHtml(res.engine)}</strong></span>
    </div>
    ${res.chart_hint ? `<div id="ai-auto-chart" style="width:100%;height:200px"></div>` : ""}
    ${tableHtml}
    <details>
      <summary style="cursor:pointer;font-size:0.78rem;color:var(--text-muted)">Mostra SQL generato</summary>
      <pre class="sql-box" style="margin-top:0.4rem">${escapeHtml(res.sql)}</pre>
    </details>
  `;

  if (res.chart_hint && res.rows.length > 1) {
    initChart(document.getElementById("ai-auto-chart"), {
      tooltip: { trigger: "axis" },
      grid: { left: 10, right: 16, top: 14, bottom: 32, containLabel: true },
      xAxis: { type: "category", data: res.rows.map((r) => String(r[res.chart_hint.x] ?? "")), axisLabel: { rotate: 18 } },
      yAxis: { type: "value", name: res.chart_hint.y },
      series: [{ type: "bar", data: res.rows.map((r) => Number(r[res.chart_hint.y] || 0)) }],
    });
  }
}

document.getElementById("ai-spotlight-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = aiInput.value.trim();
  if (!q) {
    setAiPanelOpen(true);
    return;
  }
  submitAiQuestion(q);
});

aiInput.addEventListener("focus", () => {
  if (aiResultBody.innerHTML.trim() === "") {
    aiResultBody.innerHTML = `<p class="page-subtitle">Seleziona un suggerimento qui sopra o scrivi una domanda sui dati in italiano.</p>`;
  }
  setAiPanelOpen(true);
});

aiToggleBtn.addEventListener("click", () => {
  const isOpen = !aiPanel.classList.contains("hidden");
  setAiPanelOpen(!isOpen);
  if (!isOpen && aiResultBody.innerHTML.trim() === "") {
    aiResultBody.innerHTML = `<p class="page-subtitle">Seleziona un suggerimento qui sopra o scrivi una domanda sui dati in italiano.</p>`;
  }
});

document.getElementById("ai-close-panel-btn").addEventListener("click", () => setAiPanelOpen(false));
aiExportBtn.addEventListener("click", () => {
  if (state.lastAiResult) {
    exportCsv("assistente_sql.csv", state.lastAiResult.columns, state.lastAiResult.rows);
  }
});

document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    setAiPanelOpen(true);
    aiInput.focus();
  } else if (e.key === "Escape" && !aiPanel.classList.contains("hidden") && !drawerEl.open) {
    setAiPanelOpen(false);
  }
});

// --------------------------------------------------------------------------
// Bootstrap
// --------------------------------------------------------------------------
async function bootstrap() {
  applyTheme(state.theme);

  document.getElementById("theme-toggle-btn").addEventListener("click", () => {
    applyTheme(state.theme === "dark" ? "light" : "dark");
    renderCurrentView();
  });

  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mobileDlg = document.getElementById("mobile-nav-dialog");
      if (mobileDlg.open) mobileDlg.close();
      setActiveNav(btn.getAttribute("data-view"));
      renderCurrentView();
    });
  });

  const mobileDlg = document.getElementById("mobile-nav-dialog");
  document.getElementById("mobile-menu-btn").addEventListener("click", () => mobileDlg.showModal());
  document.getElementById("mobile-nav-close").addEventListener("click", () => mobileDlg.close());
  mobileDlg.addEventListener("click", (e) => { if (e.target === mobileDlg) mobileDlg.close(); });

  document.getElementById("area-select").addEventListener("change", (e) => {
    state.area = e.target.value;
    renderCurrentView();
  });

  document.getElementById("refresh-btn").addEventListener("click", async () => {
    await apiPost("/api/cache/clear", {});
    renderCurrentView();
  });

  try {
    state.meta = await apiGet("/api/meta");
    const dot = document.getElementById("db-status-dot");
    const lbl = document.getElementById("db-status-label");
    if (state.meta.engine === "oracle") {
      dot.classList.remove("preview");
      lbl.textContent = "Oracle Live";
    } else {
      dot.classList.add("preview");
      lbl.textContent = "Preview Locale (SQLite)";
    }
  } catch (_) {}

  setActiveNav("overview");
  await renderCurrentView();
}

bootstrap();
