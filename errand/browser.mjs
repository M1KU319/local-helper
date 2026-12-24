// ./do 用的浏览器工具（MCP，标准输入输出）：open、look、fill、click 四样，直接用装好的 @qwen-code/browser-use 连用户的 Chrome。
// 配了 LOCAL_HELPER_AGY 的再加一样 ask_expert：难题问 Gemini，事都在 expert.py 里做，这里只把关卡给的编号交给它。
// 不带原来的 js 工具：它能跑任意代码，关卡看不住（gate.py 只看得见这里的参数）。
//
// 每次看页面都把关卡要用的写进 $ERRAND_RUN/state.json：
//   items   这一页每个能动的东西（ref → 名字、种类、值、在哪个网站；按的东西再加：在不在表单里、是不是真链接和它的地址、那张表单里说按下去会怎样的几句）
//   heads   这一页的大标题（h1、h2）
//   seen    走过的每一页上的每一格现在是什么值、是不是必填（翻页以后还在）；blind：我们填过、网页上读不出值（网页自己画的下拉）
//           名字一样的几格（两位旅客两个「姓名」）各是各的，nth 是写给人看的「（第 2 个）」，照页上的先后；删掉一行，后面的往前顶
//   filled  我们真填上的，按先后；was 是填以前的值，read 是填完读出来的（null：还没读出来过）；gone：那一行后来被网页删掉了
//   terms   这一页上说钱的句子：带钱数的、不退不改、会扣款、自动续费的（倒计时的数字换成「…」）
//   text    网页上写的字（不含格子里的值、选项、按钮）：依据写“网页上写的”时对着它查
// 人看不见的字（白底白字、移出屏幕、缩成一个点、透明）不进快照：它看到的就是你看得到的。看不见的格子标出来，关卡不让填。
// 密码、验证码、银行卡的格子：值不给模型看，也不写进文件。
//
// 什么时候才动网页：
//   · 关卡放行一次就给一个号（pass，钩子加进这一次调用的参数里，模型看不见）。open、fill、click、ask_expert 动手以前拿号去 gate.jsonl 里找那一行：
//     没有号就是钩子没跑（没批准），不做；号用掉就记进 used.jsonl，同一个号第二次不做；真要动网页了再记一行（hand），没点上的再记一行（missed）。
//   · 那一行里记着关卡看的是哪一页、哪个东西（saw）。动手以前在网页上再看一眼，不是那一页、那个东西了就不动；停下来问过他的，
//     整张清单、说钱的句子、焦点、弹出来的框也要和他看的时候一样。
//   · 点一个真链接（<a href> 去另一个地址、自己身上没有 onclick），关卡没停下来问的，不在网页上按它，直接去那个地址：网页的脚本接不到这一下。他点了头的才真按。
//   · 动网页的一个一个来。他按了停，或者点一下到了 LOAD 毫秒，这一次就作废（alive 变成 false）：它后面的每一步先看自己作废没有，
//     作废了什么都不再碰——不点、不换标签页、不写 state.json。真正点的那一下自己的时限更短（PRESS），所以到点的时候要么点下去了，要么确定没点。
//     只有点一下有 LOAD 这个时限。点以前再看的那一眼、open、look、fill 这里没有另设：浏览器那边没报错、他也没按停，就一直等着。
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';

const M = os.homedir() + '/.qwen/browser-use/node_modules/';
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

// 网页上的字都从这里过：只要前 n 个字，按整个字数，表情不切成半个；网页上本来就坏的半个字、\0 去掉——写不进文件、总账不收，这一页就走不下去了
const whole = (s, n) => (n ? [...s.slice(0, 2 * n)].slice(0, n).join('') : s).replace(/\p{Surrogate}|\0/gu, '');
const clean = (x) => (typeof x === 'string' ? whole(x) : Array.isArray(x) ? x.map(clean) : x && typeof x === 'object' ? Object.fromEntries(Object.entries(x).map(([k, v]) => [k, clean(v)])) : x);
// 送进网页里跑的函数，整段会变成字符串，用不了外面的变量：把 whole 写进它里面
const sent = (fn) => (0, eval)(`(${String(fn).replace('{', `{ const whole = ${whole};`)})`);

// 在网页里跑：一个东西是什么
const describe = sent(function (el) {
  const clean = (s) => (s ?? '').replace(/\s+/g, ' ').trim();
  const CONTROL = 'a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],[role=switch],[role=option],[role=combobox],[contenteditable=true]';
  const t = el.matches(CONTROL) ? el : el.closest(CONTROL) ?? el.closest('label')?.control ?? el;
  const a = (n) => t.getAttribute(n), root = t.getRootNode(), win = t.ownerDocument.defaultView;
  const named = (ids) => clean((ids ?? '').split(/\s+/).map((i) => (i ? root.getElementById(i)?.innerText : '')).join(' '));
  const tag = t.tagName.toLowerCase(), type = tag === 'input' || tag === 'button' ? t.type : tag;
  const cell = t.closest('td,th,dd')?.previousElementSibling;
  const own = clean(named(a('aria-labelledby')) || a('aria-label') || [...(t.labels ?? [])].map((l) => l.innerText).join(' '));
  const label = own || clean(cell?.innerText) || clean(a('placeholder') || a('title')) || whole(clean(t.previousElementSibling?.innerText), 40);
  const box = t.closest('fieldset,[role=group],[role=radiogroup]');
  const group = box ? clean(box.querySelector(':scope > legend')?.innerText || named(box.getAttribute('aria-labelledby')) || box.getAttribute('aria-label')) : '';
  const on = t.checked ?? a('aria-checked') === 'true', opt = tag === 'select' ? t.selectedOptions[0] : null;
  const picked = (s) => (/^(-+|请选择.*|(please )?(select|choose)\b.*)$/i.test(clean(s)) ? '' : clean(s));      // 下拉里的「请选择」：没选
  const value = type === 'checkbox' || a('role') === 'checkbox' || a('role') === 'switch' ? (on ? '勾上' : '')
    : type === 'radio' || a('role') === 'radio' ? (on ? own : '')
    : tag === 'select' ? (!opt || opt.value === '' ? '' : picked(opt.label))
    : 'value' in t && tag !== 'button' ? t.value : a('role') === 'combobox' ? picked(t.innerText) : clean(t.innerText);
  const to = (u) => new URL(u || '', win.location.href);
  // 真链接：去的是另一个地址（# 后面的不算），自己身上没有 onclick，也不是下载。关卡放行的，直接去那个地址，不在网页上按它
  const link = tag === 'a' && /^https?:$/.test(t.protocol) && t.href.split('#')[0] !== win.location.href.split('#')[0] && a('onclick') === null && !t.onclick && a('download') === null;
  // 按的东西在不在表单里：写着交（submit）的，交到哪；type=button 的、不是真链接的 <a>，交的动作多半在脚本里，也算在表单里
  const inside = t.form ?? t.closest('form'), sends = type === 'submit' || type === 'image';
  const pressed = !link && !/^(select|textarea)$/.test(tag) && (tag !== 'input' || /^(submit|image|button|reset)$/.test(type)) && !t.isContentEditable;
  const form = inside && pressed
    ? { method: sends ? (a('formmethod') || inside.getAttribute('method') || '').toLowerCase() || null : null, host: sends ? to(a('formaction') || inside.getAttribute('action')).hostname : win.location.hostname } : null;
  // 这张表单里（不在表单里的，整页去掉导航和页脚）说到按、继续、最后一步，说到提交、说改不了撤不回的几句：words.py 的 final 看是不是按下去就交
  const words = () => {
    const page = inside ?? t.ownerDocument.body, walk = t.ownerDocument.createTreeWalker(page, 5), BREAK = 'br,hr,input,select,textarea,label,legend', KEY = 'button,[role=button]';
    const row = (n) => { let e = n; while (e !== page && !e.matches('label,legend') && /^(inline|contents)/.test(win.getComputedStyle(e).display)) e = e.parentElement; return e; };
    const lines = []; let last = null;                                 // 一行一行的字，和 innerText 差在：格子的名字、格子断行；并排的按钮各是各的（「城市 [　] 上一步 继续」不是一句话），夹在一句话里的按钮不断
    while (walk.nextNode()) {
      const n = walk.currentNode, e = n.nodeType === 1 ? n : n.parentElement;
      if (n.nodeType === 1) { if (n.matches(BREAK)) last = null; continue; }
      if (!n.data.trim() || e.closest('script,style,noscript,option,textarea') || !e.getClientRects().length || win.getComputedStyle(e).visibility === 'hidden' || (!inside && e.closest('nav,footer,[role=navigation],[role=contentinfo]'))) { if (last && !n.data.trim()) lines.at(-1).push([' ', null]); continue; }
      const at = row(e);
      if (at !== last) lines.push([]);
      lines.at(-1).push([n.data, e.closest(KEY)]); last = at;
    }
    const said = lines.flatMap((l) => (l.some(([x, key]) => x.trim() && !key) ? [l.map(([x]) => x).join('')] : [...new Set(l.map(([, key]) => key))].filter(Boolean).map((key) => l.filter(([, k]) => k === key).map(([x]) => x).join(''))));
    const told = /[点按击继存选改退换补锁撤扣费钱款给将会限]|不[可能得许准予再允支受接]|下一|最后|最终|提交|递交|交上去|反悔|不可逆|概不|一[经次]|无法|没法|没办法|即[止时将生]|回不了|视为|机会|卡[里中上]|永久|禁止|严禁|没有|更正|编辑|冻结|注销|作废|失效|公[示开]|下单|放弃|通知|代[您你为]|自动|立即|马上|归|客服|click|press|continu|select|proceed|submi|sav|tap|choos|last|final|next|button|irrevers|undo|binding|\bno\b|\bnot\b|n[’']t\b|cannot|unable|will|shall|[’']ll\b|only|once|permanent|lock|charge|commit|chance|attempt|try|disabled|refund|possible|lose|lost|share|cost|fee|clos|waiv|forfeit|bill|money|pay|deduct|straight|stay|use up|expir|automatic|immediate|instant|accept|agree|notif|leaving|go(?:es|ing) (?:to|on|live)|就|默认|回头|影响|生效|becom|effect|counts?|giv(?:e|ing) up|gets?\b|pass|nobody|kept|ends?\b|shot|stands/i, on = /^(?:此|这|该|本操作|之后|随后|届时|然后|一旦|(?:this|it|that|these|then|after|once|you|we)\b)/i;
    return [...new Set(said.flatMap((line) => {
      const says = line.split(/(?<=[。！!；;])|(?<=[.?])\s+/).map(clean);
      return says.map((x, k) => (says[k + 1] && on.test(says[k + 1]) ? `${x} ${says[k + 1]}` : x)).filter((x) => told.test(x));      // 「点击继续。此操作不可撤销。」：后面那句说的就是它，连着
    }))].slice(0, 201).map((x) => whole(x, 300));
  };
  const r = t.getBoundingClientRect(), w = win, typed = tag === 'textarea' || (tag === 'input' && /^(text|search|email|tel|url|number|date|month|time|week|datetime-local)$/.test(type) && a('role') !== 'combobox');
  let clear = 1, small = r.width < 3 || r.height < 3;
  for (let e = t; e; e = e.parentElement) { const c = w.getComputedStyle(e), b = e.getBoundingClientRect(); clear *= c.opacity; small ||= e !== t && c.overflow !== 'visible' && (b.width < 3 || b.height < 3); }
  const unseen = small || clear < 0.05 || r.right + w.scrollX <= 0 || r.bottom + w.scrollY <= 0, veiled = typed && unseen;
  return { tag, type, own, label, group, name: a('name') || t.id || '', set: a('name') || '', autocomplete: a('autocomplete') || '', value,
    hint: clean(a('placeholder')),
    row: type === 'radio' || a('role') === 'radio' ? clean(cell?.innerText) : '',
    text: whole([...new Set([clean(t.innerText), tag === 'input' && !('checked' in t && /checkbox|radio/.test(type)) && /submit|button|reset|image/.test(type) ? clean(t.value) : '', clean(a('aria-label')), clean(a('title')), clean(a('alt')), ...[...t.querySelectorAll('img[alt]')].map((i) => clean(i.alt))])].filter(Boolean).join(' / '), 200),
    near: whole(clean(t.closest('tr,li,[role=row],[role=listitem]')?.innerText), 200), veiled, unseen, required: t.required === true || a('aria-required') === 'true', readonly: t.readOnly === true,
    options: tag === 'select' ? [...t.options].map((o) => clean(o.label)) : null,
    form, href: link ? t.hostname : null, to: link ? t.href : null, blank: link && !/^(|_self|_top|_parent)$/i.test(t.target), summary: tag === 'summary' && a('onclick') === null && !t.onclick,
    sends: !!inside && sends, list: a('aria-haspopup') === 'listbox' && !sends, opens: a('aria-expanded') !== null || (a('aria-haspopup') ?? 'false') !== 'false', words: pressed ? words() : [], box: inside ? [...t.ownerDocument.forms].indexOf(inside) : -1, host: win.location.hostname };
});

// 在网页里跑：项数多过 long 的下拉，选项先从快照里藏起来；long 是 0：放回来
function hush(long) {
  if (!long) return document.querySelectorAll('option[data-errand]').forEach((o) => { o.removeAttribute('aria-hidden'); o.removeAttribute('data-errand'); });
  for (const s of document.querySelectorAll('select')) if (s.options.length > long) for (const o of s.options) { o.setAttribute('aria-hidden', 'true'); o.setAttribute('data-errand', ''); }
}

// 在网页里跑：人看不见的字先从快照里拿掉，on 是 false 放回来。格子的标签、按钮、链接上的不动（给读屏软件的名字，别处看不到）。
// 看不见：字号不到 4，透明，移出屏幕，外面的框小到看不见，字和底一个颜色（字压在图上、别的有颜色的东西上的不算）；写在一块地方的 aria-label 里的（不是格子、按钮、一组格子的名字）
function veil(on) {
  for (const [n, was] of window.__errandVeil ?? []) if (n.data === '') n.data = was;
  for (const [e, was] of window.__errandNames ?? []) e.setAttribute('aria-label', was);
  window.__errandVeil = window.__errandNames = null;
  if (!on) return;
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

// 在网页里跑：焦点在哪一格，露着的弹框是哪几个
const facing = sent(function () {
  const a = document.activeElement, clean = (s) => whole((s ?? '').replace(/\s+/g, ' ').trim(), 80);
  const boxes = [...document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')].filter((e) => e.getClientRects().length);
  return [a && a !== document.body ? [a.tagName, a.type, a.getAttribute('name'), a.id, a.getAttribute('aria-label')] : null, boxes.map((e) => clean(e.getAttribute('aria-label') || e.innerText))];
});

// 在网页里跑：这一页的大标题
const heads = sent(function () {
  return [...document.querySelectorAll('h1,h2,[role=heading][aria-level="1"],[role=heading][aria-level="2"]')].filter((e) => e.getClientRects().length).map((e) => whole((e.innerText ?? '').replace(/\s+/g, ' ').trim(), 200)).filter(Boolean);
});

// 在网页里跑（看不见的字已经拿掉的时候）：这一页上写着钱数的、说不退不改、会扣款、自动续费的句子，说总数、扣款、不退的在前。只在这里认，关卡照抄。
// 倒计时、时钟每一秒都变，换成「…」。按钮上的不算：按的那个东西自己变没变另外比
const terms = sent(function () {
  const COIN = 'rmb|cny|usd|gbp|eur|hkd|jpy|aud|cad|sgd|chf', clean = (s) => s.replace(/\s+/g, ' ').trim();
  const sum = new RegExp(`[¥￥$£€₩₹]\\s*\\d[\\d,.]*|(?<![\\d.]|\\d,)\\d[\\d,.]*\\s*[万千百]?\\s*(?:元|块钱?|人民币|港币|美[元金]|英镑|欧元|日元|澳元|加元|新币|(?:${COIN}|pounds?|dollars?|euros?)(?![a-z]))|(?:人民币|[港美日澳加新欧]元|港币|美金|新币|英镑)\\s*\\d[\\d,.]*|\\b(?:${COIN})\\s*\\d[\\d,.]*`, 'gi');
  const deal = /[不无没][能可予许得法有支持]{0,2}\s*(?:退|取消|改签|更改)|概不|不改(?!变)|扣[款费除取]|代扣|自动[续扣]|续[费订]|预授权|违约金|手续费|滞纳金|押金|[定订]金|退[款费票订改还]|免费取消|refund|(?:cannot|can't|can not|no) (?:be )?(?:cancel|chang)|(?:will|'ll) (?:be )?(?:charg|bill|debit)|auto-?renew|renews? (?:automatically|every|each)|cancellation (?:fee|charge)|deposit|direct debit/i;
  const first = /总[价计额]|合计|共计|应付|实付|不退|扣[款费]|自动续|不[可能予]|total|amount due|non-?refundable|charged|renew/i;
  const ticks = [/(?<!\d)(?:\d{1,6}\s?(?:天|days?|小时|时|hours?|hrs?|h|分钟?|min(?:ute)?s?|m)\s?){0,3}\d{1,6}\s?(?:秒钟?|sec(?:ond)?s?|s)(?![a-z\d])/gi, /\d{1,2}[:：]\d{2}[:：]\d{2}/g, /(?<!\d)\d{1,4}[:：]\d{2}(?=\s?(?:内|后|left|remaining))/gi,
    /(?<=(?:剩余?|还[剩有]|倒计时|left|remaining|expires? in|ends in)[^\d，。,.]{0,8})(?:\d{1,4}[:：]\d{2}|(?:\d{1,6}\s?(?:天|days?|小时|时|hours?|hrs?|分钟?|min(?:ute)?s?)\s?){1,3})/gi];
  const row = (e) => { while (e !== document.body && /^(inline|contents)/.test(getComputedStyle(e).display)) e = e.parentElement; return e.closest('tr,[role=row]') ?? e; };
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), lines = []; let last = null;
  while (walk.nextNode()) {
    const n = walk.currentNode, e = n.parentElement;
    if (!n.data.trim() || e.closest('script,style,noscript,option,textarea,button,[role=button]') || !e.getClientRects().length || getComputedStyle(e).visibility === 'hidden') continue;
    const at = row(e), cell = e.closest('td,th,[role=cell]');
    if (at !== last?.at) lines.push(''); else if (cell !== last.cell) lines[lines.length - 1] += ' ';
    lines[lines.length - 1] += n.data; last = { at, cell };
  }
  const said = lines.flatMap((l, k) => {
    const s = clean(l), alone = s.match(sum) && s.replace(sum, '').replace(/[^\p{L}]/gu, '').length < 2;      // 这一行只有钱数：是上一行说的那一样的
    return (alone && k ? `${clean(lines[k - 1]).slice(-40)} ${s}` : s).split(/(?<=[。！!？?；;])|(?<=\.)\s+/).map(clean);
  }).map((s) => ticks.reduce((x, t) => x.replace(t, '…'), s)).filter((s) => s.match(sum) || deal.test(s));
  const all = [...new Set(said)];
  return [...all.filter((s) => first.test(s)), ...all.filter((s) => !first.test(s))].map((s) => whole(s));
});

const LONG = 40;
// 标题、网址、回给模型的一段、报的错最多多少字：网页想写多长写多长，太长了总账放不下（一条 512 KB，gate.py 的 ledger），这一步就没记上
const TITLE = 300, ADDRESS = 20000, REPLY = 24000, ERROR = 4000;
const address = (u) => whole(u, ADDRESS);
const LOAD = 15000, PRESS = 5000, SETTLE = 500;                     // 从开始点算，最多等网页多久；点的那一下自己最多多久；选了一项以后，给网页多久自己动
let agent, browser, tab;
const state = { url: null, host: null, tab: null, title: '', page: '', text: '', heads: [], front: '', terms: [], items: {}, seen: {}, filled: [], opened: null };
const save = () => { fs.writeFileSync(RUN + '/state.json.new', JSON.stringify(state)); fs.renameSync(RUN + '/state.json.new', RUN + '/state.json'); };      // 断在哪儿，留下的都是整份的
// 添一行，一次写完；上次写到一半断了、剩下的半行先截掉（gate.py 的 add）。used.jsonl 只有这里写
function add(name, row) {
  const f = `${RUN}/${name}`, had = fs.existsSync(f) ? fs.readFileSync(f) : Buffer.alloc(0), end = had.lastIndexOf(10) + 1;
  if (end < had.length) fs.truncateSync(f, end);
  fs.appendFileSync(f, JSON.stringify(row) + '\n');
}
const rows = (name) => (fs.existsSync(`${RUN}/${name}`) ? fs.readFileSync(`${RUN}/${name}`, 'utf8').split('\n').slice(0, -1).filter(Boolean).map((l) => JSON.parse(l)) : []);      // 最后没有换行的一截是写到一半断了的
const at = (ref) => tab.playwright.locator(`aria-ref=${ref}`);
const links = new Set(rows('links.jsonl').flatMap((r) => r.links));       // 这件事里看过的网页上看得见的链接，关卡照它认哪些网址不是模型自己拼的
const star = /[*＊]/, bare = (s) => s.replace(/[*＊]/g, '').replace(/[\s:：]+$/, '').trim();

// 一行快照里的东西 → 关卡要看的样子
function item(role, name, d) {
  const pick = role === 'radio' || CHOICE.includes(role);
  const label = bare(role === 'radio' ? d.group || d.row || d.name : CHOICE.includes(role) ? state.opened?.label ?? '' : name || d.label || d.name);
  const words = [label, d.group, d.name, name].join(' '), near = d.to && d.to.length <= ADDRESS;      // 地址太长的，不当真链接
  const secret = d.type === 'password' || /password/.test(d.autocomplete) ? '密码' : d.autocomplete === 'one-time-code' ? '验证码' : d.autocomplete.startsWith('cc-') ? '银行卡'
    : INPUT.includes(role) && !['checkbox', 'switch'].includes(role) ? SECRET.find(([, re]) => re.test(words))?.[0] ?? null : null;
  return { role, label, choice: pick ? bare(name || d.own || d.text) : null, type: d.type, group: bare(d.group) === label ? '' : bare(d.group), name: role === 'radio' ? d.set : d.name, hint: d.hint, host: d.host, secret,
    value: secret ? (d.value ? '（已填）' : '') : role === 'radio' && d.value ? bare(name || d.own) : d.value, required: d.required || star.test(name || d.label) || star.test(role === 'radio' ? d.group || d.row : ''),
    sig: JSON.stringify([d.type, d.name, d.host, d.form, d.to, d.group, d.label, d.own, ...(CLICK.includes(role) ? [d.text, d.near] : [])]), readonly: d.readonly, veiled: d.veiled, unseen: d.unseen, some: star.test(d.group), options: d.options, text: [...new Set([name, ...d.text.split(' / ')])].filter(Boolean).join(' / '), form: d.form, href: near ? d.href : null, to: near ? d.to : null, blank: d.blank, summary: d.summary, sends: d.sends, list: d.list, opens: d.opens, words: d.words, box: d.box };
}
// 一格的键。同一页上名字都一样的，从第二个起加上第几个；单选的一组有 name 的照它分，没有的，同一个选项又来一遍就是下一组
const plainKey = (i) => [state.page, i.host, i.group, i.label, i.name].join('|');
const keyOf = (i) => plainKey(i) + (i.dup > 1 ? `|第${i.dup}` : '');
function number(cells) {
  const times = {}, most = {}, named = {}, name = (i) => `${i.group}|${i.label}`;
  for (const i of cells) {
    const k = plainKey(i), t = i.role === 'radio' ? `${k}|${i.choice}` : k;
    i.dup = times[t] = (times[t] ?? 0) + 1; most[k] = Math.max(most[k] ?? 0, i.dup);
    (named[name(i)] ??= new Set()).add(keyOf(i));
  }
  for (const i of cells) { const all = [...named[name(i)]]; i.nth = all.length > 1 ? `（第 ${all.indexOf(keyOf(i)) + 1} 个）` : ''; }
  for (const k of Object.keys(state.seen)) {                         // 这一页上现在没有第这么多个了：那一行删掉了
    const [, base, n] = /^(.*)\|第(\d+)$/s.exec(k) ?? [];
    if (!(most[base] < n)) continue;
    delete state.seen[k];
    for (const f of state.filled) if (f.key === k) f.gone = true;
  }
}

const mine = (k) => state.filled.findLast((f) => f.key === k && !f.gone);       // 这一格我们最后一次填的

function remember(i) {        // 把这一格现在的样子记进 seen；单选的一组只占一条。since：从第几眼起一直在这一页上，翻走再回来就从头算
  const k = keyOf(i), old = state.seen[k], f = mine(k);
  const value = i.role === 'radio' ? i.value || (old?.role === 'radio' && old.look === state.look ? old.value : '') : i.value;
  if (f?.read === null && value && (value !== f.was || value === f.value)) f.read = value;
  state.seen[k] = { page: state.page, group: i.group, label: i.label, nth: i.nth, role: i.role, value, required: i.required || (i.role === 'radio' && old?.required) || false, secret: i.secret, look: state.look,
    since: old && old.look >= state.look - 1 ? old.since : state.look, ...(f?.read === null && { blind: true }) };
}

// ───────────── 一个一个来，到点、按了停就作废 ─────────────

class Gone extends Error {}                                         // 这一次已经作废了
let line = Promise.resolve(), turn = 0, hand = null, dark = null;   // turn：现在是第几次；hand：在网页上动着的那一下；dark：哪个标签页上看不见的字还没放回去

// 动网页的工具都从这里过：前一个完了、它在网页上动着的那一下也落定了，才轮到这一个。run 拿到 alive（作废没有）和 step（等一样东西，等到了先看作废没有）
const inTurn = (run) => (args, { signal }) => {
  const go = line.then(async () => {
    await Promise.allSettled([hand]);
    if (signal.aborted) throw new Error('停下了，没做。');
    const me = ++turn, alive = () => turn === me;
    const step = async (p) => { const got = await p; if (!alive()) throw new Gone('停下了。'); return got; };
    const over = () => { if (alive()) turn++; };
    const stopped = new Promise((_, no) => signal.addEventListener('abort', () => { over(); no(new Error('停下了。做到哪一步不知道，先 look。')); }, { once: true }));
    stopped.catch(() => {});
    const note = (what) => add('used.jsonl', { pass: args.pass, [what]: Date.now() });
    try { return await Promise.race([run(args, { alive, step, over, note }), stopped]); } finally { over(); }
  });
  line = go.catch(() => {});
  return go;
};

// 在网页上动一下：没作废才动。landed：真动了的那一刻记一笔，这时候已经作废了也记（只记不碰网页）
function touch({ alive, step, note }, act, landed = () => {}) {
  if (!alive()) throw new Gone('停下了。');
  note('hand');
  hand = act().then(landed);
  return step(hand);
}

// 藏起来的字、选项放回去：上一次看到一半就作废了的，也在这里放
async function unveil(step) {
  if (!dark) return;
  const t = dark; dark = null;
  try { await step(t.playwright.evaluate(veil, false)); await step(t.playwright.evaluate(hush, 0)); } catch (e) { if (e instanceof Gone) dark = t; throw e; }
}

const seeing = async (loc) => clean(await loc.evaluate(describe));
const front = async (t) => JSON.stringify(clean(await t.playwright.evaluate(facing)));

// 看一眼：要等的都等到了，没作废，才一口气改 state
async function look(now) {
  const { alive, step } = now, t = tab;
  await unveil(step);
  let lines, money;
  try {
    dark = t;
    await step(t.playwright.evaluate(hush, LONG));                 // 快照最多 2 万字，几张国家表就占满了：长的下拉先不让它列
    await step(t.playwright.evaluate(veil, true));
    lines = whole(await step(t.playwright.domSnapshot())).split('\n');
    money = await step(t.playwright.evaluate(terms));
  } finally { if (alive()) await unveil(step); }
  const names = lines.flatMap((l) => /^\s*- '?heading "((?:[^"\\]|\\.)*)"/.exec(l)?.[1] ?? []);
  const found = lines.map((l) => {
    const m = /^(\s*)- '?([a-z]+)(?: "((?:[^"\\]|\\.)*)")?(.*?)\[ref=(\w+)\](.*)$/.exec(l);
    return m && { indent: m[1].length, role: m[2], name: m[3] ? whole(JSON.parse(`"${m[3]}"`)) : '', ref: m[5], hand: l.includes('[cursor=pointer]') };
  });
  const live = found.filter((f) => f && (INPUT.includes(f.role) || CHOICE.includes(f.role) || CLICK.includes(f.role) || f.hand));
  const ds = await step(Promise.all(live.map((f) => seeing(at(f.ref)))));
  const face = await step(front(t)), big = clean(await step(t.playwright.evaluate(heads))), title = whole((await step(t.title())) ?? '', TITLE), url = await step(t.url());
  Object.assign(state, { url: address(url), host: new URL(url).hostname, tab: t.id, title, page: names[0] ?? title, heads: big, front: face, terms: money, look: (state.look ?? 0) + 1, at: Date.now() });
  state.items = Object.fromEntries(live.map((f, n) => [f.ref, item(f.role, f.name, ds[n])]));
  const cells = Object.values(state.items).filter((i) => INPUT.includes(i.role) && i.type !== 'file' && (i.role !== 'listbox' || i.options));      // 弹出来的列表不是一格
  number(cells);
  const shown = [], plain = []; let under = null;                  // under：密码这类格子下面缩进的几行，整段不要
  lines.forEach((l, n) => {
    const f = found[n], i = f && state.items[f.ref], depth = l.search(/\S/);
    if (under && depth > under.indent) { if (!under.secret) shown.push(l); return; }
    under = null;
    const quiet = i && (INPUT.includes(f.role) || CHOICE.includes(f.role) || CLICK.includes(f.role));
    if (!quiet) {                                                  // 一行的名字可能是拿格子里的值拼出来的（表格的一行）：下面还有东西的只留标题的
      shown.push(l); if (!/^\s*- '?option\b/.test(l)) plain.push(/:$/.test(l) && !/^\s*- '?heading/.test(l) ? l.replace(/"(?:[^"\\]|\\.)*"/, '') : l);
      return;
    }
    under = INPUT.includes(f.role) ? { indent: depth, secret: i.secret } : null;
    const notes = [!f.name && i.label && !CLICK.includes(f.role) && `这一格：${i.label}`, i.nth && `同名的${i.nth.slice(1, -1)}`, i.required && '必填', DATES[i.type], i.options?.length > LONG && `共 ${i.options.length} 项，没列出来，写那一项的全称${i.value ? `；现在是「${i.value}」` : ''}`, i.type === 'file' && '上传文件，请用户自己来', i.secret && `${i.secret}，请用户自己填${i.value ? '，已填' : ''}`].filter(Boolean);
    const line = i.secret ? l.replace(/(\[ref=\w+\]).*$/, '$1') : l;
    shown.push(line.replace(/(\[ref=\w+\])/, (r) => r + notes.map((x) => `[${x}]`).join('')));
  });
  state.text = plain.join('\n').replace(/^\s*- (\w+ ?)?/gm, '').replace(/\[[\w=-]+\]:?/g, '');
  cells.forEach(remember);
  const fresh = [...new Set(Object.values(state.items).filter((i) => i.to && !i.unseen).map((i) => i.to))].filter((u) => !links.has(u));
  if (fresh.length) { add('links.jsonl', { page: state.url, links: fresh }); fresh.forEach((u) => links.add(u)); }
  save();
  return `网址：${state.url}\n标题：${state.title}\n${shown.join('\n')}`;
}

// ───────────── 关卡放行的那一次 ─────────────


// 关卡给这一次调用的那一行（gate.py 写的），用掉它。没有：钩子没跑；用过了：同一次放行又来一遍
function passed(tool, { pass, ...args }) {
  const same = (a, b) => Object.keys(a).length === Object.keys(b).length && Object.entries(a).every(([k, v]) => b[k] === v);
  const g = pass && rows('gate.jsonl').find((x) => x.pass === pass && x.tool === tool && x.decision !== 'deny' && same(args, x.input));
  if (!g) throw new Error('关卡没有跑，这一步不做。告诉用户：退出，重新进 ./do，批准钩子。');
  if (rows('used.jsonl').some((x) => x.pass === pass)) throw new Error('这一次放行已经用过了，不再做一遍。先 look 看现在的页面。');
  add('used.jsonl', { pass, t: Date.now() });
  return g;
}

// 关卡看的那一页、那个东西还是不是现在的：state 里的要是，网页上现在的也要是。不是就不动
async function still(g, now) {
  const { step } = now, was = g.saw, i = state.items[g.input.ref];
  const kept = i && i.sig === was.sig && state.page === was.page && state.tab === was.tab && tab.id === was.tab && (g.tool !== 'click' || state.url === was.url);
  const loc = at(g.input.ref), there = kept && (await step(loc.count())) === 1 && item(i.role, '', await step(seeing(loc))).sig === i.sig
    && (g.tool !== 'click' || address(await step(tab.url())) === state.url);
  if (!there) { await look(now); throw new Error('页面变了，先 look 再来。'); }
  return i;
}

// 点一下。true：点下去了；false：不知道点下去没有；没点上的报错。Playwright 点以前先写一行「performing click action」：报错里有它的记录、又没有这一行，就是没点
async function press(ref, now, landed) {
  try { await touch(now, () => at(ref).click({ timeoutMs: PRESS }), landed); return true; } catch (e) {
    const said = String(e?.message ?? e);
    if (e instanceof Gone) throw e;
    if (said.includes('Call log') && !said.includes('performing click action') && said.length < 4000) { now.note('missed'); throw new Error(`没点上（${whole(said.split('\n')[0], 200)}）。先 look 看现在的页面。`); }
    return false;
  }
}

// 在网页里跑：记一笔，网页自己动身要走（beforeunload）就改掉；换了一张网页，这一笔就没有了
function stay() {
  if (window.__errandStay === undefined) { window.__errandStay = true; addEventListener('beforeunload', () => { window.__errandStay = false; }, { once: true }); }
}

// 填完网页自己走了没有（一选就交、一选就换一页的下拉、单选）：没走 null；走了，等新的一页出来看一眼，回那一页，等不到是 ''。看的时候网页正好在换，也是走了
async function moved(ref, now, wait) {
  const { step } = now, until = Date.now() + LOAD, staying = () => step(tab.playwright.evaluate(() => window.__errandStay ?? null)).catch((e) => { if (e instanceof Gone) throw e; return null; });
  if (wait) await step(tab.playwright.waitForTimeout(SETTLE));
  if (await staying() === true && await step(at(ref).count()) === 1) return null;
  while (await staying() === false) { if (Date.now() > until) return ''; await step(tab.playwright.waitForTimeout(200)); }
  await step(tab.playwright.waitForLoadState({ state: 'domcontentloaded' }));
  return look(now);
}

async function fill(args, now) {
  const g = passed('fill', args), { step } = now, { ref, value } = g.input, i = await still(g, now), loc = at(ref);
  const pick = CHOICE.includes(i.role), called = i.label + (i.nth ?? ''), key = pick ? state.opened?.key ?? keyOf(i) : keyOf(i), was = mine(key)?.was ?? state.seen[key]?.value ?? '';
  const f = { id: g.id, key, page: state.page, url: state.url, group: i.group, label: i.label, value, was, read: null, call: g.input, t: 0 };
  const landed = () => { f.t = Date.now(); state.filled.push(f); save(); };      // 填上了就算我们填的：他这时按了停，清单上也不写成「页面上已经有的」
  await step(tab.playwright.evaluate(stay));
  if (i.options) {
    if (!i.options.includes(value.trim())) throw new Error(`没有「${value}」这一项。有这些：${i.options.slice(0, 60).join('、')}${i.options.length > 60 ? `……共 ${i.options.length} 项` : ''}`);
    await touch(now, () => loc.selectOption({ label: value.trim() }), landed);
  } else if (i.role === 'checkbox' || i.role === 'switch') await touch(now, () => loc.setChecked(value === '勾上'), landed);
  else if (i.role === 'radio') await touch(now, () => loc.check(), landed);
  else if (pick) { if (!(await press(ref, now, landed))) throw new Error(`「${i.label}」选「${value}」：不知道点上没有。先 look 看现在是什么。`); }
  else if (i.readonly) throw new Error('这一格不能直接打字。先 click 它，再在弹出来的列表或日历里 fill 要选的那一项。');
  else await touch(now, () => loc.fill(value), landed);
  const typed = !pick && !i.options && !['radio', 'checkbox', 'switch'].includes(i.role), next = await moved(ref, now, !typed);
  if (next !== null) {
    const same = next && Object.values(state.items).find((x) => keyOf(x) === key), blank = same && !same.value && value !== '不勾';      // 又空了：没填进去，还是交上去以后换了张新的，看不出
    Object.assign(f, same && !blank ? { value: same.value || value, read: same.value } : { left: true });
    save();
    if (same && !blank) return `「${called}」现在是「${f.value}」。填完网页自己换了一遍，还是这一页，现在的页面：\n${next}`;
    return `「${called}」填了「${value}」，网页自己走了，没有按按钮${blank ? '；现在这一格又是空的' : ''}：可能已经交上去了，也可能没有。马上告诉用户。` + (next ? `现在的页面：\n${next}` : `过了 ${LOAD / 1000} 秒新的一页还没出来，过一会儿用 look 看。`);
  }
  const got = pick ? value : item(i.role, i.role === 'radio' ? i.choice : '', await step(seeing(loc))).value;
  if (!pick) {
    state.front = await step(front(tab));
    if (!got && value !== '不勾') { state.filled.pop(); save(); throw new Error(`没填进去：「${called}」还是空的。`); }
    Object.assign(f, { value: got || value, read: got });
    i.value = got;
    if (i.role === 'radio') for (const o of Object.values(state.items)) if (o !== i && keyOf(o) === keyOf(i)) o.value = '';
  }
  if (!pick) remember(i);
  save();
  if (pick) return `「${i.label}」选了「${value}」。现在的页面：\n` + await look(now);
  return `「${called}」现在是「${got || value}」` + (got && got !== value && !['radio', 'checkbox', 'switch'].includes(i.role) && !i.options ? `（网页把「${value}」改成了这样）` : '');
}

// 他点头的是那张清单：页面、格子里的值、页上写着的钱、焦点、弹框变了要重新问。要离开这一页的（leaves），关卡看过以后又空了的也要再过一遍关卡
async function unchanged(g, now) {
  const was = g.saw, then = new Map(was.cells.map(([k, v]) => [k, v]));
  if (g.decision === 'ask' && g.filled !== state.filled.length) throw new Error('清单给用户看过以后又填了东西，再点一次。');
  await look(now);
  const list = Object.entries(state.seen).map(([k, s]) => [k, s.value, s.required]);      // 和 gate.py 的 saw 里 cells 一样的三样
  const gone = list.filter(([k, v]) => then.get(k) && !v).map(([k]) => `「${state.seen[k].label}」`);
  if (gone.length) throw new Error(`${gone.join('')}刚才还有值，现在空了。网页清掉的先补上，再点。`);
  if (g.decision !== 'ask') return;
  if (JSON.stringify(list) !== JSON.stringify(was.cells)) throw new Error('页面上的内容和刚才给用户看的清单不一样了（用户自己改过，或者网页改的），再点一次。');
  if (JSON.stringify(state.terms) !== JSON.stringify(was.terms)) {
    const now = state.terms.filter((s) => !was.terms.includes(s)).slice(0, 3).map((s) => `「${whole(s, 100)}」`).join('');
    throw new Error(`页上写着的钱、退不退和刚才问用户的时候不一样了${now && `，现在写着${now}`}。再点一次，重新问用户。`);
  }
  if (state.front !== was.front) throw new Error('页面上的焦点或者弹出来的框和刚才问用户的时候不一样了，再点一次。');
}

async function click(args, now) {
  const g = passed('click', args), { step, over } = now, { ref } = g.input;
  if (g.decision === 'ask' || g.leaves) await unchanged(g, now);
  const before = await step(browser.tabs.list()), i = await still(g, now), name = i.text || i.label;
  if (i.role === 'combobox' || i.role === 'textbox') state.opened = { label: i.label, key: keyOf(i) };
  let hit = null;                                                   // null 还没点；true 点下去了；false 不知道
  const LATER = '过一会儿用 look 看现在的页面，不要直接再点一次。';
  const flow = (async () => {                                       // 点下去、跟到新标签页、等网页加载完、看一眼
    if (g.to) {                                                     // 真链接、关卡直接放行的：去那个地址，网页的脚本接不到这一下。写着在别处开的，开一个新标签页，这一页留着
      if (i.blank) tab = await step(browser.tabs.new());
      await touch(now, () => tab.goto(g.to));
      return `去了「${name}」指的网址。现在的页面：\n` + await look(now);
    }
    hit = await press(ref, now);
    try {
      const asks = await step(tab.getJsDialog());                  // 网页弹了框：点下去了
      if (asks) return `点了「${name}」，网页弹出一个框：「${whole(asks.message)}」。告诉用户：请自己在浏览器里点，点完说一声。`;
      if (!hit) return `点了「${name}」，不知道点上没有。${LATER}`;
      await step(tab.playwright.waitForTimeout(1000));
      const tabs = await step(browser.tabs.list());                 // 点开了新标签页：跟过去；这一页自己关了：回到还开着的
      const next = tabs.find((t) => !before.some((b) => b.id === t.id)) ?? (tabs.some((t) => t.id === tab.id) ? null : tabs.at(-1));
      if (next) tab = await step(browser.tabs.get(next.id));
      await step(tab.playwright.waitForLoadState({ state: 'domcontentloaded' }));
      return `点了「${name}」。现在的页面（还没变就过一会儿再 look）：\n` + await look(now);
    } catch (e) { return `点了「${name}」，${hit ? '点上了' : '不知道点上没有'}，现在的页面没看成（${whole(String(e?.message ?? e).split('\n')[0], 200)}）。${LATER}`; }
  })();
  let bell;
  const late = new Promise((ok) => { bell = setTimeout(() => { over(); ok(`点了「${name}」，${hit ? '点上了，' : '不知道点上没有，'}过了 ${LOAD / 1000} 秒网页还没加载完。${LATER}`); }, LOAD); });
  try { return await Promise.race([flow, late]); } finally { clearTimeout(bell); }
}

// 难题问 Gemini：只交编号，问话由 expert.py 照关卡记下的那份换代号、查过再发。他按了停（signal）就把它停掉
function ask(args, { signal }) {                                     // 不动网页，不排队
  const g = passed('ask_expert', args);
  return new Promise((ok, no) => execFile('../.venv/bin/python', ['expert.py', g.decision === 'ask' ? 'send' : 'ask', g.ask], { signal, maxBuffer: 2 ** 26 },
    (e, out, err) => (e ? no(new Error(err.trim() || e.message)) : ok(out.trim()))));
}

async function open(args, now) {
  const g = passed('open', args), { url } = g.input, { step } = now, host = new URL(url).hostname;
  if (host !== g.at.site) throw new Error(`浏览器会把这个网址读成 ${host}，关卡看的是 ${g.at.site}：不去。告诉用户。`);
  agent ??= await step(setupBrowserRuntime()); browser ??= await step(agent.browsers.get('chrome'));
  tab ??= await step(browser.tabs.new());
  const there = (await step(browser.tabs.list())).find((t) => t.id !== tab.id && t.url === url);
  if (there) tab = await step(browser.tabs.get(there.id)); else await touch(now, () => tab.goto(url));
  return await look(now);
}

const server = new McpServer({ name: 'errand', version: '1' });
// 参数用 passthrough：钩子加的 pass 不在说明里，模型不知道有它，这里收得到
const tool = (name, description, shape, run) => server.registerTool(name, { description, inputSchema: z.object(shape).passthrough() }, async (args, extra) => {
  try {
    const said = await run(args, extra);
    return { content: [{ type: 'text', text: said.length > REPLY ? `${whole(said, REPLY - 100)}\n（太长，后面的没列出来）` : said }] };
  } catch (e) { throw new Error(whole(String(e?.message ?? e), ERROR)); }      // Playwright 的报错里抄着网页上的字，也会切成半个
});
const ref = z.string().describe('页面里 [ref=e12] 中的 e12');
tool('open', '打开一个网址，返回页面上的字和每个能动的东西的 ref。点开了新标签页以后要回到原来那一页：open 原来的网址。', { url: z.string() }, inTurn(open));
tool('look', '再看一遍现在的页面：上面的字、每个能动的东西的 ref、每一格现在的值。', {}, inTurn((_, now) => { if (!tab) throw new Error('还没打开网页，先 open。'); return look(now); }));
tool('fill', '填一格：打字、在下拉框里选、选中一个单选、勾上或去掉一个勾、在弹出的列表或日历里挑一项。每一格都要说清依据。', {
  ref: ref.describe('要填的那一格；单选、弹出的列表里是要选的那一项'),
  value: z.string().min(1).describe('填进去的字。下拉、单选、列表写那一项的字；勾选写「勾上」或「不勾」'),
  basis: z.enum(['said', 'about_me', 'habit', 'page', 'guess']).describe('这个值是从哪来的：said 用户在对话里说的；about_me “关于我”里的一条；habit “我的习惯”里的一条；page 这个网页上写的；guess 原样找不到：是你推的、翻译的，或者没有依据随便选的'),
  source: z.string().min(1).describe('依据：said 抄用户说的那几个字；about_me、habit 写那一条的编号（如 f3、h1，几条用逗号隔开）；page 抄网页上的那句话；guess 推的、翻译的写从哪一条（编号，或者用「」引用户的原话）、怎么推的，没有依据的写为什么这么选'),
}, inTurn(fill));
tool('click', '点一下按钮、链接、下拉框。改不回的（提交、发送、删除、同意条款）程序会先停下来问用户。返回点完以后的页面。', { ref }, inTurn(click));
if (process.env.LOCAL_HELPER_AGY) tool('ask_expert', '遇到难题问 Gemini：官方规定怎么理解、该选哪一类、网页报的错是什么意思、要写一段长的正式的话。名字号码由程序换成代号再发，回答里换回来。要等几分钟。', {
  question: z.string().min(1).describe('问话。Gemini 看不见网页，也不知道前面说过什么：把网页上的原话、有哪几个选项、你拿不准什么都写进去。背景只写用户说过的、资料里查到的，照原来的说法写，不推断、不补细节；答这个问题要用到、用户却没说过的，写「没说过，不知道」。程序叫你只写编号时，写 g1 这样的编号'),
}, ask);

async function leave() {               // 退出：正做着的作废，填到一半的页面留在用户的 Chrome 里
  turn++;
  await unveil((p) => p).catch(() => {});                           // 标签页已经关了的，没有要放回去的
  if (tab) await browser.tabs.finalize({ keep: [{ tab, status: 'deliverable' }] });
  await closeBrowserRuntime(); process.exit(0);
}
process.stdin.once('end', leave); process.once('SIGTERM', leave);
await server.connect(new StdioServerTransport());
