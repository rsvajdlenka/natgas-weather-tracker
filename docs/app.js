/**
 * NatGas Weather Desk — Frontend Dashboard Logic
 * Loads data/latest.json & data/history.json and renders interactive Chart.js
 * visualizations, KPI cards, Run-to-Run log, and 50-city US weighted breakdown.
 */

const state = {
  latest: null,
  history: null,
  metric: 'hdd',          // 'hdd' | 'tdd' | 'cdd'
  trendWindow: 'total_15d', // 'total_15d' | 'days_8_15' | 'ng_14d'
  showAifs: true,
  shiftModel: 'gfs',      // 'gfs' | 'ecmwf'
  shiftRef: 'vs_72h',     // 'vs_prev_run' | 'vs_24h' | 'vs_72h' | 'vs_5d'
  targetSelection: 'FIXED_MID', // 'FIXED_MID' | 'FIXED_W2' | 'FIXED_W1' | 'YYYY-MM-DD'
  logModel: 'gfs',        // 'gfs' | 'ecmwf' | 'both'
  selectedRegion: 'ALL',
  searchQuery: '',
  sortCol: 'hdd_contribution_gfs',
  sortDir: 'desc',
  charts: {
    trend: null,
    daily: null,
    shiftBar: null,
    targetEvo: null,
    seasonal: null,
  },
};

const COLORS = {
  gfs: '#38bdf8',
  gfsFill: 'rgba(56, 189, 248, 0.78)',
  ecmwf: '#2dd4bf',
  ecmwfFill: 'rgba(45, 212, 191, 0.78)',
  aifs: '#cbd5e1',
  ng: '#f59e0b',
  ngFill: 'rgba(245, 158, 11, 0.14)',
  grid: 'rgba(148, 163, 184, 0.10)',
  tick: '#94a3b8',
};

// ---------- Formatting Helpers ----------

function fmtNum(val, decimals = 1) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
  return Number(val).toFixed(decimals);
}

function fmtSigned(val, decimals = 1, suffix = '') {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
  const n = Number(val);
  const sign = n > 0 ? '+' : '';
  return `${sign}${n.toFixed(decimals)}${suffix}`;
}

function fmtUtcShort(isoStr) {
  if (!isoStr) return '—';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} UTC`;
}

function fmtAxisUtc(ms) {
  if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return '';
  const d = new Date(Number(ms));
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(d.getUTCDate())}.${pad(d.getUTCMonth() + 1)}. ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}

function fmtTooltipUtc(ms) {
  if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return '';
  const d = new Date(Number(ms));
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(d.getUTCDate())}.${pad(d.getUTCMonth() + 1)}.${d.getUTCFullYear()} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} UTC`;
}

/**
 * Build a deduplicated, chronologically sorted [{x: sourceAvailMs, y, run, modelData}]
 * series for one weather model using ONLY snapshots where that model's data actually changed,
 * anchored to the model's exact Open-Meteo source publication timestamp.
 */
function buildModelTimeSeries(runs, modelKey, valueFn) {
  const byTime = new Map();
  for (const r of runs) {
    const md = r?.[modelKey];
    if (!md) continue;
    if (md.data_changed === false) continue;
    const val = valueFn(r, md);
    if (val === null || val === undefined || Number.isNaN(Number(val))) continue;
    const iso = md.source_avail_utc || r.timestamp_utc;
    const ms = Date.parse(iso);
    if (Number.isNaN(ms)) continue;
    byTime.set(ms, { x: ms, y: Number(val), run: r, md, iso });
  }
  return Array.from(byTime.values()).sort((a, b) => a.x - b.x);
}

/**
 * Build continuous hourly NG=F [{x: barMs, y: close}] series over [minMs, maxMs]
 * from exact hourly NYMEX bars (with daily close fallback for older timestamps).
 */
function buildHourlyNgSeries(minMs, maxMs) {
  const hourly = state.latest?.natural_gas?.history_hourly || [];
  const padMs = 6 * 3600 * 1000;
  const pts = [];
  for (const b of hourly) {
    const ms = Date.parse(b.t);
    if (Number.isNaN(ms)) continue;
    if (minMs != null && ms < minMs - padMs) continue;
    if (maxMs != null && ms > maxMs + padMs) continue;
    pts.push({ x: ms, y: Number(b.c), iso: b.t });
  }
  pts.sort((a, b) => a.x - b.x);
  return pts;
}

function fmtDayLabel(dateStr) {
  if (!dateStr) return '';
  const parts = dateStr.split('-');
  if (parts.length !== 3) return dateStr;
  return `${parts[2]}.${parts[1]}.`;
}

function seasonLabelSk(mode) {
  if (mode === 'heating') return 'Vykurovacia sezóna (HDD)';
  if (mode === 'cooling') return 'Chladiaca sezóna (CDD)';
  return 'Prechodná sezóna (TDD)';
}

function metricUpper() {
  return state.metric.toUpperCase();
}

function deltaColorClass(deltaVal, metric = state.metric, seasonMode = state.latest?.season_mode || 'heating') {
  if (deltaVal === null || deltaVal === undefined || Math.abs(deltaVal) < 0.5) {
    return 'text-slate-400';
  }
  // In heating season, +HDD / +TDD is Bullish (cold = higher gas demand -> green/cyan), - is Bearish (red).
  // In cooling season, +CDD / +TDD is Bullish (hot = higher power burn -> green/cyan).
  const isDemandDriver =
    (seasonMode === 'heating' && (metric === 'hdd' || metric === 'tdd')) ||
    (seasonMode === 'cooling' && (metric === 'cdd' || metric === 'tdd')) ||
    seasonMode === 'shoulder';

  if (isDemandDriver) {
    return deltaVal > 0 ? 'text-emerald-400' : 'text-rose-400';
  }
  return deltaVal > 0 ? 'text-sky-400' : 'text-amber-400';
}

function signalBadgeProps(bias) {
  if (bias === 'Bullish') {
    return {
      text: 'Bullish · Vyšší dopyt',
      cls: 'rounded-md border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 text-[11px] font-semibold text-emerald-300',
    };
  }
  if (bias === 'Bearish') {
    return {
      text: 'Bearish · Nižší dopyt',
      cls: 'rounded-md border border-rose-500/35 bg-rose-500/15 px-2 py-0.5 text-[11px] font-semibold text-rose-300',
    };
  }
  return {
    text: 'Neutrálny',
    cls: 'rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-semibold text-slate-300',
  };
}

function escapeHtml(str) {
  return String(str)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

// ---------- Data Fetching ----------

async function fetchJsonWithFallback(primaryPath, fallbackPath) {
  const bust = `?t=${Date.now()}`;
  try {
    const res = await fetch(primaryPath + bust, { cache: 'no-store' });
    if (res.ok) return await res.json();
  } catch (_) {
    // try fallback
  }
  const res2 = await fetch(fallbackPath + bust, { cache: 'no-store' });
  if (!res2.ok) {
    throw new Error(`Nepodarilo sa načítať ${primaryPath} (HTTP ${res2.status})`);
  }
  return await res2.json();
}

async function loadData() {
  const errEl = document.getElementById('error-banner');
  errEl.classList.add('hidden');
  try {
    const [latest, history] = await Promise.all([
      fetchJsonWithFallback('./data/latest.json', '../data/latest.json'),
      fetchJsonWithFallback('./data/history.json', '../data/history.json'),
    ]);
    state.latest = latest;
    state.history = history;
    renderAll();
  } catch (err) {
    console.error(err);
    errEl.textContent = `Chyba načítania dát: ${err.message}. Uisti sa, že existujú súbory data/latest.json a data/history.json.`;
    errEl.classList.remove('hidden');
  }
}

// ---------- Rendering: Header & KPIs ----------

function renderHeader() {
  const d = state.latest;
  const meta = d.model_meta || {};
  let cycle = d.run_cycle || '--';
  if (meta.gfs && meta.ecmwf) {
    const gT = meta.gfs.avail_utc ? meta.gfs.avail_utc.slice(11, 16) : '';
    const eT = meta.ecmwf.avail_utc ? meta.ecmwf.avail_utc.slice(11, 16) : '';
    cycle = `GFS ${meta.gfs.cycle} (${gT}) · EC ${meta.ecmwf.cycle} (${eT}) UTC`;
  }
  const season = seasonLabelSk(d.season_mode);
  const updated = fmtUtcShort(d.generated_at_utc);

  document.getElementById('hdr-run-cycle').textContent = cycle;
  document.getElementById('hdr-season-mode').textContent = season;
  document.getElementById('hdr-updated-at').textContent = updated;
  document.getElementById('mob-run-cycle').textContent = cycle;
  document.getElementById('mob-season-mode').textContent = season;
  document.getElementById('mob-updated-at').textContent = updated;
  document.getElementById('weights-sum-label').textContent = Number(d.weights_sum || 1).toFixed(4);
}

function renderKpis() {
  const d = state.latest;
  const ng = d.natural_gas || {};
  const m = state.metric;
  const mLabel = metricUpper();

  // KPI 1: Natural Gas NG=F
  document.getElementById('ng-price').textContent = ng.price !== null && ng.price !== undefined ? `$${fmtNum(ng.price, 3)}` : '—';
  const ngBadge = document.getElementById('ng-market-badge');
  if (ng.market_open) {
    ngBadge.textContent = 'Trh otvorený';
    ngBadge.className = 'rounded-md border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 text-[11px] font-semibold text-emerald-300';
  } else {
    ngBadge.textContent = 'Market Closed';
    ngBadge.className = 'rounded-md border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 text-[11px] font-semibold text-amber-300';
  }

  const ngChEl = document.getElementById('ng-change');
  if (ng.change_abs !== null && ng.change_abs !== undefined) {
    const cls = ng.change_abs > 0 ? 'text-emerald-400' : ng.change_abs < 0 ? 'text-rose-400' : 'text-slate-300';
    ngChEl.className = `font-mono-num font-semibold ${cls}`;
    ngChEl.textContent = `${fmtSigned(ng.change_abs, 3, '$')} (${fmtSigned(ng.change_pct, 2, '%')})`;
  } else {
    ngChEl.textContent = '—';
    ngChEl.className = 'font-mono-num font-semibold text-slate-400';
  }
  document.getElementById('ng-range').textContent =
    ng.day_low != null && ng.day_high != null ? `$${fmtNum(ng.day_low, 3)} – $${fmtNum(ng.day_high, 3)}` : '—';
  document.getElementById('ng-quote-time').textContent = fmtUtcShort(ng.quote_time_utc);

  // KPI 2: GFS
  const gfs = d.models.gfs;
  const gfs15 = gfs.windows.total_15d[m];
  const gfs16 = gfs.windows.total_16d ? gfs.windows.total_16d[m] : null;
  const gfsSdPrev = gfs.same_day_shifts?.vs_prev_run?.available ? gfs.same_day_shifts.vs_prev_run[`${m}_diff`] : null;
  const gfsSd24h = gfs.same_day_shifts?.vs_24h?.available ? gfs.same_day_shifts.vs_24h[`${m}_diff`] : null;
  const gfsDeltaPrev = gfsSdPrev !== null ? gfsSdPrev : gfs.deltas?.vs_prev_run?.[`total_15d_${m}`];
  const gfsDelta24h = gfsSd24h !== null ? gfsSd24h : gfs.deltas?.vs_24h?.[`total_15d_${m}`];

  document.getElementById('gfs-15d-val').textContent = fmtNum(gfs15, 1);
  document.getElementById('gfs-metric-unit').textContent = `${mLabel} (15d)`;
  document.getElementById('gfs-16d-val').textContent = gfs16 !== null ? `${fmtNum(gfs16, 1)} ${mLabel}` : '—';
  document.getElementById('gfs-tdd-val').textContent = fmtNum(gfs.windows.total_15d.tdd, 1);
  document.getElementById('gfs-d17').textContent = `${fmtNum(gfs.windows.days_1_7[m], 1)} ${mLabel}`;
  document.getElementById('gfs-d815').textContent = `${fmtNum(gfs.windows.days_8_15[m], 1)} ${mLabel}`;

  const gfsDpEl = document.getElementById('gfs-delta-prev');
  gfsDpEl.textContent = gfsDeltaPrev !== null && gfsDeltaPrev !== undefined ? fmtSigned(gfsDeltaPrev, 1) : '—';
  gfsDpEl.className = `font-mono-num text-sm font-bold ${deltaColorClass(gfsDeltaPrev)}`;
  gfsDpEl.title = gfsSdPrev !== null ? 'Čistá zmena len na rovnakých kalendárnych dňoch (bez rolovania)' : 'Zmena 15d súčtu';

  const gfsD24El = document.getElementById('gfs-delta-24h');
  gfsD24El.textContent = gfsDelta24h !== null && gfsDelta24h !== undefined ? fmtSigned(gfsDelta24h, 1) : '—';
  gfsD24El.className = `font-mono-num ${deltaColorClass(gfsDelta24h)}`;

  const gfsSig = signalBadgeProps(gfs.signal?.bias);
  const gfsSigEl = document.getElementById('gfs-signal-badge');
  gfsSigEl.textContent = gfsSig.text;
  gfsSigEl.className = gfsSig.cls;

  // KPI 3: ECMWF IFS
  const ecmwf = d.models.ecmwf;
  const aifs = d.models.ecmwf_aifs;
  const ecmwf15 = ecmwf.windows.total_15d[m];
  const ecmwfSdPrev = ecmwf.same_day_shifts?.vs_prev_run?.available ? ecmwf.same_day_shifts.vs_prev_run[`${m}_diff`] : null;
  const ecmwfSd24h = ecmwf.same_day_shifts?.vs_24h?.available ? ecmwf.same_day_shifts.vs_24h[`${m}_diff`] : null;
  const ecmwfDeltaPrev = ecmwfSdPrev !== null ? ecmwfSdPrev : ecmwf.deltas?.vs_prev_run?.[`total_15d_${m}`];
  const ecmwfDelta24h = ecmwfSd24h !== null ? ecmwfSd24h : ecmwf.deltas?.vs_24h?.[`total_15d_${m}`];

  document.getElementById('ecmwf-15d-val').textContent = fmtNum(ecmwf15, 1);
  document.getElementById('ecmwf-metric-unit').textContent = `${mLabel} (15d)`;
  document.getElementById('ecmwf-tdd-val').textContent = fmtNum(ecmwf.windows.total_15d.tdd, 1);
  document.getElementById('aifs-15d-val').textContent = aifs ? `${fmtNum(aifs.windows.total_15d[m], 1)}` : '—';
  document.getElementById('ecmwf-d17').textContent = `${fmtNum(ecmwf.windows.days_1_7[m], 1)} ${mLabel}`;
  document.getElementById('ecmwf-d815').textContent = `${fmtNum(ecmwf.windows.days_8_15[m], 1)} ${mLabel}`;

  const ecmwfDpEl = document.getElementById('ecmwf-delta-prev');
  ecmwfDpEl.textContent = ecmwfDeltaPrev !== null && ecmwfDeltaPrev !== undefined ? fmtSigned(ecmwfDeltaPrev, 1) : '—';
  ecmwfDpEl.className = `font-mono-num text-sm font-bold ${deltaColorClass(ecmwfDeltaPrev)}`;
  ecmwfDpEl.title = ecmwfSdPrev !== null ? 'Čistá zmena len na rovnakých kalendárnych dňoch (bez rolovania)' : 'Zmena 15d súčtu';

  const ecmwfD24El = document.getElementById('ecmwf-delta-24h');
  ecmwfD24El.textContent = ecmwfDelta24h !== null && ecmwfDelta24h !== undefined ? fmtSigned(ecmwfDelta24h, 1) : '—';
  ecmwfD24El.className = `font-mono-num ${deltaColorClass(ecmwfDelta24h)}`;

  const ecmwfSig = signalBadgeProps(ecmwf.signal?.bias);
  const ecmwfSigEl = document.getElementById('ecmwf-signal-badge');
  ecmwfSigEl.textContent = ecmwfSig.text;
  ecmwfSigEl.className = ecmwfSig.cls;

  // KPI 4: Model Spread (GFS - ECMWF on 15d)
  const diff15 = Number((gfs.windows.total_15d[m] - ecmwf.windows.total_15d[m]).toFixed(2));
  const diff17 = Number((gfs.windows.days_1_7[m] - ecmwf.windows.days_1_7[m]).toFixed(2));
  const diff815 = Number((gfs.windows.days_8_15[m] - ecmwf.windows.days_8_15[m]).toFixed(2));

  const spreadValEl = document.getElementById('spread-15d-val');
  spreadValEl.textContent = fmtSigned(diff15, 1);
  spreadValEl.className = `font-mono-num text-3xl font-bold tracking-tight ${
    Math.abs(diff15) < 1 ? 'text-slate-200' : diff15 > 0 ? 'text-sky-400' : 'text-teal-400'
  }`;
  document.getElementById('spread-metric-unit').textContent = mLabel;

  const badgeEl = document.getElementById('spread-colder-badge');
  const summaryEl = document.getElementById('spread-summary');
  if (m === 'hdd') {
    if (Math.abs(diff15) < 1) {
      badgeEl.textContent = 'Zhoda modelov';
      badgeEl.className = 'rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-semibold text-slate-300';
      summaryEl.textContent = 'GFS a ECMWF sú na 15-dňovom horizonte v tesnej zhode.';
    } else if (diff15 > 0) {
      badgeEl.textContent = 'GFS chladnejší';
      badgeEl.className = 'rounded-md border border-sky-500/35 bg-sky-500/15 px-2 py-0.5 text-[11px] font-semibold text-sky-300';
      summaryEl.textContent = `GFS predpovedá chladnejšie počasie o +${Math.abs(diff15).toFixed(1)} HDD (vyšší dopyt).`;
    } else {
      badgeEl.textContent = 'ECMWF chladnejší';
      badgeEl.className = 'rounded-md border border-teal-500/35 bg-teal-500/15 px-2 py-0.5 text-[11px] font-semibold text-teal-300';
      summaryEl.textContent = `ECMWF predpovedá chladnejšie počasie o +${Math.abs(diff15).toFixed(1)} HDD (vyšší dopyt).`;
    }
  } else {
    const higherModel = diff15 > 0 ? 'GFS' : 'ECMWF';
    badgeEl.textContent = Math.abs(diff15) < 1 ? 'Zhoda modelov' : `${higherModel} vyšší ${mLabel}`;
    badgeEl.className = 'rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-semibold text-slate-200';
    summaryEl.textContent =
      Math.abs(diff15) < 1
        ? `Modely sú na 15d horizonte prakticky zhodné (${mLabel}).`
        : `${higherModel} vykazuje o +${Math.abs(diff15).toFixed(1)} ${mLabel} viac na 15-dňovom horizonte.`;
  }

  document.getElementById('spread-d17').textContent = `${fmtSigned(diff17, 1)} ${mLabel}`;
  document.getElementById('spread-d815').textContent = `${fmtSigned(diff815, 1)} ${mLabel}`;
}

// ---------- Rendering: Main Trend Chart ----------

function renderTrendChart() {
  const ctx = document.getElementById('trendChart').getContext('2d');
  if (state.charts.trend) {
    state.charts.trend.destroy();
    state.charts.trend = null;
  }

  const singleNote = document.getElementById('trend-single-run-note');
  const subtitle = document.getElementById('trend-subtitle');
  const runs = (state.history?.runs || []).slice(-60);
  const m = state.metric;
  const mLabel = metricUpper();

  // Mode 3: Continuous Hourly NG=F Price Chart + Exact Source-Time Weather Model Releases
  if (state.trendWindow === 'ng_14d') {
    singleNote.classList.add('hidden');
    const hourlyPts = buildHourlyNgSeries(null, null).slice(-180);

    if (hourlyPts.length >= 10) {
      subtitle.textContent =
        'Proporcionálna časová os UTC: hodinová cena NG=F s presnými časmi zverejnenia zmien GFS a ECMWF v zdroji';

      const minMs = hourlyPts[0].x;
      const maxMs = hourlyPts[hourlyPts.length - 1].x;

      // Helper to interpolate/match NG price at any exact source timestamp
      function ngPriceAt(ms) {
        let best = hourlyPts[0];
        let bestDist = Infinity;
        for (const pt of hourlyPts) {
          const dist = Math.abs(pt.x - ms);
          if (dist < bestDist) {
            bestDist = dist;
            best = pt;
          }
        }
        return best.y;
      }

      const gfsEvents = buildModelTimeSeries(runs, 'gfs', (_, md) => md[`total_15d_${m}`])
        .filter((p) => p.x >= minMs && p.x <= maxMs + 3600 * 1000)
        .map((p) => ({
          x: p.x,
          y: p.md.ng_price_at_source ?? ngPriceAt(p.x),
          model: 'GFS',
          md: p.md,
          iso: p.iso,
        }));

      const ecEvents = buildModelTimeSeries(runs, 'ecmwf', (_, md) => md[`total_15d_${m}`])
        .filter((p) => p.x >= minMs && p.x <= maxMs + 3600 * 1000)
        .map((p) => ({
          x: p.x,
          y: p.md.ng_price_at_source ?? ngPriceAt(p.x),
          model: 'ECMWF',
          md: p.md,
          iso: p.iso,
        }));

      const allEvents = [...gfsEvents, ...ecEvents];

      const eventColor = (ev) => {
        const sig = ev.md?.signal || 'Neutral';
        if (sig === 'Bullish') return '#10b981';
        if (sig === 'Bearish') return '#f43f5e';
        return ev.model === 'GFS' ? COLORS.gfs : COLORS.ecmwf;
      };

      const releaseLinesPlugin = {
        id: 'releaseLinesProportional',
        beforeDatasetsDraw(chart) {
          const { ctx: c, chartArea, scales } = chart;
          if (!chartArea || !scales.x) return;
          c.save();
          for (const ev of allEvents) {
            const xPx = scales.x.getPixelForValue(ev.x);
            if (xPx < chartArea.left || xPx > chartArea.right) continue;
            const sig = ev.md?.signal || 'Neutral';
            c.strokeStyle =
              sig === 'Bullish'
                ? 'rgba(16, 185, 129, 0.34)'
                : sig === 'Bearish'
                ? 'rgba(244, 63, 94, 0.34)'
                : 'rgba(148, 163, 184, 0.22)';
            c.lineWidth = 1.1;
            c.setLineDash([3, 3]);
            c.beginPath();
            c.moveTo(xPx, chartArea.top);
            c.lineTo(xPx, chartArea.bottom);
            c.stroke();
          }
          c.restore();
        },
      };

      state.charts.trend = new Chart(ctx, {
        type: 'line',
        data: {
          datasets: [
            {
              label: 'NG=F Hodinová cena ($/MMBtu)',
              data: hourlyPts,
              borderColor: COLORS.ng,
              backgroundColor: COLORS.ngFill,
              borderWidth: 2,
              pointRadius: 0,
              pointHoverRadius: 4,
              fill: true,
              tension: 0.12,
            },
            {
              label: 'Vydanie GFS (zmena dát)',
              data: gfsEvents,
              showLine: false,
              pointStyle: 'circle',
              pointRadius: 5.5,
              pointHoverRadius: 8,
              pointBackgroundColor: gfsEvents.map(eventColor),
              pointBorderColor: '#070b12',
              pointBorderWidth: 1.5,
            },
            {
              label: 'Vydanie ECMWF (zmena dát)',
              data: ecEvents,
              showLine: false,
              pointStyle: 'triangle',
              pointRadius: 6,
              pointHoverRadius: 8.5,
              pointBackgroundColor: ecEvents.map(eventColor),
              pointBorderColor: '#070b12',
              pointBorderWidth: 1.5,
            },
          ],
        },
        plugins: [releaseLinesPlugin],
        options: {
          responsive: true,
          maintainAspectRatio: false,
          parsing: false,
          interaction: { mode: 'nearest', axis: 'x', intersect: false },
          plugins: {
            legend: { labels: { color: COLORS.tick, boxWidth: 12, font: { size: 11 } } },
            tooltip: {
              backgroundColor: '#0e1420',
              borderColor: 'rgba(148,163,184,0.25)',
              borderWidth: 1,
              titleColor: '#f8fafc',
              bodyColor: '#cbd5e1',
              callbacks: {
                title: (items) => (items[0]?.raw?.x ? fmtTooltipUtc(items[0].raw.x) : ''),
                label: (item) => {
                  const raw = item.raw;
                  if (item.datasetIndex === 0) {
                    return `NG=F: $${Number(raw.y).toFixed(3)} / MMBtu`;
                  }
                  const sd = raw.md?.[`same_day_delta_${m}`];
                  return `${raw.model} (${raw.md?.source_cycle || ''}): ${fmtNum(raw.md?.[`total_15d_${m}`], 1)} ${mLabel} (rovnaké dni ${fmtSigned(sd, 1)})`;
                },
                afterLabel: (item) => {
                  if (item.datasetIndex === 0) return [];
                  const md = item.raw?.md;
                  if (!md) return [];
                  const lines = [];
                  if (md.ng_reaction_2h_pct != null) {
                    lines.push(`Reakcia NG (+2h): ${fmtSigned(md.ng_reaction_2h_pct, 2, '%')}`);
                  }
                  if (md.ng_reaction_6h_pct != null) {
                    lines.push(
                      `Reakcia NG (+${md.ng_reaction_6h_hours || 6}h): ${fmtSigned(md.ng_reaction_6h_pct, 2, '%')} ($${fmtNum(md.ng_price_after_6h, 3)})`
                    );
                  }
                  return lines;
                },
              },
            },
          },
          scales: {
            x: {
              type: 'linear',
              min: minMs,
              max: Math.max(maxMs, ...allEvents.map((e) => e.x)) + 2 * 3600 * 1000,
              grid: { color: COLORS.grid },
              ticks: {
                color: COLORS.tick,
                font: { size: 10 },
                maxTicksLimit: 8,
                callback: (val) => fmtAxisUtc(val),
              },
            },
            y: {
              grid: { color: COLORS.grid },
              ticks: {
                color: COLORS.ng,
                font: { size: 11, family: 'JetBrains Mono' },
                callback: (v) => `$${Number(v).toFixed(2)}`,
              },
            },
          },
        },
      });
      return;
    }
  }

  // Mode 1 & 2: True Proportional UTC Time-Axis Weather Trend + Continuous Hourly NG=F
  const fieldKey = state.trendWindow === 'days_8_15' ? `days_8_15_${m}` : `total_15d_${m}`;
  const winLabel = state.trendWindow === 'days_8_15' ? 'Dni 8–15' : 'Spolu 15 dní';

  subtitle.textContent =
    `Skutočná časová os UTC podľa zdrojového vydania modelov (${winLabel} ${mLabel}, len zmenené behy) + hodinová cena NG=F`;

  const gfsPts = buildModelTimeSeries(runs, 'gfs', (_, md) => md[fieldKey]);
  const ecmwfPts = buildModelTimeSeries(runs, 'ecmwf', (_, md) => md[fieldKey]);

  const allX = [...gfsPts.map((p) => p.x), ...ecmwfPts.map((p) => p.x)];
  if (allX.length <= 1) {
    singleNote.classList.remove('hidden');
  } else {
    singleNote.classList.add('hidden');
  }

  const minMs = allX.length ? Math.min(...allX) : undefined;
  const maxMs = allX.length ? Math.max(...allX) : undefined;
  let ngPts = buildHourlyNgSeries(minMs, maxMs);
  // Fallback to run prices if hourly array is empty
  if (!ngPts.length) {
    ngPts = runs
      .filter((r) => r.ng_price != null)
      .map((r) => ({ x: Date.parse(r.timestamp_utc), y: Number(r.ng_price) }))
      .filter((p) => !Number.isNaN(p.x))
      .sort((a, b) => a.x - b.x);
  }
  const axisMax = Math.max(maxMs || 0, ngPts.length ? ngPts[ngPts.length - 1].x : 0);

  state.charts.trend = new Chart(ctx, {
    type: 'line',
    data: {
      datasets: [
        {
          label: `GFS (${winLabel} ${mLabel})`,
          data: gfsPts,
          yAxisID: 'y',
          borderColor: COLORS.gfs,
          backgroundColor: COLORS.gfs,
          borderWidth: 2.4,
          pointRadius: 4,
          pointHoverRadius: 6.5,
          tension: 0.15,
        },
        {
          label: `ECMWF (${winLabel} ${mLabel})`,
          data: ecmwfPts,
          yAxisID: 'y',
          borderColor: COLORS.ecmwf,
          backgroundColor: COLORS.ecmwf,
          borderWidth: 2.4,
          pointRadius: 4,
          pointHoverRadius: 6.5,
          tension: 0.15,
        },
        {
          label: 'NG=F hodinová ($/MMBtu)',
          data: ngPts,
          yAxisID: 'y1',
          borderColor: COLORS.ng,
          backgroundColor: COLORS.ng,
          borderDash: [4, 3],
          borderWidth: 1.7,
          pointRadius: 0,
          pointHoverRadius: 4,
          tension: 0.1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      parsing: false,
      interaction: { mode: 'nearest', axis: 'x', intersect: false },
      plugins: {
        legend: {
          labels: { color: '#cbd5e1', boxWidth: 12, padding: 14, font: { size: 11 } },
        },
        tooltip: {
          backgroundColor: '#0e1420',
          borderColor: 'rgba(148,163,184,0.25)',
          borderWidth: 1,
          titleColor: '#f8fafc',
          bodyColor: '#cbd5e1',
          callbacks: {
            title: (items) => (items[0]?.raw?.x ? fmtTooltipUtc(items[0].raw.x) : ''),
            label: (item) => {
              const raw = item.raw;
              if (!raw || raw.y === null || raw.y === undefined) return `${item.dataset.label}: —`;
              if (item.dataset.yAxisID === 'y1') {
                return `NG=F (${fmtAxisUtc(raw.x)} UTC): $${Number(raw.y).toFixed(3)}`;
              }
              const cyc = raw.md?.source_cycle ? ` [${raw.md.source_cycle}]` : '';
              const sd = raw.md?.[`same_day_delta_${m}`];
              const sdPart = sd != null ? ` · rovnaké dni ${fmtSigned(sd, 1)}` : '';
              return `${item.dataset.label}${cyc}: ${Number(raw.y).toFixed(1)} ${mLabel}${sdPart}`;
            },
          },
        },
      },
      scales: {
        x: {
          type: 'linear',
          min: minMs ? minMs - 3 * 3600 * 1000 : undefined,
          max: axisMax ? axisMax + 3 * 3600 * 1000 : undefined,
          title: { display: true, text: 'Čas zverejnenia zdrojových dát (UTC – proporcionálna os)', color: '#64748b', font: { size: 10 } },
          grid: { color: COLORS.grid },
          ticks: {
            color: COLORS.tick,
            font: { size: 10 },
            maxTicksLimit: 8,
            callback: (val) => fmtAxisUtc(val),
          },
        },
        y: {
          type: 'linear',
          position: 'left',
          title: { display: true, text: `Vážené ${mLabel} (USA)`, color: COLORS.tick, font: { size: 11 } },
          grid: { color: COLORS.grid },
          ticks: { color: COLORS.tick, font: { size: 11, family: 'JetBrains Mono' } },
        },
        y1: {
          type: 'linear',
          position: 'right',
          title: { display: true, text: 'NG=F ($/MMBtu)', color: COLORS.ng, font: { size: 11 } },
          grid: { drawOnChartArea: false },
          ticks: {
            color: COLORS.ng,
            font: { size: 11, family: 'JetBrains Mono' },
            callback: (v) => `$${Number(v).toFixed(2)}`,
          },
        },
      },
    },
  });
}

// ---------- Rendering: Daily Breakdown Chart (Days 1-16) ----------

function renderDailyChart() {
  const ctx = document.getElementById('dailyChart').getContext('2d');
  if (state.charts.daily) {
    state.charts.daily.destroy();
    state.charts.daily = null;
  }

  const m = state.metric;
  const mLabel = metricUpper();
  const gfsDaily = state.latest.models.gfs.daily || [];
  const ecmwfDaily = state.latest.models.ecmwf.daily || [];
  const aifsDaily = state.latest.models.ecmwf_aifs?.daily || [];

  document.getElementById('daily-subtitle').textContent =
    `Porovnanie denných vážených ${mLabel}: GFS (16 dní) vs. ECMWF IFS (15 dní)`;

  const labels = gfsDaily.map((d) => `D${d.day} (${fmtDayLabel(d.date)})`);
  const gfsVals = gfsDaily.map((d) => d[m]);
  const ecmwfVals = gfsDaily.map((_, i) => (ecmwfDaily[i] ? ecmwfDaily[i][m] : null));
  const aifsVals = gfsDaily.map((_, i) => (aifsDaily[i] ? aifsDaily[i][m] : null));

  const datasets = [
    {
      type: 'bar',
      label: `GFS 16d (${mLabel})`,
      data: gfsVals,
      backgroundColor: COLORS.gfsFill,
      borderColor: COLORS.gfs,
      borderWidth: 1,
      borderRadius: 3,
      barPercentage: 0.85,
      categoryPercentage: 0.78,
    },
    {
      type: 'bar',
      label: `ECMWF IFS 15d (${mLabel})`,
      data: ecmwfVals,
      backgroundColor: COLORS.ecmwfFill,
      borderColor: COLORS.ecmwf,
      borderWidth: 1,
      borderRadius: 3,
      barPercentage: 0.85,
      categoryPercentage: 0.78,
    },
  ];

  if (state.showAifs && aifsDaily.length > 0) {
    datasets.push({
      type: 'line',
      label: `ECMWF AIFS (${mLabel})`,
      data: aifsVals,
      borderColor: COLORS.aifs,
      backgroundColor: COLORS.aifs,
      borderDash: [3, 3],
      borderWidth: 1.8,
      pointRadius: 2.5,
      tension: 0.25,
      order: 0,
    });
  }

  // Subtle vertical divider plugin between Day 7 and Day 8
  const windowDividerPlugin = {
    id: 'windowDivider',
    beforeDraw(chart) {
      const { ctx: c, chartArea, scales } = chart;
      if (!chartArea || !scales.x) return;
      const xPos = (scales.x.getPixelForValue(6) + scales.x.getPixelForValue(7)) / 2;
      c.save();
      c.strokeStyle = 'rgba(148, 163, 184, 0.35)';
      c.lineWidth = 1;
      c.setLineDash([4, 4]);
      c.beginPath();
      c.moveTo(xPos, chartArea.top);
      c.lineTo(xPos, chartArea.bottom);
      c.stroke();
      c.restore();
    },
  };

  state.charts.daily = new Chart(ctx, {
    data: { labels, datasets },
    plugins: [windowDividerPlugin],
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { labels: { color: '#cbd5e1', boxWidth: 11, font: { size: 11 } } },
        tooltip: {
          backgroundColor: '#0e1420',
          borderColor: 'rgba(148,163,184,0.25)',
          borderWidth: 1,
          titleColor: '#f8fafc',
          bodyColor: '#cbd5e1',
          callbacks: {
            afterBody(items) {
              const idx = items[0]?.dataIndex;
              if (idx === undefined) return [];
              const g = gfsDaily[idx];
              const e = ecmwfDaily[idx];
              const lines = [];
              if (g) lines.push(`GFS Tavg: ${fmtNum(g.avg_temp_f, 1)} °F`);
              if (e) lines.push(`ECMWF Tavg: ${fmtNum(e.avg_temp_f, 1)} °F`);
              if (g && e) lines.push(`Rozdiel (G−E): ${fmtSigned(g[m] - e[m], 1)} ${mLabel}`);
              return lines;
            },
          },
        },
      },
      scales: {
        x: {
          grid: { display: false },
          ticks: {
            color: COLORS.tick,
            font: { size: 10 },
            maxRotation: 45,
            minRotation: 35,
          },
        },
        y: {
          beginAtZero: true,
          grid: { color: COLORS.grid },
          ticks: { color: COLORS.tick, font: { size: 11, family: 'JetBrains Mono' } },
        },
      },
    },
  });
}

// ---------- Rendering: Same-Day Shift Bar Chart (No Calendar Roll) ----------

function renderSameDayShiftChart() {
  const ctx = document.getElementById('shiftBarChart').getContext('2d');
  if (state.charts.shiftBar) {
    state.charts.shiftBar.destroy();
    state.charts.shiftBar = null;
  }

  const m = state.metric;
  const mLabel = metricUpper();
  const modelObj = state.latest.models[state.shiftModel];
  const shifts = modelObj?.same_day_shifts || {};

  // Pick selected reference or gracefully fall back to the first available reference
  let shift = shifts[state.shiftRef];
  if (!shift || !shift.available) {
    for (const fallbackKey of ['vs_72h', 'vs_5d', 'vs_24h', 'vs_prev_run']) {
      if (shifts[fallbackKey]?.available) {
        shift = shifts[fallbackKey];
        state.shiftRef = fallbackKey;
        const sel = document.getElementById('shift-ref-select');
        if (sel) sel.value = fallbackKey;
        break;
      }
    }
  }

  const sumText = document.getElementById('shift-summary-text');
  const sumTemp = document.getElementById('shift-summary-temp');

  if (!shift || !shift.available || !shift.by_date?.length) {
    sumText.textContent = 'Zatiaľ chýba starší beh s dennými dátami na porovnanie rovnakých dní.';
    sumTemp.textContent = '—';
    return;
  }

  const diffField = `${m}_diff`;
  const totalDiff = shift[diffField];
  const diffColor = deltaColorClass(totalDiff);
  const directionText =
    Math.abs(totalDiff) < 0.5
      ? 'bez výraznej zmeny'
      : totalDiff > 0
      ? m === 'cdd'
        ? 'oteplenie / vyšší dopyt (Bullish)'
        : 'ochladenie / vyšší dopyt (Bullish)'
      : m === 'cdd'
      ? 'ochladenie / nižší dopyt (Bearish)'
      : 'oteplenie / nižší dopyt (Bearish)';

  sumText.innerHTML =
    `<span class="font-semibold text-slate-100">${shift.common_days} rovnakých dní</span> ` +
    `(${fmtDayLabel(shift.start_date)}–${fmtDayLabel(shift.end_date)} vs. beh ${escapeHtml(shift.ref_run_id || '')}): ` +
    `<strong class="font-mono-num ${diffColor}">${fmtSigned(totalDiff, 1)} ${mLabel}</strong> ` +
    `<span class="text-slate-400">· ${directionText}</span>`;

  const tDiff = shift.avg_temp_diff_f;
  sumTemp.innerHTML =
    `Teplota: <strong class="${tDiff < 0 ? 'text-sky-400' : tDiff > 0 ? 'text-rose-400' : 'text-slate-300'}">${fmtSigned(tDiff, 1)} °F</strong>`;

  const labels = shift.by_date.map((r) => fmtDayLabel(r.date));
  const diffs = shift.by_date.map((r) => r[diffField]);
  const barColors = diffs.map((v) =>
    v >= 0 ? 'rgba(16, 185, 129, 0.78)' : 'rgba(244, 63, 94, 0.78)'
  );
  const borderColors = diffs.map((v) => (v >= 0 ? '#10b981' : '#f43f5e'));

  state.charts.shiftBar = new Chart(ctx, {
    type: 'bar',
    data: {
      labels,
      datasets: [
        {
          label: `Zmena ${mLabel} (${state.shiftModel.toUpperCase()} na rovnakých dňoch)`,
          data: diffs,
          backgroundColor: barColors,
          borderColor: borderColors,
          borderWidth: 1,
          borderRadius: 3,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: '#0e1420',
          borderColor: 'rgba(148,163,184,0.25)',
          borderWidth: 1,
          titleColor: '#f8fafc',
          bodyColor: '#cbd5e1',
          callbacks: {
            title: (items) => {
              const row = shift.by_date[items[0].dataIndex];
              return `Dátum ${row.date} (${fmtDayLabel(row.date)})`;
            },
            label: (item) => {
              const row = shift.by_date[item.dataIndex];
              return `Zmena ${mLabel}: ${fmtSigned(row[diffField], 2)} ${mLabel}`;
            },
            afterLabel: (item) => {
              const row = shift.by_date[item.dataIndex];
              const oldVal = m === 'hdd' ? row.ref_hdd : m === 'cdd' ? row.ref_cdd : row.ref_hdd + row.ref_cdd;
              const newVal = m === 'hdd' ? row.cur_hdd : m === 'cdd' ? row.cur_cdd : row.cur_hdd + row.cur_cdd;
              return [
                `Stará predpoveď: ${fmtNum(oldVal, 1)} ${mLabel} (${fmtNum(row.ref_temp_f, 1)} °F)`,
                `Nová predpoveď: ${fmtNum(newVal, 1)} ${mLabel} (${fmtNum(row.cur_temp_f, 1)} °F)`,
                `Zmena teploty: ${fmtSigned(row.temp_diff_f, 1)} °F`,
              ];
            },
          },
        },
      },
      scales: {
        x: {
          grid: { display: false },
          ticks: { color: COLORS.tick, font: { size: 10 } },
        },
        y: {
          grid: { color: COLORS.grid },
          title: { display: true, text: `Delta ${mLabel} (+ chladnejšie / − teplejšie)`, color: COLORS.tick, font: { size: 10 } },
          ticks: {
            color: COLORS.tick,
            font: { size: 11, family: 'JetBrains Mono' },
            callback: (v) => (v > 0 ? `+${v}` : `${v}`),
          },
        },
      },
    },
  });
}

// ---------- Rendering: Fixed Target Date / Week Evolution vs NG=F ----------

function populateTargetDateSelect() {
  const select = document.getElementById('target-date-select');
  const gfsDaily = state.latest.models.gfs.daily || [];
  if (!select || !gfsDaily.length) return;

  const prevValue = state.targetSelection;
  const dates = gfsDaily.map((d) => d.date);

  const midStart = dates[3] || dates[0];
  const midEnd = dates[Math.min(9, dates.length - 1)];
  const w2Start = dates[7] || dates[0];
  const w2End = dates[Math.min(13, dates.length - 1)];
  const w1Start = dates[0];
  const w1End = dates[Math.min(6, dates.length - 1)];

  const opts = [
    { value: 'FIXED_MID', label: `Fixný blok o 4–10 dní (${fmtDayLabel(midStart)}–${fmtDayLabel(midEnd)})` },
    { value: 'FIXED_W2', label: `Fixný 2. týždeň (${fmtDayLabel(w2Start)}–${fmtDayLabel(w2End)})` },
    { value: 'FIXED_W1', label: `Fixný 1. týždeň (${fmtDayLabel(w1Start)}–${fmtDayLabel(w1End)})` },
  ];

  gfsDaily.forEach((d) => {
    opts.push({
      value: d.date,
      label: `Konkrétny deň: ${fmtDayLabel(d.date)} (Deň ${d.day})`,
    });
  });

  select.innerHTML = opts
    .map((o) => `<option value="${escapeHtml(o.value)}">${escapeHtml(o.label)}</option>`)
    .join('');

  if (opts.some((o) => o.value === prevValue)) {
    select.value = prevValue;
  } else {
    state.targetSelection = 'FIXED_MID';
    select.value = 'FIXED_MID';
  }
}

function renderTargetEvolutionChart() {
  const ctx = document.getElementById('targetEvoChart').getContext('2d');
  if (state.charts.targetEvo) {
    state.charts.targetEvo.destroy();
    state.charts.targetEvo = null;
  }

  const gfsDaily = state.latest.models.gfs.daily || [];
  const dates = gfsDaily.map((d) => d.date);
  if (!dates.length) return;

  let targetDates = [];
  let targetTitle = '';
  if (state.targetSelection === 'FIXED_MID') {
    targetDates = dates.slice(3, 10);
    targetTitle = `Fixný blok (${fmtDayLabel(targetDates[0])}–${fmtDayLabel(targetDates[targetDates.length - 1])}, ${targetDates.length} dní)`;
  } else if (state.targetSelection === 'FIXED_W2') {
    targetDates = dates.slice(7, 14);
    targetTitle = `Fixný 2. týždeň (${fmtDayLabel(targetDates[0])}–${fmtDayLabel(targetDates[targetDates.length - 1])}, ${targetDates.length} dní)`;
  } else if (state.targetSelection === 'FIXED_W1') {
    targetDates = dates.slice(0, 7);
    targetTitle = `Fixný 1. týždeň (${fmtDayLabel(targetDates[0])}–${fmtDayLabel(targetDates[targetDates.length - 1])}, ${targetDates.length} dní)`;
  } else {
    targetDates = [state.targetSelection];
    targetTitle = `Konkrétny deň ${fmtDayLabel(state.targetSelection)}`;
  }

  const m = state.metric;
  const mLabel = metricUpper();
  const runs = (state.history?.runs || []).slice(-60);

  function extractTargetVal(_, md) {
    const dailyMap = md?.daily;
    if (!dailyMap) return null;
    // Require full coverage of all target dates so every point compares exact identical dates
    let sum = 0;
    for (const dt of targetDates) {
      const entry = dailyMap[dt];
      if (!entry) return null;
      if (m === 'hdd') sum += entry.h;
      else if (m === 'cdd') sum += entry.c;
      else sum += entry.h + entry.c;
    }
    return Number(sum.toFixed(2));
  }

  const gfsPts = buildModelTimeSeries(runs, 'gfs', extractTargetVal);
  const ecPts = buildModelTimeSeries(runs, 'ecmwf', extractTargetVal);

  const allX = [...gfsPts.map((p) => p.x), ...ecPts.map((p) => p.x)];
  const minMs = allX.length ? Math.min(...allX) : undefined;
  const maxMs = allX.length ? Math.max(...allX) : undefined;
  const ngPts = buildHourlyNgSeries(minMs, maxMs);
  const axisMax = Math.max(maxMs || 0, ngPts.length ? ngPts[ngPts.length - 1].x : 0);

  const datesEl = document.getElementById('target-evo-dates');
  const shiftEl = document.getElementById('target-evo-shift');
  datesEl.textContent = `${targetTitle} · GFS ${gfsPts.length}× / EC ${ecPts.length}× zmenených behov`;

  const parts = [];
  if (gfsPts.length >= 2) {
    const dG = gfsPts[gfsPts.length - 1].y - gfsPts[0].y;
    parts.push(`GFS: <span class="${deltaColorClass(dG)}">${fmtSigned(dG, 1)}</span>`);
  }
  if (ecPts.length >= 2) {
    const dE = ecPts[ecPts.length - 1].y - ecPts[0].y;
    parts.push(`ECMWF: <span class="${deltaColorClass(dE)}">${fmtSigned(dE, 1)}</span>`);
  }
  shiftEl.innerHTML = parts.length ? `Zmena za celé obdobie: ${parts.join(' · ')} ${mLabel}` : 'Čaká sa na viac behov pre tieto dátumy';

  state.charts.targetEvo = new Chart(ctx, {
    type: 'line',
    data: {
      datasets: [
        {
          label: `GFS (${mLabel})`,
          data: gfsPts,
          yAxisID: 'y',
          borderColor: COLORS.gfs,
          backgroundColor: COLORS.gfs,
          borderWidth: 2.4,
          pointRadius: 4,
          pointHoverRadius: 6,
          tension: 0.15,
        },
        {
          label: `ECMWF (${mLabel})`,
          data: ecPts,
          yAxisID: 'y',
          borderColor: COLORS.ecmwf,
          backgroundColor: COLORS.ecmwf,
          borderWidth: 2.4,
          pointRadius: 4,
          pointHoverRadius: 6,
          tension: 0.15,
        },
        {
          label: 'NG=F hodinová ($/MMBtu)',
          data: ngPts,
          yAxisID: 'y1',
          borderColor: COLORS.ng,
          backgroundColor: COLORS.ng,
          borderDash: [4, 3],
          borderWidth: 1.6,
          pointRadius: 0,
          pointHoverRadius: 4,
          tension: 0.1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      parsing: false,
      interaction: { mode: 'nearest', axis: 'x', intersect: false },
      plugins: {
        legend: { labels: { color: '#cbd5e1', boxWidth: 11, font: { size: 11 } } },
        tooltip: {
          backgroundColor: '#0e1420',
          borderColor: 'rgba(148,163,184,0.25)',
          borderWidth: 1,
          titleColor: '#f8fafc',
          bodyColor: '#cbd5e1',
          callbacks: {
            title: (items) => (items[0]?.raw?.x ? fmtTooltipUtc(items[0].raw.x) : ''),
            label: (item) => {
              const raw = item.raw;
              if (!raw || raw.y === null || raw.y === undefined) return `${item.dataset.label}: —`;
              if (item.dataset.yAxisID === 'y1') {
                return `NG=F (${fmtAxisUtc(raw.x)} UTC): $${Number(raw.y).toFixed(3)}`;
              }
              const cyc = raw.md?.source_cycle ? ` [${raw.md.source_cycle}]` : '';
              return `${item.dataset.label}${cyc}: ${Number(raw.y).toFixed(1)} ${mLabel}`;
            },
          },
        },
      },
      scales: {
        x: {
          type: 'linear',
          min: minMs ? minMs - 3 * 3600 * 1000 : undefined,
          max: axisMax ? axisMax + 3 * 3600 * 1000 : undefined,
          title: { display: true, text: 'Čas zverejnenia zdrojových dát (UTC – proporcionálna os)', color: '#64748b', font: { size: 10 } },
          grid: { color: COLORS.grid },
          ticks: {
            color: COLORS.tick,
            font: { size: 10 },
            maxTicksLimit: 7,
            callback: (val) => fmtAxisUtc(val),
          },
        },
        y: {
          position: 'left',
          title: { display: true, text: `${mLabel} (rovnaké dátumy)`, color: COLORS.tick, font: { size: 11 } },
          grid: { color: COLORS.grid },
          ticks: { color: COLORS.tick, font: { size: 11, family: 'JetBrains Mono' } },
        },
        y1: {
          position: 'right',
          title: { display: true, text: 'NG=F ($/MMBtu)', color: COLORS.ng, font: { size: 11 } },
          grid: { drawOnChartArea: false },
          ticks: {
            color: COLORS.ng,
            font: { size: 11, family: 'JetBrains Mono' },
            callback: (v) => `$${Number(v).toFixed(2)}`,
          },
        },
      },
    },
  });
}

// ---------- Rendering: Bonus Seasonal Week 3-4 Chart ----------

function renderSeasonalSection() {
  const sec = document.getElementById('seasonal-section');
  const seas = state.latest.seasonal_week3_4;

  if (state.charts.seasonal) {
    state.charts.seasonal.destroy();
    state.charts.seasonal = null;
  }

  if (!seas || !seas.available || !seas.daily?.length) {
    sec.classList.add('hidden');
    return;
  }

  sec.classList.remove('hidden');
  const m = state.metric;
  const mLabel = metricUpper();

  document.getElementById('seasonal-subtitle').textContent =
    `Ansámblový priemer (${seas.ensemble_members || 51} členov) · obdobie ${fmtDayLabel(seas.start_date)} – ${fmtDayLabel(seas.end_date)}`;
  document.getElementById('seas-w3-val').textContent = `${fmtNum(seas.week3?.[m], 1)} ${mLabel}`;
  document.getElementById('seas-w4-val').textContent = `${fmtNum(seas.week4?.[m], 1)} ${mLabel}`;

  const diffEl = document.getElementById('seas-temp-diff');
  const td = seas.vs_15d_avg_temp_diff_f;
  if (td !== null && td !== undefined) {
    const label = td < 0 ? `${fmtSigned(td, 1)} °F (chladnejšie)` : `${fmtSigned(td, 1)} °F (teplejšie)`;
    diffEl.textContent = label;
    diffEl.className = `font-mono-num ml-1 ${td < 0 ? 'text-sky-400' : 'text-rose-400'}`;
  } else {
    diffEl.textContent = '—';
  }

  const ctx = document.getElementById('seasonalChart').getContext('2d');
  const labels = seas.daily.map((d) => `D${d.day} (${fmtDayLabel(d.date)})`);
  const metricVals = seas.daily.map((d) => d[m]);
  const tempVals = seas.daily.map((d) => d.avg_temp_f);

  state.charts.seasonal = new Chart(ctx, {
    data: {
      labels,
      datasets: [
        {
          type: 'bar',
          label: `SEAS5 denné ${mLabel}`,
          data: metricVals,
          yAxisID: 'y',
          backgroundColor: 'rgba(56, 189, 248, 0.38)',
          borderColor: '#38bdf8',
          borderWidth: 1,
          borderRadius: 3,
        },
        {
          type: 'line',
          label: 'Priem. teplota USA (°F)',
          data: tempVals,
          yAxisID: 'y1',
          borderColor: '#f59e0b',
          backgroundColor: '#f59e0b',
          borderWidth: 2,
          pointRadius: 2.5,
          tension: 0.3,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { labels: { color: '#cbd5e1', boxWidth: 11, font: { size: 11 } } },
        tooltip: {
          backgroundColor: '#0e1420',
          borderColor: 'rgba(148,163,184,0.25)',
          borderWidth: 1,
          titleColor: '#f8fafc',
          bodyColor: '#cbd5e1',
        },
      },
      scales: {
        x: {
          grid: { display: false },
          ticks: { color: COLORS.tick, font: { size: 10 } },
        },
        y: {
          beginAtZero: true,
          position: 'left',
          title: { display: true, text: mLabel, color: COLORS.tick, font: { size: 11 } },
          grid: { color: COLORS.grid },
          ticks: { color: COLORS.tick, font: { size: 11, family: 'JetBrains Mono' } },
        },
        y1: {
          position: 'right',
          title: { display: true, text: 'Teplota (°F)', color: COLORS.ng, font: { size: 11 } },
          grid: { drawOnChartArea: false },
          ticks: { color: COLORS.ng, font: { size: 11, family: 'JetBrains Mono' } },
        },
      },
    },
  });
}

// ---------- Rendering: Run-to-Run Log Table (Last 20 Runs) ----------

function renderRunLog() {
  const tbody = document.getElementById('run-log-tbody');
  const runs = state.history?.runs || [];
  const m = state.metric;

  if (!runs.length) {
    tbody.innerHTML = '<tr><td colspan="12" class="py-6 text-center font-sans text-slate-500">Zatiaľ nie sú k dispozícii žiadne záznamy.</td></tr>';
    return;
  }

  const modelsToShow = state.logModel === 'both' ? ['gfs', 'ecmwf'] : [state.logModel];
  const entries = [];

  for (const run of runs) {
    for (const mkey of modelsToShow) {
      const md = run[mkey];
      if (!md || md.data_changed === false) continue;
      const srcIso = md.source_avail_utc || run.timestamp_utc;
      const srcMs = Date.parse(srcIso) || 0;
      entries.push({ run, mkey, md, srcIso, srcMs });
    }
  }

  entries.sort((a, b) => b.srcMs - a.srcMs);
  const topEntries = entries.slice(0, 25);

  if (!topEntries.length) {
    tbody.innerHTML = '<tr><td colspan="12" class="py-6 text-center font-sans text-slate-500">Zatiaľ nie sú k dispozícii žiadne zmenené behy.</td></tr>';
    return;
  }

  const rowsHtml = topEntries.map(({ run, mkey, md, srcIso }) => {
    const d17 = md[`days_1_7_${m}`];
    const d815 = md[`days_8_15_${m}`];
    const d15 = md[`total_15d_${m}`];
    const d16 = mkey === 'gfs' ? md[`total_16d_${m}`] : null;
    const sdDelta = md[`same_day_delta_${m}`];
    const delta = md[`delta_prev_${m}`];
    const sig = signalBadgeProps(md.signal);
    const modelTag =
      mkey === 'gfs'
        ? '<span class="rounded bg-sky-500/15 px-1.5 py-0.5 text-[11px] font-semibold text-sky-300">GFS</span>'
        : '<span class="rounded bg-teal-500/15 px-1.5 py-0.5 text-[11px] font-semibold text-teal-300">ECMWF</span>';
    const srcTag =
      run.source === 'previous_runs_backfill'
        ? '<span class="ml-1 text-[10px] text-slate-500" title="Doplnené z Open-Meteo Previous Runs">(hist)</span>'
        : '';

    const ngAtSrc = md.ng_price_at_source ?? run.ng_price_at_run ?? run.ng_price;
    const marketAtSrc = md.ng_market_at_source ?? run.ng_market_at_run;
    const closedTag =
      marketAtSrc === 'closed'
        ? '<span class="ml-1 text-[10px] text-slate-500" title="Trh bol v čase zverejnenia zatvorený (posledná zatváracia cena)">(off)</span>'
        : '';

    const reactPct = md.ng_reaction_6h_pct ?? run.ng_reaction_6h_pct;
    const react2h = md.ng_reaction_2h_pct ?? run.ng_reaction_2h_pct;
    const priceAfter6h = md.ng_price_after_6h ?? run.ng_price_after_6h;
    const reactHours = md.ng_reaction_6h_hours ?? run.ng_reaction_6h_hours;

    const reactCls =
      reactPct == null
        ? 'text-slate-500'
        : reactPct > 0.15
        ? 'text-emerald-400'
        : reactPct < -0.15
        ? 'text-rose-400'
        : 'text-slate-300';
    const reactTipParts = [];
    if (react2h != null) reactTipParts.push(`+2h: ${fmtSigned(react2h, 2, '%')}`);
    if (priceAfter6h != null) reactTipParts.push(`Cena po ${reactHours || 6}h: $${fmtNum(priceAfter6h, 3)}`);
    const reactTitle = reactTipParts.length ? reactTipParts.join(' · ') : 'Čaká sa na ďalšie hodinové dáta NG=F';
    const isWeekendGap = reactHours != null && reactHours > 9;
    const reactText =
      reactPct != null
        ? `${fmtSigned(reactPct, 2, '%')}${isWeekendGap ? '<span class="ml-1 text-[10px] text-slate-500">gap</span>' : ''}`
        : '—';

    return `
      <tr class="transition hover:bg-slate-800/35">
        <td class="whitespace-nowrap py-2.5 pr-3 text-slate-200" title="Čas zverejnenia dát v zdroji Open-Meteo">${fmtUtcShort(srcIso)}${srcTag}</td>
        <td class="px-3 py-2.5 text-slate-300">${escapeHtml(md.source_cycle || run.run_cycle || '—')}</td>
        <td class="px-3 py-2.5 font-sans">${modelTag}</td>
        <td class="px-3 py-2.5 text-right text-slate-300">${fmtNum(d17, 1)}</td>
        <td class="px-3 py-2.5 text-right font-semibold text-slate-100">${fmtNum(d815, 1)}</td>
        <td class="px-3 py-2.5 text-right font-bold text-slate-50">${fmtNum(d15, 1)}</td>
        <td class="px-3 py-2.5 text-right text-slate-400">${d16 !== null && d16 !== undefined ? fmtNum(d16, 1) : '—'}</td>
        <td class="px-3 py-2.5 text-right font-bold ${deltaColorClass(sdDelta)}">${fmtSigned(sdDelta, 1)}</td>
        <td class="px-3 py-2.5 text-right text-slate-400">${fmtSigned(delta, 1)}</td>
        <td class="px-3 py-2.5 font-sans"><span class="${sig.cls}">${sig.text}</span></td>
        <td class="whitespace-nowrap px-3 py-2.5 text-right font-semibold text-amber-300">${ngAtSrc != null ? '$' + fmtNum(ngAtSrc, 3) : '—'}${closedTag}</td>
        <td class="whitespace-nowrap py-2.5 pl-3 text-right font-bold ${reactCls}" title="${escapeHtml(reactTitle)}">${reactText}</td>
      </tr>
    `;
  });

  tbody.innerHTML = rowsHtml.join('');
}

// ---------- Rendering: Regions & 50-City Table ----------

function renderRegions() {
  const grid = document.getElementById('regions-grid');
  const filterSelect = document.getElementById('region-filter');
  const regions = state.latest.regions || [];
  const totalGfsHdd = state.latest.models.gfs.windows.total_15d.hdd || 1;

  // Populate dropdown once
  if (filterSelect.options.length <= 1) {
    for (const r of regions) {
      const opt = document.createElement('option');
      opt.value = r.region;
      opt.textContent = `${r.region} (${r.cities_count} miest · ${r.weight_pct.toFixed(1)}%)`;
      filterSelect.appendChild(opt);
    }
  }
  filterSelect.value = state.selectedRegion;

  grid.innerHTML = regions
    .map((r) => {
      const sharePct = Math.min(100, Math.max(2, (r.hdd_contribution_gfs / totalGfsHdd) * 100));
      const isSelected = state.selectedRegion === r.region;
      return `
        <button
          type="button"
          data-region="${escapeHtml(r.region)}"
          class="region-card ${isSelected ? 'selected' : ''} rounded-lg p-3 text-left"
        >
          <div class="flex items-center justify-between gap-1">
            <span class="text-xs font-bold text-slate-100">${escapeHtml(r.region)}</span>
            <span class="font-mono-num text-[11px] text-slate-400">${r.weight_pct.toFixed(1)}%</span>
          </div>
          <div class="mt-2 flex items-baseline justify-between">
            <span class="font-mono-num text-base font-bold text-sky-300">${fmtNum(r.hdd_contribution_gfs, 1)}</span>
            <span class="font-mono-num text-[11px] text-teal-300">EC: ${fmtNum(r.hdd_contribution_ecmwf, 1)}</span>
          </div>
          <div class="mt-0.5 flex items-center justify-between text-[10px] text-slate-400">
            <span>príspevok HDD</span>
            <span class="font-mono-num">${fmtNum(r.gfs_avg_temp_f, 1)} °F</span>
          </div>
          <div class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div class="h-full rounded-full bg-sky-400/80" style="width: ${sharePct.toFixed(1)}%"></div>
          </div>
        </button>
      `;
    })
    .join('');

  grid.querySelectorAll('.region-card').forEach((btn) => {
    btn.addEventListener('click', () => {
      const reg = btn.getAttribute('data-region');
      state.selectedRegion = state.selectedRegion === reg ? 'ALL' : reg;
      renderRegions();
      renderCitiesTable();
    });
  });
}

function renderCitiesTable() {
  const tbody = document.getElementById('cities-tbody');
  const countInfo = document.getElementById('cities-count-info');
  let list = [...(state.latest.cities || [])];

  if (state.selectedRegion !== 'ALL') {
    list = list.filter((c) => c.region === state.selectedRegion);
  }
  if (state.searchQuery.trim() !== '') {
    const q = state.searchQuery.trim().toLowerCase();
    list = list.filter(
      (c) =>
        c.city.toLowerCase().includes(q) ||
        c.state.toLowerCase().includes(q) ||
        c.region.toLowerCase().includes(q)
    );
  }

  const col = state.sortCol;
  const dir = state.sortDir === 'asc' ? 1 : -1;
  list.sort((a, b) => {
    const va = a[col];
    const vb = b[col];
    if (typeof va === 'string' && typeof vb === 'string') {
      return va.localeCompare(vb) * dir;
    }
    return ((va ?? 0) - (vb ?? 0)) * dir;
  });

  // Update header sort indicators
  document.querySelectorAll('#cities-table th.sortable').forEach((th) => {
    const c = th.getAttribute('data-sort');
    th.classList.remove('sort-asc', 'sort-desc');
    const ind = th.querySelector('.sort-indicator');
    if (c === state.sortCol) {
      th.classList.add(state.sortDir === 'asc' ? 'sort-asc' : 'sort-desc');
      if (ind) ind.textContent = state.sortDir === 'asc' ? '↑' : '↓';
    } else if (ind) {
      ind.textContent = '↕';
    }
  });

  if (!list.length) {
    tbody.innerHTML = '<tr><td colspan="9" class="py-6 text-center text-slate-500">Žiadne mesto nezodpovedá zadanému filtru.</td></tr>';
    countInfo.textContent = 'Zobrazených 0 z 50 miest';
    return;
  }

  tbody.innerHTML = list
    .map((c) => {
      const diffCls =
        Math.abs(c.hdd_diff_gfs_ecmwf) < 1
          ? 'text-slate-400'
          : c.hdd_diff_gfs_ecmwf > 0
          ? 'text-sky-400'
          : 'text-teal-400';
      return `
        <tr class="transition hover:bg-slate-800/35">
          <td class="font-mono-num py-2 pr-2 text-slate-500">${c.rank}</td>
          <td class="px-3 py-2 font-medium text-slate-100">${escapeHtml(c.city)}, <span class="text-slate-400">${escapeHtml(c.state)}</span></td>
          <td class="px-3 py-2 text-slate-400">${escapeHtml(c.region)}</td>
          <td class="font-mono-num px-3 py-2 text-right text-slate-300">${fmtNum(c.weight_pct, 2)}%</td>
          <td class="font-mono-num px-3 py-2 text-right text-slate-300">${fmtNum(c.gfs_avg_temp_f, 1)}°F</td>
          <td class="font-mono-num px-3 py-2 text-right font-semibold text-sky-300">${fmtNum(c.gfs_15d_hdd, 1)}</td>
          <td class="font-mono-num px-3 py-2 text-right font-semibold text-teal-300">${fmtNum(c.ecmwf_15d_hdd, 1)}</td>
          <td class="font-mono-num px-3 py-2 text-right font-semibold ${diffCls}">${fmtSigned(c.hdd_diff_gfs_ecmwf, 1)}</td>
          <td class="font-mono-num py-2 pl-3 text-right font-bold text-slate-100">${fmtNum(c.hdd_contribution_gfs, 2)}</td>
        </tr>
      `;
    })
    .join('');

  const shownWeight = list.reduce((acc, c) => acc + c.weight_pct, 0);
  const shownContrib = list.reduce((acc, c) => acc + c.hdd_contribution_gfs, 0);
  countInfo.textContent = `Zobrazených ${list.length} z 50 miest · súčet váh: ${shownWeight.toFixed(2)}% · príspevok GFS HDD: ${shownContrib.toFixed(2)}`;
}

// ---------- Master Render & Event Wiring ----------

function renderAll() {
  if (!state.latest) return;
  renderHeader();
  renderKpis();
  renderTrendChart();
  renderDailyChart();
  renderSameDayShiftChart();
  populateTargetDateSelect();
  renderTargetEvolutionChart();
  renderSeasonalSection();
  renderRunLog();
  renderRegions();
  renderCitiesTable();
}

function wireEvents() {
  // Metric switcher (HDD / TDD / CDD)
  document.querySelectorAll('[data-metric]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.metric = btn.getAttribute('data-metric');
      document.querySelectorAll('[data-metric]').forEach((b) => b.classList.toggle('active', b === btn));
      renderKpis();
      renderTrendChart();
      renderDailyChart();
      renderSameDayShiftChart();
      renderTargetEvolutionChart();
      renderSeasonalSection();
      renderRunLog();
    });
  });

  // Same-Day Shift model switcher (GFS / ECMWF)
  document.querySelectorAll('[data-shift-model]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.shiftModel = btn.getAttribute('data-shift-model');
      document.querySelectorAll('[data-shift-model]').forEach((b) => b.classList.toggle('active', b === btn));
      renderSameDayShiftChart();
    });
  });

  // Same-Day Shift reference run selector
  document.getElementById('shift-ref-select').addEventListener('change', (e) => {
    state.shiftRef = e.target.value;
    renderSameDayShiftChart();
  });

  // Fixed target date / week evolution selector
  document.getElementById('target-date-select').addEventListener('change', (e) => {
    state.targetSelection = e.target.value;
    renderTargetEvolutionChart();
  });

  // Trend chart window switcher
  document.querySelectorAll('[data-win]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.trendWindow = btn.getAttribute('data-win');
      document.querySelectorAll('[data-win]').forEach((b) => b.classList.toggle('active', b === btn));
      renderTrendChart();
    });
  });

  // AIFS toggle
  document.getElementById('toggle-aifs').addEventListener('change', (e) => {
    state.showAifs = e.target.checked;
    renderDailyChart();
  });

  // Run-to-Run Log model switcher
  document.querySelectorAll('[data-log-model]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.logModel = btn.getAttribute('data-log-model');
      document.querySelectorAll('[data-log-model]').forEach((b) => b.classList.toggle('active', b === btn));
      renderRunLog();
    });
  });

  // City search
  document.getElementById('city-search').addEventListener('input', (e) => {
    state.searchQuery = e.target.value;
    renderCitiesTable();
  });

  // Region dropdown filter
  document.getElementById('region-filter').addEventListener('change', (e) => {
    state.selectedRegion = e.target.value;
    renderRegions();
    renderCitiesTable();
  });

  // Sortable table headers
  document.querySelectorAll('#cities-table th.sortable').forEach((th) => {
    th.addEventListener('click', () => {
      const col = th.getAttribute('data-sort');
      if (state.sortCol === col) {
        state.sortDir = state.sortDir === 'asc' ? 'desc' : 'asc';
      } else {
        state.sortCol = col;
        state.sortDir = col === 'city' || col === 'region' || col === 'rank' ? 'asc' : 'desc';
      }
      renderCitiesTable();
    });
  });

  // Refresh button
  document.getElementById('btn-refresh').addEventListener('click', () => {
    loadData();
  });
}

document.addEventListener('DOMContentLoaded', () => {
  wireEvents();
  loadData();
});
