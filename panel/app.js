'use strict';
/* Basant Foods owner panel. Plain JavaScript, no build step. Everything goes through /api/v1/, which checks
   permissions. Text from the API is only ever added as text nodes (see h()), never as HTML. */

// ---------- Page helpers ----------

const $ = (selector) => document.querySelector(selector);

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  const { value, ...rest } = props;
  for (const [key, val] of Object.entries(rest)) {
    if (val === undefined || val === null || val === false) continue;
    if (key.startsWith('on')) el.addEventListener(key.slice(2), val);
    else el.setAttribute(key, val === true ? '' : val);
  }
  el.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  if (value !== undefined && value !== null) el.value = value; // after children, so <select> can use it
  return el;
}

const INDIA = 'Asia/Kolkata';
const today = () => new Intl.DateTimeFormat('en-CA', { timeZone: INDIA }).format(new Date());
const timeNow = () => new Intl.DateTimeFormat('en-GB', {
  timeZone: INDIA, hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
}).format(new Date());
const rupees = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 0, maximumFractionDigits: 2 });
const moneyText = (v) => rupees.format(Number(v) || 0);
const money = (v) => h('span', { class: 'money' }, moneyText(v));
const dateText = (d) => (d ? new Date(`${d}T12:00:00Z`).toLocaleDateString('en-IN', { timeZone: INDIA, day: 'numeric', month: 'short', year: 'numeric' }) : '');
const stampText = (s) => (s ? new Date(s).toLocaleString('en-IN', { timeZone: INDIA, day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' }) : '');
function clock(t) {
  const [hour, minute] = t.split(':');
  return `${hour % 12 || 12}:${minute} ${hour < 12 ? 'am' : 'pm'}`;
}
const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const tag = (text, kind = '') => h('span', { class: `tag ${kind}` }, text);
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
function daysText(weekdays) {
  const days = (weekdays || '').split(',').map((d) => d.trim()).filter(Boolean);
  return !days.length || days.length === 7 ? 'Every day' : days.map((d) => DAYS[d]).join(', ');
}

let toastTimer;
function toast(text) {
  const el = $('#toast');
  el.textContent = text;
  // A popover shows above an open sheet. Reopening puts it on top again.
  if (el.showPopover) { if (el.matches(':popover-open')) el.hidePopover(); el.showPopover(); }
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.textContent = ''; if (el.hidePopover) el.hidePopover(); }, 4500);
}

// ---------- API ----------

const API = '/api/v1/';
// Kept per browser tab and cleared when the tab closes
const session = {
  get() { try { return JSON.parse(sessionStorage.getItem('basant')) || null; } catch { return null; } },
  set(tokens) { sessionStorage.setItem('basant', JSON.stringify(tokens)); },
  clear() { sessionStorage.removeItem('basant'); },
};

function errorText(data, fallback) {
  const general = ['error', 'detail', 'non_field_errors', 'message', 'success'];
  const walk = (value, label) => {
    if (typeof value === 'string') return [label ? `${label}: ${value}` : value];
    if (Array.isArray(value)) return value.flatMap((v) => walk(v, label));
    if (value && typeof value === 'object') {
      return Object.entries(value).flatMap(([key, v]) => walk(v, general.includes(key) ? label
        : key === 'username' ? 'User ID' : key.replace(/_id$/, '').replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase())));
    }
    return [];
  };
  return [...new Set(walk(data, ''))].join('\n') || fallback;
}

let refreshing = null;
function refreshLogin() {
  // Several requests can fail at once; they share one refresh
  refreshing = refreshing || (async () => {
    const res = await fetch(`${API}auth/token/refresh/`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh: session.get()?.refresh || '' }),
    });
    if (res.ok) { session.set({ ...session.get(), ...(await res.json()) }); return true; }
    if (res.status === 401 || res.status === 400) return false;
    throw new Error('The server is not responding. Try again in a minute.');
  })().finally(() => { refreshing = null; });
  return refreshing;
}

async function request(path, { method = 'GET', body, login = true } = {}, retried = false) {
  const headers = { Accept: '*/*' };
  const isFile = body instanceof FormData;
  if (body && !isFile) headers['Content-Type'] = 'application/json';
  if (login) headers.Authorization = `Bearer ${session.get()?.access || ''}`;
  let res;
  try {
    res = await fetch(API + path, { method, headers, body: isFile ? body : body && JSON.stringify(body) });
    if (res.status === 401 && login) {
      if (!retried && await refreshLogin()) return request(path, { method, body, login }, true);
      signOut('Your login has expired. Log in again.');
      throw new Error('Your login has expired. Log in again.');
    }
  } catch (err) {
    if (err instanceof TypeError) throw new Error("Can't reach the server. Check your internet connection and try again.");
    throw err;
  }
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    throw new Error(errorText(data, res.status >= 500
      ? 'The server had a problem. Nothing more was shown, so check before trying again.'
      : `That didn't work (error ${res.status}).`));
  }
  return res;
}

async function api(path, options) {
  const res = await request(path, options);
  return res.status === 204 ? null : res.json();
}

async function download(path, filename) {
  const url = URL.createObjectURL(await (await request(path)).blob());
  h('a', { href: url, download: filename }).click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

const query = (params) => new URLSearchParams(
  Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')).toString();
const getProducts = () => api('products/items/');
const getPartners = () => api('deliveries/partners/');

// ---------- Building blocks ----------

/** Button that runs an async action, blocks double clicks and shows errors. */
function actionButton(label, run, { kind = '', ask } = {}) {
  const button = h('button', {
    type: 'button', class: kind,
    onclick: async () => {
      if (ask && !confirm(ask)) return;
      button.disabled = true;
      try { await run(); } catch (err) { toast(err.message); } finally { button.disabled = false; }
    },
  }, label);
  return button;
}

/** Form with one submit button. run() gets the named fields as an object. */
function makeForm(label, run, ...fields) {
  const error = h('p', { class: 'error', role: 'alert' });
  const button = h('button', { class: 'primary' }, label);
  const form = h('form', {
    onsubmit: async (event) => {
      event.preventDefault();
      if (button.disabled) return;
      error.textContent = '';
      button.disabled = true;
      try { await run(Object.fromEntries(new FormData(form)), form); }
      catch (err) { error.textContent = err.message; error.scrollIntoView({ block: 'nearest' }); }
      finally { button.disabled = false; }
    },
  }, ...fields, error, h('div', { class: 'row' }, button));
  return form;
}

function field(label, name, props = {}, note) {
  const { tag: kind = 'input', options, ...rest } = props;
  const children = (options || []).map(([value, text]) => h('option', { value }, text));
  return h('label', {}, label, h(kind, { name, ...rest }, children), note && h('small', {}, note));
}
const priceField = (label, name, props, note) => field(label, name, { type: 'number', min: '0', step: '0.01', inputmode: 'decimal', ...props }, note);
const check = (label, name, checked) => h('label', { class: 'check' }, h('input', { type: 'checkbox', name, checked }), label);
const facts = (rows) => h('dl', { class: 'facts' }, rows.filter(([, v]) => v !== '' && v !== null && v !== undefined)
  .map(([name, value]) => [h('dt', {}, name), h('dd', {}, value)]));
const section = (title, ...children) => h('section', {}, h('h3', {}, title), ...children);
const openButton = (text, run) => h('button', { type: 'button', class: 'open', onclick: run }, text);

const METHODS = [['cash', 'Cash'], ['upi', 'UPI / QR'], ['bank_transfer', 'Bank transfer'], ['cheque', 'Cheque'], ['online', 'Online']];
const methodText = (m) => (METHODS.find(([key]) => key === m) || [m, m])[1];
const paymentFields = (max) => [
  h('div', { class: 'pair' },
    priceField('Amount', 'amount', { required: true, min: '0.01', max }),
    field('Paid by', 'method', { tag: 'select', options: METHODS })),
  field('Note', 'notes', { maxlength: 300 }),
];

function dayPicker(weekdays) {
  const chosen = new Set((weekdays || '').split(',').map((d) => d.trim()).filter(Boolean));
  return h('fieldset', { class: 'days' }, h('legend', {}, 'Delivery days'), DAYS.map((day, i) => h('label', {},
    h('input', { type: 'checkbox', name: `day${i}`, checked: !chosen.size || chosen.has(String(i)) }), h('span', {}, day))));
}
function pickedDays(form) {
  const days = DAYS.map((_, i) => i).filter((i) => form.elements[`day${i}`].checked);
  if (!days.length) throw new Error('Choose at least one delivery day.');
  return days.join(',');
}

/**
 * Editable product lines. lines: [{product, name, quantity, price, time}].
 * price/slot choose the columns. priceFor(product) fills in the price when a product is chosen.
 */
function lineEditor(products, lines, { price = false, slot = false, priceFor } = {}) {
  const box = h('div', { class: 'lines' });
  const rows = [];
  function add(line = {}) {
    const custom = !line.product && line.name;
    const choices = products.filter((p) => p.is_available || p.id === line.product);
    // Keep a line whose product is no longer in the list, instead of silently swapping it
    const missing = line.product && !choices.some((p) => p.id === line.product);
    const product = h('select', {
      required: true, value: custom ? 'custom' : line.product || '',
      onchange: () => {
        const picked = products.find((p) => String(p.id) === product.value);
        if (price) cost.value = picked && priceFor ? priceFor(picked) : '';
      },
    }, h('option', { value: '' }, 'Choose a product'),
      custom && h('option', { value: 'custom' }, line.name),
      missing && h('option', { value: line.product }, line.name || `Product ${line.product}`),
      choices.map((p) => h('option', { value: p.id }, p.name)));
    const quantity = h('input', { type: 'number', min: '1', step: '1', inputmode: 'numeric', required: true, value: line.quantity ?? 1 });
    const cost = h('input', { type: 'number', min: '0', step: '0.01', inputmode: 'decimal', placeholder: priceFor ? '' : 'Auto', required: Boolean(priceFor), value: line.price ?? '' });
    const time = h('input', { type: 'time', required: true, value: (line.time || '').slice(0, 5) });
    const row = { product, quantity, cost, time, name: line.name };
    row.el = h('div', { class: `line ${slot ? 'slot' : ''} ${price ? '' : 'no-price'}` },
      slot && h('label', {}, 'Time', time),
      h('label', {}, 'Product', product),
      h('label', {}, 'Qty', quantity),
      price && h('label', {}, 'Price ₹', cost),
      h('button', {
        type: 'button', class: 'danger', 'aria-label': 'Remove this line', title: 'Remove this line',
        onclick: () => { rows.splice(rows.indexOf(row), 1); row.el.remove(); },
      }, '✕'));
    rows.push(row);
    box.append(row.el);
  }
  lines.forEach(add);
  if (!lines.length) add();
  return {
    node: h('div', { class: 'lines' }, box, h('div', {}, h('button', {
      type: 'button', class: 'plain', onclick: () => add({ time: rows.at(-1)?.time.value }),
    }, 'Add a product'))),
    value() {
      if (!rows.length) throw new Error('Add at least one product.');
      return rows.map((r) => ({
        product: r.product.value === 'custom' ? null : Number(r.product.value),
        name: r.name, quantity: Number(r.quantity.value), price: r.cost.value, time: r.time.value,
      }));
    },
  };
}

/** Search box plus list of matching customers. onPick gets the chosen customer. */
function customerPicker(onPick) {
  let found = [];
  let chosen = null;
  let latest = 0;
  let timer;
  const select = h('select', {
    name: 'customer_id', required: true,
    onchange: () => { chosen = found.find((c) => String(c.id) === select.value) || null; if (chosen) onPick(chosen); },
  });
  async function load(text) {
    const mine = ++latest;
    try {
      const data = await api(`customers/?${query({ search: text, page: 1, page_size: 20 })}`);
      if (mine !== latest) return; // a newer search has started
      found = data.results;
      if (chosen && !found.some((c) => c.id === chosen.id)) found.unshift(chosen);
      select.replaceChildren(
        h('option', { value: '' }, found.length ? 'Choose a customer' : 'No customer matches that search'),
        ...found.map((c) => h('option', { value: c.id }, c.phone ? `${c.name} (${c.phone})` : c.name)));
      select.value = chosen ? chosen.id : '';
    } catch (err) { toast(err.message); }
  }
  load('');
  return [
    h('label', {}, 'Find customer', h('input', {
      type: 'search', placeholder: 'Name or phone',
      // Enter would otherwise submit the whole form
      onkeydown: (e) => { if (e.key === 'Enter') e.preventDefault(); },
      oninput: (e) => { clearTimeout(timer); timer = setTimeout(() => load(e.target.value.trim()), 300); },
    })),
    h('label', {}, 'Customer', select),
  ];
}

const partnerOptions = (partners, key, current) => partners
  .filter((p) => p[key] && (p.is_active || p[key] === current)).map((p) => [p[key], p.name]);

// ---------- Side sheet ----------

let sheetCall = 0;
async function openSheet(title, build) {
  const sheet = $('#sheet');
  const mine = ++sheetCall;
  const body = h('div', { class: 'sheet-body' }, h('p', { class: 'loading' }, 'Loading…'));
  sheet.replaceChildren(
    h('div', { class: 'sheet-head' }, h('h2', { id: 'sheet-title' }, title),
      h('button', { type: 'button', onclick: closeSheet }, 'Close')),
    body);
  if (!sheet.open) sheet.showModal();
  sheet.scrollTop = 0;
  try {
    const content = await build();
    if (mine === sheetCall) body.replaceChildren(...[content].flat(Infinity).filter(Boolean));
  } catch (err) {
    if (mine === sheetCall) body.replaceChildren(h('p', { class: 'error', role: 'alert' }, err.message));
  }
}
function closeSheet() { sheetCall++; $('#sheet').close(); }

/** After a change: say so, refresh the page behind, then reopen the sheet or close it. */
function saved(text, reopen) {
  toast(text);
  reload();
  if (reopen) reopen(); else closeSheet();
}

// ---------- Lists ----------

let reload = () => {};

function table(columns, rows) {
  return h('table', { class: 'table' },
    h('thead', {}, h('tr', {}, columns.map((c) => h('th', { scope: 'col', class: c.num && 'num' }, c.label)))),
    h('tbody', {}, rows.map((row) => h('tr', {}, columns.map((c) => h('td', { 'data-label': c.label, class: c.num && 'num' }, c.cell(row) ?? ''))))));
}

/**
 * A page with a title, optional tabs and search, and a table.
 * tabs: [{label, path, params, columns, empty, search, match, action}]. Give match(row, text) when the API
 * returns the whole list; otherwise search and paging happen on the server.
 */
function listPage(title, tabs, startAt = 0) {
  return (main) => {
    let tab = tabs[startAt];
    let page = 1;
    let text = '';
    let timer;
    let latest = 0;
    const results = h('div', { class: 'results' });
    const actions = h('div', { class: 'row' });
    const tabBar = h('div', { class: 'tabs' });
    const search = h('input', {
      type: 'search',
      oninput: () => { clearTimeout(timer); timer = setTimeout(() => { text = search.value.trim(); page = 1; load(); }, 300); },
    });
    const searchLabel = h('label', { class: 'grow' }, h('span', {}, 'Search'), search);

    function setUp() {
      tabBar.replaceChildren(...tabs.map((t) => h('button', {
        type: 'button', 'aria-pressed': String(t === tab),
        onclick: () => { tab = t; page = 1; text = ''; search.value = ''; setUp(); load(); },
      }, t.label)));
      tabBar.hidden = tabs.length < 2;
      searchLabel.hidden = !tab.search;
      search.placeholder = tab.search || '';
      actions.replaceChildren(...(tab.action ? [h('button', { type: 'button', class: 'primary', onclick: tab.action.run }, tab.action.label)] : []));
    }

    async function load() {
      const mine = ++latest;
      if (!results.childElementCount) results.replaceChildren(h('p', { class: 'loading' }, 'Loading…'));
      try {
        const params = tab.match ? tab.params || {} : { ...tab.params, search: text, page, page_size: 20 };
        const data = await api(`${tab.path}?${query(params)}`);
        if (mine !== latest) return;
        let rows = Array.isArray(data) ? data : data.results;
        if (tab.match && text) rows = rows.filter((r) => tab.match(r, text.toLowerCase()));
        if (!rows.length) {
          results.replaceChildren(h('div', { class: 'empty' }, h('p', {}, text ? `Nothing matches “${text}”.` : tab.empty)));
          return;
        }
        const pages = Array.isArray(data) ? 1 : Math.ceil(data.count / 20);
        results.replaceChildren(table(tab.columns, rows));
        if (pages > 1) {
          results.append(h('div', { class: 'pager' },
            h('button', { type: 'button', disabled: page <= 1, onclick: () => { page--; load(); } }, 'Previous'),
            h('span', {}, `Page ${page} of ${pages}`),
            h('button', { type: 'button', disabled: page >= pages, onclick: () => { page++; load(); } }, 'Next')));
        }
      } catch (err) {
        if (mine !== latest) return;
        if (page > 1 && err.message.includes('Invalid page')) { page--; load(); return; }
        results.replaceChildren(h('p', { class: 'error', role: 'alert' }, err.message),
          h('div', {}, h('button', { type: 'button', onclick: load }, 'Try again')));
      }
    }

    setUp();
    main.append(h('div', { class: 'head' }, h('h1', {}, title), actions), tabBar, searchLabel, results);
    reload = load;
    load();
  };
}

const has = (text, ...values) => values.some((v) => String(v || '').toLowerCase().includes(text));
const withHindi = (name, hindi) => [name, hindi && h('div', { class: 'hi', lang: 'hi' }, hindi)];

// ---------- Today ----------

const ORDER_STATUS = {
  pending: ['New', 'wait'], accepted: ['Accepted', ''], preparing: ['Preparing', ''],
  out_for_delivery: ['On the way', 'wait'], delivered: ['Delivered', 'good'], cancelled: ['Cancelled', 'bad'],
};
const orderTag = (status) => tag(...(ORDER_STATUS[status] || [status]));
const itemsText = (items) => items.map((i) => `${i.quantity} ${i.product_name}`).join(', ');

function sun() {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '-32 -32 64 64');
  svg.setAttribute('aria-hidden', 'true');
  const shape = (name, attrs) => {
    const el = document.createElementNS(ns, name);
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
    svg.append(el);
  };
  shape('circle', { r: 31, fill: '#fff' });
  for (let i = 0; i < 12; i++) shape('path', { d: 'M-3.6 -17 L0 -30 L3.6 -17 Z', fill: '#F5B81C', transform: `rotate(${i * 30})` });
  shape('circle', { r: 15, fill: '#F5B81C', stroke: '#0B3B1E', 'stroke-width': 2.5 });
  return svg;
}

function roundRail(orders) {
  const now = timeNow();
  const stops = new Map();
  for (const order of orders) {
    const key = (order.scheduled_delivery_time || '').slice(0, 5);
    stops.set(key, [...(stops.get(key) || []), order]);
  }
  const rail = h('div', { class: 'rail' });
  const marker = h('div', { class: 'now' }, sun(), h('span', {}, clock(now)));
  let placed = false;
  // Orders with no time go last
  for (const key of [...stops.keys()].sort((a, b) => (a || '99').localeCompare(b || '99'))) {
    const past = Boolean(key) && key <= now;
    if (!past && !placed) { rail.append(marker); placed = true; }
    rail.append(h('div', { class: `stop ${past ? 'past' : ''}` },
      h('span', { class: 'time' }, key ? clock(key) : 'Any time'),
      h('ul', {}, stops.get(key).map((o) => {
        const done = o.status === 'delivered';
        const late = past && !done;
        return h('li', {}, h('button', { type: 'button', class: `ticket ${done ? 'done' : late ? 'late' : ''}`, onclick: () => openOrder(o.id) },
          h('strong', {}, o.customer_name), h('span', {}, itemsText(o.items)),
          h('span', { class: 'muted' }, o.delivery_partner_name || 'No partner yet'),
          h('span', {}, late ? tag('Late', 'bad') : orderTag(o.status))));
      }))));
  }
  if (!placed) rail.append(marker);
  requestAnimationFrame(() => {
    const offset = marker.getBoundingClientRect().left - rail.getBoundingClientRect().left;
    rail.scrollLeft += offset - rail.clientWidth * 0.4;
  });
  return rail;
}

function todayPage(main) {
  let latest = 0;
  const content = h('div', { class: 'results' }, h('p', { class: 'loading' }, 'Loading…'));
  async function load() {
    const mine = ++latest;
    const day = today();
    try {
      const [orders, money_, waiting, discounts] = await Promise.all([
        api(`orders/?${query({ date: day })}`),
        api(`billing/invoices/dashboard_stats/?${query({ date: day })}`),
        api('orders/?status=pending&page=1&page_size=8'),
        api('orders/price-overrides/?status=PENDING'),
      ]);
      if (mine !== latest) return;
      const active = orders.filter((o) => o.status !== 'cancelled');
      const done = active.filter((o) => o.status === 'delivered').length;
      content.replaceChildren(
        h('section', { class: 'round' },
          h('div', { class: 'round-head' }, h('h2', {}, 'Today’s round'),
            h('span', { class: 'muted' }, active.length ? `${done} of ${count(active.length, 'order')} delivered` : '')),
          active.length ? roundRail(active)
            : h('div', { class: 'rail' }, h('p', {}, 'No orders for today yet. Add an order, or set up a schedule so orders are made for you.'))),
        h('p', { class: 'summary' }, 'Billed today ', money(money_.today_sales), ', received ', money(money_.today_received),
          '. Customers still owe ', money(money_.total_pending), ' in total.'),
        h('div', { class: 'attention' },
          h('section', { class: 'panel' }, h('h2', {}, 'New orders to accept'),
            waiting.count ? h('ul', { class: 'list' }, waiting.results.map((o) => h('li', {},
              h('div', { class: 'grow' }, openButton(`${o.customer_name}, ${o.order_number}`, () => openOrder(o.id)), h('div', { class: 'muted' }, itemsText(o.items))),
              actionButton('Accept', async () => {
                await api(`orders/${o.id}/`, { method: 'PATCH', body: { status: 'accepted' } });
                saved(`${o.order_number} accepted`);
              })))) : h('p', { class: 'muted' }, 'All new orders are accepted.'),
            waiting.count > waiting.results.length && h('p', { class: 'muted' }, `${waiting.count - waiting.results.length} more in Orders.`)),
          h('section', { class: 'panel' }, h('h2', {}, 'Price requests'),
            discounts.length ? h('ul', { class: 'list' }, discounts.map((d) => h('li', {},
              h('div', { class: 'grow' }, h('strong', {}, `${d.quantity} ${d.product_name}`), ' for ', moneyText(d.requested_price), ' each instead of ', moneyText(d.standard_price),
                h('div', { class: 'muted' }, `Asked by ${d.requested_by_name}: ${d.reason}`)),
              h('div', { class: 'row' }, ['APPROVED', 'REJECTED'].map((decision) => actionButton(decision === 'APPROVED' ? 'Approve' : 'Reject', async () => {
                await api(`orders/price-overrides/${d.id}/review/`, { method: 'POST', body: { decision } });
                saved(decision === 'APPROVED' ? 'Price approved' : 'Price rejected');
              }, { kind: decision === 'REJECTED' ? 'danger' : '' })))))) : h('p', { class: 'muted' }, 'No price requests.'))));
    } catch (err) {
      if (mine !== latest) return;
      content.replaceChildren(h('p', { class: 'error', role: 'alert' }, err.message),
        h('div', {}, h('button', { type: 'button', onclick: load }, 'Try again')));
    }
  }
  main.append(
    h('div', { class: 'head' },
      h('h1', {}, new Date().toLocaleDateString('en-IN', { timeZone: INDIA, weekday: 'long', day: 'numeric', month: 'long' })),
      h('button', { type: 'button', class: 'primary', onclick: newOrder }, 'Add order')),
    content,
    h('button', { type: 'button', class: 'mobile-signout', onclick: () => signOut() }, 'Log out'));
  reload = load;
  load();
}

// ---------- Orders ----------

const NEXT_STEP = { pending: ['accepted', 'Accept order'], accepted: ['preparing', 'Start preparing'], preparing: ['out_for_delivery', 'Send out for delivery'] };

const orderColumns = [
  { label: 'Order', cell: (o) => openButton(`${o.order_number} ${o.customer_name}`, () => openOrder(o.id)) },
  { label: 'Items', cell: (o) => itemsText(o.items) },
  { label: 'Delivery', cell: (o) => (o.scheduled_delivery_date ? `${dateText(o.scheduled_delivery_date)}${o.scheduled_delivery_time ? `, ${clock(o.scheduled_delivery_time)}` : ''}` : `Ordered ${stampText(o.created_at)}`) },
  { label: 'Partner', cell: (o) => o.delivery_partner_name || 'None yet' },
  { label: 'Total', num: true, cell: (o) => money(o.total_amount) },
  { label: 'Status', cell: (o) => orderTag(o.status) },
];
const orderTab = (label, status) => ({
  label, path: 'orders/', params: { status }, columns: orderColumns, search: 'Customer, phone or order number',
  empty: status ? 'No orders here.' : 'No orders yet. Add the first one.', action: { label: 'Add order', run: () => newOrder() },
});
const ordersPage = listPage('Orders', [
  orderTab('All'), orderTab('New', 'pending'), orderTab('Accepted', 'accepted'), orderTab('Preparing', 'preparing'),
  orderTab('On the way', 'out_for_delivery'), orderTab('Delivered', 'delivered'), orderTab('Cancelled', 'cancelled'),
]);

function openOrder(id) {
  return openSheet('Order', async () => {
    const [order, deliveries, products, partners] = await Promise.all([
      api(`orders/${id}/`), api(`deliveries/?order=${id}`), getProducts(), getPartners(),
    ]);
    $('#sheet-title').textContent = `${order.order_number} ${order.customer_name}`;
    const again = () => openOrder(id);
    const delivery = deliveries[0];
    const open = !['delivered', 'cancelled'].includes(order.status) && !(delivery && ['delivered', 'failed'].includes(delivery.status));
    const step = open && NEXT_STEP[order.status];
    const deliver = async () => {
      // Through the delivery when there is one: that also adds it to the customer's delivery record
      if (delivery) await api(`deliveries/${delivery.id}/`, { method: 'PATCH', body: { status: 'delivered' } });
      else await api(`orders/${id}/`, { method: 'PATCH', body: { status: 'delivered' } });
      saved('Order marked delivered', again);
    };
    const canDeliver = open && (delivery || order.status === 'out_for_delivery');
    const editable = open && !order.has_invoice && order.items.every((i) => i.product);

    const parts = [h('section', {},
      h('div', {}, orderTag(order.status)),
      facts([
        ['Phone', order.customer_phone], ['Address', order.delivery_address],
        ['Delivery', order.scheduled_delivery_date && `${dateText(order.scheduled_delivery_date)} ${order.scheduled_delivery_time ? clock(order.scheduled_delivery_time) : ''}`],
        ['Ordered', stampText(order.created_at)], ['Partner', order.delivery_partner_name || 'None yet'], ['Note', order.notes],
        ['Items', itemsText(order.items)], ['Total', money(order.total_amount)],
        ['Bill', order.has_invoice ? order.invoice_number || 'On a combined bill' : 'Not billed yet'],
      ]),
      (step || canDeliver) && h('div', { class: 'row' },
        step && actionButton(step[1], async () => {
          await api(`orders/${id}/`, { method: 'PATCH', body: { status: step[0] } });
          saved(`Order is now: ${ORDER_STATUS[step[0]][0].toLowerCase()}`, again);
        }, { kind: 'primary' }),
        canDeliver && actionButton('Mark delivered', deliver, { kind: step ? '' : 'primary', ask: `Mark ${order.order_number} as delivered? This can't be undone.` })),
      order.status === 'delivered' && !order.has_invoice && h('div', { class: 'row' },
        actionButton('Make bill for this order', async () => {
          const bill = await api(`orders/${id}/generate-invoice/`, { method: 'POST', body: {} });
          saved(`Bill ${bill.invoice_number} made`, () => openBill(bill.id));
        }, { ask: 'Make a separate bill for this order? It will then not be on the monthly bill.' })))];

    if (open && delivery) {
      parts.push(section('Delivery partner', makeForm('Save partner', async (data) => {
        await api(`deliveries/${delivery.id}/`, { method: 'PATCH', body: { driver: Number(data.driver) } });
        saved('Partner saved', again);
      }, field('Partner', 'driver', {
        tag: 'select', required: true, value: delivery.driver || '',
        options: [['', 'Choose a partner'], ...partnerOptions(partners, 'user', delivery.driver)],
      }))));
    }
    if (editable) {
      const lines = lineEditor(products, order.items.map((i) => ({ product: i.product, name: i.product_name, quantity: i.quantity, price: i.price })), { price: true });
      parts.push(section('Change order', makeForm('Save changes', async (data) => {
        await api(`orders/${id}/`, {
          method: 'PATCH',
          body: {
            delivery_address: data.delivery_address, notes: data.notes,
            scheduled_delivery_date: data.date || null, scheduled_delivery_time: data.time || null,
            items: lines.value().map((l) => ({ product_id: l.product, quantity: l.quantity, ...(l.price !== '' && { requested_price: l.price }) })),
          },
        });
        saved('Order saved', again);
      }, lines.node, h('p', { class: 'muted' }, 'Leave a price empty to use the customer’s usual price.'),
        h('div', { class: 'pair' },
          field('Delivery date', 'date', { type: 'date', value: order.scheduled_delivery_date }),
          field('Delivery time', 'time', { type: 'time', value: (order.scheduled_delivery_time || '').slice(0, 5) })),
        field('Address', 'delivery_address', { tag: 'textarea', required: true, value: order.delivery_address }),
        field('Note', 'notes', { tag: 'textarea', value: order.notes }))));
    }
    if (open && !order.has_invoice) {
      parts.push(section('Cancel order', makeForm('Cancel order', async (data) => {
        if (!confirm(`Cancel ${order.order_number}? This can't be undone.`)) return;
        await api(`orders/${id}/cancel-order/`, { method: 'POST', body: { reason: data.reason } });
        saved('Order cancelled', again);
      }, field('Reason', 'reason', { required: true }))));
    }
    return parts;
  });
}

function newOrder() {
  return openSheet('Add order', async () => {
    const [products, partners] = await Promise.all([getProducts(), getPartners()]);
    const lines = lineEditor(products, []);
    const address = field('Address', 'delivery_address', { tag: 'textarea', required: true });
    return makeForm('Add order', async (data) => {
      const order = await api('orders/', {
        method: 'POST',
        body: {
          customer_id: Number(data.customer_id), delivery_partner_id: Number(data.partner) || null,
          delivery_address: data.delivery_address, notes: data.notes,
          scheduled_delivery_date: data.date || null, scheduled_delivery_time: data.time || null,
          items: lines.value().map((l) => ({ product_id: l.product, quantity: l.quantity })),
        },
      });
      // Show it: a filtered list may hide a new order, and it could get added twice
      saved('Order added', () => openOrder(order.id));
    }, customerPicker((c) => { address.querySelector('textarea').value = c.address; }), lines.node,
      h('p', { class: 'muted' }, 'The customer’s usual prices are used. You can change them after adding the order.'),
      h('div', { class: 'pair' },
        field('Delivery date', 'date', { type: 'date', value: today() }),
        field('Delivery time', 'time', { type: 'time' })),
      field('Delivery partner', 'partner', { tag: 'select', options: [['', 'Choose later'], ...partnerOptions(partners, 'id')] }),
      address, field('Note', 'notes', { tag: 'textarea' }));
  });
}

// ---------- Schedules ----------

const scheduleLines = (s) => (s.slots.length ? s.slots : s.items.map((i) => ({ ...i, delivery_time: s.delivery_time })));
const schedulesPage = listPage('Schedules', [
  {
    label: 'Daily schedules', path: 'orders/schedules/', search: 'Customer or partner',
    match: (s, text) => has(text, s.customer_name, s.customer_phone, s.delivery_partner_name),
    empty: 'No schedules yet. Add one, and its orders are made for you on each delivery day.',
    action: { label: 'Add schedule', run: () => editSchedule() },
    columns: [
      { label: 'Customer', cell: (s) => openButton(s.customer_name, () => editSchedule(s.id)) },
      { label: 'Days', cell: (s) => daysText(s.weekdays) },
      { label: 'Deliveries', cell: (s) => h('div', {}, scheduleLines(s).map((l) => h('div', {}, `${clock(l.delivery_time)}: ${l.quantity} ${l.product_name}`))) },
      { label: 'Partner', cell: (s) => s.delivery_partner_name },
      { label: 'Status', cell: (s) => (s.is_active ? tag('Running', 'good') : tag('Paused', 'wait')) },
    ],
  },
  {
    label: 'Repeat orders', path: 'orders/recurring/', search: 'Customer or partner',
    match: (r, text) => has(text, r.customer_name, r.customer_phone, r.delivery_partner_name),
    empty: 'No repeat orders. Use daily schedules for new customers.',
    columns: [
      { label: 'Customer', cell: (r) => r.customer_name },
      { label: 'Days', cell: (r) => (r.frequency === 'daily' ? 'Every day' : daysText(r.weekdays)) },
      { label: 'Items', cell: (r) => itemsText(r.items) },
      { label: 'Today', cell: (r) => (r.today_order_generated ? openButton('Order made', () => openOrder(r.today_order_id))
        : r.is_scheduled_today ? actionButton('Make today’s order', async () => {
          await api(`orders/recurring/${r.id}/generate-order/`, { method: 'POST', body: { date: today() } });
          saved('Order made');
        }) : 'Not today') },
      { label: 'Status', cell: (r) => h('div', { class: 'row' }, r.is_paused ? tag('Paused', 'wait') : tag('Running', 'good'),
        actionButton(r.is_paused ? 'Resume' : 'Pause', async () => {
          await api(`orders/recurring/${r.id}/${r.is_paused ? 'resume' : 'pause'}/`, { method: 'POST' });
          saved(r.is_paused ? 'Repeat order resumed' : 'Repeat order paused');
        })) },
    ],
  },
]);

function editSchedule(id) {
  return openSheet(id ? 'Schedule' : 'Add schedule', async () => {
    const [schedule, products, partners] = await Promise.all([
      id ? api(`orders/schedules/${id}/`) : null, getProducts(), getPartners(),
    ]);
    let customer = schedule && await api(`customers/${schedule.customer_profile}/`);
    if (schedule) $('#sheet-title').textContent = schedule.customer_name;
    const again = () => editSchedule(id);
    // Older schedules keep one time and a list of items instead of time slots
    const oldStyle = Boolean(schedule && !schedule.slots.length && schedule.items.length);
    const priceFor = (p) => customer?.custom_prices.find((c) => c.is_active && c.product === p.id)?.custom_price ?? p.price;
    const start = (schedule ? (oldStyle ? schedule.items : schedule.slots) : []).map((l) => {
      const product = products.find((p) => p.id === l.product);
      return { product: l.product, name: l.product_name, quantity: l.quantity, time: l.delivery_time, price: Number(l.unit_price) ? l.unit_price : product && priceFor(product) };
    });
    const lines = lineEditor(products, start, { price: true, slot: !oldStyle, priceFor });
    const address = field('Address', 'delivery_address', { tag: 'textarea', value: schedule?.delivery_address }, 'Leave empty to use the customer’s saved address.');

    const form = makeForm(id ? 'Save schedule' : 'Add schedule', async (data, formEl) => {
      const rows = lines.value().map((l) => ({
        product_id: l.product, quantity: l.quantity, unit_price: l.price, ...(!oldStyle && { delivery_time: l.time }),
      }));
      const body = {
        delivery_partner_id: Number(data.partner), weekdays: pickedDays(formEl), delivery_address: data.delivery_address,
        start_date: data.start_date, end_date: data.end_date || null, notes: data.notes,
        [oldStyle ? 'items' : 'slots']: rows,
        delivery_time: oldStyle ? data.delivery_time : rows.map((r) => r.delivery_time).sort()[0],
      };
      if (id) await api(`orders/schedules/${id}/`, { method: 'PATCH', body });
      else await api('orders/schedules/', { method: 'POST', body: { ...body, customer_id: Number(data.customer_id) } });
      saved(id ? 'Schedule saved' : 'Schedule added', id && again);
    },
      !id && customerPicker((c) => { customer = c; address.querySelector('textarea').value = c.address; }),
      field('Delivery partner', 'partner', {
        tag: 'select', required: true, value: schedule?.delivery_partner || '',
        options: [['', 'Choose a partner'], ...partnerOptions(partners, 'id', schedule?.delivery_partner)],
      }),
      dayPicker(schedule?.weekdays),
      oldStyle && field('Delivery time', 'delivery_time', { type: 'time', required: true, value: schedule.delivery_time.slice(0, 5) }),
      lines.node,
      h('div', { class: 'pair' },
        field('First day', 'start_date', { type: 'date', required: true, value: schedule?.start_date || today() }),
        field('Last day', 'end_date', { type: 'date', value: schedule?.end_date }, 'Empty means no end.')),
      address, field('Note', 'notes', { tag: 'textarea', value: schedule?.notes }),
      id && h('p', { class: 'muted' }, 'Changes apply to new orders. Orders already made stay the same.'));
    if (!id) return form;

    return [
      h('section', {},
        h('div', { class: 'row' }, schedule.is_active ? tag('Running', 'good') : tag('Paused', 'wait'),
          schedule.next_scheduled_delivery && h('span', {}, `Next delivery ${dateText(schedule.next_scheduled_delivery)}`)),
        h('div', { class: 'row' }, actionButton(schedule.is_active ? 'Pause schedule' : 'Resume schedule', async () => {
          await api(`orders/schedules/${id}/pause-schedule/`, { method: 'POST', body: { pause: schedule.is_active } });
          saved(schedule.is_active ? 'Schedule paused' : 'Schedule resumed', again);
        }))),
      form,
      section('Skip one day', makeForm('Skip this day', async (data) => {
        if (!confirm(`Skip ${dateText(data.date)} for ${schedule.customer_name}? An order already made for that day may be cancelled.`)) return;
        await api(`orders/schedules/${id}/cancel-date/`, { method: 'POST', body: { date: data.date, reason: data.reason } });
        saved(`${dateText(data.date)} skipped`, again);
      }, h('div', { class: 'pair' },
        field('Day', 'date', { type: 'date', required: true, min: today(), value: today() }),
        field('Reason', 'reason'))),
        schedule.cancellation_exceptions.length > 0 && h('p', { class: 'muted' },
          `Skipped: ${schedule.cancellation_exceptions.map((e) => dateText(e.cancelled_date)).join(', ')}`)),
    ];
  });
}

// ---------- Customers ----------

const customersPage = listPage('Customers', [{
  label: 'Customers', path: 'customers/', search: 'Name or phone',
  empty: 'No customers yet. Add one, then give them a user ID.',
  action: { label: 'Add customer', run: () => addCustomer() },
  columns: [
    { label: 'Customer', cell: (c) => h('div', {}, openButton(c.name, () => openCustomer(c.id)), c.name_hi && h('div', { class: 'hi', lang: 'hi' }, c.name_hi)) },
    { label: 'Phone', cell: (c) => c.phone },
    { label: 'User ID', cell: (c) => (!c.login_id ? h('span', { class: 'muted' }, 'No login') : h('span', {}, c.login_id, ' ', !c.login_active && tag('Off', 'bad'))) },
    { label: 'Owes', num: true, cell: (c) => h('span', {}, c.has_overdue && tag('Overdue', 'bad'), ' ', money(c.total_pending_amount)) },
  ],
}]);

const customerFields = (c = {}) => [
  field('Name', 'name', { required: true, maxlength: 200, value: c.name }),
  field('Phone', 'phone', { type: 'tel', inputmode: 'numeric', value: c.phone }, '10-digit mobile number'),
  field('Address', 'address', { tag: 'textarea', value: c.address }),
];

function addCustomer() {
  return openSheet('Add customer', async () => makeForm('Add customer', async (data) => {
    const customer = await api('customers/', { method: 'POST', body: data });
    saved('Customer added', () => openCustomer(customer.id));
  }, customerFields()));
}

/** The password is only known right after it is set, so this stays on screen until the sheet is closed. */
function credentialsBox({ login_id: userId, password }) {
  const text = `Basant Foods login\nUser ID: ${userId}\nPassword: ${password}`;
  return h('div', { class: 'credentials', role: 'status' },
    h('h3', {}, 'Give these to the customer now'),
    h('div', {}, 'User ID', h('br'), h('code', {}, userId)),
    h('div', {}, 'Password', h('br'), h('code', {}, password)),
    h('p', {}, 'The password won’t be shown again. If it is lost, make a new one.'),
    h('div', {}, actionButton('Copy both', async () => {
      try { await navigator.clipboard.writeText(text); } catch { throw new Error("Couldn't copy. Select the text and copy it yourself."); }
      toast('User ID and password copied');
    })));
}

function loginSection(customer, again, credentials) {
  const exists = Boolean(customer.login_id);
  const suggestion = customer.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 30);
  return section('Customer login',
    credentials && credentialsBox(credentials),
    exists ? h('div', { class: 'row' }, h('strong', { class: 'grow' }, customer.login_id),
      customer.login_active ? tag('On', 'good') : tag('Off', 'bad'),
      actionButton(customer.login_active ? 'Turn login off' : 'Turn login on', async () => {
        await api(`customers/${customer.id}/login/`, { method: 'PATCH', body: { is_active: !customer.login_active } });
        saved(customer.login_active ? 'Login turned off' : 'Login turned on', () => again());
      }, {
        kind: customer.login_active ? 'danger' : '',
        ask: customer.login_active ? `${customer.name} will be logged out and can't log in again. Turn the login off?` : undefined,
      })) : h('p', {}, 'This customer can’t log in to the app yet. Give them a user ID and password.'),
    makeForm(exists ? 'Set new password' : 'Create login', async (data) => {
      if (exists && !confirm('The old password will stop working. Set a new one?')) return;
      const result = await api(`customers/${customer.id}/login/`, { method: 'POST', body: data });
      saved(exists ? 'New password set' : 'Login created', () => again(result));
    },
      field('User ID', 'username', {
        required: true, maxlength: 150, pattern: '[A-Za-z0-9_@.+\\-]+', autocapitalize: 'none', autocomplete: 'off', spellcheck: 'false',
        value: customer.login_id || (suggestion ? `${suggestion}-${customer.id}` : `customer-${customer.id}`),
      }, 'English letters, numbers and - _ . only, with no spaces.'),
      field('Password', 'password', { type: 'text', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false' },
        'Leave empty and a strong one is made for you.')));
}

function openCustomer(id, credentials) {
  return openSheet('Customer', async () => {
    const [customer, products] = await Promise.all([api(`customers/${id}/`), getProducts()]);
    $('#sheet-title').textContent = customer.name;
    const again = (newCredentials) => openCustomer(id, newCredentials);
    const prices = customer.custom_prices.filter((p) => p.is_active);
    return [
      h('section', {}, facts([
        ['Phone', customer.phone], ['Address', withHindi(customer.address, customer.address_hi)],
        ['Billed', money(customer.total_billed_amount)], ['Paid', money(customer.total_paid_amount)],
        ['Owes', h('span', {}, money(customer.total_pending_amount), ' ', customer.has_overdue && tag('Overdue', 'bad'))],
      ]), h('div', { class: 'row' }, actionButton('Download statement', () => download(`customers/${id}/ledger-pdf/`, `BasantFoods_Statement_${id}.pdf`)))),
      loginSection(customer, again, credentials),
      section('Record payment', makeForm('Record payment', async (data) => {
        if (!confirm(`Record ${moneyText(data.amount)} from ${customer.name}?`)) return;
        await api(`customers/${id}/collect-payment/`, { method: 'POST', body: data });
        saved('Payment recorded', () => again());
      }, h('p', { class: 'muted' }, 'Pays the oldest bills first. Anything extra is kept as advance.'), paymentFields())),
      section('Special prices',
        prices.length ? h('ul', { class: 'list' }, prices.map((p) => h('li', {}, h('span', {}, p.product_name), money(p.custom_price))))
          : h('p', { class: 'muted' }, 'This customer pays the normal prices.'),
        makeForm('Save price', async (data) => {
          await api(`customers/${id}/prices/`, { method: 'POST', body: { product: Number(data.product), custom_price: data.custom_price } });
          saved('Price saved', () => again());
        }, h('div', { class: 'pair' },
          field('Product', 'product', { tag: 'select', required: true, options: [['', 'Choose a product'], ...products.map((p) => [p.id, `${p.name} (${moneyText(p.price)})`])] }),
          priceField('Their price', 'custom_price', { required: true })))),
      section('Details', makeForm('Save details', async (data) => {
        await api(`customers/${id}/`, { method: 'PATCH', body: data });
        saved('Details saved', () => again());
      }, customerFields(customer))),
    ];
  });
}

// ---------- Products ----------

const safeImage = (url) => (/^https?:\/\//i.test(url || '') ? url : null);
const productsPage = listPage('Products', [
  {
    label: 'Products', path: 'products/items/', search: 'Product name',
    match: (p, text) => has(text, p.name, p.name_hi, p.category_name),
    empty: 'No products yet. Add the first one.',
    action: { label: 'Add product', run: () => editProduct() },
    columns: [
      { label: 'Product', cell: (p) => h('div', { class: 'row' },
        safeImage(p.image_url) ? h('img', { class: 'thumb', src: safeImage(p.image_url), alt: '', loading: 'lazy' }) : h('span', { class: 'thumb' }),
        h('div', {}, openButton(p.name, () => editProduct(p)), p.name_hi && h('div', { class: 'hi', lang: 'hi' }, p.name_hi))) },
      { label: 'Category', cell: (p) => p.category_name },
      { label: 'Costs you', num: true, cell: (p) => money(p.cost_price) },
      { label: 'Price', num: true, cell: (p) => h('span', {}, money(p.price), p.unit && ` / ${p.unit}`) },
      { label: 'Status', cell: (p) => (p.is_available ? tag('On sale', 'good') : tag('Hidden')) },
    ],
  },
  {
    label: 'Categories', path: 'products/categories/', search: 'Category name',
    match: (c, text) => has(text, c.name, c.name_hi),
    empty: 'No categories yet. Add one to group your products.',
    action: { label: 'Add category', run: () => editCategory() },
    columns: [
      { label: 'Category', cell: (c) => openButton(c.name, () => editCategory(c)) },
      { label: 'Hindi name', cell: (c) => h('span', { lang: 'hi' }, c.name_hi) },
    ],
  },
]);
const hindiField = (value) => field('Hindi name', 'name_hi', { lang: 'hi', maxlength: 500, value }, 'Leave empty to fill it in automatically.');

function editProduct(product) {
  return openSheet(product ? product.name : 'Add product', async () => {
    const categories = await api('products/categories/');
    return [
      makeForm(product ? 'Save product' : 'Add product', async (data, form) => {
        const body = {
          name: data.name, name_hi: data.name_hi, category: Number(data.category) || null, price: data.price,
          cost_price: data.cost_price || '0', unit: data.unit, description: data.description,
          is_available: form.elements.is_available.checked,
        };
        if (data.photo?.size) {
          const upload = new FormData();
          upload.append('image', data.photo);
          body.image_url = (await api('products/upload-image/', { method: 'POST', body: upload })).image_url;
        }
        await api(product ? `products/items/${product.id}/` : 'products/items/', { method: product ? 'PATCH' : 'POST', body });
        saved(product ? 'Product saved' : 'Product added');
      },
        field('Name', 'name', { required: true, maxlength: 200, value: product?.name }),
        hindiField(product?.name_hi),
        h('div', { class: 'pair' },
          priceField('Price ₹', 'price', { required: true, value: product?.price }),
          priceField('Costs you ₹', 'cost_price', { value: product?.cost_price }, 'Only you can see this.')),
        h('div', { class: 'pair' },
          field('Category', 'category', { tag: 'select', value: product?.category || '', options: [['', 'None'], ...categories.map((c) => [c.id, c.name])] }),
          field('Sold by', 'unit', { maxlength: 50, value: product ? product.unit : 'Pc' }, 'For example Pc, Plate or Kg')),
        field('Photo', 'photo', { type: 'file', accept: 'image/jpeg,image/png,image/webp,image/gif' }, 'JPG, PNG, WEBP or GIF, up to 10 MB.'),
        field('Description', 'description', { tag: 'textarea', value: product?.description }),
        check('On sale', 'is_available', product ? product.is_available : true)),
      product && section('Remove product', h('p', { class: 'muted' }, 'A product that has been used in orders, bills or schedules is hidden instead, so old records stay correct.'),
        h('div', {}, actionButton('Remove product', async () => {
          await api(`products/items/${product.id}/`, { method: 'DELETE' });
          saved('Product removed');
        }, { kind: 'danger', ask: `Remove ${product.name}?` }))),
    ];
  });
}

function editCategory(category) {
  return openSheet(category ? category.name : 'Add category', async () => [
    makeForm(category ? 'Save category' : 'Add category', async (data) => {
      await api(category ? `products/categories/${category.id}/` : 'products/categories/', { method: category ? 'PATCH' : 'POST', body: data });
      saved(category ? 'Category saved' : 'Category added');
    }, field('Name', 'name', { required: true, maxlength: 100, value: category?.name }), hindiField(category?.name_hi)),
    category && section('Remove category', h('p', { class: 'muted' }, 'Its products stay, without a category.'),
      h('div', {}, actionButton('Remove category', async () => {
        await api(`products/categories/${category.id}/`, { method: 'DELETE' });
        saved('Category removed');
      }, { kind: 'danger', ask: `Remove ${category.name}?` }))),
  ]);
}

// ---------- Delivery partners ----------

const partnersPage = listPage('Delivery partners', [{
  label: 'Partners', path: 'deliveries/partners/', search: 'Name, phone or number plate',
  match: (p, text) => has(text, p.name, p.phone, p.number_plate),
  empty: 'No delivery partners yet. Add one, and they can log in with their mobile number.',
  action: { label: 'Add partner', run: () => editPartner() },
  columns: [
    { label: 'Partner', cell: (p) => openButton(p.name, () => editPartner(p)) },
    { label: 'Phone', cell: (p) => p.phone },
    { label: 'Vehicle', cell: (p) => [p.vehicle_type, p.number_plate].filter(Boolean).join(', ') },
    { label: 'To deliver', num: true, cell: (p) => p.active_deliveries_count },
    { label: 'Login', cell: (p) => (p.is_active ? tag('On', 'good') : tag('Off', 'bad')) },
  ],
}]);

function editPartner(partner) {
  const vehicles = ['Scooter', 'E-Bike', 'Auto Cargo', 'Mini Van'];
  // Keep an older vehicle type that is no longer offered
  if (partner && !vehicles.includes(partner.vehicle_type)) vehicles.push(partner.vehicle_type);
  return openSheet(partner ? partner.name : 'Add partner', async () => [
    makeForm(partner ? 'Save partner' : 'Add partner', async (data, form) => {
      const body = { ...data };
      if (partner) {
        // Only send what changed, so an older vehicle type isn't rejected
        if (body.vehicle_type === partner.vehicle_type) delete body.vehicle_type;
        body.is_active = form.elements.is_active.checked;
      }
      await api(partner ? `deliveries/partners/${partner.id}/` : 'deliveries/partners/', { method: partner ? 'PATCH' : 'POST', body });
      saved(partner ? 'Partner saved' : 'Partner added');
    },
      field('Name', 'name', { required: true, maxlength: 150, value: partner?.name }),
      // Disabled fields are not sent
      field('Mobile number', 'phone', { type: 'tel', inputmode: 'numeric', required: true, maxlength: 15, disabled: Boolean(partner), value: partner?.phone },
        partner ? 'This is their login. To change it, remove this partner and add them again with the new number.' : 'They log in with a code sent to this number.'),
      field('Emergency phone', 'emergency_phone', { type: 'tel', inputmode: 'numeric', maxlength: 15, value: partner?.emergency_phone }),
      h('div', { class: 'pair' },
        field('Vehicle', 'vehicle_type', { tag: 'select', value: partner?.vehicle_type || 'Scooter', options: vehicles.map((v) => [v, v]) }),
        field('Number plate', 'number_plate', { maxlength: 30, value: partner?.number_plate })),
      field('Licence number', 'license_number', { maxlength: 50, value: partner?.license_number }),
      partner && check('Can log in', 'is_active', partner.is_active)),
    partner && section('Remove partner', h('p', { class: 'muted' }, 'They will be logged out and can’t log in again. Old deliveries are kept.'),
      h('div', {}, actionButton('Remove partner', async () => {
        await api(`deliveries/partners/${partner.id}/`, { method: 'DELETE' });
        saved('Partner removed');
      }, { kind: 'danger', ask: `Remove ${partner.name}?` }))),
  ]);
}

// ---------- Bills and payments ----------

const BILL_STATUS = { unpaid: ['Unpaid', 'bad'], partially_paid: ['Part paid', 'wait'], paid: ['Paid', 'good'], void: ['Cancelled', ''] };
const billTag = (status) => tag(...(BILL_STATUS[status] || [status]));
const billTab = (label, status) => ({
  label, path: 'billing/invoices/', params: { status }, search: 'Bill number, customer or phone',
  empty: status ? 'No bills here.' : 'No bills yet.',
  action: { label: 'Make monthly bills', run: () => monthlyBills() },
  columns: [
    { label: 'Bill', cell: (b) => openButton(b.invoice_number, () => openBill(b.id)) },
    { label: 'Customer', cell: (b) => b.customer_name },
    { label: 'For', cell: (b) => b.billing_period || stampText(b.created_at) },
    { label: 'Total', num: true, cell: (b) => money(b.grand_total) },
    { label: 'To collect', num: true, cell: (b) => money(b.pending_amount) },
    { label: 'Status', cell: (b) => h('span', {}, billTag(b.status), ' ', b.is_overdue && tag('Overdue', 'bad')) },
  ],
});
const billsPage = listPage('Bills', [
  billTab('Unpaid', 'unpaid'), billTab('Part paid', 'partially_paid'), billTab('Paid', 'paid'), billTab('All bills'),
  {
    label: 'Payments', path: 'billing/payments/', empty: 'No payments yet. Record one from a bill or a customer.',
    columns: [
      { label: 'Payment', cell: (p) => openButton(p.customer_name || p.invoice_number || `Payment ${p.id}`, () => openPayment(p)) },
      { label: 'Received', cell: (p) => stampText(p.received_at) },
      { label: 'Paid by', cell: (p) => methodText(p.method) },
      { label: 'Amount', num: true, cell: (p) => money(p.amount) },
      { label: 'Status', cell: (p) => (p.is_reversed ? tag('Reversed', 'bad') : tag('Received', 'good')) },
    ],
  },
]);

function monthlyBills() {
  return openSheet('Make monthly bills', async () => {
    const [year, month] = today().split('-').map(Number);
    const last = month === 1 ? `${year - 1}-12` : `${year}-${String(month - 1).padStart(2, '0')}`;
    return makeForm('Make monthly bills', async (data) => {
      const [y, m] = data.month.split('-').map(Number);
      if (!y || !m) throw new Error('Enter the month as YYYY-MM, for example 2026-11.');
      if (data.month >= today().slice(0, 7)
        && !confirm('This month isn’t over. Deliveries made after this won’t be on these bills. Make them now?')) return;
      const result = await api('billing/invoices/generate-monthly/', { method: 'POST', body: { year: y, month: m } });
      saved(result.invoices_generated_count ? `${count(result.invoices_generated_count, 'bill')} made` : 'No new bills were needed for that month');
    }, h('p', {}, 'Makes one bill for each customer with delivered orders that aren’t billed yet. Customers who already have a bill for that month are skipped.'),
      field('Month', 'month', { type: 'month', required: true, pattern: '\\d{4}-\\d{2}', value: last }));
  });
}

function openBill(id) {
  return openSheet('Bill', async () => {
    const [bill, products] = await Promise.all([api(`billing/invoices/${id}/`), getProducts()]);
    $('#sheet-title').textContent = bill.invoice_number;
    const again = () => openBill(id);
    const owed = Number(bill.pending_amount);
    const isVoid = bill.status === 'void';
    const parts = [h('section', {},
      h('div', { class: 'row' }, billTag(bill.status), bill.is_overdue && tag('Overdue', 'bad')),
      facts([
        ['Customer', bill.customer_name], ['Phone', bill.customer_phone], ['Month', bill.billing_period], ['Made', stampText(bill.created_at)],
        ['Due', dateText(bill.due_date)], ['Discount', Number(bill.discount_amount) > 0 && money(bill.discount_amount) || null],
        ['Total', money(bill.grand_total)], ['Paid', money(bill.total_paid)], ['To collect', money(bill.pending_amount)], ['Note', bill.notes],
      ]),
      h('ul', { class: 'list' }, bill.items.map((i) => h('li', {}, h('span', {}, `${i.quantity} × ${i.product_name} at ${moneyText(i.unit_price)}`), money(i.total_price)))),
      h('div', { class: 'row' }, actionButton('Download PDF', () => download(`billing/invoices/${id}/pdf/`, `BasantFoods_${bill.invoice_number}.pdf`))))];

    if (!isVoid && owed > 0) {
      parts.push(section('Record payment', makeForm('Record payment', async (data) => {
        if (!confirm(`Record ${moneyText(data.amount)} for ${bill.invoice_number}?`)) return;
        await api(`billing/invoices/${id}/payments/`, { method: 'POST', body: data });
        saved('Payment recorded', again);
      }, paymentFields(bill.pending_amount))));
    }
    if (!isVoid) {
      const lines = lineEditor(products, bill.items.map((i) => ({ product: i.product, name: i.product_name, quantity: i.quantity, price: i.unit_price })),
        { price: true, priceFor: (p) => p.price });
      const before = JSON.stringify(lines.value());
      parts.push(section('Correct this bill', makeForm('Save correction', async (data) => {
        const items = lines.value();
        const body = { discount_amount: data.discount_amount || '0', due_date: data.due_date || null, reason: data.reason };
        if (data.excess_treatment) body.excess_treatment = data.excess_treatment;
        // Only send the items if they changed, so the saved lines aren't rebuilt for nothing
        if (JSON.stringify(items) !== before) {
          body.items = items.map((l) => ({
            product_id: l.product, quantity: l.quantity, unit_price: l.price, ...(l.product === null && { product_name: l.name }),
          }));
        }
        await api(`billing/invoices/${id}/edit_bill/`, { method: 'PATCH', body });
        saved('Bill corrected', again);
      }, lines.node,
        h('div', { class: 'pair' },
          priceField('Discount ₹', 'discount_amount', { value: bill.discount_amount }),
          field('Due date', 'due_date', { type: 'date', value: bill.due_date })),
        Number(bill.total_paid) > 0 && field('If they have now paid too much', 'excess_treatment', {
          tag: 'select', options: [['', 'Decide later'], ['credit', 'Keep it as credit'], ['refund', 'Refund it']],
        }),
        field('Reason', 'reason', { required: true }, 'Saved in the bill’s history.')),
        bill.audit_logs.length > 0 && h('ul', { class: 'list' }, bill.audit_logs.map((log) => h('li', {},
          h('span', {}, `${stampText(log.created_at)}: ${log.reason}`),
          h('span', { class: 'money' }, `${moneyText(log.previous_total)} → ${moneyText(log.updated_total)}`))))));
    }
    return parts;
  });
}

function openPayment(payment) {
  return openSheet(`Payment of ${moneyText(payment.amount)}`, async () => [
    h('section', {}, facts([
      ['Customer', payment.customer_name], ['Received', stampText(payment.received_at)], ['Paid by', methodText(payment.method)],
      ['Reference', payment.reference_number], ['Note', payment.notes],
      ['Used for', payment.allocations.filter((a) => !a.is_reversed).map((a) => `${a.invoice_number} (${moneyText(a.allocated_amount)})`).join(', ')],
      ['Advance', Number(payment.unallocated_amount) > 0 ? money(payment.unallocated_amount) : null],
      ['Reversed', payment.is_reversed ? `${stampText(payment.reversed_at)}: ${payment.reversal_reason}` : null],
    ]), h('div', { class: 'row' }, actionButton('Download receipt', () => download(`billing/payments/${payment.id}/receipt/`, `BasantFoods_Receipt_${payment.id}.pdf`)))),
    !payment.is_reversed && section('Reverse payment',
      makeForm('Reverse payment', async (data) => {
        if (!confirm(`Reverse this payment of ${moneyText(payment.amount)}? This can't be undone.`)) return;
        await api(`billing/payments/${payment.id}/reverse/`, { method: 'POST', body: { reason: data.reason } });
        saved('Payment reversed');
      }, h('p', { class: 'muted' }, 'Use this for a payment recorded by mistake. The bills it paid will be owed again.'),
        field('Reason', 'reason', { required: true }))),
  ]);
}

// ---------- Logins ----------

const ROLES = { owner: 'Owner', delivery: 'Delivery partner', customer: 'Customer' };
const loginsPage = listPage('Logins', [{
  label: 'Logins', path: 'accounts/users/', search: 'User ID, name or phone',
  match: (a, text) => has(text, a.username, a.name, a.phone, a.customer_name, ROLES[a.role]),
  empty: 'No logins yet.',
  columns: [
    { label: 'User ID', cell: (a) => h('strong', {}, a.username) },
    { label: 'Who', cell: (a) => a.customer_name || a.name || a.phone },
    { label: 'Type', cell: (a) => h('span', {}, ROLES[a.role], ' ', a.role === 'customer' && !a.customer_name && tag('No customer linked', 'wait')) },
    { label: 'Status', cell: (a) => (a.is_active ? tag('On', 'good') : tag('Off', 'bad')) },
    { label: 'Change', cell: (a) => (a.role === 'owner' ? '' : actionButton(a.is_active ? 'Turn off' : 'Turn on', async () => {
      await api(`accounts/users/${a.id}/`, { method: 'PATCH', body: { is_active: !a.is_active } });
      saved(a.is_active ? `${a.username} turned off` : `${a.username} turned on`);
    }, { kind: a.is_active ? 'danger' : '', ask: a.is_active ? `Turn off ${a.username}? They will be logged out.` : undefined })) },
  ],
}]);

// ---------- Login screen ----------

function showLogin(message = '') {
  const card = h('div', { class: 'login-card' });
  const enter = (tokens) => { session.set({ access: tokens.access, refresh: tokens.refresh }); start(); };
  const screen = (form, switchLabel, switchTo) => {
    card.replaceChildren(
      h('img', { src: 'logo.png', alt: 'Basant Foods', width: 339, height: 288 }),
      h('h1', {}, 'Owner login'), message && h('p', { class: 'error', role: 'alert' }, message), form,
      h('div', {}, h('button', { type: 'button', class: 'plain', onclick: () => { message = ''; switchTo(); } }, switchLabel)));
    card.querySelector('input').focus();
  };

  const askPhone = () => screen(makeForm('Send code', async (data) => {
    const result = await api('auth/request-otp/', { method: 'POST', body: { phone: data.phone }, login: false });
    message = '';
    askCode(data.phone, result.session_id);
  }, field('Mobile number', 'phone', { type: 'tel', inputmode: 'numeric', autocomplete: 'tel-national', required: true })),
  'Use user ID and password', askPassword);

  const askCode = (phone, sessionId) => screen(makeForm('Log in', async (data) => {
    const result = await api('auth/verify-otp/', { method: 'POST', body: { phone, otp: data.otp, session_id: sessionId }, login: false });
    if (result.role !== 'owner') throw new Error('Only the owner can use this panel. Use the Basant Foods app instead.');
    enter(result.tokens);
  }, h('p', {}, `Enter the 6-digit code sent to ${phone}.`),
    field('Code', 'otp', { inputmode: 'numeric', autocomplete: 'one-time-code', pattern: '[0-9]{6}', maxlength: 6, required: true })),
  'Use a different number', askPhone);

  const askPassword = () => screen(makeForm('Log in', async (data) => {
    enter(await api('auth/token/', { method: 'POST', body: { ...data, target_role: 'owner' }, login: false }));
  }, field('User ID', 'username', { autocomplete: 'username', autocapitalize: 'none', required: true }),
    field('Password', 'password', { type: 'password', autocomplete: 'current-password', required: true })),
  'Use a mobile code instead', askPhone);

  $('#app').replaceChildren(h('main', { class: 'login' }, card));
  askPhone();
}

function signOut(message) {
  session.clear();
  reload = () => {};
  if ($('#sheet').open) closeSheet();
  showLogin(message);
}

// ---------- Start ----------

const PAGES = {
  today: ['Today', todayPage], orders: ['Orders', ordersPage], schedules: ['Schedules', schedulesPage],
  customers: ['Customers', customersPage], bills: ['Bills', billsPage], products: ['Products', productsPage],
  partners: ['Partners', partnersPage], logins: ['Logins', loginsPage],
};

function showPage() {
  if (!session.get()) return;
  const key = Object.hasOwn(PAGES, location.hash.slice(1)) ? location.hash.slice(1) : 'today';
  const [title, build] = PAGES[key];
  document.title = `${title} | Basant Foods`;
  if ($('#sheet').open) closeSheet();
  document.querySelectorAll('.nav a').forEach((link) => {
    if (link.hash === `#${key}`) {
      link.setAttribute('aria-current', 'page');
      link.scrollIntoView({ block: 'nearest', inline: 'center' });
    } else link.removeAttribute('aria-current');
  });
  const main = h('main', { tabindex: '-1' });
  $('.frame main').replaceWith(main);
  build(main);
  window.scrollTo(0, 0);
  main.focus({ preventScroll: true });
}

function start() {
  if (!session.get()) { showLogin(); return; }
  $('#app').replaceChildren(h('div', { class: 'frame' },
    h('div', { class: 'side' },
      h('img', { src: 'logo.png', alt: 'Basant Foods', width: 339, height: 288 }),
      h('nav', { class: 'nav', 'aria-label': 'Pages' }, Object.entries(PAGES).map(([key, [title]]) => h('a', { href: `#${key}` }, title))),
      h('button', { type: 'button', class: 'signout', onclick: () => signOut() }, 'Log out')),
    h('main')));
  showPage();
}

window.addEventListener('hashchange', showPage);
// Coming back to the tab shows what changed meanwhile
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && session.get() && !$('#sheet').open && ['', '#today'].includes(location.hash)) reload();
});
start();
