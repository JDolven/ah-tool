// Items: every item with a current AH price in one table, sortable on any column (GET /api/items/table).
// The sort and the filters live in the address (#/items?sort=volatility&dir=desc&...), so a view can be bookmarked
// or shared.
import { api } from '../api.js';
import {
  esc, money, num, pct, itemLink, discountBar, debounce, noData, errorState, skeletonRows, emptyState, isNum,
  confBadge, flagChip, searchText, diffClass, sourceTag
} from '../util.js';
import { DataTable } from '../table.js';
import { watchBtn } from '../ui.js';

const QUALITIES = [[0, 'Poor'], [1, 'Common'], [2, 'Uncommon'], [3, 'Rare'], [4, 'Epic'], [5, 'Legendary']];
const CONF_RANK = { high: 0, medium: 1, low: 2 };
const DEFAULTS = { sort: 'listed_value', dir: 'desc', q: '', cls: '', qual: '', min: '', conf: 'all', stale: false };

export async function render(ctx) {
  const { el, query } = ctx;
  const st = {
    sort: query.sort || DEFAULTS.sort,
    dir: query.dir === 'asc' ? 'asc' : 'desc',
    q: query.q || '',
    cls: query.cls || '',
    qual: /^[0-5]$/.test(query.qual || '') ? query.qual : '',
    min: isNum(Number(query.min)) && Number(query.min) > 0 ? query.min : '',
    conf: ['medium', 'high'].includes(query.conf) ? query.conf : 'all',
    stale: query.stale === '1',
  };

  el.innerHTML = `
    <header class="page-head">
      <div>
        <h1>Items</h1>
        <p class="lead">Every item with a current price. Click a column heading to sort by it – click again to reverse.
        <strong>Market price</strong> is the median daily lowest price of the 14 days before the latest scan.</p>
      </div>
    </header>
    <section class="card filters">
      <div class="filter-row">
        <label class="field field-grow">
          <span class="field-label">Filter</span>
          <input type="search" id="it-q" placeholder="Name or ID…" value="${esc(st.q)}">
        </label>
        <label class="field">
          <span class="field-label">Category</span>
          <select id="it-cls" class="select-in"><option value="">All</option></select>
        </label>
        <label class="field">
          <span class="field-label">Quality</span>
          <select id="it-qual" class="select-in"><option value="">Any</option>${QUALITIES.map(([v, l]) => `<option value="${v}" ${st.qual === String(v) ? 'selected' : ''}>${l} or better</option>`).join('')}</select>
        </label>
        <label class="field">
          <span class="field-label">Min. market price (gold)</span>
          <input type="number" id="it-min" min="0" step="1" value="${esc(st.min)}" inputmode="decimal" placeholder="0">
        </label>
        <label class="field">
          <span class="field-label">Price confidence</span>
          <select id="it-conf" class="select-in">
            <option value="all" ${st.conf === 'all' ? 'selected' : ''}>All</option>
            <option value="medium" ${st.conf === 'medium' ? 'selected' : ''}>Hide low</option>
            <option value="high" ${st.conf === 'high' ? 'selected' : ''}>High only</option>
          </select>
        </label>
        <label class="toggle" title="Also show items not seen in the latest scans (their price may be out of date)"><input type="checkbox" id="it-stale" ${st.stale ? 'checked' : ''}><span class="toggle-ui"></span> Include unlisted</label>
      </div>
    </section>
    <div class="result-bar" id="it-summary"></div>
    <section class="card card-flush" id="it-table">${skeletonRows(12, 8)}</section>`;

  let watched = new Map();
  let data = [];
  const writeHash = () => {
    const q = new URLSearchParams();
    for (const k of Object.keys(DEFAULTS)) {
      const v = k === 'stale' ? (st.stale ? '1' : '') : String(st[k] ?? '');
      const d = k === 'stale' ? '' : String(DEFAULTS[k]);
      if (v && v !== d) q.set(k, v);
    }
    const s = q.toString();
    const h = `#/items${s ? `?${s}` : ''}`;
    if (location.hash !== h) history.replaceState(null, '', h);
  };

  const table = new DataTable(el.querySelector('#it-table'), columns(() => watched), {
    sortKey: st.sort,
    sortDir: st.dir,
    limit: 200,
    rowKey: (r) => r.item_id,
    rowClass: (r) => (r.confidence === 'low' ? 'row-lowconf' : '') + (r.stale ? ' row-stale' : ''),
    empty: emptyState('No items match the filters', 'Clear the filter text or pick another category.'),
    onRender: () => {
      if (table && (table.sortKey !== st.sort || table.sortDir !== st.dir)) {
        st.sort = table.sortKey;
        st.dir = table.sortDir;
        writeHash();
      }
    },
  });

  const onWatch = (e) => {
    if (!ctx.alive()) return window.removeEventListener('ahtool:watch', onWatch);
    const { item_id, watch } = e.detail || {};
    if (watch) watched.set(String(item_id), watch);
    else watched.delete(String(item_id));
  };
  window.addEventListener('ahtool:watch', onWatch);

  const apply = () => {
    const t = searchText(st.q).toLowerCase();
    const minC = (Number(st.min) || 0) * 10000;
    const qual = st.qual === '' ? null : Number(st.qual);
    const maxRank = st.conf === 'high' ? 0 : st.conf === 'medium' ? 1 : 2;
    const rows = data.filter((d) => {
      if (st.cls !== '' && String(d.class_id ?? '') !== st.cls) return false;
      if (qual !== null && (d.quality ?? 1) < qual) return false;
      const ref = isNum(d.baseline) ? d.baseline : d.price;
      if (minC && !(isNum(ref) && ref >= minC)) return false;
      if ((CONF_RANK[d.confidence] ?? 2) > maxRank) return false;
      if (t && !(String(d.name || '').toLowerCase().includes(t) || String(d.item_id) === t)) return false;
      return true;
    });
    table.setRows(rows);
    const value = rows.reduce((s, d) => s + (isNum(d.listed_value) ? d.listed_value : 0), 0);
    el.querySelector('#it-summary').innerHTML = `<span><strong>${num(rows.length)}</strong> of ${num(data.length)} items</span>
      <span class="muted" title="Current price × quantity listed, summed over the items shown">Listed value: ${money(value)}</span>
      ${rows.length > 200 ? '<span class="muted">The first 200 are shown – sort or filter, or show all below.</span>' : ''}`;
    writeHash();
  };

  const fillClasses = () => {
    const seen = new Map();
    for (const d of data) if (d.class_id !== null && d.class_id !== undefined) seen.set(String(d.class_id), d.class_name || `Class ${d.class_id}`);
    const sel = el.querySelector('#it-cls');
    sel.innerHTML = '<option value="">All</option>' + [...seen].sort((a, b) => a[1].localeCompare(b[1], 'en-GB'))
      .map(([v, l]) => `<option value="${esc(v)}" ${st.cls === v ? 'selected' : ''}>${esc(l)}</option>`).join('');
  };

  const load = async () => {
    try {
      const [res, wl] = await Promise.all([api.itemTable(!st.stale), api.watchlist().catch(() => [])]);
      if (!ctx.alive()) return;
      watched = new Map((Array.isArray(wl) ? wl : []).map((w) => [String(w.item_id), w]));
      data = (res && Array.isArray(res.items)) ? res.items : [];
      if (!data.length) {
        el.querySelector('#it-table').innerHTML = noData();
        el.querySelector('#it-summary').innerHTML = '';
        return;
      }
      fillClasses();
      apply();
    } catch (err) {
      if (ctx.alive()) el.querySelector('#it-table').innerHTML = errorState(err);
    }
  };

  el.querySelector('#it-q').addEventListener('input', debounce((e) => { st.q = e.target.value; apply(); }, 150));
  el.querySelector('#it-min').addEventListener('input', debounce((e) => { st.min = e.target.value; apply(); }, 200));
  el.querySelector('#it-cls').addEventListener('change', (e) => { st.cls = e.target.value; apply(); });
  el.querySelector('#it-qual').addEventListener('change', (e) => { st.qual = e.target.value; apply(); });
  el.querySelector('#it-conf').addEventListener('change', (e) => { st.conf = e.target.value; apply(); });
  el.querySelector('#it-stale').addEventListener('change', (e) => {
    st.stale = e.target.checked;
    el.querySelector('#it-table').innerHTML = skeletonRows(12, 8);
    writeHash();
    load();
  });

  await load();
}

const dash = '<span class="muted">–</span>';
const signedPct = (v) => (isNum(v) ? `<span class="${diffClass(v)}">${pct(v, 1, true)}</span>` : dash);

function columns(getWatched) {
  return [
    {
      key: 'name',
      label: 'Item',
      defaultDir: 'asc',
      sort: (r) => (r.name || `Item #${r.item_id}`).toLowerCase(),
      render: (r) => `${itemLink(r.item_id, r.name, r.quality)}${confBadge(r.confidence)}${r.price_flag ? ' ' + flagChip(r.price_flag) : ''}${
        r.stale ? ` <span class="tag-mini" title="Not seen in the latest scans – last seen ${esc(r.last_date || '?')}">unlisted</span>` : ''}`,
    },
    { key: 'class_name', label: 'Category', defaultDir: 'asc', hideMd: true, render: (r) => (r.class_name ? esc(r.class_name) : dash) },
    { key: 'price', label: 'Price now', align: 'right', cls: 'nowrap', title: 'Lowest buyout per unit now', render: (r) => `${money(r.price)}${sourceTag(r.source)}` },
    { key: 'baseline', label: 'Market price', align: 'right', title: 'Median daily lowest price of the 14 days before the latest scan', render: (r) => money(r.baseline) },
    { key: 'discount', label: 'Discount now', title: 'How far the price now is below market price (negative: above it)', render: (r) => discountBar(r.discount) },
    { key: 'change7', label: 'Change 7d', align: 'right', title: 'Mean daily price of the last 7 days against the 7 days before', render: (r) => signedPct(r.change7) },
    { key: 'volatility', label: 'Volatility', align: 'right', title: 'How much the daily price swings: standard deviation / mean over the last 30 days. Under 10 % is steady, over 50 % jumpy', render: (r) => (isNum(r.volatility) ? `<span class="${r.volatility >= 0.5 ? 'down' : ''}">${pct(r.volatility, 0)}</span>` : dash) },
    { key: 'min30', label: 'Low 30d', align: 'right', hideMd: true, title: 'Lowest daily price of the last 30 days (outliers removed)', render: (r) => money(r.min30) },
    { key: 'max30', label: 'High 30d', align: 'right', hideMd: true, title: 'Highest daily price of the last 30 days (outliers removed)', render: (r) => money(r.max30) },
    { key: 'available', label: 'Qty', align: 'right', hideSm: true, title: 'Quantity listed now', render: (r) => num(r.available) },
    { key: 'avail14', label: 'Avg qty 14d', align: 'right', hideMd: true, title: 'Average quantity listed over the last 14 days', render: (r) => (isNum(r.avail14) ? num(Math.round(r.avail14)) : dash) },
    { key: 'listed_value', label: 'Listed value', align: 'right', hideSm: true, title: 'Price now × quantity listed', render: (r) => money(r.listed_value) },
    { key: 'de_value', label: 'Disenchant', align: 'right', hideMd: true, title: 'What its enchanting materials sell for after the AH cut, per disenchant (Classic rates)', render: (r) => money(r.de_value) },
    { key: 'vendor_sell', label: 'Vendor', align: 'right', hideMd: true, title: 'What a vendor pays per unit', render: (r) => money(r.vendor_sell) },
    { key: 'days_of_data', label: 'Days', align: 'right', hideMd: true, title: 'Days with a price in the history', render: (r) => num(r.days_of_data) },
    {
      key: 'watch',
      label: '',
      sortable: false,
      align: 'right',
      render: (r) => watchBtn({ id: r.item_id, name: r.name, quality: r.quality, price: r.price, watch: getWatched().get(String(r.item_id)) || null }, { iconOnlySm: true }),
    },
  ];
}
