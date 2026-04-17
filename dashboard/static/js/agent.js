// AI Agent tab — populates the /panel-agent section.
// Depends on dashboard.js helpers (fetchJSON, esc, pnlSign, shortTs, pnlClass).

(function () {
  const REFRESH_MS = 15000;
  let equityChart = null;

  // ── Live chart (TV embed + Lightweight Charts with entry/SL/TP lines) ─────
  // Agent universe split by TradingView symbol namespace. Crypto routed to
  // BINANCE USDT (what ccxt fetches), equities to NASDAQ/NYSE, indices via
  // broker mapping, metals via TVC.
  const AGENT_TV_SYMBOL_MAP = {
    // FX majors
    'EURUSD': 'FX:EURUSD', 'GBPUSD': 'FX:GBPUSD', 'USDJPY': 'FX:USDJPY',
    'AUDUSD': 'FX:AUDUSD', 'NZDUSD': 'FX:NZDUSD', 'USDCAD': 'FX:USDCAD',
    'USDCHF': 'FX:USDCHF', 'EURGBP': 'FX:EURGBP', 'EURJPY': 'FX:EURJPY',
    'GBPJPY': 'FX:GBPJPY',
    // Metals
    'XAUUSD': 'TVC:GOLD', 'XAGUSD': 'TVC:SILVER',
    // Indices
    'US30':  'PEPPERSTONE:US30',
    'US500': 'PEPPERSTONE:US500',
    'NAS100':'PEPPERSTONE:NAS100',
    // Crypto (map to Binance USDT perpetuals — matches our ccxt source)
    'BTCUSD': 'BINANCE:BTCUSDT', 'ETHUSD': 'BINANCE:ETHUSDT',
    'SOLUSD': 'BINANCE:SOLUSDT', 'BNBUSD': 'BINANCE:BNBUSDT',
    'XRPUSD': 'BINANCE:XRPUSDT', 'DOGEUSD':'BINANCE:DOGEUSDT',
    'AVAXUSD':'BINANCE:AVAXUSDT','ADAUSD': 'BINANCE:ADAUSDT',
    // Equities
    'SPY':  'AMEX:SPY',   'QQQ':  'NASDAQ:QQQ',
    'AAPL': 'NASDAQ:AAPL','MSFT': 'NASDAQ:MSFT',
    'GOOGL':'NASDAQ:GOOGL','AMZN':'NASDAQ:AMZN',
    'NVDA': 'NASDAQ:NVDA','TSLA': 'NASDAQ:TSLA',
    'META': 'NASDAQ:META',
  };

  const agentLw = { chart: null, series: null, priceLines: [], resizeObs: null };
  let agentCurrentSymbol = null;

  // Full agent universe — mirrors AGENT_UNIVERSE in ForexTrader/agents/trading_agent.py.
  // Grouped by asset class for the dropdown.
  const AGENT_UNIVERSE = {
    forex:    ['EURUSD','GBPUSD','USDJPY','AUDUSD','NZDUSD','USDCAD','USDCHF','EURGBP','EURJPY','GBPJPY'],
    metals:   ['XAUUSD','XAGUSD'],
    indices:  ['NAS100','US500','US30'],
    crypto:   ['BTCUSD','ETHUSD','SOLUSD','BNBUSD','XRPUSD','ADAUSD'],
    equities: ['SPY','QQQ','AAPL','MSFT','GOOGL','AMZN','NVDA','TSLA','META'],
  };

  function agentClearPriceLines() {
    if (!agentLw.series) return;
    agentLw.priceLines.forEach(pl => {
      try { agentLw.series.removePriceLine(pl); } catch (_) {}
    });
    agentLw.priceLines = [];
  }

  function ensureAgentLwChart(container) {
    const LW = window.LightweightCharts;
    if (!LW || !container) return false;
    if (agentLw.chart) return true;
    // Defer creation until the panel is visible — creating a chart inside a
    // display:none container makes it stuck at 0 size with no redraw.
    const cw = container.clientWidth || 0;
    if (cw === 0) return false;
    const w = Math.max(cw, 200);
    const bgCard = tokenColor('bg-card', '#111111');
    const textMuted = tokenColor('text-muted', '#8a8a8a');
    const borderLight = tokenColor('border-light', '#2a2a2a');
    const green = tokenColor('green', '#22c55e');
    const red = tokenColor('red', '#ef4444');
    const chart = LW.createChart(container, {
      autoSize: true,
      width: w, height: 300,
      layout: { background: { type: 'solid', color: bgCard }, textColor: textMuted },
      grid: {
        vertLines: { color: 'rgba(42, 42, 42, 0.5)' },
        horzLines: { color: 'rgba(42, 42, 42, 0.5)' },
      },
      timeScale: { timeVisible: true, secondsVisible: false, borderColor: borderLight },
      rightPriceScale: { borderColor: borderLight },
    });
    const opts = {
      upColor: green, downColor: red, borderVisible: false,
      wickUpColor: green, wickDownColor: red,
    };
    let series = null;
    if (typeof chart.addCandlestickSeries === 'function') {
      series = chart.addCandlestickSeries(opts);
    } else if (typeof chart.addSeries === 'function' && LW.CandlestickSeries) {
      series = chart.addSeries(LW.CandlestickSeries, opts);
    }
    if (!series) { chart.remove(); return false; }
    agentLw.chart = chart;
    agentLw.series = series;
    agentLw.resizeObs = new ResizeObserver(() => {
      if (!agentLw.chart || !container) return;
      const cw = container.clientWidth;
      if (cw > 0) agentLw.chart.applyOptions({ width: cw });
    });
    agentLw.resizeObs.observe(container);
    return true;
  }

  let agentTvLoadedSymbol = null;
  function loadAgentTvChart(symbol) {
    if (!symbol) return;
    const wrap = document.getElementById('agent-tv-chart-wrap');
    if (!wrap) return;
    // Defer if the panel is hidden — TradingView embed fails silently into a
    // 0-sized container and then won't recover when the tab becomes visible.
    if (!wrap.clientWidth) return;
    if (agentTvLoadedSymbol === symbol) return;  // already loaded for this symbol
    agentTvLoadedSymbol = symbol;
    const tvSym = AGENT_TV_SYMBOL_MAP[symbol] || `FX:${symbol}`;
    wrap.innerHTML = '';
    const container = document.createElement('div');
    container.id = 'agent-tv-widget-container';
    container.style.height = '100%';
    wrap.appendChild(container);
    const script = document.createElement('script');
    script.src = 'https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js';
    script.async = true;
    script.textContent = JSON.stringify({
      autosize: true, symbol: tvSym, interval: '60',
      timezone: 'Etc/UTC', theme: 'dark', style: '1', locale: 'en',
      backgroundColor: tokenColor('bg-card', '#111111'),
      gridColor: 'rgba(42, 42, 42, 0.55)',
      hide_top_toolbar: false, hide_legend: false, allow_symbol_change: true,
      save_image: false, calendar: false, hide_volume: false,
      support_host: 'https://www.tradingview.com',
      studies: ['STD;EMA'],
    });
    container.appendChild(script);
  }

  async function refreshAgentLevelsChart(symbol, positions) {
    const container = document.getElementById('agent-lw-chart');
    const statusEl = document.getElementById('agent-lw-status');
    if (!container) return;
    if (!window.LightweightCharts) {
      if (statusEl) statusEl.textContent = 'Chart library failed to load';
      return;
    }
    if (!ensureAgentLwChart(container)) {
      if (statusEl) statusEl.textContent = (container.clientWidth || 0) === 0
        ? 'Waiting for tab to become visible…'
        : 'Chart failed to init';
      return;
    }
    if (statusEl) statusEl.textContent = 'Loading…';
    const bars = await fetchJSON(`/api/agent/chart_bars?symbol=${encodeURIComponent(symbol)}&tf=H1&limit=300`);
    agentClearPriceLines();
    if (!bars || !bars.bars || bars.bars.length === 0) {
      agentLw.series.setData([]);
      if (statusEl) statusEl.textContent = bars?.error === 'no_parquet_cache'
        ? 'No parquet cache yet for this symbol'
        : 'No bars available';
      return;
    }
    const candles = bars.bars
      .map(b => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close }))
      .sort((a, b) => a.time - b.time);
    try {
      agentLw.series.setData(candles);
    } catch (e) {
      if (statusEl) statusEl.textContent = 'Bad candle data: ' + (e?.message || '');
      return;
    }
    agentLw.chart.timeScale().fitContent();

    const LW = window.LightweightCharts;
    const LS = LW.LineStyle || {};
    const dashed = LS.Dashed != null ? LS.Dashed : 2;
    const solid  = LS.Solid  != null ? LS.Solid  : 0;
    const matches = (positions || []).filter(p => (p.symbol || '').toUpperCase() === symbol);
    const entryColor = tokenColor('yellow', '#eab308');
    const slColor = tokenColor('red', '#ef4444');
    const tpColor = tokenColor('green', '#22c55e');
    matches.forEach(p => {
      const id = p.id != null ? `#${p.id}` : '';
      const e = Number(p.entry_price); const sl = Number(p.stop_loss); const tp = Number(p.take_profit);
      if (Number.isFinite(e)) agentLw.priceLines.push(agentLw.series.createPriceLine({
        price: e, color: entryColor, lineWidth: 2, lineStyle: solid,
        axisLabelVisible: true, title: `Entry ${id}`,
      }));
      if (Number.isFinite(sl)) agentLw.priceLines.push(agentLw.series.createPriceLine({
        price: sl, color: slColor, lineWidth: 2, lineStyle: dashed,
        axisLabelVisible: true, title: `SL ${id}`,
      }));
      if (Number.isFinite(tp)) agentLw.priceLines.push(agentLw.series.createPriceLine({
        price: tp, color: tpColor, lineWidth: 2, lineStyle: dashed,
        axisLabelVisible: true, title: `TP ${id}`,
      }));
    });
    if (statusEl) {
      const upd = bars.updated_utc ? ` · ${String(bars.updated_utc).slice(0,19).replace('T',' ')}Z` : '';
      statusEl.textContent = `${candles.length} bars · ${matches.length} open${upd} · ${bars.source || ''}`;
    }
  }

  function buildAgentSymbolSelect(positions) {
    const el = document.getElementById('agent-symbol-tabs');
    if (!el) return;
    const posSyms = new Set((positions || []).map(p => (p.symbol || '').toUpperCase()).filter(Boolean));

    // Default selection: first symbol with an open position, else NAS100.
    if (!agentCurrentSymbol) {
      const firstOpen = [...posSyms].sort()[0];
      agentCurrentSymbol = firstOpen || 'NAS100';
    }

    const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
    const groups = Object.entries(AGENT_UNIVERSE).map(([cls, syms]) => {
      const opts = syms.map(s => {
        const dot = posSyms.has(s) ? '● ' : '';
        const sel = s === agentCurrentSymbol ? ' selected' : '';
        return `<option value="${s}"${sel}>${dot}${s}</option>`;
      }).join('');
      return `<optgroup label="${cap(cls)}">${opts}</optgroup>`;
    }).join('');

    const onThisChart = posSyms.has(agentCurrentSymbol)
      ? (positions || []).filter(p => (p.symbol || '').toUpperCase() === agentCurrentSymbol).length
      : 0;
    const badgeHtml = onThisChart
      ? `<span class="card-badge badge-green">${onThisChart} open on chart</span>`
      : '';

    // Reuse existing DOM to preserve focus on the select during re-render.
    let sel = document.getElementById('agent-symbol-select');
    let badgeEl = document.getElementById('agent-symbol-badge');
    if (!sel) {
      el.innerHTML = `
        <div class="symbol-picker-wrap">
          <label for="agent-symbol-select" class="visually-hidden">Chart symbol</label>
          <select id="agent-symbol-select" class="agent-symbol-select">${groups}</select>
          <span id="agent-symbol-badge">${badgeHtml}</span>
        </div>`;
      sel = document.getElementById('agent-symbol-select');
      badgeEl = document.getElementById('agent-symbol-badge');
      sel.addEventListener('change', (e) => {
        agentCurrentSymbol = e.target.value;
        loadAgentTvChart(agentCurrentSymbol);
        refreshAgentLevelsChart(agentCurrentSymbol, positions);
        buildAgentSymbolSelect(positions);
      });
    } else {
      sel.innerHTML = groups;
      sel.value = agentCurrentSymbol;
      if (badgeEl) badgeEl.innerHTML = badgeHtml;
    }
  }

  // ── Design-token color helpers ──────────────────────────────────────
  // Canvas, Lightweight Charts, and TV embed options don't cascade CSS vars,
  // so we resolve token values once at read time and pass literal hex. A
  // future theme switch just needs to update the :root tokens.
  function tokenColor(name, fallback) {
    const v = getComputedStyle(document.documentElement)
      .getPropertyValue(`--${name}`).trim();
    return v || fallback || '#888';
  }
  function assetClassColor(cls) {
    const fallback = { forex: '#60a5fa', metals: '#f59e0b', indices: '#a78bfa',
                       crypto: '#22d3ee', equities: '#22c55e' }[cls] || '#888';
    return tokenColor(`class-${cls}`, fallback);
  }

  function renderAgentRiskDonut(classes) {
    const el = document.getElementById('agent-risk-donut');
    if (!el) return;
    if (!classes || !classes.length) {
      el.innerHTML = '<div class="text-muted" style="font-size:12px;">No open positions — no risk allocated</div>';
      return;
    }
    const total = classes.reduce((a, b) => a + (b.risk_pct || 0), 0);
    if (total <= 0) {
      el.innerHTML = '<div class="text-muted" style="font-size:12px;">All positions report 0 risk</div>';
      return;
    }
    const size = 220, cx = size / 2, cy = size / 2, r = 80, rInner = 50;
    let angle = -Math.PI / 2;  // start at 12 o'clock
    const arcs = [];
    for (const c of classes) {
      const frac = (c.risk_pct || 0) / total;
      if (frac <= 0) continue;
      const a0 = angle, a1 = angle + frac * Math.PI * 2;
      angle = a1;
      const x0 = cx + r * Math.cos(a0), y0 = cy + r * Math.sin(a0);
      const x1 = cx + r * Math.cos(a1), y1 = cy + r * Math.sin(a1);
      const xi1 = cx + rInner * Math.cos(a1), yi1 = cy + rInner * Math.sin(a1);
      const xi0 = cx + rInner * Math.cos(a0), yi0 = cy + rInner * Math.sin(a0);
      const large = (a1 - a0) > Math.PI ? 1 : 0;
      const d = `M ${x0} ${y0} A ${r} ${r} 0 ${large} 1 ${x1} ${y1} L ${xi1} ${yi1} A ${rInner} ${rInner} 0 ${large} 0 ${xi0} ${yi0} Z`;
      const col = assetClassColor(c.asset_class);
      arcs.push(`<path d="${d}" fill="${col}" style="stroke: var(--bg-card);" stroke-width="1"><title>${c.asset_class}: ${c.risk_pct.toFixed(2)}% (${c.positions} pos)</title></path>`);
    }
    const pctTxt = total.toFixed(2) + '%';
    el.innerHTML = `<svg viewBox="0 0 ${size} ${size}" width="${size}" height="${size}" style="max-width:100%;height:auto;" role="img" aria-label="Risk allocation ${pctTxt} total">
      ${arcs.join('')}
      <text x="${cx}" y="${cy - 4}" text-anchor="middle" style="fill: var(--text-primary);" font-family="Inter,sans-serif" font-weight="700" font-size="20">${pctTxt}</text>
      <text x="${cx}" y="${cy + 16}" text-anchor="middle" style="fill: var(--text-muted);" font-family="Inter,sans-serif" font-size="11">total risk</text>
    </svg>`;
  }

  function renderAgentRiskTable(data) {
    const el = document.getElementById('agent-risk-table');
    if (!el) return;
    const classes = data.by_asset_class || [];
    if (!classes.length) {
      el.innerHTML = '<div class="text-muted" style="padding:16px 4px;font-size:12px;">No open positions</div>';
      return;
    }
    let html = '<table><thead><tr><th>Asset Class</th><th class="text-right">Positions</th><th class="text-right">Risk %</th><th class="text-right">Share</th><th>Symbols</th></tr></thead><tbody>';
    for (const c of classes) {
      const col = assetClassColor(c.asset_class);
      const syms = (c.symbols || []).join(', ');
      html += `<tr>
        <td><span style="display:inline-block;width:8px;height:8px;background:${col};border-radius:2px;margin-right:6px;"></span>${esc(c.asset_class)}</td>
        <td class="text-right">${c.positions}</td>
        <td class="text-right">${(c.risk_pct || 0).toFixed(2)}%</td>
        <td class="text-right">${((c.share_of_total || 0) * 100).toFixed(1)}%</td>
        <td style="font-size:11px;">${esc(syms)}</td>
      </tr>`;
    }
    html += '</tbody></table>';
    el.innerHTML = html;
  }

  // ── Sentiment card (shares /api/sentiment with the Sentiment tab, cached) ─
  async function refreshAgentSentiment() {
    const d = await fetchJSON('/api/sentiment');
    if (!d) return;
    const ageEl = document.getElementById('agent-sent-age');
    if (ageEl) {
      const age = d._cache_age_s ?? null;
      ageEl.textContent = age == null ? 'live' : `updated ${age}s ago`;
      ageEl.className = 'card-badge ' + ((age != null && age < 60) ? 'badge-green' : 'badge-blue');
    }

    const fg = document.getElementById('agent-fear-greed');
    if (fg) {
      const cur = d.fear_greed?.current;
      if (!cur) {
        fg.innerHTML = '<div class="text-muted" style="font-size:12px;">Fear & Greed unavailable</div>';
      } else {
        const v = Number(cur.value || 0);
        const label = cur.value_classification || '';
        const color = v >= 60 ? tokenColor('green', '#22c55e')
                    : v >= 40 ? tokenColor('yellow', '#eab308')
                    : v >= 25 ? tokenColor('orange', '#f97316')
                              : tokenColor('red', '#ef4444');
        fg.innerHTML = `
          <div style="display:flex;align-items:center;gap:16px;">
            <div style="font-size:44px;font-weight:700;color:${color};line-height:1;">${v}</div>
            <div>
              <div style="font-size:14px;font-weight:600;">${esc(label)}</div>
              <div class="text-muted" style="font-size:11px;">Crypto Fear &amp; Greed Index</div>
            </div>
          </div>`;
      }
    }

    const biasesEl = document.getElementById('agent-llm-biases');
    if (biasesEl) {
      const biases = d.llm_analysis?.asset_biases || [];
      if (!biases.length) {
        biasesEl.innerHTML = '<div class="text-muted" style="font-size:11px;grid-column:1/-1;">No LLM biases logged yet</div>';
      } else {
        biasesEl.innerHTML = biases.slice(0, 8).map(b => {
          const bias = String(b.bias || '').toLowerCase();
          const cls = bias.includes('bull') ? 'badge-green' : bias.includes('bear') ? 'badge-red' : 'badge-blue';
          return `<div class="bias-card">
            <div class="bias-symbol">${esc(b.symbol)}</div>
            <div><span class="card-badge ${cls}">${esc(b.bias)}</span></div>
            <div class="text-muted" style="font-size:11px;">${esc(String(b.reasoning || '').slice(0,120))}</div>
          </div>`;
        }).join('');
      }
    }

    const hdEl = document.getElementById('agent-headlines');
    if (hdEl) {
      const hs = d.headlines || [];
      if (!hs.length) {
        hdEl.innerHTML = '<li class="text-muted" style="padding:12px;font-size:12px;">No headlines</li>';
      } else {
        hdEl.innerHTML = hs.slice(0, 25).map(h => `
          <li>
            <div class="headline-title">${esc(h.title)}</div>
            <div class="headline-meta"><span>${esc(h.source)}</span> · <span>${esc(h.pubDate || '')}</span></div>
          </li>`).join('');
      }
    }
  }

  async function refreshAgentRisk() {
    const d = await fetchJSON('/api/agent/risk_allocation');
    if (!d) return;
    const badge = document.getElementById('agent-risk-total');
    if (badge) {
      const n = d.open_positions || 0;
      const t = (d.total_risk_pct || 0).toFixed(2);
      badge.textContent = n ? `${t}% · ${n} pos` : 'no risk';
      badge.className = 'card-badge ' + (n ? 'badge-blue' : '');
    }
    renderAgentRiskDonut(d.by_asset_class || []);
    renderAgentRiskTable(d);
  }

  async function refreshAgentCharts() {
    const d = await fetchJSON('/api/agent/positions?status=open&limit=100');
    const positions = (d && d.positions) || [];
    buildAgentSymbolSelect(positions);
    // loadAgentTvChart dedupes internally on `agentTvLoadedSymbol` — and bails
    // when the panel is hidden — so calling it every refresh is safe and picks
    // up the panel becoming visible.
    loadAgentTvChart(agentCurrentSymbol);
    await refreshAgentLevelsChart(agentCurrentSymbol, positions);
  }

  function fmtNum(v, dec = 2) {
    if (v == null || Number.isNaN(Number(v))) return '--';
    return Number(v).toFixed(dec);
  }

  // The API field carries EUR; legacy key `pnl_usd` persists for one release
  // while callers migrate. Prefer `pnl_eur` when present.
  function pnlCurrency(r) {
    return r.pnl_eur != null ? r.pnl_eur : r.pnl_usd;
  }

  function badgeClass(v) {
    if (v >= 1.0) return 'badge-green';
    if (v >= 0.7) return 'badge-yellow';
    return 'badge-red';
  }

  async function refreshAgentStatus() {
    const s = await fetchJSON('/api/agent/status');
    if (!s) return;
    const dot = document.querySelector('#status-agent .status-dot');
    if (dot) dot.className = `status-dot ${s.alive ? 'on' : 'off'}`;

    const set = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.textContent = v;
    };
    const hbBadge = document.getElementById('agent-heartbeat-badge');
    if (hbBadge) {
      if (s.alive && s.stale_seconds != null) {
        hbBadge.textContent = `alive · ${s.stale_seconds}s ago`;
        hbBadge.className = 'card-badge badge-green';
      } else {
        hbBadge.textContent = 'offline';
        hbBadge.className = 'card-badge badge-red';
      }
    }
    set('agent-loop', s.alive ? 'alive' : 'offline');
    set('agent-open', s.open_positions ?? 0);
    set('agent-closed', s.closed_trades ?? 0);
    set('agent-breaker', s.breaker || 'unknown');
  }

  async function refreshAgentPerf() {
    const p = await fetchJSON('/api/agent/performance');
    const el = document.getElementById('agent-perf-row');
    if (!el || !p) return;
    const promo = p.promotion_metric || 0;
    const pfCls = badgeClass(p.pf || 0);
    el.innerHTML = `
      <div class="stat-card"><div class="stat-label">Closed trades</div><div class="stat-value">${p.total_trades || 0}</div></div>
      <div class="stat-card"><div class="stat-label">Hit rate</div><div class="stat-value">${((p.hit_rate || 0) * 100).toFixed(1)}%</div></div>
      <div class="stat-card"><div class="stat-label">Profit factor</div><div class="stat-value"><span class="card-badge ${pfCls}">${fmtNum(p.pf, 2)}</span></div></div>
      <div class="stat-card"><div class="stat-label">Promotion metric</div><div class="stat-value"><span class="card-badge ${badgeClass(promo)}">${fmtNum(promo, 2)}</span></div></div>
    `;

    const calEl = document.getElementById('agent-calibration');
    if (!calEl) return;
    if (!p.by_confidence || !p.by_confidence.length) {
      calEl.innerHTML = '<div class="text-muted" style="padding:16px 20px;font-size:12px;">No closed trades yet</div>';
      return;
    }
    let html = '<table><thead><tr><th>Confidence</th><th class="text-right">Trades</th><th class="text-right">Win rate</th><th class="text-right">Avg pips</th></tr></thead><tbody>';
    for (const b of p.by_confidence) {
      html += `<tr><td>${esc(b.confidence)}</td>
        <td class="text-right">${b.trades}</td>
        <td class="text-right">${(b.win_rate * 100).toFixed(1)}%</td>
        <td class="text-right ${pnlClass(b.avg_pips)}">${pnlSign(b.avg_pips, 1)}</td></tr>`;
    }
    html += '</tbody></table>';
    calEl.innerHTML = html;
  }

  async function refreshAgentAssetClass() {
    const d = await fetchJSON('/api/agent/by_asset_class');
    const el = document.getElementById('agent-asset-class');
    if (!el || !d) return;
    if (!d.rows || !d.rows.length) {
      el.innerHTML = '<div class="text-muted" style="padding:16px 20px;font-size:12px;">No trades yet</div>';
      return;
    }
    let html = '<table><thead><tr><th>Class</th><th class="text-right">Closed</th><th class="text-right">Open</th><th class="text-right">Win rate</th><th class="text-right">PF</th></tr></thead><tbody>';
    for (const r of d.rows) {
      html += `<tr><td>${esc(r.asset_class)}</td>
        <td class="text-right">${r.trades}</td>
        <td class="text-right">${r.open_positions}</td>
        <td class="text-right">${(r.hit_rate * 100).toFixed(1)}%</td>
        <td class="text-right"><span class="card-badge ${badgeClass(r.pf)}">${fmtNum(r.pf, 2)}</span></td></tr>`;
    }
    html += '</tbody></table>';
    el.innerHTML = html;
  }

  async function refreshAgentOpenPositions() {
    const d = await fetchJSON('/api/agent/positions?status=open&limit=50');
    const el = document.getElementById('agent-open-positions');
    if (!el || !d) return;
    const rows = d.positions || [];
    if (!rows.length) {
      el.innerHTML = '<div class="empty-teaching">No open positions<span class="hint">agent evaluates 30 symbols every 15 min · approved proposals land here</span></div>';
      return;
    }
    let html = '<table><caption class="visually-hidden">Open agent positions</caption><thead><tr><th scope="col">ID</th><th scope="col">Symbol</th><th scope="col">Dir</th><th scope="col">Class</th><th scope="col" class="text-right">Entry</th><th scope="col" class="text-right">Mark</th><th scope="col" class="text-right">SL</th><th scope="col" class="text-right">TP</th><th scope="col" class="text-right">P&L pips</th><th scope="col" class="text-right">P&L €</th><th scope="col">Conf</th><th scope="col">Thesis</th></tr></thead><tbody>';
    for (const r of rows) {
      const dirCls = r.direction === 'long' ? 'text-green' : 'text-red';
      html += `<tr><td>${r.id}</td>
        <td><strong>${esc(r.symbol)}</strong></td>
        <td class="${dirCls}">${esc(r.direction)}</td>
        <td><span class="card-badge">${esc(r.market_asset_class || '')}</span></td>
        <td class="text-right">${fmtNum(r.entry_price, 5)}</td>
        <td class="text-right">${r.current_price != null ? fmtNum(r.current_price, 5) : '<span class="text-muted">—</span>'}</td>
        <td class="text-right">${fmtNum(r.stop_loss, 5)}</td>
        <td class="text-right">${fmtNum(r.take_profit, 5)}</td>
        <td class="text-right ${pnlClass(r.pnl_pips)}">${r.pnl_pips != null ? pnlSign(r.pnl_pips, 1) : '<span class="text-muted">—</span>'}</td>
        <td class="text-right ${pnlClass(pnlCurrency(r))}">${pnlCurrency(r) != null ? pnlSign(pnlCurrency(r), 2) : '<span class="text-muted">—</span>'}</td>
        <td>${esc(r.confidence)}</td>
        <td style="max-width:320px;font-size:11px;">${esc((r.thesis || '').slice(0, 180))}</td></tr>`;
    }
    html += '</tbody></table>';
    el.innerHTML = html;
  }

  async function refreshAgentActivity() {
    const d = await fetchJSON('/api/agent/activity?limit=40');
    const el = document.getElementById('agent-activity');
    if (!el || !d) return;
    const evs = d.events || [];
    if (!evs.length) {
      el.innerHTML = '<div class="text-muted" style="padding:16px 20px;font-size:12px;">No agent activity yet</div>';
      return;
    }
    const kindColor = k => {
      if (k.startsWith('APPROVED')) return 'badge-green';
      if (k.startsWith('EXIT') || k.startsWith('ACTION:CLOSE')) return 'badge-yellow';
      if (k.startsWith('REJECTED')) return 'badge-red';
      if (k.startsWith('ACTION')) return 'badge-blue';
      return 'badge-blue';
    };
    let html = '';
    for (const ev of evs) {
      html += `<div class="decision-row" style="padding:8px 16px;border-bottom:1px solid #1a1a1a;font-size:12px;">
        <span class="text-muted" style="font-family:'JetBrains Mono',monospace;font-size:10px;">${esc(shortTs(ev.ts))}</span>
        <span class="card-badge ${kindColor(ev.kind)}" style="margin-left:8px;">${esc(ev.kind)}</span>
        ${ev.symbol ? `<strong style="margin-left:8px;">${esc(ev.symbol)}</strong>` : ''}
        ${ev.direction ? ` <span class="text-muted">${esc(ev.direction)}</span>` : ''}
        <div class="text-muted" style="margin-top:4px;font-size:11px;">${esc(ev.detail || '')}</div>
      </div>`;
    }
    el.innerHTML = html;
  }

  async function refreshAgentClosedTrades() {
    const d = await fetchJSON('/api/agent/positions?status=closed&limit=30');
    const el = document.getElementById('agent-closed-trades');
    if (!el || !d) return;
    const rows = d.positions || [];
    if (!rows.length) {
      el.innerHTML = '<div class="empty-teaching">No closed trades yet<span class="hint">rows appear when positions hit TP, SL, or the agent exits</span></div>';
      return;
    }
    let html = '<table><caption class="visually-hidden">Recently closed agent trades</caption><thead><tr><th scope="col">Symbol</th><th scope="col">Dir</th><th scope="col" class="text-right">Entry</th><th scope="col" class="text-right">Exit</th><th scope="col" class="text-right">P&L pips</th><th scope="col" class="text-right">P&L €</th><th scope="col">Reason</th><th scope="col">Conf</th></tr></thead><tbody>';
    for (const r of rows) {
      const dirCls = r.direction === 'long' ? 'text-green' : 'text-red';
      html += `<tr><td><strong>${esc(r.symbol)}</strong></td>
        <td class="${dirCls}">${esc(r.direction)}</td>
        <td class="text-right">${fmtNum(r.entry_price, 5)}</td>
        <td class="text-right">${fmtNum(r.exit_price, 5)}</td>
        <td class="text-right ${pnlClass(r.pnl_pips)}">${pnlSign(r.pnl_pips, 1)}</td>
        <td class="text-right ${pnlClass(pnlCurrency(r))}">${pnlSign(pnlCurrency(r), 2)}</td>
        <td>${esc(r.close_reason || '')}</td>
        <td>${esc(r.confidence || '')}</td></tr>`;
    }
    html += '</tbody></table>';
    el.innerHTML = html;
  }

  async function refreshAgentCycles() {
    const d = await fetchJSON('/api/agent/cycles?limit=30');
    const el = document.getElementById('agent-cycles');
    if (!el || !d) return;
    const cycles = d.cycles || [];
    if (!cycles.length) {
      el.innerHTML = '<div class="text-muted" style="padding:16px 20px;font-size:12px;">No cycles logged yet</div>';
      return;
    }
    let html = '<table><thead><tr><th>Cycle</th><th class="text-right">Proposals</th><th class="text-right">Approved</th><th class="text-right">Rejected</th><th class="text-right">Resolved</th><th class="text-right">Actions</th><th>Note</th></tr></thead><tbody>';
    for (const c of cycles) {
      html += `<tr><td style="font-family:'JetBrains Mono',monospace;font-size:11px;">${esc(shortTs(c.timestamp_utc))}</td>
        <td class="text-right">${c.proposals}</td>
        <td class="text-right text-green">${c.approved}</td>
        <td class="text-right text-red">${c.rejected}</td>
        <td class="text-right">${c.resolved}</td>
        <td class="text-right">${c.actions}</td>
        <td style="font-size:11px;max-width:320px;">${esc(c.cycle_note || '')}</td></tr>`;
    }
    html += '</tbody></table>';
    el.innerHTML = html;
  }

  async function refreshAgentEquityCurve() {
    const d = await fetchJSON('/api/agent/equity_curve');
    const canvas = document.getElementById('agent-equity-chart');
    const empty = document.getElementById('agent-equity-empty');
    if (!canvas || !d) return;
    const pts = d.points || [];
    if (!pts.length) {
      if (empty) empty.style.display = 'flex';
      return;
    }
    if (empty) empty.style.display = 'none';

    const ctx = canvas.getContext('2d');
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    canvas.width = w * devicePixelRatio;
    canvas.height = h * devicePixelRatio;
    ctx.scale(devicePixelRatio, devicePixelRatio);
    ctx.clearRect(0, 0, w, h);

    const values = pts.map(p => p.cumulative_usd);
    const minV = Math.min(0, ...values);
    const maxV = Math.max(0, ...values);
    const range = (maxV - minV) || 1;
    const xs = (i) => (i / Math.max(pts.length - 1, 1)) * (w - 40) + 30;
    const ys = (v) => h - 20 - ((v - minV) / range) * (h - 40);

    ctx.strokeStyle = tokenColor('border', '#222');
    ctx.beginPath();
    ctx.moveTo(30, ys(0));
    ctx.lineTo(w - 10, ys(0));
    ctx.stroke();

    ctx.strokeStyle = tokenColor('accent', '#00e5a0');
    ctx.lineWidth = 2;
    ctx.beginPath();
    pts.forEach((p, i) => {
      const x = xs(i), y = ys(p.cumulative_usd);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.fillStyle = tokenColor('text-muted', '#8a8a8a');
    ctx.font = '11px Inter, sans-serif';
    ctx.fillText(`€${values[values.length - 1].toFixed(2)}`, w - 70, 18);
  }

  // ── MT5 broker snapshot (observe-only) ─────────────────────────────
  // Pulls live Vantage demo balance/equity/positions. The agent loop still
  // books to its paper ledger for this integration pass.
  async function refreshAgentBroker() {
    const d = await fetchJSON('/api/agent/broker_account');
    const badge = document.getElementById('agent-broker-badge');
    const meta = document.getElementById('agent-broker-meta');
    const bal = document.getElementById('agent-broker-balance');
    const eq  = document.getElementById('agent-broker-equity');
    const fm  = document.getElementById('agent-broker-free');
    const pc  = document.getElementById('agent-broker-positions');
    if (!d) {
      if (badge) { badge.textContent = 'OFFLINE'; badge.className = 'card-badge badge-red'; }
      if (meta)  meta.textContent = 'Dashboard could not reach broker endpoint.';
      return;
    }
    if (d.connected) {
      const a = d.account || {};
      const cur = a.currency || 'EUR';
      const fmt = (v) => (typeof v === 'number')
        ? v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
        : '--';
      if (badge) {
        badge.textContent = `CONNECTED · ${a.server || '?'}`;
        badge.className = 'card-badge badge-green';
      }
      if (bal) bal.textContent = `${fmt(a.balance)} ${cur}`;
      if (eq)  eq.textContent  = `${fmt(a.equity)} ${cur}`;
      if (fm)  fm.textContent  = `${fmt(a.margin_free)} ${cur}`;
      if (pc)  pc.textContent  = String(d.position_count || 0);
      if (meta) {
        const parts = [];
        if (a.login)      parts.push(`Login ${a.login}`);
        if (a.leverage)   parts.push(`Leverage 1:${a.leverage}`);
        if (a.company)    parts.push(esc(a.company));
        if (d.fetched_utc) parts.push(`${String(d.fetched_utc).slice(11,19)}Z${d.cached ? ' (cached)' : ''}`);
        meta.textContent = parts.join(' · ');
      }
    } else {
      if (badge) { badge.textContent = 'OFFLINE — paper fallback'; badge.className = 'card-badge badge-red'; }
      if (bal) bal.textContent = '--';
      if (eq)  eq.textContent  = '--';
      if (fm)  fm.textContent  = '--';
      if (pc)  pc.textContent  = '--';
      if (meta) meta.textContent = (d.error || 'MT5 unreachable') + ' · P&L sized off 100,000 EUR fallback';
    }
  }

  async function refreshAgent() {
    await Promise.all([
      refreshAgentStatus(),
      refreshAgentBroker(),
      refreshAgentPerf(),
      refreshAgentAssetClass(),
      refreshAgentOpenPositions(),
      refreshAgentActivity(),
      refreshAgentClosedTrades(),
      refreshAgentCycles(),
      refreshAgentEquityCurve(),
      refreshAgentCharts(),
      refreshAgentRisk(),
      refreshAgentSentiment(),
    ]);
  }

  // Expose refreshAgentStatus so the overview header dot stays live on all tabs.
  window.refreshAgent = refreshAgent;
  window.refreshAgentStatus = refreshAgentStatus;

  // Initial + interval
  refreshAgent();
  setInterval(refreshAgent, REFRESH_MS);
})();
