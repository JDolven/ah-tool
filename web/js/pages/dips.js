import { api } from '../api.js';
import { esc, money, num, itemLink, discountBar, debounce, errorState, skeletonRows, emptyState, relTime, searchText } from '../util.js';
import { DataTable } from '../table.js';

const state = { drop: 20, minGold: 0, text: '', mine: false, hideFalling: true };

export async function render(ctx) {
  const { el } = ctx;
  el.innerHTML = `
    <header class="page-head">
      <div>
        <h1>Dips</h1>
        <p class="lead">Items whose lowest price just fell well below their <strong>usual price</strong> – the median of the hourly lowest price over the last 72 hours. Buy, and sell again when the price is back.</p>
      </div>
    </header>
    <section class="card filters">
      <div class="filter-row">
        <label class="field field-slider">
          <span class="field-label">Minimum drop <strong id="dip-val">${state.drop} %</strong></span>
          <input type="range" id="dip-drop" min="10" max="50" step="5" value="${state.drop}" aria-label="Minimum drop in percent">
          <span class="slider-scale"><span>10 %</span><span>30 %</span><span>50 %</span></span>
        </label>
        <label class="field">
          <span class="field-label">Min. usual price (gold)</span>
          <input type="number" id="dip-min" min="0" step="1" value="${state.minGold}" inputmode="decimal">
        </label>
        <label class="field field-grow">
          <span class="field-label">Filter</span>
          <input type="search" id="dip-txt" placeholder="Name or ID…" value="${esc(state.text)}">
        </label>
        <label class="toggle" title="Only reagents for recipes you can craft (My Professions)"><input type="checkbox" id="dip-mine" ${state.mine ? 'checked' : ''}><span class="toggle-ui"></span> My crafts</label>
        <label class="toggle" title="Hide items whose price was already going down before the dip"><input type="checkbox" id="dip-fall" ${state.hideFalling ? 'checked' : ''}><span class="toggle-ui"></span> Hide falling</label>
      </div>
    </section>
    <div class="result-bar" id="dip-summary"></div>
    <section class="card card-flush" id="dip-table">${skeletonRows(10, 6)}</section>
    <p class="muted">Not a promise: units sold are estimates (a cancelled auction looks like a sale), prices are up to an hour old, and some dips are the new price.</p>`;

  const $ = (id) => el.querySelector(id);
  const table = new DataTable($('#dip-table'), COLUMNS, {
    sortKey: 'gain',
    sortDir: 'desc',
    rowKey: (r) => r.item_id,
    empty: emptyState('No dips right now', 'Lower the minimum drop, show falling items or remove some filters.'),
  });

  let res = null;
  let token = 0;
  const apply = () => {
    if (!res || !res.available) return;
    const minC = state.minGold * 10000;
    const t = searchText(state.text);
    const rows = res.items.filter((d) => d.usual >= minC && (!state.mine || d.for_my_crafts) && (!state.hideFalling || !d.falling)
      && (!t || String(d.name || '').toLowerCase().includes(t) || String(d.item_id) === t));
    table.setRows(rows);
    $('#dip-summary').innerHTML = `<span><strong>${num(rows.length)}</strong> of ${num(res.total)} dips</span>
      <span class="muted">Blizzard’s snapshot from ${esc(relTime(res.ts))}</span>`;
  };
  const load = async () => {
    const mine = ++token; // an answer for an earlier slider position never replaces a newer one
    try {
      const r = await api.dips(state.drop / 100);
      if (!ctx.alive() || mine !== token) return;
      res = r;
      if (!r.available) {
        $('#dip-summary').innerHTML = '';
        $('#dip-table').innerHTML = r.ts
          ? emptyState('Not enough history yet', `Needs 24 hourly snapshots from Blizzard, has ${num(r.snapshots)}.`)
          : emptyState('No hourly prices here', 'Dips need Blizzard’s hourly snapshots of this realm, which the web version collects.');
        return;
      }
      apply();
    } catch (err) {
      if (ctx.alive() && mine === token) $('#dip-table').innerHTML = errorState(err);
    }
  };
  const reload = debounce(() => {
    $('#dip-table').innerHTML = skeletonRows(10, 6);
    load();
  }, 250);

  $('#dip-drop').addEventListener('input', (e) => {
    state.drop = Number(e.target.value);
    $('#dip-val').textContent = `${state.drop} %`;
    reload();
  });
  $('#dip-min').addEventListener('input', debounce((e) => { state.minGold = Math.max(0, Number(e.target.value) || 0); apply(); }, 200));
  $('#dip-txt').addEventListener('input', debounce((e) => { state.text = e.target.value; apply(); }, 150));
  $('#dip-mine').addEventListener('change', (e) => { state.mine = e.target.checked; apply(); });
  $('#dip-fall').addEventListener('change', (e) => { state.hideFalling = e.target.checked; apply(); });

  await load();
}

const COLUMNS = [
  { key: 'name', label: 'Item', defaultDir: 'asc', sort: (r) => (r.name || `Item #${r.item_id}`).toLowerCase(),
    render: (r) => `${itemLink(r.item_id, r.name, r.quality)}${r.falling ? ' <span class="tag-mini" title="The price was already going down before the dip: this may be the new price">falling</span>' : ''}${
      r.for_my_crafts ? ' <span class="badge b-mine" title="Reagent for a recipe you can craft">✓ My crafts</span>' : ''}` },
  { key: 'price', label: 'Price now', align: 'right', render: (r) => money(r.price) },
  { key: 'usual', label: 'Usual price', align: 'right', title: 'Median of the hourly lowest price over the last 72 hours', render: (r) => money(r.usual) },
  { key: 'drop', label: 'Drop', render: (r) => discountBar(r.drop) },
  { key: 'gain', label: 'Possible profit', align: 'right',
    title: 'Buy the units on offer at the dip price, cheapest first, and sell them at the usual price after the AH cut; never more units than are sold in a day',
    render: (r) => `${money(r.gain)}<div class="cell-sub">${money(r.profit)} each</div>` },
  { key: 'units', label: 'On offer', align: 'right', hideSm: true, title: 'Units listed at the dip price (at least the chosen drop), and what all of them cost',
    render: (r) => `${num(r.units)}<div class="cell-sub">${money(r.cost)}</div>` },
  { key: 'sold_day', label: 'Sold / day', align: 'right', hideSm: true, title: 'Units sold in the last 24 hours around the usual price or below, estimated', render: (r) => num(r.sold_day) },
  { key: 'recovered', label: 'Came back', align: 'right', hideSm: true, sort: (r) => (r.past ? r.recovered / r.past + r.past / 1000 : -1),
    title: 'Earlier dips of this size in the last 8 days, and how many were back at 95 % of the usual price within 24 hours',
    render: (r) => (r.past ? `${num(r.recovered)} of ${num(r.past)}` : '<span class="muted">–</span>') },
];
