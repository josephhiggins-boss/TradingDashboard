const API = '';
const REFRESH_INTERVAL = 15000;
let lastRefresh = 0;

// ─── TAB NAVIGATION ─────────────────────────────────────────────────────────
// Tabs are role=tab buttons inside a role=tablist; keyboard nav via arrow/home/end
// follows the WAI-ARIA tabs pattern. aria-selected tracks state alongside the
// legacy .active class (both kept to avoid touching every per-tab CSS selector).
//
// Tab switches bump _fetchGen so late-arriving responses from the previous tab
// can no-op instead of clobbering the newly visible panel.
let _fetchGen = 0;

function activateTab(tab) {
  if (!tab) return;
  _fetchGen++;
  document.querySelectorAll('.tab').forEach(t => {
    t.classList.remove('active');
    t.setAttribute('aria-selected', 'false');
    t.setAttribute('tabindex', '-1');
  });
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  tab.classList.add('active');
  tab.setAttribute('aria-selected', 'true');
  tab.setAttribute('tabindex', '0');
  document.getElementById(`panel-${tab.dataset.tab}`).classList.add('active');

  if (tab.dataset.tab === 'overview') {
    requestAnimationFrame(() => { if (typeof refreshOverview === 'function') refreshOverview(); });
  }
  if (tab.dataset.tab === 'forex') {
    requestAnimationFrame(() => {
      refreshLevelsChart(currentSymbol);
      const el = document.getElementById('lw-levels-chart');
      if (lwLevelsState.chart && el && el.clientWidth > 0) {
        lwLevelsState.chart.applyOptions({ width: el.clientWidth });
      }
    });
  }
  if (tab.dataset.tab === 'agent') {
    // Agent panel was display:none at page load — charts couldn't measure the
    // container. First time it becomes visible, run a full refresh so the TV
    // iframe + Lightweight chart initialise into a real-size container.
    requestAnimationFrame(() => {
      if (typeof window.refreshAgent === 'function') window.refreshAgent();
    });
  }
  if (typeof refreshSidebarTrades === 'function') refreshSidebarTrades();
}

document.querySelectorAll('.tab').forEach(tab => {
  tab.addEventListener('click', () => activateTab(tab));
});

// Arrow-key nav across the tablist (WAI-ARIA tabs pattern)
document.querySelector('[role="tablist"]')?.addEventListener('keydown', (e) => {
  const tabs = [...document.querySelectorAll('[role="tab"]')];
  const i = tabs.indexOf(document.activeElement);
  if (i < 0) return;
  let next = -1;
  if (e.key === 'ArrowRight') next = (i + 1) % tabs.length;
  else if (e.key === 'ArrowLeft') next = (i - 1 + tabs.length) % tabs.length;
  else if (e.key === 'Home') next = 0;
  else if (e.key === 'End') next = tabs.length - 1;
  if (next >= 0) {
    e.preventDefault();
    tabs[next].focus();
    activateTab(tabs[next]);
  }
});

// ─── HELPERS ────────────────────────────────────────────────────────────────

async function fetchJSON(url) {
  try {
    const r = await fetch(API + url, { credentials: 'same-origin' });
    if (r.status === 401) {
      return null;
    }
    if (!r.ok) return null;
    return await r.json();
  } catch { return null; }
}

function esc(s) {
  if (!s) return '';
  const d = document.createElement('div');
  d.textContent = String(s);
  return d.innerHTML;
}

function pnlClass(v) {
  if (v > 0) return 'text-green';
  if (v < 0) return 'text-red';
  return 'text-muted';
}

function pnlSign(v, dec = 1) {
  if (v == null) return '--';
  const n = Number(v);
  if (n === 0) return '0.' + '0'.repeat(dec);
  // Shape + color is redundant encoding for color-blindness; keep both.
  const glyph = n > 0 ? '<span class="pnl-arrow" aria-hidden="true">▲</span>' : '<span class="pnl-arrow" aria-hidden="true">▼</span>';
  const sign = n > 0 ? '+' : '';
  return glyph + sign + n.toFixed(dec);
}

function shortTs(ts) {
  if (!ts) return '--';
  return ts.replace('T', ' ').slice(0, 16);
}

function biasColor(b) {
  if (b === 'bullish') return 'text-green';
  if (b === 'bearish') return 'text-red';
  return 'text-muted';
}

// ─── STATUS ─────────────────────────────────────────────────────────────────

async function refreshStatus() {
  const d = await fetchJSON('/api/status');
  if (!d) return;
  const setBot = (id, on) => {
    const el = document.getElementById(id);
    if (el) el.querySelector('.status-dot').className = `status-dot ${on ? 'on' : 'off'}`;
  };
  setBot('status-forex', d.bots_running?.forex);
  setBot('status-poly', d.bots_running?.polymarket);
}

// ─── OVERVIEW ───────────────────────────────────────────────────────────────

async function refreshOverview() {
  // Overview is now agent-centric: MT5 broker snapshot + agent status + recent
  // activity. Forex and Polymarket were archived 2026-04-17.
  const [broker, status, activity] = await Promise.all([
    fetchJSON('/api/agent/broker_account'),
    fetchJSON('/api/agent/status'),
    fetchJSON('/api/agent/activity?limit=20'),
  ]);

  const bBadge = document.getElementById('overview-broker-badge');
  const bal = document.getElementById('overview-balance');
  const eq  = document.getElementById('overview-equity');
  const fm  = document.getElementById('overview-free');
  const fmtMoney = (v, cur) => (typeof v === 'number')
    ? `${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${cur}`
    : '--';
  if (broker && broker.connected) {
    const a = broker.account || {};
    const cur = a.currency || 'EUR';
    if (bBadge) { bBadge.textContent = `CONNECTED · ${a.server || '?'}`; bBadge.className = 'card-badge badge-green'; }
    if (bal) bal.textContent = fmtMoney(a.balance, cur);
    if (eq)  eq.textContent  = fmtMoney(a.equity, cur);
    if (fm)  fm.textContent  = fmtMoney(a.margin_free, cur);
  } else {
    if (bBadge) { bBadge.textContent = 'OFFLINE — paper fallback'; bBadge.className = 'card-badge badge-red'; }
    if (bal) bal.textContent = '--';
    if (eq)  eq.textContent  = '--';
    if (fm)  fm.textContent  = '--';
  }

  const hb = document.getElementById('overview-heartbeat');
  if (status) {
    if (hb) {
      if (status.alive && status.stale_seconds != null) {
        hb.textContent = `alive · ${status.stale_seconds}s ago`;
        hb.className = 'card-badge badge-green';
      } else {
        hb.textContent = 'offline';
        hb.className = 'card-badge badge-red';
      }
    }
    const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
    setTxt('overview-open', status.open_positions ?? 0);
    setTxt('overview-closed', status.closed_trades ?? 0);
    setTxt('overview-breaker', status.breaker || 'unknown');
  }

  const feed = document.getElementById('overview-activity');
  if (feed && activity) {
    const evs = activity.events || [];
    if (!evs.length) {
      feed.innerHTML = '<div class="empty-teaching">No agent activity yet<span class="hint">events will stream as the agent proposes, approves, or exits trades</span></div>';
    } else {
      const kindColor = k => {
        if (k.startsWith('APPROVED')) return 'badge-green';
        if (k.startsWith('EXIT') || k.startsWith('ACTION:CLOSE')) return 'badge-yellow';
        if (k.startsWith('REJECTED')) return 'badge-red';
        return 'badge-blue';
      };
      feed.innerHTML = evs.map(ev => `
        <div class="decision-row" style="padding:8px 16px;border-bottom:1px solid var(--border);font-size:12px;">
          <span class="text-muted" style="font-family:var(--mono);font-size:10px;">${esc(shortTs(ev.ts))}</span>
          <span class="card-badge ${kindColor(ev.kind)}" style="margin-left:8px;">${esc(ev.kind)}</span>
          ${ev.symbol ? `<strong style="margin-left:8px;">${esc(ev.symbol)}</strong>` : ''}
          ${ev.direction ? ` <span class="text-muted">${esc(ev.direction)}</span>` : ''}
          <div class="text-muted" style="margin-top:4px;font-size:11px;">${esc(ev.detail || '')}</div>
        </div>`).join('');
    }
  }
}

// Wire the "Open Agent tab →" shortcut button. Script loads at end of body,
// so the button already exists — no DOMContentLoaded wrapper needed.
(function () {
  const btn = document.getElementById('overview-open-agent');
  if (btn) btn.addEventListener('click', () => {
    const t = document.getElementById('tab-agent');
    if (t) { t.focus(); activateTab(t); }
  });
})();

function buildTradeTable(rows, type) {
  if (!rows || rows.length === 0) return '<div class="text-muted" style="padding:16px;">No trades yet</div>';
  return `<table>
    <tr><th>Time</th><th>Symbol</th><th>Side</th><th>Strategy</th><th>Price</th><th class="text-right">P&L (pips)</th><th>Status</th></tr>
    ${rows.map(r => `<tr>
      <td>${shortTs(r.ts)}</td>
      <td><strong>${esc(r.symbol)}</strong></td>
      <td class="${r.side === 'BUY' ? 'text-green' : 'text-red'}">${r.side || '--'}</td>
      <td class="text-muted">${esc(r.strategy || '--')}</td>
      <td>${r.price ? Number(r.price).toFixed(r.symbol === 'XAUUSD' ? 2 : (r.symbol === 'USDJPY' ? 3 : 5)) : '--'}</td>
      <td class="text-right ${pnlClass(r.pnl)}">${r.status === 'closed' ? pnlSign(r.pnl) : '<span class="text-yellow">--</span>'}</td>
      <td><span class="card-badge ${r.status === 'closed' ? (r.pnl > 0 ? 'badge-green' : 'badge-red') : 'badge-yellow'}">${r.status}</span></td>
    </tr>`).join('')}
  </table>`;
}

function buildPolyTable(rows) {
  if (!rows || rows.length === 0) return '<div class="text-muted" style="padding:16px;">No signals yet</div>';
  return `<table>
    <tr><th>Time</th><th>Market</th><th>Action</th><th class="text-right">Size</th><th>Status</th></tr>
    ${rows.map(r => `<tr>
      <td>${shortTs(r.ts)}</td>
      <td title="${esc(r.market)}">${esc((r.market || '').slice(0, 35))}</td>
      <td class="${r.action === 'BUY' ? 'text-green' : 'text-red'}">${r.action}</td>
      <td class="text-right">$${(r.size_usdc || 0).toFixed(2)}</td>
      <td><span class="card-badge ${r.status === 'closed' ? 'badge-green' : 'badge-blue'}">${r.status}</span></td>
    </tr>`).join('')}
  </table>`;
}

// ─── FOREX ───────────────────────────────────────────────────────────────────

const TV_SYMBOL_MAP = {
  'EURUSD': 'FX:EURUSD',
  'GBPUSD': 'FX:GBPUSD',
  'USDJPY': 'FX:USDJPY',
  'XAUUSD': 'TVC:GOLD',
  'AUDUSD': 'FX:AUDUSD',
  'NZDUSD': 'FX:NZDUSD',
  'USDCAD': 'FX:USDCAD',
  'NAS100': 'PEPPERSTONE:NAS100',
};

let currentSymbol = 'EURUSD';
let tvWidgetLoaded = false;
let forexSymbols = [];

/** Lightweight Charts: entry/SL/TP lines (TV embed iframe cannot be drawn on). */
const lwLevelsState = { chart: null, series: null, priceLines: [], resizeObs: null };

function clearLwPriceLines() {
  if (!lwLevelsState.series) return;
  lwLevelsState.priceLines.forEach(pl => {
    try {
      lwLevelsState.series.removePriceLine(pl);
    } catch (_) { /* noop */ }
  });
  lwLevelsState.priceLines = [];
}

function addCandlestickSeriesCompat(chart, LW, options) {
  if (chart && typeof chart.addCandlestickSeries === 'function') {
    return chart.addCandlestickSeries(options);
  }
  if (chart && typeof chart.addSeries === 'function' && LW && LW.CandlestickSeries) {
    return chart.addSeries(LW.CandlestickSeries, options);
  }
  return null;
}

function ensureLwLevelsChart(container) {
  const LW = typeof window !== 'undefined' ? window.LightweightCharts : null;
  if (!LW || !container) return false;
  if (lwLevelsState.chart) return true;
  const w = Math.max(container.clientWidth || 600, 200);
  const chart = LW.createChart(container, {
    width: w,
    height: 300,
    layout: {
      background: { type: 'solid', color: '#111111' },
      textColor: '#888888',
    },
    grid: {
      vertLines: { color: 'rgba(42, 42, 42, 0.5)' },
      horzLines: { color: 'rgba(42, 42, 42, 0.5)' },
    },
    timeScale: { timeVisible: true, secondsVisible: false, borderColor: '#2a2a2a' },
    rightPriceScale: { borderColor: '#2a2a2a' },
  });
  const candleOpts = {
    upColor: '#22c55e',
    downColor: '#ef4444',
    borderVisible: false,
    wickUpColor: '#22c55e',
    wickDownColor: '#ef4444',
  };
  const series = addCandlestickSeriesCompat(chart, LW, candleOpts);
  if (!series) {
    chart.remove();
    return false;
  }
  lwLevelsState.chart = chart;
  lwLevelsState.series = series;
  lwLevelsState.resizeObs = new ResizeObserver(() => {
    if (!lwLevelsState.chart || !container) return;
    const cw = container.clientWidth;
    if (cw > 0) lwLevelsState.chart.applyOptions({ width: cw });
  });
  lwLevelsState.resizeObs.observe(container);
  return true;
}

async function refreshLevelsChart(symbol) {
  const statusEl = document.getElementById('lw-levels-status');
  const container = document.getElementById('lw-levels-chart');
  if (!container) return;
  const LW = window.LightweightCharts;
  if (!LW) {
    if (statusEl) statusEl.textContent = 'Chart library failed to load';
    return;
  }
  if (!ensureLwLevelsChart(container)) {
    if (statusEl) statusEl.textContent = 'Chart failed (blocked script or incompatible lightweight-charts build)';
    return;
  }

  if (statusEl) statusEl.textContent = 'Loading…';

  const [barData, trades] = await Promise.all([
    fetchJSON(`/api/forex/chart_bars?symbol=${encodeURIComponent(symbol)}&interval=15m`),
    fetchJSON(`/api/forex/trades_by_symbol?symbol=${encodeURIComponent(symbol)}`),
  ]);

  clearLwPriceLines();

  if (!barData) {
    if (statusEl) statusEl.textContent = 'Chart data unavailable — log in to the dashboard or check the network.';
    return;
  }

  if (!barData.bars || barData.bars.length === 0) {
    lwLevelsState.series.setData([]);
    let msg = 'No candle data';
    if (barData?.error === 'no_mt5_cache') {
      msg = 'No MT5 cache — run ForexTrader with MT5 connected, or set DASHBOARD_FOREX_DATA to ForexTrader data/ (chart_cache/*.json).';
    } else if (barData?.error === 'read_failed') {
      msg = 'Could not read chart cache file';
    } else if (barData?.error === 'empty') {
      msg = 'MT5 chart cache file has no bars yet';
    }
    if (statusEl) statusEl.textContent = msg;
    return;
  }

  const candles = barData.bars.map(b => ({
    time: b.time,
    open: b.open,
    high: b.high,
    low: b.low,
    close: b.close,
  })).sort((a, b) => a.time - b.time);
  try {
    lwLevelsState.series.setData(candles);
  } catch (e) {
    if (statusEl) statusEl.textContent = 'Invalid candle series — ' + (e && e.message ? e.message : 'check console');
    return;
  }
  lwLevelsState.chart.timeScale().fitContent();

  const openTrades = (trades || []).filter(t => String(t.status || '').toLowerCase() === 'open');
  const LineStyle = LW.LineStyle || {};
  const dashed = LineStyle.Dashed != null ? LineStyle.Dashed : 2;
  const solid = LineStyle.Solid != null ? LineStyle.Solid : 0;

  openTrades.forEach(t => {
    const id = t.id != null ? `#${t.id}` : '';
    const p = Number(t.price);
    if (Number.isFinite(p)) {
      lwLevelsState.priceLines.push(lwLevelsState.series.createPriceLine({
        price: p,
        color: '#eab308',
        lineWidth: 2,
        lineStyle: solid,
        axisLabelVisible: true,
        title: `Entry ${id}`,
      }));
    }
    if (t.sl != null && t.sl !== '') {
      const sl = Number(t.sl);
      if (Number.isFinite(sl)) {
        lwLevelsState.priceLines.push(lwLevelsState.series.createPriceLine({
          price: sl,
          color: '#ef4444',
          lineWidth: 2,
          lineStyle: dashed,
          axisLabelVisible: true,
          title: `SL ${id}`,
        }));
      }
    }
    if (t.tp != null && t.tp !== '') {
      const tp = Number(t.tp);
      if (Number.isFinite(tp)) {
        lwLevelsState.priceLines.push(lwLevelsState.series.createPriceLine({
          price: tp,
          color: '#22c55e',
          lineWidth: 2,
          lineStyle: dashed,
          axisLabelVisible: true,
          title: `TP ${id}`,
        }));
      }
    }
  });

  const src = barData.source || 'mt5';
  const upd = barData.updated_utc
    ? String(barData.updated_utc).slice(0, 19).replace('T', ' ') + ' UTC'
    : '';
  if (statusEl) {
    const tail = upd ? ` · ${src} · ${upd}` : ` · ${src}`;
    statusEl.textContent = openTrades.length
      ? `${candles.length} bars · ${openTrades.length} open${tail}`
      : `${candles.length} bars · no open trades${tail}`;
  }
}

function loadTVChart(symbol) {
  const tvSym = TV_SYMBOL_MAP[symbol] || `FX:${symbol}`;
  const wrap = document.getElementById('tv-chart-wrap');
  wrap.innerHTML = '';

  const container = document.createElement('div');
  container.id = 'tv-widget-container';
  container.style.height = '100%';
  wrap.appendChild(container);

  const script = document.createElement('script');
  script.src = 'https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js';
  script.async = true;
  script.textContent = JSON.stringify({
    autosize: true,
    symbol: tvSym,
    interval: '15',
    timezone: 'Etc/UTC',
    theme: 'dark',
    style: '1',
    locale: 'en',
    backgroundColor: '#111111',
    gridColor: 'rgba(42, 42, 42, 0.55)',
    hide_top_toolbar: false,
    hide_legend: false,
    allow_symbol_change: true,
    save_image: false,
    calendar: false,
    hide_volume: false,
    support_host: 'https://www.tradingview.com',
    studies: ['STD;EMA'],
  });
  container.appendChild(script);
  currentSymbol = symbol;
}

function buildSymbolTabs(symbols) {
  const el = document.getElementById('symbol-tabs');
  if (!el) return;
  el.innerHTML = symbols.map(s =>
    `<span class="sym-tab${s === currentSymbol ? ' active' : ''}" data-sym="${s}">${s}</span>`
  ).join('');

  el.querySelectorAll('.sym-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      const sym = tab.dataset.sym;
      el.querySelectorAll('.sym-tab').forEach(t => t.classList.remove('active'));
      tab.classList.add('active');
      loadTVChart(sym);
      refreshTradeMarkers(sym); /* also refreshes Entry/SL/TP levels chart */
    });
  });
}

async function refreshTradeMarkers(symbol) {
  const trades = await fetchJSON(`/api/forex/trades_by_symbol?symbol=${symbol}`);
  const el = document.getElementById('forex-trade-markers');
  if (!el) {
    refreshLevelsChart(symbol);
    return;
  }
  if (!trades || trades.length === 0) {
    el.innerHTML = `<div class="text-muted" style="padding:16px;">No trades for ${symbol}</div>`;
    refreshLevelsChart(symbol);
    return;
  }
  el.innerHTML = `<table>
    <tr><th></th><th>Time</th><th>Side</th><th>Entry</th><th>SL</th><th>TP</th><th class="text-right">P&L</th><th>Status</th></tr>
    ${trades.map(r => {
      const isBuy = r.side === 'BUY';
      const dec = symbol === 'XAUUSD' ? 2 : (symbol === 'USDJPY' ? 3 : 5);
      return `<tr class="marker-row">
        <td class="marker-icon ${isBuy ? 'marker-buy' : 'marker-sell'}">${isBuy ? '\u25B2' : '\u25BC'}</td>
        <td>${shortTs(r.ts)}</td>
        <td class="${isBuy ? 'text-green' : 'text-red'}">${r.side}</td>
        <td>${Number(r.price).toFixed(dec)}</td>
        <td class="text-red">${r.sl ? Number(r.sl).toFixed(dec) : '--'}</td>
        <td class="text-green">${r.tp ? Number(r.tp).toFixed(dec) : '--'}</td>
        <td class="text-right ${pnlClass(r.pnl)}">${r.status === 'closed' ? pnlSign(r.pnl) : '--'}</td>
        <td><span class="card-badge ${r.status === 'closed' ? (r.pnl > 0 ? 'badge-green' : 'badge-red') : 'badge-yellow'}">${r.status}</span></td>
      </tr>`;
    }).join('')}
  </table>`;
  refreshLevelsChart(symbol);
}

function drawPnlChart(data) {
  const canvas = document.getElementById('pnl-chart');
  const empty = document.getElementById('pnl-chart-empty');
  if (!canvas) return;

  if (!data || data.length === 0) {
    if (empty) empty.style.display = 'flex';
    return;
  }
  if (empty) empty.style.display = 'none';

  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.parentElement.getBoundingClientRect();
  canvas.width = rect.width * dpr;
  canvas.height = rect.height * dpr;
  ctx.scale(dpr, dpr);
  const W = rect.width;
  const H = rect.height;

  const values = data.map(d => d.pnl);
  const minV = Math.min(0, ...values);
  const maxV = Math.max(0, ...values);
  const range = maxV - minV || 1;
  const pad = { top: 16, right: 12, bottom: 20, left: 48 };
  const cw = W - pad.left - pad.right;
  const ch = H - pad.top - pad.bottom;

  ctx.clearRect(0, 0, W, H);

  const toX = (i) => pad.left + (i / Math.max(values.length - 1, 1)) * cw;
  const toY = (v) => pad.top + ch - ((v - minV) / range) * ch;

  // Zero line
  const zeroY = toY(0);
  ctx.strokeStyle = 'rgba(100, 116, 139, 0.3)';
  ctx.lineWidth = 1;
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(pad.left, zeroY);
  ctx.lineTo(W - pad.right, zeroY);
  ctx.stroke();
  ctx.setLineDash([]);

  // Fill gradient
  const lastV = values[values.length - 1];
  const isPositive = lastV >= 0;
  const gradColor = isPositive ? [34, 197, 94] : [239, 68, 68];
  const grad = ctx.createLinearGradient(0, pad.top, 0, H - pad.bottom);
  grad.addColorStop(0, `rgba(${gradColor.join(',')}, ${isPositive ? 0.25 : 0.05})`);
  grad.addColorStop(1, `rgba(${gradColor.join(',')}, ${isPositive ? 0.02 : 0.2})`);

  ctx.beginPath();
  ctx.moveTo(toX(0), zeroY);
  values.forEach((v, i) => ctx.lineTo(toX(i), toY(v)));
  ctx.lineTo(toX(values.length - 1), zeroY);
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();

  // Line
  ctx.beginPath();
  values.forEach((v, i) => {
    if (i === 0) ctx.moveTo(toX(i), toY(v));
    else ctx.lineTo(toX(i), toY(v));
  });
  ctx.strokeStyle = isPositive ? '#22c55e' : '#ef4444';
  ctx.lineWidth = 2;
  ctx.lineJoin = 'round';
  ctx.stroke();

  // End dot
  const lastX = toX(values.length - 1);
  const lastY = toY(lastV);
  ctx.beginPath();
  ctx.arc(lastX, lastY, 4, 0, Math.PI * 2);
  ctx.fillStyle = isPositive ? '#22c55e' : '#ef4444';
  ctx.fill();
  ctx.strokeStyle = '#111111';
  ctx.lineWidth = 2;
  ctx.stroke();

  // Y-axis labels
  ctx.fillStyle = '#666666';
  ctx.font = '10px JetBrains Mono, monospace';
  ctx.textAlign = 'right';
  const steps = 4;
  for (let i = 0; i <= steps; i++) {
    const v = minV + (range * i / steps);
    const y = toY(v);
    ctx.fillText(v.toFixed(1), pad.left - 6, y + 3);
  }

  // Current value label
  ctx.fillStyle = isPositive ? '#22c55e' : '#ef4444';
  ctx.font = 'bold 12px JetBrains Mono, monospace';
  ctx.textAlign = 'left';
  ctx.fillText(`${lastV >= 0 ? '+' : ''}${lastV.toFixed(1)}`, lastX + 8, lastY + 4);
}

async function refreshForex() {
  const stats = await fetchJSON('/api/forex/stats');
  if (stats) {
    const o = stats.overall || {};
    const total = o.total || 0;
    const wr = total > 0 ? ((o.wins / total) * 100).toFixed(0) : '--';
    document.getElementById('forex-stats').innerHTML = `
      <div class="stat-card">
        <div class="stat-label">Total P&L (closed)</div>
        <div class="stat-value ${pnlClass(o.total_pnl)}">${pnlSign(o.total_pnl)} <span style="font-size:14px;">pips</span></div>
        <div class="stat-sub">${stats.open_count || 0} open positions</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Closed Trades</div>
        <div class="stat-value neutral">${total}</div>
        <div class="stat-sub">W: ${o.wins || 0} | L: ${o.losses || 0} | ${wr}% WR</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Best Trade</div>
        <div class="stat-value text-green">${pnlSign(o.best_trade)}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Worst Trade</div>
        <div class="stat-value text-red">${pnlSign(o.worst_trade)}</div>
      </div>
    `;

    if (stats.by_symbol && stats.by_symbol.length > 0) {
      document.getElementById('forex-by-symbol').innerHTML = `<table>
        <tr><th>Symbol</th><th class="text-right">Trades</th><th class="text-right">Wins</th><th class="text-right">Win %</th><th class="text-right">P&L</th><th class="text-right">Avg P&L</th></tr>
        ${stats.by_symbol.map(s => {
          const wr2 = s.trades > 0 ? ((s.wins / s.trades) * 100).toFixed(0) : '0';
          return `<tr>
            <td><strong>${esc(s.symbol)}</strong></td>
            <td class="text-right">${s.trades}</td>
            <td class="text-right">${s.wins}</td>
            <td class="text-right">${wr2}%</td>
            <td class="text-right ${pnlClass(s.pnl)}">${pnlSign(s.pnl)}</td>
            <td class="text-right ${pnlClass(s.avg_pnl)}">${pnlSign(s.avg_pnl)}</td>
          </tr>`;
        }).join('')}
      </table>`;
    }
  }

  // Strategy breakdown
  const byStrategy = await fetchJSON('/api/forex/by_strategy');
  if (byStrategy && byStrategy.length > 0) {
    document.getElementById('forex-by-strategy').innerHTML = `<table>
      <tr><th>Strategy</th><th class="text-right">Trades</th><th class="text-right">Wins</th><th class="text-right">Win %</th><th class="text-right">P&L</th><th class="text-right">Avg</th></tr>
      ${byStrategy.map(s => {
        const wr2 = s.trades > 0 ? ((s.wins / s.trades) * 100).toFixed(0) : '0';
        return `<tr>
          <td><strong>${esc(s.strategy)}</strong></td>
          <td class="text-right">${s.trades}</td>
          <td class="text-right">${s.wins}</td>
          <td class="text-right">${wr2}%</td>
          <td class="text-right ${pnlClass(s.total_pnl)}">${pnlSign(s.total_pnl)}</td>
          <td class="text-right ${pnlClass(s.avg_pnl)}">${pnlSign(s.avg_pnl)}</td>
        </tr>`;
      }).join('')}
    </table>`;
  } else {
    document.getElementById('forex-by-strategy').innerHTML = '<div class="text-muted" style="padding:16px;">No closed trades yet</div>';
  }

  // LLM scoring summary (llm_trade_log.json — uses llm_score / llm_adjustment)
  const llmLog = await fetchJSON('/api/forex/llm_log');
  const llmEl = document.getElementById('forex-llm-summary');
  if (!llmEl) {
    /* skip */
  } else if (!llmLog) {
    llmEl.innerHTML = '<div class="text-muted" style="padding:12px 16px;">Could not load LLM log (check dashboard auth or API).</div>';
  } else {
    const s = llmLog.summary || {};
    const trades_scored = llmLog.trades || [];
    const hasData =
      (typeof s.total_scored === 'number' && s.total_scored > 0) ||
      (Array.isArray(trades_scored) && trades_scored.length > 0);
    let llmHtml = `<div style="padding:12px 16px;">`;
    if (hasData) {
      const resolved = typeof s.with_outcome === 'number' ? s.with_outcome : ((s.wins || 0) + (s.losses || 0));
      const pending = typeof s.pending_outcome === 'number' ? s.pending_outcome : Math.max(0, (s.total_scored || 0) - resolved);
      const winRateResolved = resolved > 0 ? ((s.wins / resolved) * 100).toFixed(0) : '--';
      const bs = s.by_source || {};
      const srcRow = (key, label) => {
        const x = bs[key] || {};
        const r = x.resolved || 0;
        const w = x.wins || 0;
        const l = x.losses || 0;
        if (r <= 0) return '';
        const pct = ((w / r) * 100).toFixed(0);
        return `<tr><td>${esc(label)}</td><td class="text-right">${r}</td><td class="text-right text-green">${w}</td><td class="text-right text-red">${l}</td><td class="text-right">${pct}%</td></tr>`;
      };
      const sourceTable = `
        <table style="font-size:11px;width:100%;max-width:520px;margin:0 0 12px 0;border-collapse:collapse;">
          <tr style="border-bottom:1px solid var(--border);">
            <th style="text-align:left;padding:4px 8px 4px 0;">Origin</th>
            <th class="text-right" style="padding:4px;">Resolved</th>
            <th class="text-right" style="padding:4px;">W</th>
            <th class="text-right" style="padding:4px;">L</th>
            <th class="text-right" style="padding:4px;">Win %</th>
          </tr>
          ${srcRow('live', 'Live / demo bot')}
          ${srcRow('llm_backtest', 'Offline: llm_backtest.py')}
          ${srcRow('llm_iterative', 'Offline: llm_iterative_backtest.py')}
          ${srcRow('unspecified', 'Unlabeled (older rows)')}
        </table>`;
      llmHtml += `
        <p class="text-muted" style="font-size:11px;line-height:1.45;margin:0 0 10px 0;">
          <strong>Same file as LLM backtest scripts.</strong> <code>llm_trade_log.json</code> is appended by the running bot <em>and</em> by
          <code>scripts/llm_backtest.py</code> / <code>llm_iterative_backtest.py</code>, which write <strong>simulated</strong> wins/losses from historical bars.
          Those are <strong>not</strong> proof that a real position hit SL/TP at the broker. New rows are tagged (<code>entry_source</code>); older rows appear as &quot;Unlabeled&quot;.
        </p>
        <div style="display:flex;gap:20px;margin-bottom:8px;flex-wrap:wrap;">
          <div><span class="text-muted">Signals graded (all sources):</span> <strong>${s.total_scored}</strong></div>
          <div><span class="text-muted">Avg LLM score:</span> <strong>${s.avg_confidence}/10</strong></div>
        </div>
        ${sourceTable}
        <div style="margin-bottom:8px;font-size:13px;">
          <span class="text-muted">All sources combined — resolved in log:</span>
          <strong>${resolved}</strong>
          <span class="text-muted"> — </span>
          <strong class="text-green">${s.wins || 0} W</strong>
          <span class="text-muted"> / </span>
          <strong class="text-red">${s.losses || 0} L</strong>
          <span class="text-muted"> → </span>
          <strong>${winRateResolved}%</strong>
          <span class="text-muted"> wins among resolved rows</span>
        </div>
        ${pending > 0 ? `<div class="text-muted" style="font-size:12px;margin-bottom:10px;">No outcome in log yet: <strong>${pending}</strong> graded signals</div>` : ''}`;
      if (trades_scored.length > 0) {
        llmHtml += `<table style="font-size:12px;">
          <tr><th>Symbol</th><th>Strategy</th><th class="text-right">Score</th><th>Action</th><th>Outcome</th><th>Source</th></tr>
          ${trades_scored.slice(-10).reverse().map(t => {
            const src = t.entry_source || t.source || '';
            const srcLabel = src === 'live' ? 'live' : src === 'llm_backtest' ? 'backtest' : src === 'llm_iterative' ? 'iterative' : (src ? esc(src) : '—');
            return `<tr>
            <td>${esc(t.symbol || '')}</td>
            <td class="text-muted">${esc(t.strategy || '')}</td>
            <td class="text-right"><strong>${t.confidence != null ? t.confidence : (t.llm_score != null ? t.llm_score : '--')}</strong>/10</td>
            <td>${esc(t.llm_adjustment || t.adjustment || 'none')}</td>
            <td class="${t.outcome === 'win' ? 'text-green' : t.outcome === 'loss' ? 'text-red' : 'text-muted'}">${t.outcome || 'pending'}</td>
            <td class="text-muted" style="font-size:11px;">${srcLabel}</td>
          </tr>`;
          }).join('')}
        </table>`;
      }
    } else {
      llmHtml += `<div class="text-muted">No rows in <code>llm_trade_log.json</code> yet, or the log path does not match this dashboard (<code>DASHBOARD_FOREX_DATA</code> → ForexTrader <code>data/</code>). Each new signal scored by the supervisor appends here.</div>`;
    }
    llmHtml += `</div>`;
    llmEl.innerHTML = llmHtml;
  }

  // Symbol tabs + chart (only init once, then just refresh markers)
  const symbols = await fetchJSON('/api/forex/symbols');
  if (symbols && symbols.length > 0 && forexSymbols.join() !== symbols.join()) {
    forexSymbols = symbols;
    if (!forexSymbols.includes(currentSymbol)) currentSymbol = forexSymbols[0];
    buildSymbolTabs(forexSymbols);
    loadTVChart(currentSymbol);
  }

  refreshTradeMarkers(currentSymbol);

  // Equity curve
  const curve = await fetchJSON('/api/forex/pnl_curve');
  drawPnlChart(curve);

  const openPos = await fetchJSON('/api/forex/open');
  document.getElementById('forex-open').innerHTML = openPos && openPos.length > 0
    ? buildTradeTable(openPos, 'forex')
    : '<div class="text-muted" style="padding:16px;">No open positions</div>';

  const trades = await fetchJSON('/api/forex/trades?limit=30');
  if (trades) {
    document.getElementById('forex-trades').innerHTML = buildTradeTable(trades, 'forex');
  }
}

// ─── POLYMARKET ─────────────────────────────────────────────────────────────

function drawPolyPnlChart(data) {
  const canvas = document.getElementById('poly-pnl-chart');
  const empty = document.getElementById('poly-pnl-empty');
  if (!canvas) return;
  if (!data || data.length === 0) {
    if (empty) empty.style.display = 'flex';
    return;
  }
  if (empty) empty.style.display = 'none';

  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.parentElement.getBoundingClientRect();
  canvas.width = rect.width * dpr;
  canvas.height = rect.height * dpr;
  ctx.scale(dpr, dpr);
  const W = rect.width;
  const H = rect.height;

  const values = data.map(d => d.pnl);
  const minV = Math.min(0, ...values);
  const maxV = Math.max(0, ...values);
  const range = maxV - minV || 1;
  const pad = { top: 16, right: 12, bottom: 20, left: 52 };
  const cw = W - pad.left - pad.right;
  const ch = H - pad.top - pad.bottom;
  ctx.clearRect(0, 0, W, H);

  const toX = (i) => pad.left + (i / Math.max(values.length - 1, 1)) * cw;
  const toY = (v) => pad.top + ch - ((v - minV) / range) * ch;

  const zeroY = toY(0);
  ctx.strokeStyle = 'rgba(100, 116, 139, 0.3)';
  ctx.lineWidth = 1;
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(pad.left, zeroY);
  ctx.lineTo(W - pad.right, zeroY);
  ctx.stroke();
  ctx.setLineDash([]);

  const lastV = values[values.length - 1];
  const isPositive = lastV >= 0;
  const gradColor = isPositive ? [34, 197, 94] : [239, 68, 68];
  const grad = ctx.createLinearGradient(0, pad.top, 0, H - pad.bottom);
  grad.addColorStop(0, `rgba(${gradColor.join(',')}, ${isPositive ? 0.25 : 0.05})`);
  grad.addColorStop(1, `rgba(${gradColor.join(',')}, ${isPositive ? 0.02 : 0.2})`);

  ctx.beginPath();
  ctx.moveTo(toX(0), zeroY);
  values.forEach((v, i) => ctx.lineTo(toX(i), toY(v)));
  ctx.lineTo(toX(values.length - 1), zeroY);
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();

  ctx.beginPath();
  values.forEach((v, i) => {
    if (i === 0) ctx.moveTo(toX(i), toY(v));
    else ctx.lineTo(toX(i), toY(v));
  });
  ctx.strokeStyle = isPositive ? '#22c55e' : '#ef4444';
  ctx.lineWidth = 2;
  ctx.lineJoin = 'round';
  ctx.stroke();

  const lastX = toX(values.length - 1);
  const lastY = toY(lastV);
  ctx.beginPath();
  ctx.arc(lastX, lastY, 4, 0, Math.PI * 2);
  ctx.fillStyle = isPositive ? '#22c55e' : '#ef4444';
  ctx.fill();
  ctx.strokeStyle = '#111111';
  ctx.lineWidth = 2;
  ctx.stroke();

  ctx.fillStyle = '#666666';
  ctx.font = '10px JetBrains Mono, monospace';
  ctx.textAlign = 'right';
  for (let i = 0; i <= 4; i++) {
    const v = minV + (range * i / 4);
    ctx.fillText('$' + v.toFixed(2), pad.left - 6, toY(v) + 3);
  }

  ctx.fillStyle = isPositive ? '#22c55e' : '#ef4444';
  ctx.font = 'bold 12px JetBrains Mono, monospace';
  ctx.textAlign = 'left';
  ctx.fillText(`$${lastV >= 0 ? '+' : ''}${lastV.toFixed(2)}`, lastX + 8, lastY + 4);
}

async function refreshPoly() {
  const [stats, pnlData] = await Promise.all([
    fetchJSON('/api/poly/stats'),
    fetchJSON('/api/poly/pnl'),
  ]);

  if (stats) {
    const o = stats.overall || {};
    const p = pnlData || {};
    const hasClosed = (p.total_closed || 0) > 0;

    document.getElementById('poly-stats').innerHTML = `
      <div class="stat-card">
        <div class="stat-label">Realized P&amp;L</div>
        <div class="stat-value ${hasClosed ? pnlClass(p.total_pnl) : 'neutral'}">${hasClosed ? '$' + pnlSign(p.total_pnl, 2) : '--'}</div>
        <div class="stat-sub">${hasClosed ? `${p.wins}W / ${p.losses}L (${p.win_rate}%)` : 'Waiting for closes...'}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Total Signals</div>
        <div class="stat-value neutral">${o.total || 0}</div>
        <div class="stat-sub">${o.unique_markets || 0} markets tracked</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Best / Worst</div>
        <div class="stat-value neutral" style="font-size:16px;">
          <span class="text-green">${hasClosed ? '$' + pnlSign(p.best_trade, 2) : '--'}</span>
          <span class="text-muted"> / </span>
          <span class="text-red">${hasClosed ? '$' + pnlSign(p.worst_trade, 2) : '--'}</span>
        </div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Volume</div>
        <div class="stat-value neutral">$${(o.volume || 0).toFixed(0)}</div>
        <div class="stat-sub">Since ${shortTs(o.first_ts)}</div>
      </div>
    `;

    if (stats.by_source && stats.by_source.length > 0) {
      document.getElementById('poly-sources').innerHTML = `<table>
        <tr><th>Source Wallet</th><th class="text-right">Trades</th><th class="text-right">Volume</th></tr>
        ${stats.by_source.map(s => `<tr>
          <td><code>${esc((s.source || '').slice(0, 10))}...</code></td>
          <td class="text-right">${s.trades}</td>
          <td class="text-right">$${(s.volume || 0).toFixed(2)}</td>
        </tr>`).join('')}
      </table>`;
    }
  }

  // P&L equity curve
  if (pnlData && pnlData.curve) {
    drawPolyPnlChart(pnlData.curve);
  }

  // P&L by market
  if (pnlData && pnlData.by_market && pnlData.by_market.length > 0) {
    document.getElementById('poly-pnl-by-market').innerHTML = `<table>
      <tr><th>Market</th><th class="text-right">Trades</th><th class="text-right">Wins</th><th class="text-right">P&L</th></tr>
      ${pnlData.by_market.map(m => `<tr>
        <td title="${esc(m.market)}">${esc((m.market || '').slice(0, 35))}</td>
        <td class="text-right">${m.trades}</td>
        <td class="text-right">${m.wins}</td>
        <td class="text-right ${pnlClass(m.pnl)}">$${pnlSign(m.pnl, 2)}</td>
      </tr>`).join('')}
    </table>`;
  } else {
    document.getElementById('poly-pnl-by-market').innerHTML = '<div class="text-muted" style="padding:16px;">No closed trades yet</div>';
  }

  // Closed trades with P&L
  if (pnlData && pnlData.trades && pnlData.trades.length > 0) {
    document.getElementById('poly-closed-trades').innerHTML = `<table>
      <tr><th>Time</th><th>Market</th><th class="text-right">Entry</th><th class="text-right">Exit</th><th class="text-right">Size</th><th class="text-right">P&L</th></tr>
      ${pnlData.trades.reverse().map(t => `<tr>
        <td>${shortTs(t.ts)}</td>
        <td title="${esc(t.market)}">${esc((t.market || '').slice(0, 30))}</td>
        <td class="text-right">${t.entry.toFixed(3)}</td>
        <td class="text-right">${t.exit.toFixed(3)}</td>
        <td class="text-right">$${t.size_usdc.toFixed(2)}</td>
        <td class="text-right ${pnlClass(t.pnl_usdc)}">$${pnlSign(t.pnl_usdc, 2)}</td>
      </tr>`).join('')}
    </table>`;
  } else {
    document.getElementById('poly-closed-trades').innerHTML = '<div class="text-muted" style="padding:16px;">No closed trades yet</div>';
  }

  const markets = await fetchJSON('/api/poly/markets');
  if (markets && markets.length > 0) {
    document.getElementById('poly-markets').innerHTML = `<table>
      <tr><th>Market</th><th class="text-right">Trades</th><th class="text-right">Volume</th><th>Last</th></tr>
      ${markets.map(m => `<tr>
        <td title="${esc(m.market)}">${esc((m.market || '').slice(0, 40))}</td>
        <td class="text-right">${m.trades}</td>
        <td class="text-right">$${(m.volume || 0).toFixed(2)}</td>
        <td class="text-muted">${shortTs(m.last_ts)}</td>
      </tr>`).join('')}
    </table>`;
  }

  const trades = await fetchJSON('/api/poly/trades?limit=30');
  if (trades) {
    document.getElementById('poly-trades').innerHTML = buildPolyTable(trades);
  }
}

// ─── SENTIMENT ──────────────────────────────────────────────────────────────

async function refreshSentiment() {
  const d = await fetchJSON('/api/sentiment');
  if (!d) return;

  // Fear & Greed
  if (d.fear_greed && d.fear_greed.current) {
    const fg = d.fear_greed.current;
    const val = parseInt(fg.value || 50);
    let color = 'var(--yellow)';
    if (val < 30) color = 'var(--red)';
    else if (val > 70) color = 'var(--green)';
    document.getElementById('fear-greed').innerHTML = `
      <div class="fear-greed-gauge">
        <div class="gauge-value" style="color:${color}">${val}</div>
        <div style="flex:1;">
          <div style="font-size:14px;font-weight:600;margin-bottom:8px;">${esc(fg.value_classification || 'Neutral')}</div>
          <div class="gauge-bar"><div class="gauge-marker" style="left:${val}%"></div></div>
          <div style="display:flex;justify-content:space-between;margin-top:4px;">
            <span class="text-red" style="font-size:11px;">Extreme Fear</span>
            <span class="text-green" style="font-size:11px;">Extreme Greed</span>
          </div>
          ${d.fear_greed.history ? `<div style="margin-top:12px;display:flex;gap:6px;">
            ${d.fear_greed.history.slice(0,7).reverse().map(h => {
              const v = parseInt(h.value);
              let bg = 'var(--yellow-dim)'; let c = 'var(--yellow)';
              if (v < 30) { bg = 'var(--red-dim)'; c = 'var(--red)'; }
              else if (v > 70) { bg = 'var(--green-dim)'; c = 'var(--green)'; }
              return `<div style="flex:1;text-align:center;padding:6px 4px;background:${bg};border-radius:6px;">
                <div style="font-size:16px;font-weight:700;color:${c};font-family:var(--mono);">${v}</div>
                <div style="font-size:9px;color:var(--text-muted);">${h.value_classification || ''}</div>
              </div>`;
            }).join('')}
          </div>` : ''}
        </div>
      </div>
    `;
  }

  // LLM Analysis — timestamp gets a staleness badge so users can tell at a
  // glance when the analysis pipeline hasn't run (the writer lived in the
  // legacy runner which was archived 2026-04-17).
  const tsEl = document.getElementById('llm-timestamp');
  if (d.llm_analysis) {
    document.getElementById('llm-summary').textContent = d.llm_analysis.summary || 'No analysis available.';
    if (tsEl) {
      const ts = d.llm_analysis.timestamp;
      let ageHours = null;
      try {
        const parsed = ts ? new Date(ts) : null;
        if (parsed && !Number.isNaN(parsed.getTime())) {
          ageHours = (Date.now() - parsed.getTime()) / 3_600_000;
        }
      } catch (_) { /* leave null */ }
      tsEl.textContent = shortTs(ts);
      if (ageHours != null && ageHours > 24) {
        tsEl.className = 'card-badge badge-red';
        tsEl.title = `Last analysis ${Math.round(ageHours)}h ago — LLM analyst writer is not running (legacy runner archived 2026-04-17).`;
      } else if (ageHours != null && ageHours > 12) {
        tsEl.className = 'card-badge badge-yellow';
        tsEl.title = `${Math.round(ageHours)}h since last analysis`;
      } else {
        tsEl.className = 'card-badge badge-blue';
        tsEl.title = '';
      }
    }

    const biases = d.llm_analysis.asset_biases || [];
    document.getElementById('llm-biases').innerHTML = biases.map(b => `
      <div class="bias-card">
        <div class="bias-symbol">${esc(b.symbol)}</div>
        <div class="bias-label ${biasColor(b.bias)}">${(b.bias || 'neutral').toUpperCase()}</div>
        <div class="bias-confidence">${b.confidence || 0}% confidence</div>
        <div class="bias-reasoning">${esc(b.reasoning || '')}</div>
      </div>
    `).join('');

    const events = d.llm_analysis.risk_events || [];
    document.getElementById('risk-events').innerHTML = events.length > 0
      ? events.map(e => `<li class="risk-event">${esc(e)}</li>`).join('')
      : '<li class="text-muted" style="padding:12px;">No risk events identified</li>';
  } else {
    document.getElementById('llm-summary').textContent =
      'LLM analysis writer is not running (legacy runner archived 2026-04-17). Fear & Greed and news headlines below remain live.';
    if (tsEl) {
      tsEl.textContent = 'offline';
      tsEl.className = 'card-badge badge-red';
      tsEl.title = 'Writer process is offline.';
    }
  }

  // Headlines
  const hl = d.headlines || [];
  document.getElementById('headlines').innerHTML = hl.length > 0
    ? hl.map(h => {
        const lower = (h.title || '').toLowerCase();
        const bull = ['rally','surge','gain','rise','bullish','strong','growth','recover','positive','rate cut'].some(k => lower.includes(k));
        const bear = ['crash','plunge','drop','fall','decline','slump','fear','recession','crisis','warn','tariff'].some(k => lower.includes(k));
        const cls = bull ? 'bullish' : (bear ? 'bearish' : 'neutral');
        return `<li class="headline-item">
          <span class="headline-dot ${cls}"></span>
          <div>
            <div class="headline-text">${esc(h.title)}</div>
            <div class="headline-source">${esc(h.source)} ${h.pubDate ? '| ' + esc(h.pubDate) : ''}</div>
          </div>
        </li>`;
      }).join('')
    : '<li class="text-muted" style="padding:16px;">No headlines available</li>';
}

// ─── SIDEBAR: LIVE TRADES ───────────────────────────────────────────────────

async function refreshSidebarAgentPositions(el, countEl) {
  const d = await fetchJSON('/api/agent/positions?status=open&limit=50');
  const positions = (d && d.positions) || [];
  if (!positions.length) {
    el.innerHTML = '<div class="text-muted" style="padding:12px;font-size:12px;text-align:center;">No open agent positions</div>';
    if (countEl) countEl.textContent = '0';
    return;
  }
  if (countEl) countEl.textContent = positions.length;
  el.innerHTML = positions.map(p => {
    const pnlPips = Number(p.pnl_pips || 0);
    const pnlUsd = Number(p.pnl_usd || 0);
    const isProfit = pnlPips >= 0;
    const cls = isProfit ? 'profit' : 'loss';
    const pnlColor = isProfit ? 'text-green' : 'text-red';
    const sideIcon = (p.direction || '').toLowerCase() === 'long' ? '\u25B2' : '\u25BC';
    const sideColor = (p.direction || '').toLowerCase() === 'long' ? 'text-green' : 'text-red';
    const entry = Number(p.entry_price);
    const sl = Number(p.stop_loss);
    const tp = Number(p.take_profit);
    const dec = entry > 1000 ? 1 : (entry > 50 ? 2 : (entry > 5 ? 3 : 5));
    return `<div class="trade-card ${cls}">
      <div class="trade-card-header">
        <div><span class="${sideColor}">${sideIcon}</span> <span class="trade-card-symbol">${esc(p.symbol)}</span></div>
        <div class="trade-card-pnl ${pnlColor}">${pnlSign(pnlPips)} pips</div>
      </div>
      <div class="trade-card-details">
        <div>Entry: <span>${Number.isFinite(entry) ? entry.toFixed(dec) : '--'}</span></div>
        <div>SL: <span class="text-red">${Number.isFinite(sl) ? sl.toFixed(dec) : '--'}</span></div>
        <div>TP: <span class="text-green">${Number.isFinite(tp) ? tp.toFixed(dec) : '--'}</span></div>
        <div>Risk: <span>${Number(p.risk_pct || 0).toFixed(2)}%</span></div>
        <div>Conf: <span>${esc(p.confidence || '--')}</span></div>
        <div>P&L$ <span class="${pnlColor}">${pnlUsd >= 0 ? '+' : ''}${pnlUsd.toFixed(2)}</span></div>
      </div>
      <div style="font-size:10px;color:var(--text-muted);margin-top:6px;">${esc(p.market_asset_class || '')} ${p.entry_time ? '| ' + shortTs(p.entry_time) : ''}</div>
    </div>`;
  }).join('');
}

async function refreshSidebarTrades() {
  // The legacy forex bot was archived 2026-04-17. The AI trading agent is the
  // only live system, so the sidebar shows agent positions on every tab —
  // not just the Agent tab — to avoid stale forex trades bleeding across.
  const el = document.getElementById('sidebar-trades');
  const countEl = document.getElementById('sidebar-trade-count');
  const titleEl = document.getElementById('sidebar-trades-title');
  if (!el) return;

  if (titleEl) titleEl.textContent = 'Agent Positions';
  return refreshSidebarAgentPositions(el, countEl);
}

// ─── SIDEBAR: AI CHAT ───────────────────────────────────────────────────────

function initChat() {
  const input = document.getElementById('chat-input');
  const btn = document.getElementById('chat-send');
  const msgs = document.getElementById('chat-messages');
  if (!input || !btn || !msgs) return;

  async function sendMessage() {
    const q = input.value.trim();
    if (!q) return;

    msgs.innerHTML += `<div class="chat-msg user"><div class="chat-bubble">${esc(q)}</div></div>`;
    input.value = '';
    btn.disabled = true;
    msgs.scrollTop = msgs.scrollHeight;

    msgs.innerHTML += `<div class="chat-msg bot" id="chat-loading"><div class="chat-bubble pulse">Thinking...</div></div>`;
    msgs.scrollTop = msgs.scrollHeight;

    const activeTab = document.querySelector('.tab.active')?.dataset?.tab || 'forex';
    const url = activeTab === 'agent' ? '/api/agent/chat' : '/api/chat';

    try {
      const r = await fetch(url, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({question: q}),
      });
      const data = await r.json();
      const loadEl = document.getElementById('chat-loading');
      if (loadEl) loadEl.remove();
      msgs.innerHTML += `<div class="chat-msg bot"><div class="chat-bubble">${esc(data.answer || 'No response.')}</div></div>`;
    } catch {
      const loadEl = document.getElementById('chat-loading');
      if (loadEl) loadEl.remove();
      msgs.innerHTML += `<div class="chat-msg bot"><div class="chat-bubble">Failed to get response.</div></div>`;
    }
    btn.disabled = false;
    msgs.scrollTop = msgs.scrollHeight;
  }

  btn.addEventListener('click', sendMessage);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });
}

// ─── MARKET CONDITIONS ──────────────────────────────────────────────────────

async function refreshConditions() {
  const data = await fetchJSON('/api/forex/conditions');
  if (!data || !data.regimes) return;

  const tsEl = document.getElementById('conditions-ts');
  if (tsEl && data.ts) tsEl.textContent = shortTs(data.ts);

  const el = document.getElementById('market-conditions');
  if (!el) return;

  const regimes = data.regimes || {};
  const biases = data.sentiment_biases || {};
  const fg = data.fear_greed || {};
  const cal = data.calendar_events || [];

  let html = '<div class="conditions-grid">';
  for (const [sym, regime] of Object.entries(regimes)) {
    const regimeLower = (regime || 'unknown').toLowerCase().replace(/\s/g, '_');
    const bias = biases[sym];
    let sentHtml = '';
    if (bias) {
      const sColor = bias.bias === 'bullish' ? 'text-green' : (bias.bias === 'bearish' ? 'text-red' : 'text-muted');
      sentHtml = `<div class="condition-sentiment"><span class="${sColor}">${bias.bias}</span> (${bias.score})</div>`;
    }
    html += `<div class="condition-card">
      <div class="condition-symbol">${esc(sym)}</div>
      <div class="condition-regime regime-${regimeLower}">${esc(regime)}</div>
      ${sentHtml}
    </div>`;
  }

  if (fg.value !== undefined) {
    const fgVal = parseInt(fg.value);
    let fgColor = 'var(--yellow)';
    if (fgVal < 30) fgColor = 'var(--red)';
    else if (fgVal > 70) fgColor = 'var(--green)';
    html += `<div class="condition-card">
      <div class="condition-symbol" style="font-size:12px;color:var(--text-muted);">Fear & Greed</div>
      <div style="font-size:28px;font-weight:800;font-family:var(--mono);color:${fgColor};">${fgVal}</div>
      <div class="condition-sentiment">${esc(fg.label || '')}</div>
    </div>`;
  }
  html += '</div>';

  if (cal.length > 0) {
    html += `<div class="conditions-strip">
      <div class="conditions-strip-title">\u26a0\ufe0f Calendar Blocks</div>
      ${cal.map(c => `<div style="font-size:12px;color:var(--text-secondary);">${esc(c.symbol)}: ${esc(c.reason)}</div>`).join('')}
    </div>`;
  }

  el.innerHTML = html;
}

// ─── SETUP PROXIMITY ────────────────────────────────────────────────────────

async function refreshSetupProximity() {
  const data = await fetchJSON('/api/forex/conditions');
  if (!data || !data.setups) return;

  const el = document.getElementById('setup-proximity');
  if (!el) return;

  const setups = data.setups || [];
  if (setups.length === 0) {
    el.innerHTML = '<div class="text-muted" style="padding:16px;">No setup data yet</div>';
    return;
  }

  const sorted = setups.sort((a, b) => b.readiness - a.readiness);

  el.innerHTML = sorted.map(s => {
    const r = s.readiness || 0;
    const isHot = r >= 70;
    const barColor = r >= 70 ? 'var(--green)' : (r >= 40 ? 'var(--yellow)' : 'var(--text-muted)');
    const rColor = r >= 70 ? 'text-green' : (r >= 40 ? 'text-yellow' : 'text-muted');
    const conds = s.conditions || {};

    let condHtml = '';
    if (s.strategy === 'EMA_Crossover') {
      condHtml = buildCondList([
        [conds.ema_converging, `EMAs ${conds.ema_converging ? 'converging' : 'diverging'} (gap: ${(conds.ema_gap_pct || 0).toFixed(3)}%)`],
        [conds.rsi > 30 && conds.rsi < 70, `RSI: ${conds.rsi || '--'} ${conds.rsi > 30 && conds.rsi < 70 ? 'OK' : 'extreme'}`],
        [conds.session_active, `Session: ${conds.session_active ? 'active' : 'inactive'}`],
        [conds.trend_aligned, `Trend: ${conds.trend_aligned ? 'aligned' : 'not aligned'}`],
        [conds.vol_ok, `Vol: ${conds.vol_ratio || '--'}x ${conds.vol_ok ? 'OK' : 'out of range'}`],
      ]);
    } else if (s.strategy === 'MTF_Pullback') {
      condHtml = buildCondList([
        [conds.h4_trend === 'UP' || conds.h4_trend === 'DOWN', `H4 trend: ${conds.h4_trend || 'NONE'}`],
        [conds.pullback_near, `Pullback: ${conds.dist_to_ema21_atr || '--'} ATR from EMA21`],
        [conds.rsi_in_zone, `RSI: ${conds.rsi || '--'} ${conds.rsi_in_zone ? '(neutral zone)' : ''}`],
        [conds.session_active, `Session: ${conds.session_active ? 'active' : 'inactive'}`],
      ]);
    } else if (s.strategy === 'RSI_MeanReversion') {
      const nearExtreme = (conds.rsi || 50) < 35 || (conds.rsi || 50) > 65;
      condHtml = buildCondList([
        [nearExtreme, `RSI: ${conds.rsi || '--'} (${conds.dist_oversold}pts from OS / ${conds.dist_overbought}pts from OB)`],
        [Math.min(conds.near_swing_low_atr || 99, conds.near_swing_high_atr || 99) <= 1.5,
          `Swing: ${Math.min(conds.near_swing_low_atr || 99, conds.near_swing_high_atr || 99).toFixed(1)} ATR`],
        [conds.session_active, `Session: ${conds.session_active ? 'active' : 'inactive'}`],
        [(conds.vol_ratio || 1) >= 0.4 && (conds.vol_ratio || 1) <= 2.0, `Vol: ${conds.vol_ratio || '--'}x`],
      ]);
    }

    return `<div class="setup-card${isHot ? ' hot' : ''}">
      <div class="setup-card-header">
        <div class="setup-name">${esc(s.strategy)} <span class="text-muted">${esc(s.symbol)}</span></div>
        <div class="setup-readiness ${rColor}">${r}%</div>
      </div>
      <div class="setup-bar"><div class="setup-bar-fill" style="width:${r}%;background:${barColor};"></div></div>
      <div class="setup-conditions">${condHtml}</div>
    </div>`;
  }).join('');
}

function buildCondList(items) {
  return items.map(([met, text]) => {
    const dotCls = met === true ? 'met' : (met === false ? 'far' : 'close');
    return `<div class="setup-cond"><span class="dot ${dotCls}"></span> ${esc(text)}</div>`;
  }).join('');
}

// ─── DECISION FEED ──────────────────────────────────────────────────────────

async function refreshPositionMonitor() {
  const data = await fetchJSON('/api/forex/position_monitor?limit=80');
  const el = document.getElementById('position-monitor-feed');
  const badge = document.getElementById('position-monitor-badge');
  if (!el) return;

  if (!data) {
    el.innerHTML = '<div class="text-muted" style="padding:16px;">Unable to load position monitor</div>';
    return;
  }

  const st = data.status || {};
  if (badge) {
    const ex = st.execute === true ? 'EXEC' : 'SHADOW';
    const on = st.enabled === true ? 'ON' : (st.enabled === false ? 'OFF' : '?');
    badge.textContent = `${on} | ${ex} | ${st.model || 'gpt-4o'}`;
    badge.className = 'card-badge ' + (st.execute === true ? 'badge-red' : 'badge-yellow');
  }

  const entries = data.entries || [];
  if (entries.length === 0) {
    el.innerHTML = '<div class="text-muted" style="padding:16px;">No events yet — bot writes here when it evaluates open positions (needs OPENAI_API_KEY and open trades).</div>';
    return;
  }

  const rev = entries.slice().reverse();
  el.innerHTML = rev.map(e => {
    const raw = e.raw || {};
    const val = e.validated || {};
    const mode = e.execute ? 'EXEC' : 'SHADOW';
    const modeCls = e.execute ? 'approved' : 'skip';
    const ra = raw.action || '--';
    const va = val.action || '--';
    const reason = raw.reasoning || '';
    const conf = raw.confidence != null ? ` · conf ${raw.confidence}/10` : '';
    const fracHint = val.close_fraction != null && val.close_fraction > 0
      ? ` · ${(val.close_fraction * 100).toFixed(0)}% vol` : '';
    let levels = '';
    if (va === 'set_levels' && val.sl != null && val.tp != null) {
      levels = `<br><span class="text-muted">SL ${Number(val.sl).toFixed(5)} · TP ${Number(val.tp).toFixed(5)}</span>`;
    } else if (va === 'close_partial' && val.close_fraction) {
      levels = `<br><span class="text-muted">Close ${(val.close_fraction * 100).toFixed(0)}% of position</span>`;
    }
    return `<div class="decision-entry ${modeCls}">
      <div class="decision-header">
        <div>
          <span class="decision-symbol">${esc(e.symbol || '')}</span>
          <span class="text-muted" style="font-size:11px;"> #${e.ticket != null ? e.ticket : '--'}</span>
          <span class="card-badge badge-blue" style="margin-left:8px;font-size:10px;">${esc(mode)}</span>
          <span class="text-muted" style="font-size:11px;margin-left:8px;font-family:var(--mono);">${esc(ra)} \u2192 ${esc(va)}${esc(conf)}</span>
        </div>
        <span class="decision-time">${shortTs(e.ts)}</span>
      </div>
      <div class="decision-reason">
        <strong>LLM</strong> ${esc(ra)} \u2192 <strong>policy</strong> ${esc(va)}${fracHint}
        ${levels}
        ${reason ? `<br><em>${esc(reason)}</em>` : ''}
      </div>
    </div>`;
  }).join('');
}

async function refreshDecisionFeed() {
  const decisions = await fetchJSON('/api/forex/decisions?limit=30');
  const el = document.getElementById('decision-feed');
  if (!el) return;

  if (!decisions || decisions.length === 0) {
    el.innerHTML = '<div class="text-muted" style="padding:16px;">No decisions yet -- waiting for signals...</div>';
    return;
  }

  el.innerHTML = decisions.map(d => {
    const actionCls = d.action === 'go' ? 'approved' : (d.action === 'skip' ? 'skip' : 'resize');
    const actionIcon = d.action === 'go' ? '\u2705' : (d.action === 'skip' ? '\u274c' : '\u26a0\ufe0f');
    const sideColor = d.side === 'BUY' ? 'text-green' : 'text-red';
    const llmPart = (d.llm_score != null && d.llm_score !== '')
      ? ` | LLM: ${d.llm_score}/10`
      : '';
    const adjPart = d.llm_adjustment
      ? ` · adj=${esc(d.llm_adjustment)}`
      : '';
    return `<div class="decision-entry ${actionCls}" onclick="this.classList.toggle('expanded')">
      <div class="decision-header">
        <div>
          ${actionIcon}
          <span class="decision-symbol">${esc(d.symbol)}</span>
          <span class="${sideColor}" style="font-size:11px;">${d.side}</span>
          <span class="text-muted" style="font-size:11px;"> ${esc(d.strategy)} | ${esc(d.gate)}${llmPart}${adjPart}</span>
        </div>
        <span class="decision-time">${d.ts ? d.ts.slice(11, 19) : '--'}</span>
      </div>
      <div class="decision-reason">${esc(d.reason || '')}${d.llm_reasoning ? '<br><em>' + esc(d.llm_reasoning) + '</em>' : ''}</div>
    </div>`;
  }).join('');
}

// ─── BACKTEST STATS ─────────────────────────────────────────────────────────

async function refreshBacktestStats() {
  const data = await fetchJSON('/api/forex/backtest_stats');
  const el = document.getElementById('backtest-stats');
  if (!el) return;

  if (!data || !data.strategies) {
    el.innerHTML = '<div class="text-muted" style="padding:16px;">No backtest data available</div>';
    return;
  }

  const combined = data.combined || {};
  let html = `<div class="bt-combined">
    <div>Trades: <strong>${combined.trades || 0}</strong></div>
    <div>Win Rate: <strong>${combined.win_rate || 0}%</strong></div>
    <div>Total Pips: <strong class="${pnlClass(combined.total_pips)}">${pnlSign(combined.total_pips)}</strong></div>
    <div>PF: <strong>${combined.profit_factor || 0}</strong></div>
    <div>Est. Monthly: <strong>${combined.est_monthly_pips || 0} pips</strong></div>
  </div>`;

  html += `<table>
    <tr><th>Strategy</th><th class="text-right">Trades</th><th class="text-right">Win %</th><th class="text-right">Pips</th><th class="text-right">Avg</th><th class="text-right">PF</th></tr>`;

  for (const [name, strat] of Object.entries(data.strategies)) {
    const t = strat.total || {};
    html += `<tr>
      <td><strong>${esc(name)}</strong></td>
      <td class="text-right">${t.trades || 0}</td>
      <td class="text-right">${t.win_rate || 0}%</td>
      <td class="text-right ${pnlClass(t.total_pips)}">${pnlSign(t.total_pips)}</td>
      <td class="text-right">${pnlSign(t.avg_pips)}</td>
      <td class="text-right">${t.profit_factor || '--'}</td>
    </tr>`;
  }
  html += '</table>';
  el.innerHTML = html;
}

// ─── STRATEGY MATRIX ────────────────────────────────────────────────────────

async function refreshStrategyMatrix() {
  const btData = await fetchJSON('/api/forex/backtest_stats');
  const el = document.getElementById('strategy-matrix');
  if (!el || !btData || !btData.strategies) {
    if (el) el.innerHTML = '<div class="text-muted" style="padding:16px;">No data</div>';
    return;
  }

  const allSymbols = new Set();
  for (const strat of Object.values(btData.strategies)) {
    for (const sym of Object.keys(strat.by_symbol || {})) {
      allSymbols.add(sym);
    }
  }
  const symbols = [...allSymbols].sort();
  const strategies = Object.keys(btData.strategies);

  let html = `<table class="strategy-perf-matrix"><tr><th></th>${symbols.map(s => `<th class="text-right" style="font-size:10px;">${s}</th>`).join('')}</tr>`;
  for (const strat of strategies) {
    html += `<tr><td><strong style="font-size:11px;">${esc(strat)}</strong></td>`;
    for (const sym of symbols) {
      const d = (btData.strategies[strat].by_symbol || {})[sym];
      if (d) {
        const color = d.total_pips > 0 ? 'text-green' : (d.total_pips < 0 ? 'text-red' : 'text-muted');
        html += `<td class="text-right ${color}" style="font-size:10px;" title="${d.trades} trades, ${d.win_rate}% WR">${pnlSign(d.total_pips, 0)}</td>`;
      } else {
        html += '<td class="text-right text-muted" style="font-size:10px;">--</td>';
      }
    }
    html += '</tr>';
  }
  html += '</table>';
  el.innerHTML = html;
}

// ─── REFRESH LOOP ───────────────────────────────────────────────────────────

async function refreshAll() {
  await Promise.all([
    refreshStatus(),
    refreshOverview(),
    // refreshForex + refreshPoly archived 2026-04-17 — panels hidden, data still flows for overview cards
    refreshSentiment(),
    refreshSidebarTrades(),
    refreshConditions(),
    refreshSetupProximity(),
    refreshDecisionFeed(),
    refreshPositionMonitor(),
    refreshBacktestStats(),
    refreshStrategyMatrix(),
  ]);
  lastRefresh = Date.now();
}

function updateTimer() {
  const el = document.getElementById('refresh-timer');
  if (!lastRefresh) { el.textContent = 'loading...'; return; }
  const ago = Math.floor((Date.now() - lastRefresh) / 1000);
  el.textContent = `updated ${ago}s ago`;
}

refreshAll();
initChat();
setInterval(refreshAll, REFRESH_INTERVAL);
setInterval(updateTimer, 1000);

// ─── SIDEBAR TOGGLE (mobile) ─────────────────────────────────────────────────
(function () {
  const btn = document.getElementById('sidebar-toggle-btn');
  const sidebar = document.querySelector('.sidebar');
  const backdrop = document.getElementById('sidebar-backdrop');
  if (!btn || !sidebar || !backdrop) return;

  function openSidebar() {
    sidebar.classList.add('open');
    backdrop.classList.add('visible');
    btn.setAttribute('aria-expanded', 'true');
    btn.setAttribute('aria-label', 'Close trades & chat');
  }

  function closeSidebar() {
    sidebar.classList.remove('open');
    backdrop.classList.remove('visible');
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-label', 'Open trades & chat');
  }

  btn.addEventListener('click', () => {
    sidebar.classList.contains('open') ? closeSidebar() : openSidebar();
  });

  backdrop.addEventListener('click', closeSidebar);

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && sidebar.classList.contains('open')) closeSidebar();
  });
})();
