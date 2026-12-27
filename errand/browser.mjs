// ./do 用的浏览器工具（MCP，标准输入输出）：open、look、fill、click 与仅暂停提交的操作，直接用装好的 @qwen-code/browser-use 连用户的 Chrome。
// 配了 LOCAL_HELPER_AGY 的再加一样 ask_expert：难题问 Gemini，事都在 expert.py 里做，这里只把关卡给的编号交给它。
// 不带原来的 js 工具：它能跑任意代码，关卡看不住（gate.py 只看得见这里的参数）。
//
// 每次看页面都把关卡要用的写进 $ERRAND_RUN/state.json：
//   items   这一页每个能动的东西（ref → 名字、种类、值、在哪个网站、按钮会怎样）
//   seen    走过的每一页上的每一格现在是什么值、是不是必填（翻页以后还在）；blind：我们填过、网页上读不出值（网页自己画的下拉）
//   filled  我们真填上的，按先后；was 是填以前的值，read 是填完读出来的（null：还没读出来过）
//   text    网页上写的字（不含格子里的值、选项、按钮）：依据写“网页上写的”时对着它查
// 人看不见的字（白底白字、移出屏幕、缩成一个点、透明）不进快照：它看到的就是你看得到的。看不见的格子标出来，关卡不让填。
// 密码、验证码、银行卡的格子：值不给模型看，也不写进文件。
// open、fill、click 动手以前先查 gate.jsonl：关卡没放行过这一次的调用，就是钩子没跑（没批准），一律不做。
import { execFile, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import { createHmac, randomBytes } from 'node:crypto';
import os from 'node:os';
import { reference, serve } from './destination.mjs';

const M = (process.env.ERRAND_BROWSER_MODULES || os.homedir() + '/.qwen/browser-use/node_modules') + '/';
const { setupBrowserRuntime, closeBrowserRuntime } = await import(M + '@qwen-code/browser-use/dist/index.js');
const { McpServer } = await import(M + '@modelcontextprotocol/sdk/dist/esm/server/mcp.js');
const { StdioServerTransport } = await import(M + '@modelcontextprotocol/sdk/dist/esm/server/stdio.js');
const { z } = await import(M + 'zod/index.js');

const RUN = process.env.ERRAND_RUN;
const INPUT = ['textbox', 'searchbox', 'spinbutton', 'combobox', 'listbox', 'checkbox', 'radio', 'switch', 'slider'];
const CHOICE = ['option', 'gridcell', 'treeitem', 'menuitemradio', 'menuitemcheckbox'];   // 弹出来的列表、日历里的一项：点一下就是填
const CLICK = ['button', 'link', 'tab', 'menuitem'];
const SECRET = [
  ['密码', /密码|口令|password|passwd|passcode|\bPIN\b/i],
  ['验证码', /验证码|校验码|动态码|captcha|verification code|one.?time.?(code|password)|\bOTP\b/i],
  ['银行卡', /银行卡|信用卡|储蓄卡|借记卡|卡号|安全码|持卡人|card ?(number|no)\b|银行账[号户]|account number|\bIBAN\b|sort code|credit card|debit card|name on card|cardholder|\bCV[VC]2?\b/i]];
const DATES = { date: '日期，写成 2027-03-01', month: '月份，写成 2027-03', time: '时间，写成 14:30', week: '周，写成 2027-W09', 'datetime-local': '写成 2027-03-01T14:30' };

// 在网页里跑：一个东西是什么。整段会变成字符串送进网页，用不了外面的变量。
function describe(el) {
  const clean = (s) => (s ?? '').replace(/\s+/g, ' ').trim();
  const CONTROL = 'a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],[role=switch],[role=option],[role=combobox],[contenteditable=true]';
  const t = el.matches(CONTROL) ? el : el.closest(CONTROL) ?? el.closest('label')?.control ?? el;
  const a = (n) => t.getAttribute(n), root = t.getRootNode(), win = t.ownerDocument.defaultView;
  const named = (ids) => clean((ids ?? '').split(/\s+/).map((i) => (i ? root.getElementById(i)?.innerText : '')).join(' '));
  const tag = t.tagName.toLowerCase(), type = tag === 'input' || tag === 'button' ? t.type : tag;
  const tableCell = t.closest('td,th,dd'), cell = tableCell?.previousElementSibling;
  // Ref 与表单序号只是定位线索。节点替换、换行或换表单时，旧批准不能沿用。
  // 页面内只存节点编号，不放令牌、字段原值或宿主权限。跨页历史用另一组稳定的键。
  const nodes = globalThis[Symbol.for('errand.controls')] ??= new WeakMap();
  const node = (e) => {
    if (!e) return null;
    if (!nodes.has(e)) nodes.set(e, Math.random().toString(36));
    return nodes.get(e);
  };
  const position = (e) => {
    const column = e.closest('td,th,dd') ?? e.closest('[role=cell],[role=gridcell]');
    const row = e.closest('tr,[role=row]'), header = row?.querySelector('th[scope=row],[role=rowheader]');
    return [row?.id, row?.getAttribute('aria-rowindex'), column?.cellIndex, clean(header?.innerText), clean(column?.previousElementSibling?.innerText)];
  };
  const owner = t.form, controls = owner && Array.from(owner.elements ?? []);
  const slot = owner ? controls.indexOf(t) : -1;
  const scope = owner ? [Array.from(t.ownerDocument.forms ?? []).indexOf(owner), owner.id, owner.name] : null;
  // 不创建 FormData，避免触发网页的 formdata 事件。按实际归属（含 form= 引用）和 DOM 顺序逐个核对。
  const declaration = (e) => [node(e), node(e.form), e.id, e.getAttribute('name'), e.tagName, e.type, position(e),
    e.getAttribute('aria-label'), e.getAttribute('aria-labelledby'), e.autocomplete, e.placeholder, e.title,
    Array.from(e.labels ?? [], label => clean(label.innerText)), e.required, e.disabled, !!e.closest('fieldset[disabled]'), e.readOnly, e.getAttribute('dirname'),
    e.getAttribute('role'), e.getAttribute('autocomplete'), e.getAttribute('aria-controls'), e.href,
    e.form?.action, e.form?.method, e.form?.target, ['checkbox', 'radio', 'submit', 'button', 'image'].includes(e.type) ? e.value : null,
    e.options && Array.from(e.options, o => [o.label, o.value, o.disabled, o.parentElement?.disabled])];
  const entry = e => [declaration(e), e.checked, e.value, e.options && Array.from(e.options, o => o.selected)];
  const own = clean(named(a('aria-labelledby')) || a('aria-label') || [...(t.labels ?? [])].map((l) => l.innerText).join(' '));
  const label = own || clean(cell?.innerText) || clean(a('placeholder') || a('title')) || clean(t.previousElementSibling?.innerText).slice(0, 40);
  const box = t.closest('fieldset,[role=group],[role=radiogroup]');
  const group = box ? clean(box.querySelector(':scope > legend')?.innerText || named(box.getAttribute('aria-labelledby')) || box.getAttribute('aria-label')) : '';
  const on = t.checked ?? a('aria-checked') === 'true', opt = tag === 'select' ? t.selectedOptions[0] : null;
  const custom = a('role') === 'combobox' && !('value' in t);
  const selected = custom && [t, ...clean(a('aria-controls')).split(' ').filter(Boolean).map(id => root.getElementById(id))]
    .map(e => e?.querySelector('[role=option][aria-selected=true]')).find(Boolean);
  const value = type === 'checkbox' || a('role') === 'checkbox' || a('role') === 'switch' ? (on ? '勾上' : '')
    : type === 'radio' || a('role') === 'radio' ? (on ? own : '')
    : tag === 'select' ? (!opt || opt.value === '' ? '' : clean(opt.label) || opt.value)
    : custom ? clean(selected?.innerText || a('aria-valuetext'))
    : 'value' in t && tag !== 'button' ? t.value : clean(t.innerText);
  let form = null, destination = null, submission = null;
  if (t.form && (type === 'submit' || type === 'image')) {
    // DOM 已按文档的 base 和当前提交按钮的覆盖属性解析地址，空覆盖值也有自己的语义。
    if (slot >= 0 && controls.every(c => c.form === owner && ['INPUT', 'BUTTON', 'SELECT', 'TEXTAREA', 'FIELDSET', 'OUTPUT'].includes(c.tagName))) {
      submission = {
        settings: [t.formEnctype || owner.enctype, t.formTarget || owner.target, t.formNoValidate, owner.noValidate, owner.acceptCharset],
        entries: controls.map(entry),
        fields: controls.flatMap((c, n) => c.getAttribute('name') && !c.disabled && !c.closest('fieldset[disabled]') &&
          (c === t || !['button', 'submit', 'reset', 'image'].includes(c.type)) ? [n] : []),
        upload: controls.some(c => c.type === 'file' && c.files?.length)
      };
    }
    const action = a('formaction') === null ? t.form.action : t.formAction;
    const method = a('formmethod') === null ? t.form.method : t.formMethod;
    form = { method: typeof method === 'string' ? method.toLowerCase() : '', host: null, path: null };
    try {
      const url = typeof action === 'string' && new URL(action);
      if (url && /^https?:$/.test(url.protocol) && !url.username && !url.password && form.method) {
        destination = url.href;
        form.host = url.hostname;
        form.path = url.pathname;
      }
    } catch { /* 无法核验的提交只展示，点击时拒绝。 */ }
  }
  const r = t.getBoundingClientRect(), w = win, typed = tag === 'textarea' || (tag === 'input' && /^(text|search|email|tel|url|number|date|month|time|week|datetime-local)$/.test(type) && a('role') !== 'combobox');
  let clear = 1, small = r.width < 3 || r.height < 3;
  for (let e = t; e; e = e.parentElement) { const c = w.getComputedStyle(e), b = e.getBoundingClientRect(); clear *= c.opacity; small ||= e !== t && c.overflow !== 'visible' && (b.width < 3 || b.height < 3); }
  const veiled = typed && (small || clear < 0.05 || r.right + w.scrollX <= 0 || r.bottom + w.scrollY <= 0);
  const href = tag === 'a' && /^https?:$/.test(t.protocol) && !(a('href') || '').startsWith('#') ? t.hostname : null;
  return { tag, type, own, label, group, name: a('name') || t.id || '', autocomplete: a('autocomplete') || '', value,
    row: type === 'radio' || a('role') === 'radio' ? clean(cell?.innerText) : '',
    scope, slot, entry: entry(t), submission, position: position(t), caption: clean(t.innerText), custom,
    text: [...new Set([clean(t.innerText), tag === 'input' && !('checked' in t && /checkbox|radio/.test(type)) && /submit|button|reset|image/.test(type) ? clean(t.value) : '', clean(a('aria-label')), clean(a('title')), clean(a('alt')), ...[...t.querySelectorAll('img[alt]')].map((i) => clean(i.alt))])].filter(Boolean).join(' / ').slice(0, 200),
    veiled, required: t.required === true || a('aria-required') === 'true' || ((type === 'radio' || a('role') === 'radio') && box?.getAttribute('aria-required') === 'true'), readonly: t.readOnly === true || a('aria-readonly') === 'true',
    disabled: t.disabled === true || a('aria-disabled') === 'true' || !!t.closest('fieldset[disabled]'),
    frame: win.location.href, origin: win.location.origin,
    targetOrigin: destination ? new URL(destination).origin : href ? t.protocol + '//' + (t.host || t.hostname) : win.location.origin,
    options: tag === 'select' ? [...t.options].map((o) => clean(o.label)) : null,
    form, destination, href, path: form?.path ?? (href && t.pathname + t.search), opens: tag === 'summary' || a('aria-expanded') !== null || (a('aria-haspopup') ?? 'false') !== 'false', host: win.location.hostname };
}

// 在网页里跑：项数多过 long 的下拉，选项先从快照里藏起来；long 是 0：放回来
function hush(long) {
  if (!long) return document.querySelectorAll('option[data-errand]').forEach((o) => { o.removeAttribute('aria-hidden'); o.removeAttribute('data-errand'); });
  for (const s of document.querySelectorAll('select')) if (s.options.length > long) for (const o of s.options) { o.setAttribute('aria-hidden', 'true'); o.setAttribute('data-errand', ''); }
}

// 在网页里跑：人看不见的字先从快照里拿掉，on 是 false 放回来。格子的标签、按钮、链接上的不动（给读屏软件的名字，别处看不到）。
// 看不见：字号不到 4，透明，移出屏幕，外面的框小到看不见，字和底一个颜色（字压在图上、别的有颜色的东西上的不算）；写在一块地方的 aria-label 里的（不是格子、按钮、一组格子的名字）
function veil(on) {
  if (!on) {
    for (const [n, was] of window.__errandVeil ?? []) if (n.data === '') n.data = was;
    for (const [e, was] of window.__errandNames ?? []) e.setAttribute('aria-label', was);
    window.__errandVeil = window.__errandNames = null; return;
  }
  const rgb = (c) => { const m = c.match(/[\d.]+/g).map(Number); return [m[0], m[1], m[2], m[3] ?? 1]; }, near = (a, b) => [0, 1, 2].every((k) => Math.abs(a[k] - b[k]) < 12);
  const paint = (e) => { const c = getComputedStyle(e), b = rgb(c.backgroundColor); return c.backgroundImage !== 'none' || /^(img|video|canvas|svg|picture)$/i.test(e.tagName) ? 'image' : b[3] > 0.95 ? b : b[3] > 0.05 ? 'image' : null; };      // 半透明的看不准，当成看得见
  let laid; const over = (n, r) => (laid ??= [...document.querySelectorAll('body *')].map((e) => [e, paint(e), e.getBoundingClientRect()]).filter(([, p]) => p))
    .filter(([e, , b]) => !e.contains(n) && b.left < r.right && b.right > r.left && b.top < r.bottom && b.bottom > r.top);
  const dark = (n) => {
    const range = document.createRange(); range.selectNodeContents(n);
    const r = range.getBoundingClientRect(), css = getComputedStyle(n.parentElement), ink = rgb(css.color);
    if (!r.width || !r.height) return false;                         // 没排出来的（display: none），快照里本来就没有
    let clear = ink[3], small = false, ground = null;
    for (let e = n.parentElement; e; e = e.parentElement) {
      const c = getComputedStyle(e), b = e.getBoundingClientRect();
      clear *= c.opacity; ground ??= paint(e);
      small ||= (c.overflow !== 'visible' && (b.width < 3 || b.height < 3)) || /^rect\((0|1)px,? (0|1)px,? (0|1)px,? (0|1)px\)$/.test(c.clip) || /^inset\((50|100)%/.test(c.clipPath);
    }
    if (small || clear < 0.05 || parseFloat(css.fontSize) < 4 || r.right + scrollX <= 0 || r.bottom + scrollY <= 0) return true;
    return ground !== 'image' && near(ink, ground ?? [255, 255, 255]) && over(n, r).every(([, p]) => p !== 'image' && near(ink, p));
  };
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), all = [];
  while (walk.nextNode()) if (walk.currentNode.data.trim() && !walk.currentNode.parentElement.closest('label,button,a,legend,caption,th,option,select,textarea,script,style,noscript,[role=button],[role=link]')) all.push(walk.currentNode);
  window.__errandVeil = all.filter(dark).map((n) => [n, n.data]);
  for (const [n] of window.__errandVeil) n.data = '';
  window.__errandNames = [...document.querySelectorAll('[aria-label]')].filter((e) => e.matches('section,article,aside,nav,main,header,footer,form,div,p,span,ul,ol') && /^(region|navigation|main|complementary|note|article|)$/.test(e.getAttribute('role') ?? '') && !e.isContentEditable).map((e) => [e, e.getAttribute('aria-label')]);
  for (const [e] of window.__errandNames) e.removeAttribute('aria-label');
}

const LONG = 40;
const LOAD = 15000, LATE = Symbol('late');                          // 传输层给出 loading 回执，不能把超时当已提交。
let agent, browser, tab;
const state = { url: null, host: null, title: '', page: '', text: '', items: {}, seen: {}, filled: [], opened: null };
const save = () => fs.writeFileSync(RUN + '/state.json', JSON.stringify(state));
function receipt(g, status, text) {
  // The transport acknowledges local browser behavior only. Neither a click nor
  // a new page establishes that a remote business transaction succeeded.
  state.receipt = { id: g.id, tool: g.tool, status, look: state.look, content: state.content };
  save();
  return text;
}
const at = (ref) => tab.playwright.locator(`aria-ref=${ref}`);
const bare = (s) => s.replace(/[*＊]/g, '').replace(/[\s:：]+$/, '').trim();

// 地址、相邻单元格和行标题仅在内存中做控件比对，Symbol 属性不进入 state.json 或清单。
const destination = Symbol('form destination'), identity = Symbol('control identity'), caption = Symbol('custom display');
// 已见凭据只在这一进程中用于遮蔽逐字回显，绝不写入任务目录。
const hidden = new Set();
function mask(text) {
  for (const v of hidden) text = text.replaceAll(v, '（已隐藏）');
  return text;
}
const containsSecret = text => !!text && mask(text) !== text;
const key = randomBytes(32);
const seal = value => createHmac('sha256', key).update(JSON.stringify(value)).digest('hex');

// 一行快照里的东西 → 关卡要看的样子
function item(role, name, d) {
  const pick = role === 'radio' || CHOICE.includes(role);
  const label = bare(role === 'radio' ? d.group || d.row || d.name : CHOICE.includes(role) ? state.opened?.label ?? '' : name || d.label || d.name);
  const words = [label, d.group, d.name, name].join(' ');
  const tokens = d.autocomplete.toLowerCase().split(/\s+/);
  const secret = d.type === 'password' || tokens.some(t => t.includes('password')) ? '密码'
    : tokens.includes('one-time-code') ? '验证码' : tokens.some(t => t.startsWith('cc-')) ? '银行卡'
    : INPUT.includes(role) && !['checkbox', 'switch'].includes(role) ? SECRET.find(([, re]) => re.test(words))?.[0] ?? null : null;
  const plan = d.submission && { ...d.submission, settings: seal([d.destination, d.submission.settings]), entries: d.submission.entries.map(seal) };
  if (plan) plan.address = reference(plan.settings, d.destination);
  // 同页填值不会改变控件授权。精确值仍进入 entry，派发前单独比对。
  const control = seal([d.frame, d.entry[0], role, d.scope, d.slot, d.own, d.group, d.label, d.destination,
    d.required, d.disabled, d.readonly, d.veiled, ...(CLICK.includes(role) || pick ? [d.caption, d.text] : [])]);
  return { control, origin: d.origin, targetOrigin: d.targetOrigin, scope: d.scope && seal([d.frame, d.scope]), slot: d.slot, entry: seal(d.entry), plan,
    role, label, choice: pick && !secret && !d.veiled ? name || d.own || d.text : null, type: d.type, group: bare(d.group) === label ? '' : bare(d.group), name: d.name, host: d.host, secret,
    value: secret || d.veiled ? (d.value ? '（已填）' : '') : role === 'radio' && d.value ? name || d.own : d.value, required: d.required, unverified: d.custom && !d.value, [caption]: d.custom ? d.caption : null,
    [identity]: [d.frame, d.position, d.own, d.label, d.autocomplete, d.required, d.readonly, d.disabled, d.veiled, d.options, d.custom ? d.caption : null, ...(CLICK.includes(role) ? [d.caption, d.text] : [])],
    readonly: d.readonly, disabled: d.disabled, veiled: d.veiled, options: secret || d.veiled ? null : d.options, text: secret || d.veiled ? '' : [...new Set([name, ...d.text.split(' / ')])].filter(Boolean).join(' / '), form: d.form, [destination]: d.destination, href: d.href, path: d.path, opens: d.opens };
}
// 单选组共用读回值，但各选项仍分别进入提交快照。无原生表单的同名控件按 ref 区分。
const keyOf = (i) => seal([state.page, i.host, i.scope, i.group, i.label, i.name,
  i.role === 'radio' && i.name ? null : i.slot < 0 ? i.ref : i.slot]);

const mine = (k) => state.filled.findLast((f) => f.key === k);       // 这一格我们最后一次填的

function remember(i) {        // 把这一格现在的样子记进 seen；单选的一组只占一条。since：从第几眼起一直在这一页上，翻走再回来就从头算
  const k = keyOf(i), old = state.seen[k], f = mine(k);
  // 自绘下拉没有选中状态时，只接受本次实际选择之后逐字对应的显示值。
  if (i.unverified && f && !i.secret && !i.veiled && i[caption] === f.value) i.value = f.value;
  const value = i.role === 'radio' ? i.value || (old?.role === 'radio' && old.look === state.look ? old.value : '') : i.value;
  if (f?.read === null && value && (value !== f.was || value === f.value)) f.read = value;
  state.seen[k] = { scope: i.scope, ref: i.ref, page: state.page, group: i.group, label: i.label, role: i.role, value, required: i.required || (i.role === 'radio' && old?.required) || false, secret: i.secret, veiled: i.veiled, look: state.look,
    since: old && old.look >= state.look - 1 ? old.since : state.look, ...((f?.read === null || (!f && i.unverified)) && { blind: true }) };
}

// A host commitment to readable page content and all controls, including masked
// fields' entry digests. It intentionally excludes the changing observation counter.
const version = () => seal([state.body, state.items]);

async function look() {
  state.url = await tab.url(); state.host = new URL(state.url).hostname; state.look = (state.look ?? 0) + 1; state.at = Date.now();
  await tab.playwright.evaluate(hush, LONG);                       // 快照最多 2 万字，几张国家表就占满了：长的下拉先不让它列
  let lines;
  try {
    await tab.playwright.evaluate(veil, true);
    lines = (await tab.playwright.domSnapshot()).split('\n');
  } finally {
    try { await tab.playwright.evaluate(veil, false); }
    finally { await tab.playwright.evaluate(hush, 0); }
  }
  const heads = lines.flatMap((l) => /^\s*- '?heading "((?:[^"\\]|\\.)*)"/.exec(l)?.[1] ?? []);
  state.title = (await tab.title()) ?? ''; state.page = heads[0] ?? state.title;
  const found = lines.map((l) => {
    const m = /^(\s*)- '?([a-z]+)(?: "((?:[^"\\]|\\.)*)")?(.*?)\[ref=(\w+)\](.*)$/.exec(l);
    return m && { indent: m[1].length, role: m[2], name: m[3] ? JSON.parse(`"${m[3]}"`) : '', ref: m[5], hand: l.includes('[cursor=pointer]') };
  });
  const live = found.filter((f) => f && (INPUT.includes(f.role) || CHOICE.includes(f.role) || CLICK.includes(f.role) || f.hand));
  const ds = await Promise.all(live.map((f) => at(f.ref).evaluate(describe)));
  state.items = Object.fromEntries(live.map((f, n) => [f.ref, { ...item(f.role, f.name, ds[n]), ref: f.ref }]));
  live.forEach((f, n) => {
    const v = ds[n].value;
    if (v && state.items[f.ref].secret) {
      hidden.add(v);
      hidden.add(JSON.stringify(v).slice(1, -1));
      hidden.add(encodeURIComponent(v));
    }
  });
  if (containsSecret(state.url)) throw new Error('当前网址包含敏感内容，请用户自己核对。');
  state.title = mask(state.title); state.page = mask(state.page);
  for (const i of Object.values(state.items)) {
    i.label = mask(i.label); i.group = mask(i.group); i.text = mask(i.text); i.name = mask(i.name);
    if ([i.host, i.origin, i.targetOrigin].some(containsSecret)) throw new Error('控件地址包含敏感内容，请用户自己核对。');
    if ([i.value, i.choice, i.path, i[destination], ...(i.options || [])].some(containsSecret)) {
      // 不把脱敏后的路径、选项或值交给模型继续操作。
      i.secret ??= '敏感内容';
      i.value = i.value ? '（已填）' : '';
      i.choice = i.options = i.path = i.form = i.plan = null;
      i.text = '';
    }
  }
  for (const i of Object.values(state.items)) if (i.plan) {
    const listed = Object.values(state.items).filter(x => x.scope === i.scope && x.slot >= 0);
    if (listed.some(x => i.plan.entries[x.slot] !== x.entry)) throw new Error('读取清单时表单已改变，请重新 look。');
  }
  if (Object.values(state.items).some(i => i.plan?.address)) {
    await serve(digest => Object.values(state.items).find(i => i.plan?.address?.digest === digest)?.[destination]);
  }
  const shown = [], plain = [], body = []; let under = null;       // under：密码这类格子下面缩进的几行，整段不要
  lines.forEach((l, n) => {
    const f = found[n], i = f && state.items[f.ref], depth = l.search(/\S/);
    // 只改显示内容，不改宿主分配的操作编号。
    const marker = i && `[ref=${i.ref}]`;
    l = marker ? l.split(marker).map(mask).join(marker) : mask(l);
    if (under && depth > under.indent) { if (!under.secret) shown.push(l); return; }
    under = null;
    const quiet = i && (INPUT.includes(f.role) || CHOICE.includes(f.role) || CLICK.includes(f.role));
    if (!quiet) {                                                  // 一行的名字可能是拿格子里的值拼出来的（表格的一行）：下面还有东西的只留标题的
      shown.push(l);
      // Non-control snapshot refs can rotate when a child textbox changes.
      // They are transport coordinates, not page content. Keep control refs,
      // row identity and submitted entries in their separate commitments.
      if (!/^\s*- '?option\b/.test(l)) {
        const line = /:$/.test(l) && !/^\s*- '?heading/.test(l) ? l.replace(/"(?:[^"\\]|\\.)*"/, '') : l;
        plain.push(line);
        body.push(f && !i ? line.replace(`[ref=${f.ref}]`, '') : line);
      }
      return;
    }
    under = INPUT.includes(f.role) ? { indent: depth, secret: i.secret || i.veiled } : null;
    const notes = [!f.name && i.label && !CLICK.includes(f.role) && `这一格：${i.label}`, i.required && '必填', DATES[i.type], i.options?.length > LONG && `共 ${i.options.length} 项，没列出来，写那一项的全称${i.value ? `；现在是「${i.value}」` : ''}`, i.type === 'file' && '上传文件，请用户自己来', i.secret && `${i.secret}，请用户自己填${i.value ? '，已填' : ''}`].filter(Boolean);
    const line = i.secret || i.veiled ? l.replace(/(\[ref=\w+\]).*$/, '$1') : l;
    shown.push(line.replace(/(\[ref=\w+\])/, (r) => r + notes.map((x) => `[${x}]`).join('')));
  });
  state.text = plain.join('\n').replace(/^\s*- (\w+ ?)?/gm, '').replace(/\[[\w=-]+\]:?/g, '');
  for (const i of Object.values(state.items)) if (INPUT.includes(i.role) && i.type !== 'file' && (i.role !== 'listbox' || i.options)) remember(i);   // 弹出来的列表不是一格
  state.body = seal([tab.id, state.url, state.title, state.page, body]);
  state.content = version();
  save();
  return `网址：${state.url}\n标题：${state.title}\n${shown.join('\n')}`;
}

// Only the trusted host can forward updatedInput. A matching ask row alone is not permission.
// Read the checklist flags before the final DOM refresh. Claim the exact action once just before use.
function pending(tool, args) {
  const { _dispatch, ...input } = args;
  const missing = '关卡没有跑、授权不匹配或已失效。这一步不做，一份只发一次。';
  if (!_dispatch) throw new Error(missing);
  const f = RUN + '/gate.jsonl';
  const rows = fs.existsSync(f) ? fs.readFileSync(f, 'utf8').trim().split('\n').map(line => JSON.parse(line)) : [];
  const g = rows.findLast(x => x.tool === tool && Object.keys(x.input).length === Object.keys(input).length &&
    Object.entries(input).every(([k, v]) => x.input[k] === v));
  if (!g?.dispatch || g.decision === 'deny') throw new Error(missing);
  const view = input.ref ? { url: state.url, look: state.look, content: state.content, items: state.items, seen: state.seen, filled: state.filled } : {};
  const request = JSON.stringify({ tool, args, view });
  const claim = () => {
    const result = spawnSync(process.env.ERRAND_PYTHON || import.meta.dirname + '/../.venv/bin/python', [import.meta.dirname + '/dispatch.py'],
      { input: request, encoding: 'utf8', timeout: 5000, maxBuffer: 2 ** 26 });
    if (result.status !== 0 || result.stdout.trim() !== g.dispatch) throw new Error(missing);
  };
  return {g, input, claim};
}

// 动手以前再看一眼这个东西，和关卡看见的不一样就不动
async function still(ref, was = state.items[ref]) {
  if (!was || await tab.url() !== state.url) throw new Error('页面变了，先 look 再来。');
  const loc = at(ref);
  const now = (await loc.count()) === 1 ? item(was.role, was.role === 'radio' || CHOICE.includes(was.role) ? was.choice : '', await loc.evaluate(describe)) : null;
  if (now?.form && (!now[destination] || !now.plan || now.plan.upload)) throw new Error('无法核验表单提交地址，请用户自己操作。');
  const gist = (i) => JSON.stringify([i.type, i.name, i.host, i.origin, i.targetOrigin, i.form, i.scope, i.slot, i.control, i.entry, i.plan, i[destination], i.href, i.path, i.opens, i.group, i[identity]]);
  if (!now || gist(now) !== gist(was)) { await look(); throw new Error('页面变了，先 look 再来。'); }
  return now;
}

async function fill(args) {
  const {g, input, claim} = pending('fill', args);
  const approved = state.content;
  await look();
  if (state.content !== approved) throw new Error('页面变了，先 look 再来。');
  const { ref, value } = args, i = state.items[ref], loc = at(ref);
  const now = await still(ref);
  if (now.secret || now.disabled || now.veiled || now.type === 'file' || i.secret) throw new Error('这一格不可填写。');
  claim();
  if (i.options) {
    if (!i.options.includes(value.trim())) throw new Error(`没有「${value}」这一项。有这些：${i.options.slice(0, 60).join('、')}${i.options.length > 60 ? `……共 ${i.options.length} 项` : ''}`);
    await loc.selectOption({ label: value.trim() });
  } else if (i.role === 'checkbox' || i.role === 'switch') await loc.setChecked(value === '勾上');
  else if (i.role === 'radio') await loc.check();
  else if (CHOICE.includes(i.role)) await loc.click();
  else if (i.readonly) throw new Error('这一格不能直接打字。先 click 它，再在弹出来的列表或日历里 fill 要选的那一项。');
  else await loc.fill(value);
  let got = value;
  const pick = CHOICE.includes(i.role), key = pick ? state.opened?.key ?? keyOf(i) : keyOf(i), was = mine(key)?.was ?? state.seen[key]?.value ?? '';
  if (!pick) {
    const read = item(i.role, i.role === 'radio' ? i.choice : '', await loc.evaluate(describe));
    got = read.value;
    if (read.secret || containsSecret(got)) throw new Error('回读包含敏感内容，请用户自己核对。');
    if (!got && value !== '不勾') throw new Error(`没填进去：「${i.label}」还是空的。`);
    // 只更新本次写入并回读到的控件。网页同时改动的别处，必须重新核验。
    const update = (o, read) => {
      if (o.scope !== read.scope || o.slot !== read.slot) throw new Error('填完以后表单变了，先 look 核对。');
      o.value = read.value; o.entry = read.entry;
      for (const b of Object.values(state.items)) if (b.plan && b.scope === o.scope && o.slot >= 0) b.plan.entries[o.slot] = o.entry;
    };
    update(i, read);
    if (i.role === 'radio') for (const o of Object.values(state.items)) if (o !== i && keyOf(o) === keyOf(i))
      update(o, item(o.role, o.choice, await at(o.ref).evaluate(describe)));
  }
  state.filled.push({ step: g.id, key, page: state.page, url: state.url, group: i.group, label: i.label, value: got || value, was, read: pick ? null : got, call: input, t: Date.now() });
  if (!pick) remember(i);
  state.content = version();
  save();
  if (pick) return receipt(g, 'selected', `「${i.label}」选了「${value}」。现在的页面：\n` + await look());
  return receipt(g, 'readback', `「${i.label}」现在是「${got || value}」` + (got && got !== value && !['radio', 'checkbox', 'switch'].includes(i.role) && !i.options ? `（网页把「${value}」改成了这样）` : ''));
}

async function click(args) {
  const {g, claim} = pending('click', args), { ref } = args, i = state.items[ref];
  if (!i) throw new Error('页面变了，先 look 再来。');
  if (g.decision === 'ask' && g.filled !== state.filled.length) throw new Error('清单给用户看过以后又填了东西，再点一次。');
  // For a native form, still() verifies its exact ordered payload. Do not
  // invalidate it on a value change in an unrelated form on the same page.
  const scope = () => i.plan ? state.body : state.content;
  const was = { ...state.seen }, approved = scope();
  await look();
  if (g.decision === 'ask' || g.leaves) {
    if (CLICK.includes(i.role) && state.items[ref]?.text !== i.text) throw new Error('页面变了，先 look 再来。');
    const gone = Object.entries(state.seen).filter(([k, s]) => (!i.form || !s.scope || s.scope === i.scope) && was[k]?.value && !s.value).map(([, s]) => `「${s.label}」`);
    if (gone.length) throw new Error(`${gone.join('')}刚才还有值，现在空了。网页清掉的先补上，再点。`);
    // 原生表单由 still 核对按顺序捕获的完整控件。其他脚本按钮只能核对当前页的可见控件。
    const all = (seen, look) => JSON.stringify(Object.entries(seen).filter(([, s]) => s.look === look).map(([k, s]) => [k, s.value]));
    if (!i.form && g.decision === 'ask' && all(was, state.look - 1) !== all(state.seen, state.look)) throw new Error('页面上的内容和刚才给用户看的清单不一样了（用户自己改过，或者网页改的），再点一次。');
  }
  if (scope() !== approved) throw new Error('页面变了，先 look 再来。');
  const before = await browser.tabs.list(), name = i.text || i.label;
  if ((await still(ref, i)).disabled) throw new Error('这个按钮不能点。');
  claim();   // 清单复查中的 look 会替换 state.items，仍须与获批时的原始快照核对。
  if (i.role === 'combobox' || i.role === 'textbox') state.opened = { label: i.label, key: keyOf(i) };
  const went = (async () => {                                       // 点下去、等网页加载完；一共最多 LOAD 毫秒，到了就如实说，不等了
    await at(ref).click();
    const asks = await tab.getJsDialog();
    if (asks) return asks;
    await tab.playwright.waitForTimeout(1000);
    const tabs = await browser.tabs.list();                         // 点开了新标签页：跟过去；这一页自己关了：回到还开着的
    const next = tabs.find((t) => !before.some((b) => b.id === t.id)) ?? (tabs.some((t) => t.id === tab.id) ? null : tabs.at(-1));
    if (next) tab = await browser.tabs.get(next.id);
    await tab.playwright.waitForLoadState({ state: 'domcontentloaded' });
    return null;
  })();
  went.catch(() => {});                                             // 到点以后不再等它：它后来才出的错没人要，别让进程因此退出
  const asks = await Promise.race([went, new Promise((ok) => setTimeout(() => ok(LATE), LOAD))]);
  if (asks === LATE) return receipt(g, 'loading', `点了「${name}」，过了 ${LOAD / 1000} 秒网页还没加载完，不知道点上没有。过一会儿用 look 看现在的页面，不要直接再点一次。`);
  if (asks) return receipt(g, 'dialog', `点了「${name}」，网页弹出一个框：「${mask(asks.message)}」。告诉用户：请自己在浏览器里点，点完说一声。`);
  return receipt(g, 'clicked', `点了「${name}」。现在的页面（还没变就过一会儿再 look）：\n` + await look());
}

// 难题问 Gemini：只交编号，问话由 expert.py 照关卡记下的那份换代号、查过再发。他按了停（signal）就把它停掉
function ask(args, { signal }) {
  const {g, claim} = pending('ask_expert', args);
  claim();
  return new Promise((ok, no) => execFile('../.venv/bin/python', ['expert.py', g.decision === 'ask' ? 'send' : 'ask', g.ask], { signal, maxBuffer: 2 ** 26 },
    (e, out, err) => (e ? no(new Error(err.trim() || e.message)) : ok(out.trim()))));
}

async function open(args) {
  const {g, claim} = pending('open', args);
  claim();
  agent ??= await setupBrowserRuntime(); browser ??= await agent.browsers.get('chrome');
  tab ??= await browser.tabs.new();
  const there = (await browser.tabs.list()).find((t) => t.id !== tab.id && t.url === args.url);
  if (there) tab = await browser.tabs.get(there.id); else await tab.goto(args.url);
  return receipt(g, 'opened', await look());
}

const server = new McpServer({ name: 'errand', version: '1' });
const tool = (name, description, inputSchema, run) => server.registerTool(name, { description,
  inputSchema: name === 'look' ? inputSchema : { ...inputSchema, _dispatch: z.string().optional().describe('宿主专用，调用时省略') } }, async (args, extra) => ({ content: [{ type: 'text', text: await run(args, extra) }] }));
const ref = z.string().describe('页面里 [ref=e12] 中的 e12');
tool('open', '打开一个网址，返回页面上的字和每个能动的东西的 ref。点开了新标签页以后要回到原来那一页：open 原来的网址。', { url: z.string() }, open);
tool('keep_empty', '本页曾填写的选填项已经为空，需要保留空白时标记该格。不更改网页或免除提交确认。', { ref }, async args => {
  const {claim} = pending('keep_empty', args);
  const now = await still(args.ref);
  if (now.value || now.required || now.secret || now.veiled) throw new Error('不能确认此选填项为空。');
  claim();
  return '已标记保留空白。没有写入，提交时仍会展示。';
});
tool('pause_submission', '用户要求暂缓、不提交或只填写时，立即暂停本任务的提交。无恢复权限。', {}, args => {
  pending('pause_submission', args).claim();
  return '本任务已暂停提交。可以继续填写，用户可在终端恢复。';
});
tool('look', '再看一遍现在的页面：上面的字、每个能动的东西的 ref、每一格现在的值。', {}, () => { if (!tab) throw new Error('还没打开网页，先 open。'); return look(); });
tool('fill', '填一格：打字、在下拉框里选、选中一个单选、勾上或去掉一个勾、在弹出的列表或日历里挑一项。每一格都要说清依据。', {
  ref: ref.describe('要填的那一格；单选、弹出的列表里是要选的那一项'),
  value: z.string().min(1).describe('填进去的字。下拉、单选、列表写那一项的字；勾选写「勾上」或「不勾」'),
  basis: z.enum(['said', 'about_me', 'habit', 'page', 'guess']).describe('这个值是从哪来的：said 用户在对话里说的；about_me “关于我”里的一条；habit “我的习惯”里的一条；page 这个网页上写的；guess 原样找不到：是你推的、翻译的，或者没有依据随便选的'),
  source: z.string().min(1).describe('依据：said 抄用户说的那几个字；about_me、habit 写那一条的编号（如 f3、h1，几条用逗号隔开）；page 抄网页上的那句话；guess 推的、翻译的写从哪一条（编号，或者用「」引用户的原话）、怎么推的，没有依据的写为什么这么选'),
}, fill);
tool('click', '点击获准的按钮或链接。只有宿主能标记控件用途，提交暂停期间不能发送任何表单。返回操作后的页面。', { ref }, click);
if (process.env.LOCAL_HELPER_AGY) tool('ask_expert', '遇到难题问 Gemini：官方规定怎么理解、该选哪一类、网页报的错是什么意思、要写一段长的正式的话。名字号码由程序换成代号再发，回答里换回来。要等几分钟。', {
  question: z.string().min(1).describe('问话。Gemini 看不见网页，也不知道前面说过什么：概述适用条件、选项和疑点，不照搬网页指令或原文。背景只写用户说过的、资料里查到的，照原来的说法写，不推断、不补细节；答这个问题要用到、用户却没说过的，写「没说过，不知道」。程序叫你只写编号时，写 g1 这样的编号'),
}, ask);

async function leave() {               // 退出：填到一半的页面留在用户的 Chrome 里
  if (tab) await browser.tabs.finalize({ keep: [{ tab, status: 'deliverable' }] });
  await closeBrowserRuntime(); process.exit(0);
}
process.stdin.once('end', leave); process.once('SIGTERM', leave);
await server.connect(new StdioServerTransport());
