// ./do 用的工具（MCP，标准输入输出）：open、look、scroll、find、fill、click、press、upload、password、answer，直接用装好的 @qwen-code/browser-use 连用户的 Chrome；run 在这台 Mac 上跑命令，output 看它后来打了什么（shell.mjs）。
// 配了 LOCAL_HELPER_AGY 的再加一样 ask_expert：难题问 Gemini，事都在 expert.py 里做，这里只把关卡给的编号交给它。
// 不带原来的 js 工具：它能跑任意代码，关卡看不住（gate.py 只看得见这里的参数）。
//
// 回话的头一个词（关卡、验收照着认）：「做了：」真的做了；「不知道：」动手了，结果不知道；「没做：」一下都没动，或者没落下。看网页的几样以「网址：」起头。
// 「没做：」「不知道：」也是平常的回话，不标成报错的（isError）：关卡要看得到、改得了里面抄的网页上的字。
//
// 每次看页面都把关卡要用的写进 $ERRAND_RUN/state.json：
//   items   这一页每个有 ref 的东西（ref → 名字、种类、值、在哪个网站；按的东西再加：在不在表单里、是不是真链接和它的地址、那张表单里说按下去会怎样的几句）。plain：不是控件（表格行、单元格、图片、一段字），也能点
//   heads   这一页的大标题（h1、h2）
//   seen    走过的每一页上的每一格现在是什么值、是不是必填（翻页以后还在）；blind：我们填过、网页上读不出值（网页自己画的下拉）
//           名字一样的几格（两位旅客两个「姓名」）各是各的，nth 是写给人看的「（第 2 个）」，照页上的先后；删掉一行，后面的往前顶
//   filled  我们真填上的，按先后；was 是填以前的值，read 是填完读出来的（null：还没读出来过）；gone：那一行后来被网页删掉了
//   terms   这一页上说钱的句子，最多 40 句：带钱数的、合计金额、不退不改、会扣款、自动续费的（倒计时的数字换成「…」）；说总数、扣款、不退的在前，再照离按钮远近
//   text    网页上写的字（不含格子里的值、选项、按钮）：依据写“网页上写的”时对着它查
//   dialog  网页弹着的框（alert、confirm、prompt、要离开这一页），没有是 null
// 人看不见的字（白底白字、移出屏幕、缩成一个点、透明）不进快照：它看到的就是你看得到的。看不见的格子标出来，关卡不让填。
// 密码、验证码、银行卡的格子：值不给模型看，也不写进文件。
//
// 整页的快照留在内存里（view）：正文在前，导航、侧栏、页眉页脚折成一行；一次给不完的写明从哪儿接着看（look 的 from），也能在里面找字（find）。
//
// 什么时候才动手：
//   · 关卡放行一次就给一个号（pass，钩子加进这一次调用的参数里，模型看不见）。除了只是看的（look、scroll、find、output），动手以前都拿号去 gate.jsonl 里找那一行：
//     没有号就是钩子没跑（没批准），不做；号用掉就记进 used.jsonl，同一个号第二次不做；真要动了再记一行（hand），没点上的再记一行（missed）。
//   · 那一行里记着关卡看的是哪一页、哪个东西（saw）。一条消息里的几个调用，关卡是先全看完才一个一个做的：动手以前在网页上再看一眼，不是那个东西了就不动；
//     停下来问过他的，清单也要和他看的时候一样；问的是付钱的，只看框里给他看的那一句（pay.line）还在不在网页上，别处的价钱变不变不管。没问过他的不比钱，只有同一条消息里前一步刚让价钱出来的，再过一遍关卡。
//   · 链接也是真的按下去，按完看去了哪：动作多半在网页的脚本里，只去它的地址什么都没做成。要直接去一个地址，模型自己用 open。
//   · 一个一个来。他按了停，或者点一下到了 LOAD 毫秒，这一次就作废（alive 变成 false）：它后面的每一步先看自己作废没有，
//     作废了什么都不再碰——不点、不换标签页、不写 state.json。真正点的那一下自己的时限更短（PRESS），所以到点的时候要么点下去了，要么确定没点。
//     只有点一下有 LOAD 这个时限。点以前再看的那一眼、open、look、fill 这里没有另设：浏览器那边没报错、他也没按停，就一直等着。
//   · 网页弹着框的时候，网页里的脚本都停着，看不了也动不了：正等着的那一步马上断（Boxed），告诉模型用 answer 点。
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { BIN, hide, password as fillPassword, pressed, saw, settle } from './secret.mjs';
import { jot, output as outputOf, rows, run as shell, stop as stopCommands } from './shell.mjs';

const M = os.homedir() + '/.qwen/browser-use/node_modules/';
const { setupBrowserRuntime, closeBrowserRuntime } = await import(M + '@qwen-code/browser-use/dist/index.js');
const { McpServer } = await import(M + '@modelcontextprotocol/sdk/dist/esm/server/mcp.js');
const { StdioServerTransport } = await import(M + '@modelcontextprotocol/sdk/dist/esm/server/stdio.js');
const { z } = await import(M + 'zod/index.js');

const RUN = process.env.ERRAND_RUN;
const INPUT = ['textbox', 'searchbox', 'spinbutton', 'combobox', 'listbox', 'checkbox', 'radio', 'switch', 'slider'];
const CHOICE = ['option', 'gridcell', 'treeitem', 'menuitemradio', 'menuitemcheckbox'];   // 弹出来的列表、日历里的一项：点一下就是填
const CLICK = ['button', 'link', 'tab', 'menuitem'];
// PASS 名字里写着密码的；NOT_PASS 说的是密码提示、邮政编码（PIN code）的不是
const PASS = /密码|口令|password|passwd|passcode|\bPIN\b/i, NOT_PASS = /提示|问题|邮编|邮政|hint|question|reminder|postal|\bzip\b/i;
const ONCE = /验证码|校验码|动态码|captcha|verification code|security code\b.{0,20}\b(?:sent|texted|emailed)|\b(?:sent|texted|emailed)\b.{0,40}security code|one.?time.?(code|password)|\bOTP\b/i;
// 银行卡的格子要有凭据才算：认漏了，按付款的时候照样弹框问；认错了，那一格永远填不上。自己写着的（BANK）算；写着「卡号」这些的（CARD）看前面紧挨着的是哪种卡：银行、信用、Visa（ISSUER）是，
// 没说哪种的（UNSAID：「请输入卡号」「Long card number」「安全码」「持卡人」）要同一张表单里还有别的凭据（PROOF），别的哪种都不是（就诊卡号、Gift card number、护照有效期）。Account number 要这一页还说着银行（NEAR_BANK），电表、会员也有
const BANK = /银行卡|信用卡|储蓄卡|借记卡|银行账[号户]|\bIBAN\b|sort code|credit card|debit card|\bCV[VC]2?\b/i;
const CARD = /卡号|card ?(?:number|no)\b|安全码|security code|有效期|持卡人|card ?holder|name on card/gi, ACCOUNT = /account ?(?:number|no)\b/i, NEAR_BANK = /bank|银行|sort code|\bIBAN\b|routing|swift/i;
const ISSUER = /(?:银行|信用|借记|储蓄|付款|支付|credit|debit|bank|payment|visa|master ?card|amex|american express)\s*卡?$/i, UNSAID = /(?:^|[^\p{L}\p{N}]|[入写的您你我新整]|(?<![a-z])(?:your|the|my|enter|full|long|new|this)|\d{1,2}[\s–-]*(?:digits?|位(?:数字)?(?:的)?))$/iu;
const PROOF = /\bCV[VC]2?\b|有效期|\bexpir(?:y|es|ation)\b|持卡人|card ?holder|银行|\bIBAN\b|sort code|付款|支付|payment/i;
const DATES = { date: '日期，写成 2027-03-01', month: '月份，写成 2027-03', time: '时间，写成 14:30', week: '周，写成 2027-W09', 'datetime-local': '写成 2027-03-01T14:30' };

const CONTROL = 'a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],[role=switch],[role=option],[role=combobox],[contenteditable=true],[contenteditable=""],[contenteditable=plaintext-only]';

// 网页上的字都从这里过：只要前 n 个字，按整个字数，表情不切成半个；网页上本来就坏的半个字、\0 去掉——写不进文件、总账不收，这一页就走不下去了
const whole = (s, n) => (n ? [...s.slice(0, 2 * n)].slice(0, n).join('') : s).replace(/\p{Surrogate}|\0/gu, '');
const deep = (fn) => function go(x) { return typeof x === 'string' ? fn(x) : Array.isArray(x) ? x.map(go) : x && typeof x === 'object' ? Object.fromEntries(Object.entries(x).map(([k, v]) => [fn(k), go(v)])) : x; };      // 里面每一段字都过一遍，键也是
const clean = deep((s) => whole(s)), hidden = deep((s) => hide(s));     // hidden：抹掉密码。一段一段地抹，不在写好的 JSON 上抹：密码是几个数的，会把别的数、编号切坏

// 说钱的，宁多勿少：漏了一句，关卡就不知道这一下要花钱。SUM 带币种的钱数；PRICE 没写币种的（「总价 1900」「每晚 680」），数后面跟着人、件、天、小时的不是钱；TOTAL 合计、金额这类字，同一句里有数就算；
// DEAL 退不退、会不会扣款；FIRST 说总数、扣款、不退的，排在前面
const any = (s) => s.replace(/(?<!\\)[a-z]/g, (c) => `[${c}${c.toUpperCase()}]`);      // 大小写都算
const COIN = any('rmb|cny|usd|gbp|eur|hkd|jpy|aud|cad|sgd|chf|sek|nok|dkk|pln|czk|huf|thb|krw|inr|twd|nzd'), CODE = Intl.supportedValuesOf('currency').join('|');      // CODE：各国的三个字母，大写才算——小写的 try、all、top 是平常的词
const SUM = new RegExp('\\p{Sc}\\s*\\d[\\d,.]*|(?<![\\d.]|\\d,)\\d[\\d,.]*\\s*[万千百]?\\s*(?:\\p{Sc}|元|円|块钱?|人民币|港币|美[元金]|英镑|欧元|日元|澳元|加元|新币|韩元|卢布|泰铢|克朗|法郎|卢比|兹罗提|里拉|(?:' + COIN + '|' + CODE + any('|kr|zł|kč|lei|pounds?|dollars?|euros?|yen|baht|rupees?|krono?r|kroner') + ')(?!\\p{L}))'
  + '|(?:人民币|[港美日澳加新欧韩]元|港币|美金|新币|英镑)\\s*\\d[\\d,.]*|(?<!\\p{L})(?:' + COIN + any('|kr\\.?|rs\\.?') + '|RM|(?=[A-Z]{3})(?:' + CODE + '))\\s*\\d[\\d,.]*', 'gu');
const PRICE = new RegExp('(?:总[价计额]|合计|共计|小计|[应实待需]付|[应实]收|[票房单售原现特]价|优惠价|价[格钱]|报价|金额|(?<!免)费用?|每[晚人间位张份天月年次]|\\b(?:(?:grand |sub-?)?total|amount|price|fees?|fare|cost|(?:nightly|daily|room) rate|balance)(?: due)?\\b)'
  + '(?:\\s*[(（][^()（）\\d]{0,8}[)）])?\\s*(?:[为是共约仅:：=]|只要|低至|is\\b|of\\b)?\\s*(?!0+(?:\\.0+)?(?![\\d.]))\\d[\\d,]*(?:\\.\\d+)?'
  + '(?![\\da-z%％]|[,.:：/~-]\\d|\\s*(?:[个人位项件张天晚夜间次份条页步题篇本年月日号时分秒点米层楼室户家名桌台辆岁度站班席折种类款笔单门瓶杯斤例周季粒片包袋盒套倍]|小时|公里)|\\s+(?!(?:incl|including|inclusive|per|for|due|to|in|plus|each|and|or|today|now|tax|vat)\\b)[a-z])', 'gi');
const DEAL = /[不无没][能可予许得法有支持]{0,2}\s*(?:退|取消|改签|更改)|概不|不改(?!变)|扣[款费除取]|代扣|(?:立即|马上|直接)(?:支付|付款|付钱|扣)|自动[续扣]|续[费订]|预授权|违约金|手续费|滞纳金|押金|[定订]金|退[款费票订改还]|免费取消|refund|(?:cannot|can't|can not|no) (?:be )?(?:cancel|chang)|(?:will|'ll) (?:be )?(?:charg|bill|debit)|auto-?renew|renews? (?:automatically|every|each)|cancellation (?:fee|charge)|deposit|direct debit/i;
const TOTAL = /总[价计额]|[合总總小共][计計]|[应應实實待需][付付缴]|[金总總]?[额額](?!外|度|头)|价[格钱]|費用|\b(?:total|amount|balance|price|fare)\b/i;
const FIRST = /总[价计额]|合计|共计|应付|实付|不退|扣[款费]|自动续|不[可能予]|total|amount due|non-?refundable|charged|renew/i;
// PAYEE 付给谁，后面跟着名字的（「收款方：某某公司」「由某某收取」「Payable to …」）；OWED 单独一格只写着「收款方」的，名字在下一格
const OWED = /^(?:收款(?:方|人|账[户号]|单位|商户|公司)|对方(?:户名|账[户号]|名称)|户名|商户|商家|卖家|(?:payee|recipient|beneficiary|merchant|seller))(?:名称?|全称|姓名| ?name)?\s*[:：]?$/i;
const PAYEE = /(?:收款(?:方|人|账[户号]|单位|商户|公司)|对方(?:户名|账[户号]|名称)|户名|商户|商家|卖家|\b(?:payee|recipient|beneficiary|merchant|seller))(?:名称?|全称|姓名| ?name)?(?:\s*[:：]\s*|\s+)[\p{L}\d]|收款[方人](?!式|信息|须知|管理|列表|资料|姓名|名称?|账)\p{L}{2}|(?:[付转汇]款?给|[转汇]入)\s*[:：]?\s*[\p{L}\d]{2}|由[^，。,;；]{2,40}(?:收取|收款|代收)|\b(?:payable|payment|pay|paid|transfer) to\b\s*:?\s*\p{L}|\b(?:sold|billed|charged) by\b\s*:?\s*\p{L}/iu;
// 倒计时、时钟，每一秒都变
const TICKS = [/(?<!\d)(?:\d{1,6}\s?(?:天|days?|小时|时|hours?|hrs?|h|分钟?|min(?:ute)?s?|m)\s?){0,3}\d{1,6}\s?(?:秒钟?|sec(?:ond)?s?|s)(?![a-z\d])/gi, /\d{1,2}[:：]\d{2}[:：]\d{2}/g, /(?<!\d)\d{1,4}[:：]\d{2}(?=\s?(?:内|后|left|remaining))/gi,
  /(?<=(?:剩余?|还[剩有]|倒计时|left|remaining|expires? in|ends in)[^\d，。,.]{0,8})(?:\d{1,4}[:：]\d{2}|(?:\d{1,6}\s?(?:天|days?|小时|时|hours?|hrs?|分钟?|min(?:ute)?s?)\s?){1,3})/gi];
const steady = (x) => TICKS.reduce((s, t) => s.replace(t, '…'), x);     // 时间换成「…」，走一秒还是同一句
const calm = (x) => steady(x).replace(/[(（]\s*\d{1,3}\s*[)）]/g, '…');   // 「重新发送 (59)」这种只有一个数的也换
const dig = (x) => calm(x).replace(/\d+(?:[.,:：]\d+)*/g, '#');       // 数都换掉：只差几个数的，换完一样
const costs = (s) => Boolean(s.match(SUM) || s.match(PRICE) || (TOTAL.test(s) && /\d/.test(s)) || DEAL.test(s));

// 网页组件（影子 DOM）里的东西，querySelector、closest、TreeWalker 都走不进去也走不出来，这几个走得过去。照排出来的样子走：插进组件里的，算在插的那个位置上
const outer = (n) => n.assignedSlot ?? n.parentElement ?? n.getRootNode().host ?? null;      // 往外一层
const around = (e, what) => { while (e && !e.matches(what)) e = outer(e); return e; };       // 组件里外都算的 closest
const nodesOf = function* (top) {                                    // 它和它里面的每一个东西、每一段字，按先后，要一个找一个
  const todo = [top];
  while (todo.length) {
    const n = todo.pop(), put = n.localName === 'slot' ? n.assignedNodes() : [];
    yield n;
    for (const k of [...(put.length ? put : (n.shadowRoot ?? n).childNodes)].reverse()) todo.push(k);
  }
};
const drawn = (n) => { const r = document.createRange(); r.selectNodeContents(n); return r.getClientRects().length > 0 && getComputedStyle(n.parentElement ?? n.getRootNode().host).visibility !== 'hidden'; };      // 这一段字排出来了没有

// 送进网页里跑的函数，整段会变成字符串，用不了外面的变量：用得到的写进它里面
const sent = (fn) => (0, eval)(`(${String(fn).replace('{', `{ const whole = ${whole}, outer = ${outer}, around = ${around}, nodesOf = ${nodesOf}, drawn = ${drawn}, SUM = ${SUM}, PRICE = ${PRICE}, DEAL = ${DEAL}, TOTAL = ${TOTAL}, FIRST = ${FIRST}, PAYEE = ${PAYEE}, OWED = ${OWED}, TICKS = [${TICKS}], steady = ${steady}, costs = ${costs}, CONTROL = '${CONTROL}';`)})`);

// 在网页里跑：一个东西是什么
const describe = sent(function (el) {
  const clean = (s) => (s ?? '').replace(/\s+/g, ' ').trim();
  const t = around(el, CONTROL) ?? el.closest('label')?.control ?? el, plain = !t.matches(CONTROL);
  const a = (n) => t.getAttribute(n), root = t.getRootNode(), win = t.ownerDocument.defaultView;
  const named = (ids) => clean((ids ?? '').split(/\s+/).map((i) => (i ? root.getElementById(i)?.innerText : '')).join(' '));
  const tag = t.tagName.toLowerCase(), type = tag === 'input' || tag === 'button' ? t.type : tag;
  const cell = t.closest('td,th,dd')?.previousElementSibling;
  const own = clean(named(a('aria-labelledby')) || a('aria-label') || [...(t.labels ?? [])].map((l) => l.innerText).join(' '));
  const label = own || (plain ? '' : clean(cell?.innerText) || clean(a('placeholder') || a('title')) || whole(clean(t.previousElementSibling?.innerText), 40));
  const box = t.closest('fieldset,[role=group],[role=radiogroup]');
  const group = box ? clean(box.querySelector(':scope > legend')?.innerText || named(box.getAttribute('aria-labelledby')) || box.getAttribute('aria-label')) : '';
  const on = t.checked ?? a('aria-checked') === 'true', opt = tag === 'select' ? t.selectedOptions[0] : null;
  const picked = (s) => (/^(-+|请选择.*|(please )?(select|choose)\b.*)$/i.test(clean(s)) ? '' : clean(s));      // 下拉里的「请选择」：没选
  const skin = win.getComputedStyle(t), dots = /^(input|textarea)$/.test(tag) && type !== 'password' && (!/^(none)?$/.test(skin.webkitTextSecurity ?? '') || /security|password/i.test(skin.fontFamily));      // 平常的格子，字盖成圆点的
  const value = type === 'checkbox' || a('role') === 'checkbox' || a('role') === 'switch' ? (on ? '勾上' : '')
    : type === 'radio' || a('role') === 'radio' ? (on ? own || '选中' : '')
    : tag === 'select' ? (!opt || opt.value === '' ? '' : picked(opt.label))
    : type === 'password' || dots ? (t.value ? '（已填）' : '')                  // 密码不带出网页
    : /^(input|textarea)$/.test(tag) ? t.value : a('role') === 'combobox' ? picked(t.innerText) : plain ? '' : clean(t.innerText);
  const to = (u) => new URL(u || '', win.location.href);
  // 真链接：去的是另一个地址（# 后面的不算），自己身上没有 onclick，也不是下载
  const link = tag === 'a' && /^https?:$/.test(t.protocol) && t.href.split('#')[0] !== win.location.href.split('#')[0] && a('onclick') === null && !t.onclick && a('download') === null;
  // 按的东西在不在表单里：写着交（submit）的，交到哪；type=button 的、不是真链接的 <a>，交的动作多半在脚本里，也算在表单里
  const inside = t.form ?? around(t, 'form'), sends = type === 'submit' || type === 'image', forms = win.__errandForms ??= new Map();
  if (inside && !forms.has(inside)) forms.set(inside, forms.size);
  const pressed = !link && !/^(select|textarea)$/.test(tag) && (tag !== 'input' || /^(submit|image|button|reset)$/.test(type)) && !t.isContentEditable;
  const form = inside && pressed
    ? { method: sends ? (a('formmethod') || inside.getAttribute('method') || '').toLowerCase() || null : null, host: sends ? to(a('formaction') || inside.getAttribute('action')).hostname : win.location.hostname } : null;
  const r = t.getBoundingClientRect(), w = win, typed = tag === 'textarea' || (tag === 'input' && /^(text|search|email|tel|url|number|date|month|time|week|datetime-local)$/.test(type) && a('role') !== 'combobox');
  let clear = 1, small = r.width < 3 || r.height < 3;
  for (let e = t; e; e = outer(e)) { const c = w.getComputedStyle(e), b = e.getBoundingClientRect(); clear *= c.opacity; small ||= e !== t && c.overflow !== 'visible' && (b.width < 3 || b.height < 3); }
  // 一块地方（表格行、一段字）：上面写的头 200 个字，和第一处不在按钮、链接里的字在哪儿——点就点在那几个字上，正中间可能是空的，也可能正好是别的按钮
  let brief = '', spot = null;
  if (plain) for (const n of nodesOf(t)) {
    if (n.nodeType !== 3 || !n.data.trim() || around(outer(n), 'script,style,noscript') || !drawn(n)) continue;
    const range = t.ownerDocument.createRange(); range.selectNodeContents(n); const [q] = range.getClientRects();
    if (!q.width || !q.height) continue;
    brief += ` ${n.data}`;
    if (!around(outer(n), CONTROL)) spot ??= { x: q.left + q.width / 2 - r.left - t.clientLeft, y: q.top + q.height / 2 - r.top - t.clientTop };
    if (brief.length >= 200) break;
  }
  const words = clean(plain ? brief : t.innerText || [...nodesOf(t)].filter((n) => n.nodeType === 3 && drawn(n)).map((n) => n.data).join(' '));      // innerText 不算插进组件里的字
  // 只有图标、没写字的：图标在代码里叫什么（trash、fa-download），没有的看样式名、data-、onclick 里写着什么（btn-del、delete、delRow）。人看图标，它看这个
  const ICON = /icon|glyph|^(fa|bi|mdi|ri|ti|lucide)-/i, bald = !words && !own, parts = bald ? [t, ...[...t.querySelectorAll('svg,use,i,span,img')].slice(0, 10)] : [];
  const STYLE = /[\d:[\]/!]|^(css|sc|jsx?|svelte|flex|grid|block|inline|hidden|relative|absolute|fixed|rounded|border|items|justify|text|bg|cursor|font|shadow|transition|opacity|outline|overflow|btn|button|active|disabled|clickable|pointer)$|^(items|justify|text|bg|cursor|font|shadow|transition|border|rounded|focus|hover|css|sc|jsx|svelte)-/i;      // 只管样子的，和编出来的
  const says = (all) => whole([...new Set(all.filter(Boolean).map((x) => clean(x).replace(/^#|\.\w+$/g, '')).filter((x) => /[^\W\d_]{2}|[\u4e00-\u9fff]/.test(x) && x.length <= 40 && !x.includes('/')))].join(' '), 80);
  const icon = says(parts.flatMap((e) => [e.getAttribute('data-icon'), e.getAttribute('data-testid'), e.id, e.localName === 'use' && (e.getAttribute('href') ?? e.getAttribute('xlink:href')), e.localName === 'img' && (e.getAttribute('src') ?? '').split(/[?#]/)[0].split('/').at(-1), ...[...e.classList].filter((c) => ICON.test(c))]));
  const code = !bald || icon ? '' : says(parts.flatMap((e) => [...[...e.attributes].filter((x) => x.name.startsWith('data-') && x.name !== 'data-errand').map((x) => x.value), ...[...e.classList].filter((c) => !STYLE.test(c)), /^\s*(?:return\s+)?(?:\w+\.)*(\w+)\s*\(/.exec(e.getAttribute('onclick') ?? '')?.[1]]));
  // 它在哪一行、哪一条、哪一张卡片里：那里面除了它自己还写着什么。一行一个「删除」，靠这个分得出删的是哪一个。卡片在代码里没有记号：和挨着的那一块是同一种、里面也有能按的、三百字以内的，算一张
  const mine = new Set([t, ...(t.labels ?? [])]), operable = (e) => { for (const n of nodesOf(e)) if (n.nodeType === 1 && n.matches(CONTROL)) return true; return false; };
  const besides = (e) => {
    let s = '';
    for (const n of nodesOf(e)) {
      if (n.nodeType !== 3 || !n.data.trim()) continue;
      let x = outer(n); while (x !== e && !mine.has(x) && !x.matches('script,style,noscript,option,textarea')) x = outer(x);
      if (x === e && drawn(n) && (s = clean(`${s} ${n.data}`)).length > 300) break;
    }
    return s;
  };
  let row = '';
  for (let e = outer(t); e && e !== t.ownerDocument.body && !row; e = outer(e)) {
    const line = e.matches('tr,[role=row],li,[role=listitem],[role=option],article,[role=article]');
    if (!line && (e.matches('td,th,[role=cell],[role=gridcell]') || ![e.previousElementSibling, e.nextElementSibling].some((x) => x?.localName === e.localName && x.classList[0] === e.classList[0] && operable(x)))) continue;
    const said = besides(e);
    if (line || said.length <= 300) row = whole(said, 120);
  }
  const unseen = small || clear < 0.05 || r.right + w.scrollX <= 0 || r.bottom + w.scrollY <= 0, veiled = typed && unseen;
  return { tag, type, dots, own, label, group, name: a('name') || t.id || '', set: a('name') || '', autocomplete: a('autocomplete') || '', value,
    hint: clean(a('placeholder')), icon, code,
    row, cell: type === 'radio' || a('role') === 'radio' ? clean(cell?.innerText) : '',
    text: whole([...new Set([words, tag === 'input' && !('checked' in t && /checkbox|radio/.test(type)) && /submit|button|reset|image/.test(type) ? clean(t.value) : '', clean(a('aria-label')), clean(a('title')), clean(a('alt')), ...(plain && brief ? [] : [...t.querySelectorAll('img[alt]')].slice(0, 5)).map((i) => clean(i.alt))])].filter(Boolean).join(' / '), 200),
    veiled, unseen, plain, spot, pressed, autofilled: t.matches(':autofill'), doc: win.__errandDoc ??= Math.random(), required: t.required === true || a('aria-required') === 'true', readonly: t.readOnly === true,
    options: tag === 'select' ? [...t.options].map((o) => clean(o.label)) : null,
    form, href: link ? t.hostname : null, to: link ? t.href : null, summary: tag === 'summary' && a('onclick') === null && !t.onclick,
    sends: !!inside && sends, list: a('aria-haspopup') === 'listbox' && !sends, opens: a('aria-expanded') !== null || (a('aria-haspopup') ?? 'false') !== 'false', box: inside ? forms.get(inside) : -1, host: win.location.hostname };
});

// 在网页里跑：这张表单里（不在表单里的，整页去掉导航和页脚），说到按、继续、最后一步，说到提交、说改不了撤不回的几句：words.py 的 final 看是不是按下去就交。同一张表单里的东西都是这几句，只算一次
const nearby = sent(function (el) {
  const t = around(el, CONTROL) ?? el, inside = t.form ?? around(t, 'form'), page = inside ?? document.body, clean = (s) => s.replace(/\s+/g, ' ').trim(), BREAK = 'br,hr,input,select,textarea,label,legend', KEY = 'button,[role=button]';
  const row = (n) => { let e = outer(n); while (e !== page && !e.matches('label,legend') && /^(inline|contents)/.test(getComputedStyle(e).display)) e = outer(e); return e; };
  const lines = []; let last = null;                                 // 一行一行的字，和 innerText 差在：格子的名字、格子断行；并排的按钮各是各的（「城市 [　] 上一步 继续」不是一句话），夹在一句话里的按钮不断
  for (const n of nodesOf(page)) {
    if (n.nodeType === 1) { if (n !== page && n.matches(BREAK)) last = null; continue; }
    if (n.nodeType !== 3) continue;
    const e = outer(n);
    if (!n.data.trim() || around(e, 'script,style,noscript,option,textarea') || !drawn(n) || (!inside && around(e, 'nav,footer,[role=navigation],[role=contentinfo]'))) { if (last && !n.data.trim()) lines.at(-1).push([' ', null]); continue; }
    const at = row(n);
    if (at !== last) lines.push([]);
    lines.at(-1).push([n.data, around(e, KEY)]); last = at;
  }
  const said = lines.flatMap((l) => (l.some(([x, key]) => x.trim() && !key) ? [l.map(([x]) => x).join('')] : [...new Set(l.map(([, key]) => key))].filter(Boolean).map((key) => l.filter(([, k]) => k === key).map(([x]) => x).join(''))));
  const told = /[点按击继存选改退换补锁撤扣费钱款给将会限]|不[可能得许准予再允支受接]|下一|最后|最终|提交|递交|交上去|反悔|不可逆|概不|一[经次]|无法|没法|没办法|即[止时将生]|回不了|视为|机会|卡[里中上]|永久|禁止|严禁|没有|更正|编辑|冻结|注销|作废|失效|公[示开]|下单|放弃|通知|代[您你为]|自动|立即|马上|归|客服|click|press|continu|select|proceed|submi|sav|tap|choos|last|final|next|button|irrevers|undo|binding|\bno\b|\bnot\b|n[’']t\b|cannot|unable|will|shall|[’']ll\b|only|once|permanent|lock|charge|commit|chance|attempt|try|disabled|refund|possible|lose|lost|share|cost|fee|clos|waiv|forfeit|bill|money|pay|deduct|straight|stay|use up|expir|automatic|immediate|instant|accept|agree|notif|leaving|go(?:es|ing) (?:to|on|live)|就|默认|回头|影响|生效|becom|effect|counts?|giv(?:e|ing) up|gets?\b|pass|nobody|kept|ends?\b|shot|stands/i, on = /^(?:此|这|该|本操作|之后|随后|届时|然后|一旦|(?:this|it|that|these|then|after|once|you|we)\b)/i;
  return [...new Set(said.flatMap((line) => {
    const says = line.split(/(?<=[。！!；;])|(?<=[.?])\s+/).map(clean);
    return says.map((x, k) => (says[k + 1] && on.test(says[k + 1]) ? `${x} ${says[k + 1]}` : x)).filter((x) => told.test(x));      // 「点击继续。此操作不可撤销。」：后面那句说的就是它，连着
  }))].slice(0, 201).map((x) => whole(x, 300));
});

// 在网页里跑：项数多过 long 的下拉，选项先从快照里藏起来；long 是 0：放回来
const hush = sent(function (long) {
  const all = [...nodesOf(document)].filter((e) => e.localName === 'select');
  if (!long) { for (const s of all) for (const o of s.querySelectorAll('option[data-errand]')) { o.removeAttribute('aria-hidden'); o.removeAttribute('data-errand'); } return; }
  for (const s of all) if (s.options.length > long) for (const o of s.options) { o.setAttribute('aria-hidden', 'true'); o.setAttribute('data-errand', ''); }
});

// 在网页里跑：人看不见的字先从快照里拿掉，on 是 false 放回来。格子的标签、按钮、链接上的不动（给读屏软件的名字，别处看不到）。
// 看不见：字号不到 4，移出屏幕，外面的框小到看不见，透明，字和底一个颜色；写在一块地方的 aria-label 里的（不是格子、按钮、一组格子的名字）。
// 颜色由浏览器算（什么写法都行）。有把握才拿：底是图、渐变、半透明的，压在别的有颜色的东西上的，颜色算不出来的，都当看得见；照颜色判，一半以上的字都看不见的，是认错了，一段都不拿
const veil = sent(function veil(on, view = window) {
  const { document } = view, all = [...nodesOf(document)], here = all.filter((n) => n.nodeType === 1);
  for (const f of here) if (/^i?frame$/.test(f.localName) && f.contentDocument) veil(on, f.contentWindow);      // 嵌进来的、同一个网站的
  for (const [n, was] of view.__errandVeil ?? []) if (n.data === '') n.data = was;
  for (const [e, name, was] of view.__errandNames ?? []) e.setAttribute(name, was);
  for (const n of view.__errandSpots ?? []) n.remove();
  for (const [e, was, how] of view.__errandHands ?? []) e.style.setProperty('cursor', was, how);
  view.__errandVeil = view.__errandNames = view.__errandSpots = view.__errandHands = null;
  if (!on) return;
  const css = new Map(), styled = (e) => css.get(e) ?? css.set(e, getComputedStyle(e)).get(e);
  // 点得动的（有 onclick、能用 Tab 走到、鼠标移上去变成手），快照可能只当它是字、不给 ref：行内的一段字（<span>详情</span>），多放一个空的进去；写着 role=presentation 的，那几个字先拿掉
  const hot = (e) => e.matches('[onclick],[tabindex]') || e.onclick || (styled(e).cursor === 'pointer' && outer(e) && styled(outer(e)).cursor !== 'pointer');
  const INLINE = 'span,b,i,em,strong,u,small,a:not([href]),font', NONE = '[role=none],[role=presentation]';
  view.__errandSpots = here.filter((e) => e.matches(INLINE) && e.childNodes.length === 1 && e.firstChild.nodeType === 3 && e.firstChild.data.trim() && hot(e)).map((e) => e.appendChild(document.createTextNode('')));
  // 只有图标、又没变成手的，快照里整个没有：看的时候先让它变成手
  view.__errandHands = here.filter((e) => (e.matches('[onclick],[tabindex="0"]') || e.onclick) && !e.matches('a[href],button,input,select,textarea,svg *') && styled(e).cursor !== 'pointer' && !e.textContent.trim() && e.getClientRects().length).map((e) => [e, e.style.getPropertyValue('cursor'), e.style.getPropertyPriority('cursor')]);
  for (const [e] of view.__errandHands) e.style.setProperty('cursor', 'pointer', 'important');
  const names = here.filter((e) => e.matches('[aria-label]') && e.matches('section,article,aside,nav,main,header,footer,form,div,p,span,ul,ol') && /^(region|navigation|main|complementary|note|article|)$/.test(e.getAttribute('role') ?? '') && !e.isContentEditable).map((e) => [e, 'aria-label']);
  view.__errandNames = [...names, ...here.filter((e) => e.matches(NONE) && hot(e)).map((e) => [e, 'role'])].map(([e, name]) => [e, name, e.getAttribute(name)]);
  const pen = document.createElement('canvas').getContext('2d', { willReadFrequently: true }), known = new Map();
  const rgb = (c) => known.get(c) ?? known.set(c, (() => {            // [红, 绿, 蓝, 透明度]；浏览器不认得的写法 null
    pen.fillStyle = '#010203'; pen.fillStyle = c; const one = pen.fillStyle; pen.fillStyle = '#030201'; pen.fillStyle = c;
    if (one !== pen.fillStyle) return null;
    pen.clearRect(0, 0, 1, 1); pen.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = pen.getImageData(0, 0, 1, 1).data; return [r, g, b, a / 255];
  })()).get(c);
  const near = (a, b) => [0, 1, 2].every((k) => Math.abs(a[k] - b[k]) < 12);
  // 它自己的底：颜色；'?' 认不出（图、渐变、半透明、算不出来的）；null 没有底，看外面一层
  const paint = (e) => { const c = styled(e), b = rgb(c.backgroundColor); return c.backgroundImage !== 'none' || /^(img|video|canvas|svg|picture|iframe|object|embed)$/i.test(e.tagName) || !b ? '?' : b[3] > 0.95 ? b : b[3] > 0.05 ? '?' : null; };
  const probe = document.documentElement.appendChild(document.createElement('i')); probe.style.cssText = 'background: Canvas';      // 一层底都没写的，是浏览器给的：平时白，color-scheme: dark 的是深的
  const base = view === top ? rgb(getComputedStyle(probe).backgroundColor) ?? '?' : '?'; probe.remove();
  let laid; const over = (n, ups, r) => (laid ??= here.map((e) => [e, paint(e), e.getBoundingClientRect()]).filter(([, p]) => p)).filter(([e, , b]) => !ups.has(e) && b.left < r.right && b.right > r.left && b.top < r.bottom && b.bottom > r.top);
  // 一段字：'gone' 照位置、大小看不见；'pale' 照颜色看不见；null 看得见
  const lost = (n) => {
    const range = document.createRange(); range.selectNodeContents(n);
    const r = range.getBoundingClientRect(), own = styled(n.parentElement ?? n.getRootNode().host), ink = rgb(own.webkitTextFillColor || own.color), ups = new Set();
    let clear = 1, small = false, ground = null, cut = false;         // cut：底只画在字上的（渐变的大字），字写成透明也看得见
    for (let e = outer(n); e; e = outer(e)) {
      const c = styled(e), b = e.getBoundingClientRect();
      ups.add(e); clear *= c.opacity; ground ??= paint(e); cut ||= /text/.test(`${c.webkitBackgroundClip} ${c.backgroundClip}`);
      small ||= (c.overflow !== 'visible' && c.display !== 'contents' && (b.width < 3 || b.height < 3)) || /^rect\((0|1)px,? (0|1)px,? (0|1)px,? (0|1)px\)$/.test(c.clip) || /^inset\((50|100)%/.test(c.clipPath);
    }
    if (small || parseFloat(own.fontSize) < 4 || r.right + view.scrollX <= 0 || r.bottom + view.scrollY <= 0) return 'gone';
    if (clear < 0.05) return 'pale';
    if (!ink || cut) return null;
    if (ink[3] < 0.05) return 'pale';
    ground ??= base;
    return ground !== '?' && near(ink, ground) && over(n, ups, r).every(([, p]) => p !== '?' && near(ink, p)) ? 'pale' : null;
  };
  const words = all.filter((n) => n.nodeType === 3 && n.data.trim() && !around(outer(n), 'script,style,noscript') && drawn(n)), how = new Map(words.map((n) => [n, lost(n)]));
  const wrong = 2 * words.filter((n) => how.get(n) === 'pale').length > words.length;
  view.__errandVeil = words.filter((n) => (how.get(n) === 'gone' || (how.get(n) === 'pale' && !wrong)) && !around(outer(n), 'label,button,a,legend,caption,th,option,select,textarea,[role=button],[role=link]')).map((n) => [n, n.data]);
  for (const [n] of view.__errandVeil) n.data = '';
  for (const [e, name] of view.__errandNames) e.removeAttribute(name);
});

// 在网页里跑：焦点在哪一格，露着的弹框是哪几个
const facing = sent(function () {
  let a = document.activeElement; while (a?.shadowRoot?.activeElement) a = a.shadowRoot.activeElement;
  const clean = (s) => whole((s ?? '').replace(/\s+/g, ' ').trim(), 80);
  const boxes = [...nodesOf(document.body)].filter((e) => e.nodeType === 1 && e.matches('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]') && e.getClientRects().length);
  return [a && a !== document.body ? [a.tagName, a.type, a.getAttribute('name'), a.id, a.getAttribute('aria-label')] : null, boxes.map((e) => clean(e.getAttribute('aria-label') || e.innerText))];
});

// 在网页里跑：这一页的大标题
const heads = sent(function () {
  return [...nodesOf(document)].filter((e) => e.nodeType === 1 && e.matches('h1,h2,[role=heading][aria-level="1"],[role=heading][aria-level="2"]') && e.getClientRects().length).map((e) => whole((e.innerText ?? '').replace(/\s+/g, ' ').trim(), 200)).filter(Boolean);
});

// 在网页里跑（看不见的字已经拿掉的时候）：这一页上写着钱数的、说不退不改、会扣款、自动续费的句子，和说付给谁的（页脚里的不算；离按钮最近的五句，一页货架每件都写着卖家）。说总数、扣款、不退的在前，付给谁的其次。只在这里认，关卡照抄。
// 倒计时、时钟换成「…」。按钮上的不算：按的那个东西自己变没变另外比
const terms = sent(function () {
  const clean = (s) => s.replace(/\s+/g, ' ').trim();
  const row = (e) => { while (e !== document.body && /^(inline|contents)/.test(getComputedStyle(e).display)) e = outer(e); return around(e, 'tr,[role=row]') ?? e; };
  const lines = [], keys = [], foot = new Set(); let last = null;    // keys：按钮排在第几行；foot：页脚里的是哪几行
  for (const n of nodesOf(document.body)) {
    if (n.nodeType === 1 && n.matches('button,[role=button],input[type=submit],input[type=image]') && n.getClientRects().length) keys.push(lines.length - 0.5);
    if (n.nodeType !== 3) continue;
    if (!n.data.trim()) { if (last) lines[lines.length - 1] += ' '; continue; }      // 「Pay」空格「GBP 45」：不留着空格就连成 PayGBP，认不出是钱
    if (around(outer(n), 'script,style,noscript,option,textarea,button,[role=button]') || !drawn(n)) continue;
    const at = row(outer(n)), cell = around(outer(n), 'td,th,[role=cell]');
    if (at !== last?.at) lines.push(''); else if (cell !== last.cell) lines[lines.length - 1] += ' ';
    lines[lines.length - 1] += n.data; last = { at, cell };
    if (around(at, 'footer,[role=contentinfo],[class*=footer i],[id*=footer i]')) foot.add(lines.length - 1);
  }
  const far = (k) => Math.min(...keys.map((x) => Math.abs(k - x))), all = new Map();      // 那一句 → 离最近的按钮几行
  // 一大段话只留说钱的那一处前后
  const cut = (s) => { const k = [SUM, FIRST, PAYEE].map((x) => s.search(x)).find((x) => x >= 0); return s.length <= 200 ? s : s.slice(Math.max(0, k - 120), Math.max(0, k - 120) + 200); };
  lines.forEach((l, k) => {
    const s = clean(l), over = k ? clean(lines[k - 1]).slice(-40) : '', both = `${over} ${s}`.trim();      // 这一行只有钱数、只有一个数：是上一行说的那一样的；上一行只写着「收款方」的，这一行是名字
    const said = ((s.match(SUM) ? s.replace(SUM, '').replace(/[^\p{L}]/gu, '').length < 2 : (/^\d[\d,.]*$/.test(s) && both.match(PRICE)) || (OWED.test(over) && s.length <= 60)) ? both : s).split(/(?<=[。！!？?；;])|(?<=\.)\s+(?!\d)/).map((x) => steady(clean(x))).filter((x) => costs(x) || (!foot.has(k) && PAYEE.test(x)));
    for (const x of said) { const y = whole(cut(x)); all.set(y, Math.min(all.get(y) ?? Infinity, far(k))); }
  });
  const only = (s) => !costs(s), near = [...all].sort(([, x], [, y]) => (x === y ? 0 : x - y)), extra = new Set(near.filter(([s]) => only(s)).slice(5).map(([s]) => s)), rank = (s) => (FIRST.test(s) ? 2 : PAYEE.test(s) ? 1 : 0);
  return near.map(([s]) => s).filter((s) => !extra.has(s)).sort((a, b) => rank(b) - rank(a));
});

const LONG = 40, SIDE = { navigation: '导航', complementary: '侧栏', banner: '页眉', contentinfo: '页脚' };
// 标题、网址、回给模型的一页（连同网址标题）、报的错、快照里的一行、给关卡对依据的全文最多多少字：网页想写多长写多长，太长了总账放不下（一条 512 KB，gate.py 的 ledger），这一步就没记上；工具的回话到 28,000 字，Qwen Code 就换成一个文件
const TITLE = 300, ADDRESS = 20000, ROOM = 26000, ERROR = 4000, WIDE = 2000, TEXT = 100000;
const address = (u) => whole(u, ADDRESS), brief = (s) => whole(s, 60);
const LOAD = 15000, PRESS = 5000, SETTLE = 500;                     // 从开始点算，最多等网页多久；在网页上动的那一下自己最多多久；填完以后，给网页多久自己动
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
let agent, browser, tab, view = null, views = [];                   // view：上一眼的整页，见 look；views：最近五眼，新的在前
const state = { url: null, host: null, tab: null, title: '', page: '', text: '', heads: [], front: '', terms: [], items: {}, seen: {}, filled: [], opened: null, dialog: null };
if (fs.existsSync(RUN + '/state.json')) Object.assign(state, JSON.parse(fs.readFileSync(RUN + '/state.json', 'utf8')), { tab: null, items: {}, opened: null, dialog: null });      // 进程断了重起的：前面填过的、猜过的、见过的格子接着算；编号、标签页是上一个进程的，不要
const save = () => { fs.writeFileSync(RUN + '/state.json.new', JSON.stringify(hidden(state))); fs.renameSync(RUN + '/state.json.new', RUN + '/state.json'); };      // 断在哪儿，留下的都是整份的
const add = (name, row) => jot(name, { ...hidden(clean(row)), pass: row.pass });      // used.jsonl、did.jsonl 只有这里写
const links = new Set(rows('links.jsonl').flatMap((r) => r.links));       // 这件事里看过的网页上看得见的链接，关卡照它认哪些网址不是模型自己拼的
const star = /[*＊]/, bare = (s) => s.replace(/[*＊]/g, '').replace(/[\s:：]+$/, '').trim();

// 真的 Playwright Page。看、点、填都直接用它：browser-use 自己的快照只给两万字，点的那一下也不等「有没有被别的东西挡住」的结果
const paged = (t) => t?.context?.backend?.session?.tabs?.get(t.id);
function pageOf(t) {
  const p = paged(t)?.page;
  if (!p && t.context?.backend?.session?.tabs && !paged(t)) throw new Error(shut());
  if (!p) throw new Error('拿不到浏览器工具里的 Page，多半是 browser-use 升级了，browser.mjs 的 pageOf 要跟着改。告诉用户。');
  if (!heard.has(p)) {
    heard.add(p);
    p.on('dialog', (d) => { if (paged(tab)?.page === p) { boxed(d.type(), d.message()); ring?.(); } });
    p.on('request', (r) => asked(p, r));
    for (const over of ['requestfinished', 'requestfailed']) p.on(over, (r) => asks.delete(r));
    const c = p.context();                                           // 下载听整个浏览器的：在新标签页里开始的，那一页一闪就关了
    if (!heard.has(c)) { heard.add(c); c.on('download', (d) => { const e = { name: whole(d.suggestedFilename(), 200), t: Date.now(), late: 0 }; fell.push(e); d.failure().then((x) => { e.end = x; }, () => { e.end = null; }); }); }
  }
  return p;
}
const shut = () => `那一页已经关了（可能是用户关的）：${whole(state.title, 60)} ${state.url}。还要用的话，用 open 重新打开。`;      // 前面的「没做：」「不知道：」由 inTurn 照动没动过手加
// 这一页还没回完的请求：换一页的、网页脚本自己发的。usual：没按东西的时候也发过两回以上的（来回问有没有新消息的），不算在等它回话；换了一页从头数。pressing：上一次按下去的时刻
const asks = new Map(), usual = new Map(); let pressing = 0;
function asked(p, r) {
  const turn = r.isNavigationRequest(), t = Date.now();
  if (!turn && !/^(fetch|xhr)$/.test(r.resourceType())) return;
  const what = `${r.method()} ${r.url().split(/[?#]/)[0]}`;
  if (turn) { if (r.frame() === p.mainFrame()) usual.clear(); } else if (t > pressing + 2000) usual.set(what, (usual.get(what) ?? 0) + 1);
  asks.set(r, { p, what: turn ? '' : what, t });
}
const waiting = () => [...asks.values()].some((x) => x.p === paged(tab)?.page && x.t >= pressing && !(usual.get(x.what) > 1));      // 换到新标签页以后，老的那一张还在发的不算
const heard = new WeakSet(), guarded = new Set();        // 已经听着的 Page；见过是密码格的（哪一张网页|ref）
const at = (ref) => pageOf(tab).locator(`aria-ref=${ref}`);
// 问这个编号的东西一句。快照以后没了的回 null，不等它回来：一页几千样东西一起问，等的时限没法定。编号只在 Playwright 自己的那一层里认得（evaluateAll 在网页那一层找，找不到），先拿到东西再问
const each = async (ref, fn) => { const [h] = await at(ref).elementHandles(); if (!h) return null; try { return await h.evaluate(fn); } finally { h.dispose(); } };

// 真的密码格：值由程序去取，别的工具不填
const real = (d) => d.type === 'password' || d.dots || /password/.test(d.autocomplete);
// 这一格是什么：值要盖着的。密码 真的密码格；像密码 平常的格子，名字里写着密码（路由器的 Wi-Fi 密码），或者原来是密码格、点了「显示密码」（hid）：fill、password 都能填。
// 标题、name 里才写着密码的不算（「找回密码」那一页的邮箱）。says 名字、标题、name；near 这一页的格子、大标题写着什么
function guarding(d, label, name, says, hid, near, mates) {
  if (hid || real(d)) return hid && !real(d) ? '像密码' : '密码';
  if (d.autocomplete === 'one-time-code') return '验证码';
  if (d.autocomplete.startsWith('cc-')) return '银行卡';
  if (PASS.test(`${label} ${name}`) && !NOT_PASS.test(says)) return '像密码';
  if (ONCE.test(says)) return '验证码';
  if (BANK.test(says) || (ACCOUNT.test(says) && NEAR_BANK.test(near))) return '银行卡';
  const terms = [label, name, d.name].flatMap((x) => [...x.matchAll(CARD)].map((m) => [m[0], x.slice(0, m.index).trimEnd()])), of = /^(.*?)\s*(?:卡|\bcards?\b)/i.exec(d.group)?.[1];      // of：这一组写着是哪种卡的
  if (terms.some(([, x]) => ISSUER.test(x))) return '银行卡';
  if (!terms.length || [...terms.map(([, x]) => x), of ?? ''].some((x) => !UNSAID.test(x) && !ISSUER.test(x))) return null;
  return PROOF.test(mates().replaceAll(terms[0][0], '')) ? '银行卡' : /security code/i.test(says) ? '验证码' : null;      // 有效期自、有效期至，不互相作证。登录第二步的 Security code 是验证码
}
// 一行快照里的东西 → 关卡要看的样子。words 是 nearby 的几句
function item(role, name, d, words = [], hid = false, about = '', mates = () => '') {
  const pick = role === 'radio' || CHOICE.includes(role), fills = INPUT.includes(role), plain = !fills && !pick && !CLICK.includes(role);
  const label = bare(role === 'radio' ? d.group || d.cell || d.name : CHOICE.includes(role) ? state.opened?.label ?? '' : plain ? whole(name || d.own, 200) : name || d.label || d.name);
  const near = d.to && d.to.length <= ADDRESS;                      // 地址太长的，不当真链接
  const i = { role, label, choice: pick ? bare(name || d.own || d.text) : null, type: d.type, group: bare(d.group) === label ? '' : bare(d.group), name: role === 'radio' ? d.set : d.name, hint: d.hint, host: d.host, secret: null,
    value: role === 'radio' && d.value ? bare(name || d.own || d.text) : d.value || (fills && d.autofilled ? '（Chrome 填好的）' : ''), required: d.required || star.test(name || d.label) || star.test(role === 'radio' ? d.group || d.cell : ''),
    sig: JSON.stringify(hidden(mark(d, fills, words))), readonly: d.readonly, veiled: d.veiled, unseen: d.unseen, some: star.test(d.group), options: d.options, text: [...new Set([plain ? whole(name, 200) : name, ...d.text.split(' / ')])].filter(Boolean).join(' / '), row: d.row, icon: d.icon, code: d.code, form: d.form, href: near ? d.href : null, to: near ? d.to : null, summary: d.summary, sends: d.sends, list: d.list, opens: d.opens, words, box: d.box, autofilled: d.autofilled, ...(plain && { plain }) };
  const says = [label, d.group, d.name, name].join(' '), cell = !/^(checkbox|radio|switch)$/.test(role) && !/^(checkbox|radio|file|button|submit|image|reset)$/.test(d.type) && (fills || /^(input|textarea)$/.test(d.tag));      // 选「信用卡」的单选不是卡号；格子外面的 label 也带着它的值，一样盖
  i.secret = cell || real(d) ? guarding(d, label, name, says, hid, about, mates) : null;
  i.pass = /密码/.test(i.secret) || (cell && !i.secret && d.type !== 'email' && PASS.test(says) && !NOT_PASS.test(says));      // password 能填的
  if (i.secret) i.value = i.value && '（已填）';
  return i;
}
// 动手以前拿来比的：是不是关卡看的那个东西。旁边的字、同一行的字、组名、id 变了不算；自己没有名字的格子才认旁边那几个字，里面的数不算。exact 只盖掉时间，问过他的那一次用；money 是它边上说钱的几句
function mark(d, fills, words) {
  const text = [...new Set(fills ? [d.own || d.label.replace(/\d+/g, '…')] : [d.own, ...d.text.split(' / ')])].filter(Boolean);
  return { doc: d.doc, type: d.type, host: d.host, form: d.form, to: d.to, text: [...new Set(text.map(calm))].sort(), exact: text.map(steady).sort(), money: words.filter(costs).map(steady) };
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

const locks = () => Object.values(state.items).filter((i) => /密码/.test(i.secret) && INPUT.includes(i.role) && !i.unseen).map((i) => [cellOf(i), i.secret === '密码', `${i.label} ${i.name}`]);      // 这一页上的密码格（它外面的 label 也认成它，不算），是真的还是只是名字像，叫什么
const cellOf = (i) => keyOf(i).slice(state.page.length);            // 密码格不照页名认：没收、又来一遍的那张表，标题常改成「出错了」
const mine = (k) => state.filled.findLast((f) => f.key === k && !f.gone);       // 这一格我们最后一次填的

function remember(i) {        // 把这一格现在的样子记进 seen；单选的一组只占一条。since：从第几眼起一直在这一页上，翻走再回来就从头算
  const k = keyOf(i), old = state.seen[k], f = mine(k);
  const value = i.role === 'radio' ? i.value || (old?.role === 'radio' && old.look === state.look ? old.value : '') : i.value;
  if (f?.read === null && value && (value !== f.was || value === f.value)) f.read = value;
  state.seen[k] = { page: state.page, group: i.group, label: i.label, nth: i.nth, role: i.role, value, required: i.required || (i.role === 'radio' && old?.required) || false, secret: i.secret, box: i.box, look: state.look,
    since: old && old.look >= state.look - 1 ? old.since : state.look, ...(f?.read === null && { blind: true }) };
}

// ───────────── 一个一个来，到点、按了停就作废 ─────────────

class Gone extends Error { stop = true; }                           // 这一次已经作废了
class Off extends Error {}                                          // 正要点，网页重画了，手里的不在网页上了：没点上
class Boxed extends Error { stop = true; }                          // 网页弹了框，正等着的那一步等不到了
const soft = (v) => (e) => { if (e.stop) throw e; return v; };      // 网页正好在换、问不到的，当成 v
// turn：现在是第几次；hand：在网页上动着的那一下；stuck：动到一半网页弹了框，等框点了才落定的那一下；ring：网页弹了框，叫醒现在这一次；box：弹着的框是什么时候弹的；dark：哪个标签页上看不见的字还没放回去
let line = Promise.resolve(), turn = 0, hand = null, stuck = null, ring = null, box = null, dark = null;

// 动手的工具都从这里过：前一个完了、它在网页上动着的那一下也落定了，才轮到这一个。run 拿到 alive（作废没有）和 step（等一样东西，等到了先看作废没有）
const inTurn = (run) => (args, { signal }) => {
  const go = line.then(async () => {
    await Promise.allSettled([hand]);
    if (signal.aborted) throw new Error('没做：停下了。');
    const me = ++turn, marks = {}, alive = () => turn === me;
    const rung = new Promise((_, no) => { ring = () => { stuck ??= hand; hand = null; no(new Boxed()); }; });
    rung.catch(() => {});
    const step = async (p) => { const got = await Promise.race([p, rung]); if (!alive()) throw new Gone('停下了。'); return got; };
    const over = () => { if (alive()) turn++; };
    const stopped = new Promise((_, no) => signal.addEventListener('abort', () => { over(); no(new Error(marks.hand && !marks.missed ? '不知道：停下了，做到哪一步不知道，先 look。' : '没做：停下了。')); }, { once: true }));
    stopped.catch(() => {});
    const note = (what) => { marks[what] = true; add('used.jsonl', { pass: args.pass, [what]: Date.now() }); };
    try { return await Promise.race([run(args, { alive, step, over, note, signal }), stopped]).then((said) => { const more = owed(); return more ? `${said}\n〔${more}〕` : said; }); } catch (e) {
      const said = e instanceof Boxed ? `网页弹着一个框（${state.dialog?.type}）：「${state.dialog?.message}」。先用 answer 点它，再接着做。` : String(e?.message ?? e);
      if (marks.hand && !marks.missed && said.startsWith('没做：')) note('missed');      // 动了手、没落下的，关卡也记成没做成
      throw new Error(/^(做了|不知道|没做)：/.test(said) ? said : (marks.hand && !marks.missed ? '不知道：' : '没做：') + said);
    } finally { over(); }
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

// 网页弹了框，记下来给关卡看
function boxed(type, message) { box = Date.now(); state.dialog = { type, message: whole(message, 2000) }; saw(tab.id, [message]); save(); }
// 现在弹着的框。那一页已经关了的，照实说
async function asking({ step }) {
  try { return await tab.getJsDialog(); } catch (e) {
    if ((await step(browser.tabs.list())).some((t) => t.id === tab.id)) throw e;
    throw new Error(shut());
  }
}
// 弹着框的时候什么都做不了：先 answer。他自己在浏览器里点掉了的，当没有
async function free(now) {
  const asks = await now.step(asking(now));
  if (asks) { if (state.dialog?.type !== asks.type || state.dialog.message !== whole(asks.message, 2000)) boxed(asks.type, asks.message); throw new Boxed(); }
  if (state.dialog) { state.dialog = null; save(); }
  if (stuck) { await now.step(Promise.allSettled([stuck])); stuck = null; }
}

// 藏起来的字、选项放回去：上一次看到一半就作废了的，也在这里放
async function unveil(step) {
  if (!dark) return;
  const p = dark; dark = null;
  if (p.isClosed()) return;
  try { await step(p.evaluate(veil, false)).catch(soft()); await step(p.evaluate(hush, 0)).catch(soft()); } catch (e) { dark = p; throw e; }      // 网页正好换了一张的，没有要放回去的
}

const seeing = async (h) => clean(await h.evaluate(describe));
// 快照的一行：「- cell "名字" [ref=e5]: 里面的字」。字里有「: 」「 #」这样的，照 YAML 的写法外面多套一层引号：前半句整个套单引号（取来就拆掉，见 take），后半句套双引号
const LINE = /^(\s*)- (\/?[a-z]+)(?: "((?:[^"\\]|\\.)*)"| (\/.*\/)(?= \[|:|$))?((?: ?\[[^\]]*\])*)(?:: ?(.*))?$/;
const unquoted = (x) => whole(JSON.parse(`"${x.replace(/\\./g, (m) => (m === '\\x' ? '\\u00' : m))}"`));
const single = (l) => l.replace(/^(\s*- )'((?:[^']|'')*)'(?=:|$)/, (_, a, b) => a + b.replaceAll("''", "'"));
function parsed(l) {
  const [, , role = '', quoted, bare, marks = '', rest = ''] = LINE.exec(l) ?? [], tail = /^"((?:[^"\\]|\\.)*)"$/.exec(rest);
  return { role, name: quoted ? unquoted(quoted) : bare ?? '', said: tail ? unquoted(tail[1]) : rest, ref: /\[ref=(\w+)\]/.exec(marks)?.[1] };
}
// 这一行里网页上写着的字，和网页上一字不差。不是一行的开头（太长拆开的）原样
const worded = (l) => { const { role, name, said } = parsed(l); return role ? [role[0] === '/' ? `${role}:` : '', name, said].filter(Boolean).join(' ') : l.trim(); };
const nameOf = (shot) => shot.lines.filter((l) => /^\s*- heading /.test(l)).map(parsed).find((x) => x.name)?.name ?? shot.title;

// 取一份整页的快照，不动 state：人看不见的字先拿掉，长的下拉先不让它列
async function take(now) {
  const { alive, step } = now, p = pageOf(tab);
  await unveil(step);
  try {
    dark = p;
    await step(p.evaluate(hush, LONG));
    await step(p.evaluate(veil, true));
    const lines = whole(await step(p.ariaSnapshot({ mode: 'ai', timeout: LOAD }))).split('\n').map(single), money = await step(p.evaluate(terms)), big = clean(await step(p.evaluate(heads))), rest = clean(await step(p.evaluate(unread)));
    // flat 拿来比前后两眼：ref 的编号、焦点在哪儿不算；表格一行、一格的名字是拿里面的字拼的，里面变没变另有几行说
    return { lines, money, big, rest, flat: lines.map((l) => l.replace(/ ?\[(?:ref=\w+|active|cursor=pointer)\]/g, '').replace(/^(\s*- (?:row|cell|gridcell)) "(?:[^"\\]|\\.)*"(?=.*:$)/, '$1').trim()), title: whole((await step(tab.title())) ?? '', TITLE), url: address(await step(tab.url())), t: Date.now() };
  } finally { if (alive()) await unveil(step); }
}

// 前后两眼差在哪。more：多出来的是第几行；real：真的变了；ticks：只有数字变了的是第几行（moving：点以前自己就在跳的那几行，不算）
function diff(was, now, moving = new Set()) {
  const a = was.flat.map(calm), b = now.flat.map(calm);
  const left = (x, y) => { const n = new Map(); for (const s of y) n.set(s, (n.get(s) ?? 0) + 1); return x.flatMap((s, k) => { const c = n.get(s) ?? 0; n.set(s, c - 1); return c > 0 ? [] : [k]; }); };
  const more = left(b, a), less = left(a, b), x = more.map((k) => dig(b[k])), y = less.map((k) => dig(a[k])), raw = left(now.flat, was.flat);
  const real = was.url !== now.url || calm(was.title) !== calm(now.title) || left(x, y).length + left(y, x).length > 0 || (!more.length && a.join('\n') !== b.join('\n'));
  return { more, real, ticks: raw.filter((k) => !moving.has(dig(b[k]))), dug: new Set(raw.map((k) => dig(b[k]))) };
}

// 在网页里跑：人看得到、快照里却没有的，says 一样一句；down 页里面能滚的长块、还能往下滚的有几处（整页的不算：快照里有）；shut 没点开的（收着的菜单、没选的标签页、折起来的一段）上面的字。能滚的长块（长表、聊天记录、整页）只画出了一部分的：上面、下面空着两屏以上；字画在图上的；整页是一个 PDF 的
const unread = sent(function () {
  if (document.contentType === 'application/pdf') return { says: ['这一页是一个 PDF，里面的字这里读不到：用 run 把它下载下来再读。'], down: 0, shut: [] };
  const all = [...nodesOf(document.body)], page = document.scrollingElement, out = [], clean = (s) => whole((s ?? '').replace(/\s+/g, ' ').trim(), 20);
  const shut = all.filter((e) => e.nodeType === 1 && (e.matches('[aria-expanded=false],[role=tab][aria-selected=false],[aria-haspopup]:not([aria-haspopup=false],[aria-expanded])') || (e.localName === 'summary' && !e.parentElement?.open)) && e.getClientRects().length).map((e) => clean(e.getAttribute('aria-label') || e.innerText || e.getAttribute('title')) || '没写字的');
  const drawings = all.filter((e) => e.nodeType === 1 && /^(img|canvas|embed|object)$/.test(e.localName) && !e.getAttribute('alt') && !e.getAttribute('aria-label') && !e.getAttribute('title') && !(e.localName === 'canvas' && e.innerText?.trim())).map((e) => e.getBoundingClientRect()).filter((r) => r.width >= 200 && r.height >= 100);
  if (drawings.length) out.push(`有 ${drawings.length} 张大图（最大的 ${drawings.map((r) => [r.width * r.height, `${Math.round(r.width)}×${Math.round(r.height)}`]).sort((a, b) => b[0] - a[0])[0][1]}）没写说明，图上写着什么这里读不到。`);
  const boxes = [page, ...all.filter((e) => e.nodeType === 1 && e !== page && e.scrollHeight > e.clientHeight + 2 && e.clientHeight > 50 && /auto|scroll/.test(getComputedStyle(e).overflowY))];
  for (const e of boxes) {
    if (e.scrollHeight <= 3 * e.clientHeight) continue;
    const from = e === page ? 0 : e.getBoundingClientRect().top; let first = null, last = null;
    for (const n of nodesOf(e)) {
      const media = n.nodeType === 1 && /^(img|video|canvas|svg|iframe|input|textarea|select)$/.test(n.localName);
      if (!media && (n.nodeType !== 3 || !n.data.trim() || !drawn(n))) continue;
      const range = document.createRange(); if (!media) range.selectNodeContents(n);
      const r = (media ? n : range).getBoundingClientRect(), up = r.top - from + e.scrollTop, down = r.bottom - from + e.scrollTop;
      if (!r.height || down < 0) continue;
      if (!first || up < first[0]) first = [up, n]; if (!last || down > last[0]) last = [down, n];
    }
    if (!first) continue;
    const say = ([, n], way) => out.push(`「${whole((n.data ?? n.alt ?? '').replace(/\s+/g, ' ').trim(), 40)}」${way}还有，网页没画出来：用 scroll(to: ${way === '往下' ? 'down' : 'up'}, ref: 那一行的 ref) 滚着看，没看完不要说没有。`);
    if (e.scrollHeight - last[0] > 2 * e.clientHeight) say(last, '往下');
    if (first[0] > 2 * e.clientHeight) say(first, '往上');
  }
  return { says: out, down: boxes.slice(1).filter((e) => e.scrollTop + e.clientHeight < e.scrollHeight - 2).length, shut };
});

// 这一眼里说钱的句子，连里面有格子、按钮的 iframe（嵌进来的付款框）写着的
async function sums({ lines, money }, { step }) {
  const inner = new Map(lines.map((l) => /^\s*- (\w+).*\[ref=((f\d+)\w+)\]/.exec(l)).filter((m) => m && (m[1] === 'button' || INPUT.includes(m[1]))).map(([, , ref, frame]) => [frame, ref]));
  return [...new Set([...money, ...(await step(Promise.all([...inner.values()].map((r) => each(r, terms).then((x) => clean(x ?? [])).catch(soft([])))))).flat()])];
}

// 看一眼：要等的都等到了，没作废，才一口气改 state。shot：刚取的那一份，不再取
async function look(now, shot) {
  const { step } = now, t = tab, p = pageOf(t);
  shot ??= await take(now);
  const { lines } = shot, up = [];                                   // up：现在这一行外面套着的几层
  const found = lines.map((l) => {
    const { role, name, ref } = parsed(l), f = { indent: l.search(/\S/), role, name, ref, hand: l.includes('[cursor=pointer]') };
    while (up.length && up.at(-1).indent >= f.indent) up.pop();
    Object.assign(f, { quiet: Boolean(f.ref) && (INPUT.includes(f.role) || CHOICE.includes(f.role) || CLICK.includes(f.role)), up: [...up] });
    f.in = f.quiet ? null : f.up.findLast((u) => u.quiet);           // 套在按钮、链接、格子里的一块：说的就是外面那一个
    up.push(f);
    return f;
  });
  const own = found.filter((f) => f.ref && !f.in);
  await step(Promise.all(own.map(async (f) => { f.d = await each(f.ref, describe).then(clean).catch(soft(null)); })));      // null：快照以后这一样东西没了
  const forms = new Map(), of = (f) => `${/^f\d+/.exec(f.ref)?.[0] ?? ''}|${f.d.box}`;
  for (const f of own) if (f.d?.pressed && !forms.has(of(f))) forms.set(of(f), each(f.ref, nearby).then((x) => clean(x ?? [])).catch(soft([])));
  for (const [k, said] of forms) forms.set(k, await step(said));
  const money = await sums(shot, now);
  const face = await step(front());
  Object.assign(state, { url: shot.url, host: new URL(shot.url).hostname, tab: t.id, title: shot.title, page: nameOf(shot), heads: shot.big, front: face, terms: money.slice(0, 40), look: (state.look ?? 0) + 1, at: Date.now() });
  for (const f of own) if (f.d && real(f.d)) guarded.add(`${f.d.doc}|${f.ref}`);
  // 一段字、一格，鼠标移上去又不变成手的，边上的话只留说钱的：一页几千样，每样都抄两百句，关卡读不动
  const near = (f) => { const { d } = f.in ?? f, all = d.pressed ? forms.get(of(f.in ?? f)) : []; return f.quiet || f.in || f.hand || f.up.some((u) => u.hand) ? all : all.filter(costs); };
  const about = [...shot.big, ...own.filter((f) => f.d && INPUT.includes(f.role)).flatMap((f) => [f.name, f.d.label, f.d.group, f.d.name])].join('\n');
  const made = (f, name) => { const { d } = f.in ?? f; return d && item(f.role, name, d, near(f), guarded.has(`${d.doc}|${f.ref}`), about, () => own.filter((o) => o !== f && o.d && of(o) === of(f) && (INPUT.includes(o.role) || CHOICE.includes(o.role) || CLICK.includes(o.role))).map((o) => [o.name, o.d.label, o.d.group, o.d.name, o.d.autocomplete].join(' ')).join('\n')); };      // 同一张表单里别的格子、按钮写着什么
  for (const f of found) if (f.ref) f.i = made(f, f.name);
  for (const f of found) if (f.i?.secret && f.quiet) for (const u of f.up) if (!u.bare) { u.bare = true; if (u.ref) u.i = made(u, ''); }      // 一行、一块地方的名字是拿里面的字拼出来的，密码格里的值也拼进去了：不要这个名字
  state.items = Object.fromEntries(found.filter((f) => f.i).map((f) => [f.ref, f.i]));
  const cells = found.filter((f) => f.i && INPUT.includes(f.role) && f.i.type !== 'file' && (f.role !== 'listbox' || f.i.options)).map((f) => f.i);      // 弹出来的列表不是一格
  number(cells);
  const named = /"(?:[^"\\]|\\.)*"/, shown = [], plain = []; let under = null;                  // under：密码这类格子下面缩进的几行，整段不要
  // 没有字的旁边写着什么：外面最近的、写着字的那一层（一行、一条），六十行以上的不算旁边
  const beside = (n) => {
    for (const u of found[n].up.toReversed()) {
      const a = found.indexOf(u); let b = a + 1; while (b < found.length && found[b].indent > u.indent) if (++b - a > 60) return '';
      const words = lines.slice(a + 1, b).filter((_, k) => { const x = found[a + 1 + k]; return a + 1 + k !== n && !INPUT.includes(x.role) && !x.up.some((y) => INPUT.includes(y.role)) && !x.bare && x.role !== '/url'; })
        .map(worded).filter((x, k, all) => x && all.indexOf(x) === k).join(' ');
      if (words) return words.length > 120 ? '' : `；旁边写着「${whole(words, 60)}」`;
    }
    return '';
  };
  lines.forEach((l, n) => {
    const f = found[n], { i } = f; l = f.bare ? l.replace(named, '') : l;
    if (under && f.indent > under.indent) { shown.push(under.secret ? null : l); return; }
    under = null;
    const bald = f.d && !f.name && !f.d.text && (CLICK.includes(f.role) || f.hand) && `没有字${f.d.icon ? `，图标在代码里叫 ${f.d.icon}` : f.d.code && `，代码里写着 ${f.d.code}`}${beside(n)}`;
    if (!i || !f.quiet) {                                          // 一行的名字可能是拿格子里的值拼出来的（表格的一行）：下面还有东西的只留标题的
      shown.push(bald ? l.replace(/(\[ref=\w+\])/, `$1[${bald}]`) : l); if (f.role !== 'option') plain.push(/:$/.test(l) && f.role !== 'heading' ? l.replace(named, '') : l);
      return;
    }
    under = INPUT.includes(f.role) ? { indent: f.indent, secret: i.secret } : null;
    const notes = [!f.name && i.label && !CLICK.includes(f.role) && `这一格：${i.label}`, i.nth && `同名的${i.nth.slice(1, -1)}`, i.required && '必填', DATES[i.type], i.options?.length > LONG && `共 ${i.options.length} 项，没列出来，写那一项的全称${i.value ? `；现在是「${i.value}」` : ''}`, i.type === 'file' && '上传文件，用 upload',
      i.secret && `${{ 密码: '密码，用 password 填', 像密码: '像密码，值不写出来，fill、password 都能填', 验证码: '验证码', 银行卡: '银行卡，不归你填：按付款的时候程序请用户填' }[i.secret]}${i.value ? '，已填' : ''}`, i.autofilled && 'Chrome 填好的', bald].filter(Boolean);
    const line = i.secret ? l.replace(/(\[ref=\w+\]).*$/, '$1') : l;
    shown.push(line.replace(/(\[ref=\w+\])/, (r) => r + notes.map((x) => `[${x}]`).join('')));
  });
  state.text = whole(plain.map(worded).join('\n'), TEXT);
  cells.forEach(remember);
  saw(t.id, state.text.split('\n'), locks(), cells.map((i) => mine(keyOf(i))?.value).filter(Boolean), [state.page, ...state.heads, ...Object.values(state.items).filter((i) => i.role === 'button' && !i.unseen).map((i) => i.name || i.label)].map(dig));
  await step(settle(t.id)).catch(soft());      // 钥匙串这时候出错，不说成这一步没做；哪一个都还存着，没丢
  const fresh = [...new Set(Object.values(state.items).filter((i) => i.to && !i.unseen).map((i) => i.to))].filter((u) => !links.has(u));
  if (fresh.length) { add('links.jsonl', { page: state.url, links: fresh }); fresh.forEach((u) => links.add(u)); }
  view = { ...shot, money, items: state.items, shown, ...arrange(found, shown) };
  views.unshift(view); views.length = Math.min(views.length, 5);
  save();
  return show();
}

// 排成给模型看的先后：露着的弹框、正文（main）、别的，折起来的几块放在最后。page 一行一行的字；open：折起来的从第几行以后开始
function arrange(found, shown) {
  const size = shown.length, ends = (k) => { let e = k + 1; while (e < size && found[e].indent > found[k].indent) e++; return e; };
  const first = [], folds = new Map(), within = (k, all) => all.some(([a, b]) => a <= k && k < b);
  for (const roles of [['dialog', 'alertdialog'], ['main']]) found.forEach((f, k) => { if (roles.includes(f.role) && !within(k, first)) first.push([k, ends(k)]); });
  const holds = (a, b) => first.some(([x]) => a < x && x < b), long = (a, b) => shown.slice(a, b).reduce((n, l) => n + (l?.length ?? 0) + 1, 0);
  const fold = (ok, call) => found.forEach((f, k) => { if (ok(f) && !within(k, [...folds].map(([a, [b]]) => [a, b]))) { const e = ends(k); if (e - k > 10 && !holds(k, e) && call(k, e)) folds.set(k, [e, SIDE[f.role] ?? '一长串链接']); } });
  fold((f) => SIDE[f.role] && !f.up.some((u) => /^(alert)?dialog$/.test(u.role)), () => true);
  // 网页没写哪儿是正文、哪儿是菜单，又一次给不完的：三十行以上、几乎全是链接的一串也折起来
  if (!first.length && long(0, size) - [...folds].reduce((n, [a, [b]]) => n + long(a, b), 0) > ROOM - 2000)
    fold((f) => /^(list|menu|tree)$/.test(f.role), (a, b) => { const rest = found.slice(a + 1, b); return b - a > 30 && !rest.some((f) => INPUT.includes(f.role)) && rest.filter((f) => /^(link|menuitem|treeitem|listitem|\/url|img|list)$/.test(f.role)).length > 0.8 * rest.length; });
  const page = [], blocks = [];
  const put = (k) => { if (shown[k] !== null) for (let s = shown[k]; ; s = s.slice(WIDE)) { page.push(s.slice(0, WIDE)); if (s.length <= WIDE) break; } };      // 太长的一行拆开，不然一次给不完也接不下去
  const go = (a, b) => { for (let k = a; k < b; k++) { const f = folds.get(k), jump = first.find(([x]) => x === k && x !== a)?.[1]; if (jump) { k = jump - 1; continue; } if (f) { blocks.push([page.length, k, ...f]); page.push(''); k = f[0] - 1; } else put(k); } };
  for (const [a, b] of first) go(a, b);
  let from = 0;
  for (const [a, b] of [...first].sort((x, y) => x[0] - y[0])) { if (a >= from) { go(from, a); from = b; } }
  go(from, size);
  const open = page.length;
  for (const [n, a, b, what] of blocks) {
    const at = page.length + 1, cells = found.slice(a, b).filter((f) => INPUT.includes(f.role)).length;
    for (let k = a; k < b; k++) put(k);
    page[n] = `${' '.repeat(found[a].indent)}〔${what}，${b - a} 行${cells ? `，里面有 ${cells} 个能填的格子` : ''}，用 find 或 look(from: ${at}) 看〕`;
  }
  return { page, open };
}

// 从第几行起给一段，放不下的写明还剩多少
function show(from = 1) {
  const { page, open, rest } = view, end = from <= open ? open : page.length, top = `网址：${view.url}\n标题：${view.title}\n${from > 1 ? `〔接着上一次看到的，从第 ${from} 行起〕\n` : ''}${rest.says.length ? `〔${rest.says.join('')}〕\n` : ''}`, out = [];
  let k = from - 1, left = ROOM - top.length - 100;
  while (k < end && (left -= page[k].length + 1) >= 0) out.push(page[k++]);
  return top + out.join('\n') + (k < end ? `\n〔还剩 ${end - k} 行没给，用 look(from: ${k + 1}) 接着看，或者用 find 找字〕` : '');
}

// 在网页里跑：滚 el 在的那一块；没给 el 的滚整页，整页滚不动的滚最大的那一块。way 是 null：只看滚到哪了。返回 moved 动了没有、top bottom 到头了没有
const roll = sent(function (a, b) {
  const [el, way] = typeof a === 'string' || a === null ? [null, a] : [a, b], page = document.scrollingElement, room = (e) => e.scrollHeight - e.clientHeight > 2 && (e === page || /auto|scroll/.test(getComputedStyle(e).overflowY));
  let e = el; while (e && !room(e)) e = outer(e);
  if (way === null) e = window.__errandRolled ?? page;
  else e ??= room(page) ? page : [...nodesOf(document.body)].filter((x) => x.nodeType === 1 && room(x) && x.getClientRects().length).sort((x, y) => y.clientHeight * y.clientWidth - x.clientHeight * x.clientWidth)[0] ?? page;
  window.__errandRolled = e;
  const was = e.scrollTop, screen = e.clientHeight * 0.9;
  if (way) e.scrollTo({ top: { down: was + screen, up: was - screen, top: 0, bottom: e.scrollHeight }[way], behavior: 'instant' });
  return { moved: Math.abs(e.scrollTop - was) > 2, top: e.scrollTop <= 1, bottom: e.scrollTop + e.clientHeight >= e.scrollHeight - 2 };
});
const WAYS = { down: '往下滚了一屏', up: '往上滚了一屏', top: '滚到了最上面', bottom: '滚到了最下面' };
// 滚一下，等网页画完、加载完，只给多出来的那几行。长表只画露着的几行，滚走的那几行就没有了
async function scroll({ to, ref }, now) {
  if (!tab) throw new Error(LAST);
  await free(now);
  if (!view || state.tab !== tab.id) await look(now);
  const { step } = now, p = pageOf(tab), h = ref === undefined ? null : state.items[ref] && (await step(at(ref).elementHandles()))[0], was = view, go = (way) => step(h ? h.evaluate(roll, way) : p.evaluate(roll, way));
  if (ref !== undefined && !h) throw new Error(`没做：${ref} 是上一次快照里的编号，现在认不出了。先 look 再来。`);
  const { moved } = await go(to); let shot, last;
  for (let n = 0; n < 6; n++) { await step(sleep(600)); last = shot; shot = await take(now); if (last && !diff(last, shot).real) break; }      // 接着加载的，等到不再多出来，最多四秒
  const { top, bottom } = await go(null);
  await look(now, shot);
  const { more } = diff(was, view), fresh = more.filter((k) => view.shown[k]), ends = bottom && top ? '这一块没有能滚的了' : bottom ? '到底了' : top ? '到顶了' : '上面下面都还有', out = [];
  let left = ROOM - 1000 - view.url.length - view.rest.says.join('').length;
  for (const k of fresh) { if ((left -= view.shown[k].length + 1) < 0) break; out.push(view.shown[k]); }
  const next = out.length < fresh.length ? view.page.indexOf(view.shown[fresh[out.length]].slice(0, WIDE)) + 1 : 0;
  return `网址：${view.url}\n标题：${view.title}\n〔${moved ? WAYS[to] : '滚不动'}，${ends}。${fresh.length ? `多出来 ${fresh.length} 行，只写这几行` : '没有多出来的'}〕\n${view.rest.says.length ? `〔${view.rest.says.join('')}〕\n` : ''}${out.join('\n')}${next ? `\n〔还有 ${fresh.length - out.length} 行没给，用 look(from: ${next}) 接着看〕` : ''}`;
}

// 这一页还有哪儿没看到
const blind = () => { const { down, shut } = view.rest, some = [...new Set(shut)].slice(0, 6).map((x) => `「${x}」`).join(''); return down || shut.length ? `这一页里还有${[down && `能往下滚的长块 ${down} 处`, shut.length && `没点开的 ${shut.length} 处`].filter(Boolean).join('、')}${some && `（${some}${shut.length > 6 ? '……' : ''}）`}，那里面的没算在内：用 scroll 滚着看，用 click 点开看。` : ''; };

const LAST = '没做：还没看过网页，先 open。';
async function again({ from }, now) {
  if (!tab) throw new Error(LAST);
  if (from === undefined) { await free(now); return look(now); }
  const n = Number(from);
  if (!view || !(n >= 1 && n <= view.page.length)) throw new Error(`没做：没有第 ${from} 行。上一次看到的一共 ${view?.page.length ?? 0} 行。`);
  return show(n);
}

// 在上一眼的全文里找字：一行里几个词都有才算，不分大小写。给那几行和前后三行
function find({ text }) {
  if (!view) throw new Error(LAST);
  const flat = (s) => s.normalize('NFKC').toLowerCase(), words = flat(text).split(/\s+/).filter(Boolean), { page } = view, top = `网址：${view.url}\n标题：${view.title}\n`, all = (s) => words.every((w) => s.includes(w));
  let hits = page.map((l) => flat(l.replace(/\[ref=\w+\]/g, ''))).flatMap((l, k) => (all(l) ? [[k, k]] : [])), split = '';
  if (!hits.length && /[^\s"':]/.test(words.join(''))) {           // 一句话里夹着加粗、链接的，表格的几格，快照里是挨着的几行：最多八行连起来看，空格不算
    const said = page.map((l) => flat(worded(l)).replace(/[\s"':]+/g, '')), want = words.map((w) => w.replace(/["':]+/g, '')), run = (a, b) => { const s = said.slice(a, b).join(''); return want.every((w) => s.includes(w)); };
    hits = said.flatMap((_, k) => { if (!run(k, k + 8) || run(k + 1, k + 8)) return []; let e = k + 1; while (!run(k, e)) e++; return [[k, e - 1]]; });
    split = '，分在挨着的几行里';
  }
  const inside = Object.entries(state.items).filter(([, i]) => i.options?.length > LONG).map(([r, i]) => [r, i, i.options.filter((o) => all(flat(o)))]).filter(([, , got]) => words.length && got.length).map(([r, i, got]) => `「${i.label}」[ref=${r}] 这个下拉里有：${whole(got.slice(0, 30).join('、'), 2000)}${got.length > 30 ? `……共 ${got.length} 项` : ''}\n`).join('');
  if (!hits.length && inside) return top + inside;
  if (!hits.length) return `${top}没找到：上一次看到的一共 ${page.length} 行，里面没有「${text}」。${view.rest.says.join('')}${blind()}网页后来变过的话，先 look 再找。`;
  const spans = [], out = []; let size = 0;
  for (const [k, e] of hits) { const a = Math.max(0, k - 3), b = Math.min(page.length, e + 4), last = spans.at(-1); if (last && a <= last[1]) { last[1] = Math.max(last[1], b); last[2]++; } else spans.push([a, b, 1]); }
  let given = 0;
  for (const [a, b, n] of spans) { const s = `〔第 ${a + 1}–${b} 行〕\n${page.slice(a, b).join('\n')}`; if ((size += s.length) > ROOM - top.length - 300 && out.length) break; out.push(whole(s, ROOM - top.length - 300)); given += n; }
  return `${top}${inside}找到 ${hits.length} 处「${text}」${split}：\n${out.join('\n')}${given < hits.length ? `\n〔还有 ${hits.length - given} 处没列，多写几个字再找〕` : ''}`;
}

// ───────────── 关卡放行的那一次 ─────────────

// 关卡给这一次调用的那一行（gate.py 写的），用掉它。没有：钩子没批准，或者到了 60 秒给断了（Qwen Code 照样叫工具）；用过了：同一次放行又来一遍
function passed(tool, { pass, ...args }) {
  const same = (a, b) => Object.keys(a).length === Object.keys(b).length && Object.entries(a).every(([k, v]) => b[k] === v);
  const g = pass && rows('gate.jsonl').find((x) => x.pass === pass && x.tool === tool && x.decision !== 'deny' && same(args, x.input));
  if (!g) throw new Error('没做：关卡没有跑完，这一步不做。原样再来一次；连着几次都这样，告诉用户：退出，重新进 ./do，批准钩子。');
  if (rows('used.jsonl').some((x) => x.pass === pass)) throw new Error('没做：这一次放行已经用过了，不再做一遍。先 look 看现在的页面。');
  add('used.jsonl', { pass, t: Date.now() });
  return g;
}

async function refuse(why, now, shot) { await look(now, shot); throw new Error(`没做：${why}先 look 再来。`); }

// 网页自己一直在变的（倒计时、在线人数、滚着换的标题），不能永远按不下去：边上变了的，同一样东西，网址、页名、边上的字各拦一次，再来就按。
// 只是数在变的不算变，一次都不拦——除非是改不回的那几样，和往里填的：「订单 7」可能成了「订单 8」，「第 1 位」可能成了「第 2 位」。warned：正要按的是哪一样、为哪几处拦过了，按下去就清掉
let warned = { key: '', of: new Set() };
function drifted(g, x, what, was, is) {
  if (calm(was) === calm(is) || (dig(was) === dig(is) && ['click', 'press'].includes(g.tool) && !g.pay && !['delete', 'submit', 'send'].includes(g.kind))) return false;
  const of = stops(g, x);
  return !of.has(what) && Boolean(of.add(what));
}
function stops(g, x) {                                               // 正要按的这一样，为哪几处拦过了
  const key = [g.tool, x.i.role, dig(x.i.text || x.i.label)].join('|');
  if (warned.key !== key) warned = { key, of: new Set() };
  return warned.of;
}
const turned = (what, was, is) => `页面变了：${what}原来是「${whole(was, 200)}」，现在是「${whole(is, 200)}」。`;

// 快照里的第 k 行这一样东西：own 它自己的字，near 边上的字（往外一层一层找，第一块除了它还写着别的字的）
function place({ lines, flat }, k) {
  const deep = (n) => lines[n].search(/\S/), end = (n) => { let j = n + 1; while (j < lines.length && deep(j) > deep(n)) j++; return j; }, last = end(k);
  for (let n = k - 1, d = deep(k); n >= 0 && d > 0; n--) {
    if (deep(n) >= d) continue;
    d = deep(n);
    const rest = [...flat.slice(n, k), ...flat.slice(last, end(n))];
    if (rest.some((l) => /"|: ?\S/.test(l))) return { own: flat.slice(k, last).join('\n'), near: rest.join('\n') };
  }
  return { own: flat.slice(k, last).join('\n'), near: '' };
}
// 编号没了，它在新的快照里是哪一个：自己的字、边上的字都一样的只有一个，就是它；几个都一样、前后一样多的，照第几个认；一样的一个都没有，只有数不一样的一个，也是它（nums）。别的都是 null
function twin(was, ref, is) {
  const line = (shot, r) => shot.lines.findIndex((l) => l.includes(`[ref=${r}]`)), from = place(was, line(was, ref)), head = dig(from.own.split('\n')[0]);
  const alike = (shot, by) => shot.lines.flatMap((l, k) => { if (!l.includes('[ref=') || dig(shot.flat[k]) !== head) return []; const p = place(shot, k); return by(p.own) === by(from.own) && by(p.near) === by(from.near) ? [k] : []; });
  const name = (k) => /\[ref=(\w+)\]/.exec(is.lines[k])[1], [a, b] = [alike(was, calm), alike(is, calm)];
  if (b.length === 1 || (b.length && b.length === a.length)) return { ref: name(b[b.length === 1 ? 0 : a.indexOf(line(was, ref))]) };
  const [c, d] = [alike(was, dig), alike(is, dig)];
  return !b.length && c.length === 1 && d.length === 1 ? { ref: name(d[0]), nums: [from.near, place(is, d[0]).near] } : null;
}

// 动手以前的最后一眼：x 还是不是关卡看的那个。网页自己重画过、重新加载过的，手里的已经不在网页上了：在新的快照里照字和位置再认一次，换成新的那个。
// x：{ i state 里的样子, h 拿住的, d 它现在的样子, shot、ref 最后一次在哪一份快照里、第几号, money 关卡看的那一眼里说钱的句子, doc 哪一张网页 }
const FIELDS = { type: '种类', host: '所在的网站', form: '交到哪儿', to: '指的网址', text: '上面的字' };
async function same(g, x, now, shot) {
  const { step } = now, was = JSON.parse(g.saw.sig);
  x.d = x.h && await step(seeing(x.h)).catch(soft(null));
  for (let n = 0; !x.d || x.d.doc !== x.doc; n++) {
    const next = n === 0 && shot && shot !== x.shot ? shot : await take(now), to = twin(x.shot, x.ref, next);
    if (!to || n > 5) await refuse(`页面变了：${g.input.ref} 是上一次快照里的编号，现在${n > 5 ? '网页一直在重画，按不住它' : '认不出是哪一个了'}。`, now, next);
    for (const [a, b, what] of [[g.saw.url, next.url, '网址'], [g.saw.page, nameOf(next), '这一页的名字'], ...(to.nums ? [[...to.nums, '它边上写的']] : [])]) if (drifted(g, x, what, a, hide(b))) await refuse(turned(what, a, b), now, next);
    const [h] = await step(at(to.ref).elementHandles());
    Object.assign(x, { shot: next, ref: to.ref, h, d: h ? await step(seeing(h)).catch(soft(null)) : null });
    if (x.d) x.doc = x.d.doc;
  }
  const is = JSON.parse(JSON.stringify(hidden(mark(x.d, INPUT.includes(x.i.role), []))));      // 过一遍 JSON：undefined、null 写法一样
  for (const [k, what] of Object.entries(FIELDS)) {
    const [a, b] = [was[k], is[k]].map((v) => (typeof v === 'string' ? v : JSON.stringify(v)));
    if (dig(a) !== dig(b) || drifted(g, x, k, a, b)) await refuse(turned(`它${what}`, a, b), now, shot);
  }
  return x;
}

// 关卡看的那个东西：拿住它，后面不管编号怎么换都是它
async function hold(g, now) {
  if (!tab) throw new Error(LAST);
  await free(now);
  const { step } = now, was = g.saw, { ref } = g.input, shot = views.find((v) => v.items[ref]?.sig === was.sig);      // 关卡看的是哪一眼：一条消息里前面几个调用可能又看过几眼
  if (tab.id !== was.tab || state.tab !== was.tab) await refuse('页面变了：换了一个标签页。', now);
  if (!shot) await refuse(`页面变了：${ref} 是上一次快照里的编号，现在认不出了。`, now);
  const x = { i: shot.items[ref], shot, ref, money: views.find((v) => v.t <= g.t_ms)?.money ?? [], doc: JSON.parse(was.sig).doc, h: (await step(at(ref).elementHandles()))[0] };
  if (['click', 'press'].includes(g.tool)) for (const [a, b, what] of [[was.url, address(await step(tab.url())), '网址'], [was.page, state.page, '这一页的名字']]) if (drifted(g, x, what, a, hide(b))) await refuse(turned(what, a, b), now);
  return same(g, x, now);
}

// 一次都没有「performing click action」，或者最后一次点的时候被挡住了，就是没点上
async function strike(h, spot, now, landed = () => {}) {
  try { await touch(now, () => h.click({ timeout: PRESS, ...(spot && { position: spot }) }), landed); return true; } catch (e) {
    if (e.stop) throw e;
    const said = String(e?.message ?? e), [, over] = OVER.exec(said.split(TRY).at(-1)) ?? [];
    if (DONE.test(said)) { landed(); return true; }                 // 点上了，等新的一页等过了时限
    if (missed(said) && said.includes('not attached')) throw new Off('没做：没点上，这一样东西已经不在网页上了。先 look 看现在的页面。');
    if (missed(said)) { now.note('missed'); throw new Error(`没做：没点上（${over ? `上面盖着别的东西：「${whole(over, 200)}」` : /is not enabled/.test(said) ? '它是灰的，点不了' : /is not visible/.test(said) ? '网页上看不见它' : `「${whole(said.split('\n')[0], 200)}」`}）。先 look 看现在的页面。`); }
    return false;
  }
}
// Playwright 记录里的几行，要整行都是它：记录里抄着网页上的字。写法见 playwright-core 的 callLog.ts，来回几遍的前面写着「2 × 」
const logged = (what) => new RegExp(`^\\s*(?:- |\\d+ × )?${what}$`, 'm'), TRY = logged('performing click action'), DONE = logged('click action done'), OVER = logged('(.{1,300}?) intercepts pointer events');
const missed = (said) => { const tries = said.split(TRY); return (said.includes('Call log') || said.includes('not attached')) && !DONE.test(said) && (tries.length === 1 || OVER.test(tries.at(-1))); };

// 在网页里跑：记一笔，网页自己动身要走（beforeunload）就改掉；换了一张网页，这一笔就没有了
function stay() {
  if (window.__errandStay === undefined) { window.__errandStay = true; addEventListener('beforeunload', () => { window.__errandStay = false; }, { once: true }); }
}

// 在网页里跑：露着的、浮在上面的有几块（弹出来的建议列表、日历）
const floats = sent(function () { return [...nodesOf(document.body)].filter((e) => e.nodeType === 1 && (/^(absolute|fixed)$/.test(getComputedStyle(e).position) || e.matches('[role=listbox],[role=option],[role=menu]')) && e.getClientRects().length).length; });

// 填完网页自己走了没有（一选就交、一选就换一页的下拉、单选）：没走 null；走了，等新的一页出来看一眼，page 是那一页，等不到是 ''。看的时候网页正好在换，也是走了。
// 网页还是那一张、只是这一格给换掉了的（here），也看一眼
async function moved(h, now, pick) {
  const { step } = now, p = pageOf(tab), until = Date.now() + LOAD, staying = () => step(p.evaluate(() => window.__errandStay ?? null)).catch(soft(null));
  await step(sleep(SETTLE));
  const here = await staying() === true;
  if (here && (pick || await step(h.evaluate((e) => e.isConnected)).catch(soft(false)))) return null;      // 弹出来的列表，挑完就收掉了
  while (await staying() === false) { if (Date.now() > until) return { page: '' }; await step(sleep(200)); }
  await step(p.waitForLoadState('domcontentloaded', { timeout: LOAD }));
  pressed(tab.id);
  return { here, page: await look(now) };
}

// 格子里现在的是不是要填的那个：只差空格、连字符、括号、千分位、大小写的算；网页在前后加了区号、币种、小数点后面的零的也算（格子里原来的字还在的不算）
function right(got, value, was) {
  const flat = (s) => s.normalize('NFKC').toLowerCase().replace(/[\s()\-‐-―−]|,(?=\d{3}(?!\d))/g, ''), a = flat(got), b = flat(value), k = a.indexOf(b);
  return a === b || (b !== '' && k >= 0 && !(flat(was) && a.includes(flat(was)) && !b.includes(flat(was))) && /^(\+\d{1,3}|\D*)$/.test(a.slice(0, k)) && /^(\.0+)?\D*$/.test(a.slice(k + b.length)));
}

// 网页上比上一眼多出来的字，最多 1,000 个；自己这一格的不算
function news(was, ref) {
  const { more } = diff(was, view), said = whole([...new Set(more.map((k) => view.shown[k]).filter((l) => l && !l.includes(`[ref=${ref}]`)).map((l) => l.trim()))].join('\n'), 1000);
  return said && `\n网页上多出来的：\n${said}`;
}

const listed = (all) => `「${all.slice(0, 60).join('」「')}」${all.length > 60 ? `……共 ${all.length} 项` : ''}`;
async function fill(args, now) {
  const g = passed('fill', args), { value } = g.input, { step } = now, x = await hold(g, now);
  if (g.pay) { await unchanged(g, x, now); await priced(g, x, view, now); }      // 一打开就扣钱的开关
  const { i, h, d } = x, p = pageOf(tab), before = view;
  const pick = CHOICE.includes(i.role), called = i.label + (i.nth ?? ''), key = pick ? state.opened?.key ?? keyOf(i) : keyOf(i), was = mine(key)?.was ?? state.seen[key]?.value ?? '';
  if (i.secret === '密码') throw new Error('没做：密码格用 password 填。');
  if (i.type === 'file') throw new Error('没做：这是上传文件的，用 upload。');
  if (i.options && !i.options.includes(value.trim())) throw new Error(`没做：没有「${value}」这一项。有这些：${listed(i.options)}`);
  if (i.readonly && !pick) throw new Error('没做：这一格不能直接打字。先 click 它，再在弹出来的列表或日历里 fill 要选的那一项。');
  const f = { id: g.id, key, page: state.page, url: state.url, group: i.group, label: i.label, value, was, read: null, call: g.input, t: 0 };
  const landed = () => { f.t = Date.now(); if (!state.filled.includes(f)) state.filled.push(f); save(); };      // 填上了就算我们填的：他这时按了停，清单上也不写成「页面上已经有的」
  const wrong = async (why) => { state.filled = state.filled.filter((x) => x !== f); await look(now); throw new Error(`没做：${why}${news(before, g.input.ref)}`); };
  await step(p.evaluate(stay));
  const tick = ['checkbox', 'switch'].includes(i.role), typed = !pick && !i.options && !tick && i.role !== 'radio';
  const good = (got) => (pick ? true : typed ? right(got, value, d.value) : tick ? got === (value === '勾上' ? '勾上' : '') : got === (i.options ? value.trim() : i.choice));      // 格子里现在是 got：是不是要填的
  if (pick) {
    const hit = await strike(h, d.spot, now, landed);
    if (!hit) { landed(); throw new Error(`不知道：「${i.label}」选「${value}」，不知道点上没有。先 look 看现在是什么。`); }
  }
  const T = { timeout: PRESS }, high = typed ? await step(p.evaluate(floats)) : 0;
  let hitch = '';                                                    // 填的那一下报的错：填没填上，下面读回来看
  const act = (go) => touch(now, go, landed).catch((e) => { if (e.stop) throw e; hitch = whole(String(e.message).split('\n')[0], 200); });
  // 先清空再填：有的格子会把新的接在旧的后面。日期、数字这类浏览器自己管的，一次就换掉
  if (!pick) await act(i.options ? () => h.selectOption({ label: value.trim() }, T) : tick ? () => h.setChecked(value === '勾上', T) : i.role === 'radio' ? () => h.check(T)
    : d.value && !DATES[i.type] && i.type !== 'number' ? () => h.fill('', T).then(() => h.fill(value, T)) : () => h.fill(value, T));
  const went = await moved(h, now, pick);
  if (went) {
    const next = went.page;
    const same = next && Object.values(state.items).some((x) => keyOf(x) === key) ? state.seen[key].value : null, stays = same !== null && (i.secret ? same !== '' : good(same));      // 还是这一格，可是空了、不是要填的：没填进去，还是交上去以后换了张新的，看不出
    if (typed && went.here && same !== null && !stays) await wrong(`「${called}」填了「${value}」，网页把这一格换成了新的，现在是「${same}」。`);
    if (!state.filled.includes(f)) landed();                         // 一填网页就走了，填的那一下没等到回话
    Object.assign(f, stays ? { value: i.secret ? value : same || value, read: same } : { left: true });
    save();
    if (stays) return `做了：「${called}」现在是「${f.value}」。填完网页自己换了一遍，还是这一页，现在的页面：\n${next}`;
    return `做了：「${called}」填了「${value}」，网页自己走了，没有按按钮${same === null ? '' : same ? `；现在这一格是「${same}」` : '；现在这一格又是空的'}：可能已经交上去了，也可能没有。马上告诉用户。` + (next ? `现在的页面：\n${next}` : `过了 ${LOAD / 1000} 秒新的一页还没出来，过一会儿用 look 看。`);
  }
  if (pick) { const seen = await look(now), is = state.seen[key]?.value; return `做了：「${i.label}」选了「${value}」${is && is !== value ? `（那一格现在写着「${is}」）` : ''}。现在的页面：\n${seen}`; }
  const read = async () => { const { value: v } = await step(seeing(h)); return i.role === 'radio' && v ? i.choice : v; };
  // 读回来；没有弹出建议的，焦点移开再读一次（有的格子移开才清掉、改掉；弹出了建议的，一移开就收起来了，留着给它选）
  const settled = async () => {
    const got = await read();
    if (!typed || !good(got) || i.role !== 'textbox' || i.opens || i.list || (await step(p.evaluate(floats))) > high) return got;
    await step(h.evaluate((e) => e.blur())); await step(sleep(SETTLE));
    return read();
  };
  let got = await settled();
  if (typed && !good(got) && !DATES[i.type] && !/[\r\n\t]/.test(value)) {      // 全选、删掉，用真的按键打一遍。有换行的不打：回车会把表交了、把话发了
    await act(() => h.selectText(T).then(() => h.press('Backspace', T)).then(() => h.type(value, { delay: 10, timeout: LOAD + 20 * value.length })));
    await step(sleep(SETTLE));
    got = await settled();
  }
  if (!good(got)) await wrong(`「${called}」要填的是「${value}」，格子里现在是「${got}」${hitch && `（${hitch}）`}。`);
  await look(now);
  // 重新看的这一眼才算：网页把这一格换成了新的一个、过一会儿又改掉的，手里拿着的那个看不出
  const there = Object.values(state.items).some((x) => keyOf(x) === key), seen = there ? state.seen[key].value : got, is = i.secret && seen ? got : seen;
  if (!good(is)) await wrong(`「${called}」填了「${value}」，过了一会儿又被网页${is ? `改成了「${is}」` : '清空了'}。`);
  Object.assign(f, { value: is || value, read: i.secret ? '（已填）' : is }); save();
  return `做了：「${called}」${there ? '现在' : '填完的时候'}是「${is || value}」${typed && is !== value ? `（网页把「${value}」改成了这样）` : ''}${there ? '' : '，后来网页变了，没再认出这一格'}${news(before, g.input.ref)}`;
}

// 一段字只剩字、数、币种：空白、标点、全角半角不算差别
const flat = (s) => steady(s).normalize('NFKC').toLowerCase().replace(/[\s;:/「」]+/g, '');
// 网页上写着的：几段字，加上每一格的名字和值。has：有没有这一句，数要整个对上（「99」不在「1,999」里）
const wrote = (texts, cells) => [...texts, ...cells.filter(([k]) => state.seen[k]).flatMap(([k, v]) => { const { group, label } = state.seen[k]; return [`${label}${v}`, `${group}${label}${v}`]; })].map(flat);
const has = (all, s) => { const x = flat(s); return all.some((t) => { for (let k = t.indexOf(x); k >= 0; k = t.indexOf(x, k + 1)) if (!(/^\d/.test(x) && /\d[.,]?$/.test(t.slice(0, k))) && !(/\d$/.test(x) && /^[.,]?\d/.test(t.slice(k + x.length)))) return true; return false; }); };

// 要付钱的，动手以前再比一遍：框里给他看的那一句、金额、付给谁，那时候网页上有的，现在都要还在。那一句没写的，写着这个金额的几处也不能少（「商品 ¥680」还在，「应付 ¥680」已经是 780 了）；那一句和金额都没写的，说钱的几句一句都不能变。
// 别处的价钱变了不算：框开着的时候他正好去网页上选卡、填卡
function paying({ saw: was, pay: { line, amount, payee } }, x, words, list) {
  const { text, exact } = mark(x.d, INPUT.includes(x.i.role), []), sig = JSON.parse(was.sig), quote = (all) => all.slice(0, 3).map((s) => `「${whole(s, 100)}」`).join('');
  const then = wrote([...was.terms, ...(was.words ?? []).map(steady), ...(was.heads ?? []), ...sig.exact], was.cells), is = wrote([...view.money, ...words, ...state.heads, ...exact, ...text], list);
  const there = (all) => all.filter((s) => flat(s) && has(then, s)), said = there(line.split('；')), much = there([amount]), told = [...said, ...much, ...there([payee])];
  const left = was.terms.filter((s) => !state.terms.includes(s)), come = state.terms.filter((s) => !was.terms.includes(s)), shows = (s) => has([flat(s)], amount);
  const gone = told.filter((s) => !has(is, s)), fewer = !said.length && much.length && was.terms.filter(shows).length > state.terms.filter(shows).length, moved = !said.length && !much.length && (left.length || come.length);
  if (gone.length || fewer || moved) throw new Error(`没做：网页上的钱变了：原来${quote(gone.length ? gone : fewer ? left.filter(shows) : left) || '没写这一句'}，现在${quote(come) || '没有了'}。再来一次，重新问用户。`);
}

// 动手以前，网页上多出来的说应付、合计、扣款的句子：关卡没见过这个价，再过一遍。只有数不一样的也算同一句，只拦一次：滚着换的广告、一直在加的合计，不能永远按不下去。
// 前面那一步是关卡看过以后才做的，别的价钱也算
const DUE = /[应應实實待需][付付缴繳]|[合总總共][计計]|总[价價额額]|[总總]金[额額]|扣[款费費除取]|代扣|自动[续扣]|续[费費]|(?:立即|马上|直接)(?:支付|付款|付钱|扣)|\b(?:total|(?:amount|balance) due|(?:will|'ll) be (?:charged|billed|debited)|auto-?renew|renews?)\b/i;
async function priced(g, x, shot, now) {
  const money = shot === view ? view.money : await sums(shot, now);
  const stepped = rows('used.jsonl').some((u) => u.pass !== g.pass && u.t > g.t_ms), blocked = stops(g, x);
  const come = money.filter((s) => !g.saw.terms.includes(s) && !x.money.includes(s) && !blocked.has(dig(s)) && (DUE.test(s) || (stepped && (s.match(SUM) || s.match(PRICE)))));
  if (!come.length) return;
  for (const s of come) blocked.add(dig(s));
  await look(now, shot);
  throw new Error(`没做：网页刚多出这一句：${come.slice(0, 3).map((s) => `「${whole(s, 100)}」`).join('')}。再按一次，程序会重新看。`);
}

// 他点头的是弹框里写着的那些：和他看的时候不一样了要重新问。要离开这一页的（leaves），关卡看过以后又空了的也要再过一遍关卡
async function unchanged(g, x, now) {
  const { i } = x;
  const was = g.saw, then = new Map(was.cells.map(([k, v]) => [k, v])), again = (s) => new Error(`没做：${s}`);
  if (g.decision === 'ask' && g.filled !== state.filled.length) throw again('清单给用户看过以后又填了东西，再点一次。');
  const cards = new Set(Object.entries(state.seen).filter(([, s]) => s.secret === '银行卡').map(([k]) => k));
  await look(now);
  const list = Object.entries(state.seen).map(([k, s]) => [k, s.value, s.required]);      // 和 gate.py 的 saw 里 cells 一样的三样
  const gone = list.filter(([k, v]) => then.get(k) && !v).map(([k]) => `「${state.seen[k].label}」`);
  if (gone.length) throw again(`${gone.join('')}刚才还有值，现在空了。网页清掉的先补上，再点。`);
  if (g.decision !== 'ask' && !g.pay) return;
  const { h } = await same(g, x, now, view), words = (await now.step(h.evaluate(nearby)).then(clean).catch(soft([]))).map(steady), old = (was.words ?? []).map(steady);
  if (g.pay) return paying(g, x, words, list);
  const other = (all) => JSON.stringify(all.filter(([k]) => !cards.has(k) && state.seen[k]?.secret !== '银行卡'));
  if (other(list) !== other(was.cells)) throw again('页面上的内容和刚才给用户看的清单不一样了（用户自己改过，或者网页改的），再点一次。');
  if (drifted(g, x, '焦点', was.front, state.front)) throw again('页面上的焦点或者弹出来的框和刚才问用户的时候不一样了，再点一次。');
  if (drifted(g, x, '大标题', was.heads.join(), state.heads.join())) throw again('这一页的大标题和刚才问用户的时候不一样了，再点一次。');
  const told = (all) => JSON.stringify(i.plain ? [] : all.filter((s) => !s.match(SUM) && !s.match(PRICE)));      // 一段字的边上只留了说钱的，见 look 的 near
  if (drifted(g, x, '按钮边上', told(old), told(words))) throw again('按钮边上写的和刚才问用户的时候不一样了，再点一次。');
}

const front = async () => JSON.stringify(clean(await pageOf(tab).evaluate(facing)));

// 点开了新标签页：跟过去；这一页自己关了：回到还开着的。before：动手以前开着的那几个。返回怎么了，没换是 ''
async function follow(before, now) {
  const { step } = now, tabs = await step(browser.tabs.list()), next = tabs.find((t) => !before.some((b) => b.id === t.id)), gone = !tabs.some((t) => t.id === tab.id);
  if (gone && !tabs.length) throw new Error('这一页自己关了，没有别的开着的页');
  if (next || gone) tab = await step(browser.tabs.get((next ?? tabs.at(-1)).id));
  return next ? '打开了一个新标签页' : gone ? '这一页自己关了，回到了还开着的一页' : '';
}

// 去一个网址。网址是一个文件的，网页不动，开始下载：回下载的结果
async function go(url, now, busy) {
  const since = Date.now();
  try { await touch(now, () => tab.goto(url)); return null; } catch (e) {
    if (e.stop) throw e;
    await now.step(sleep(SETTLE));
    if (begun(since)) return fallen(since, now, busy);
    if (/net::ERR_/.test(e.message)) { now.note('missed'); throw new Error(`没做：这个网址打不开（${whole(e.message.split('\n')[0], 200)}）。`); }
    throw e;
  }
}

// ───────────── 下载 ─────────────

// 开始了的每一个下载：{ name, t, end undefined 还在下 null 下完了 字是为什么没下成, file 落在哪儿, said 说过开始了, told 说过结果了 }；hits：按过的每一下 { t, row 它在 did.jsonl 里的那一行 }
const fell = [], hits = [], begun = (since) => fell.some((e) => e.t >= since);
// 这一个现在怎样了，一句；还在下的是 null。不先看文件夹里有什么（第一次看，系统会问他让不让）：照开始的时刻和文件名认
function ended(e) {
  const dir = path.join(os.homedir(), 'Downloads'), { name: stem, ext } = path.parse(e.name); let names;
  if (e.end) return `下载「${e.name}」没下成（${whole(e.end, 200)}）。`;
  try { names = fs.readdirSync(dir); } catch (x) { return `开始下载「${e.name}」，看不了「下载」文件夹（${x.code}，系统没让），不知道下好没有。`; }
  const all = names.map((n) => ({ n, s: fs.statSync(path.join(dir, n), { throwIfNoEntry: false }) })).filter(({ s }) => s?.isFile() && s.birthtimeMs >= e.t - 1000);
  const mine = all.filter(({ n }) => !n.endsWith('.crdownload') && n.endsWith(ext) && (n === e.name || n.replace(/ \(\d+\)(?=\.[^.]*$|$)/, '') === `${stem}${ext}`) && !fell.some((o) => o.file?.path === path.join(dir, n))).sort((a, b) => a.s.birthtimeMs - b.s.birthtimeMs)[0];      // 同名的，Chrome 加上 (1)
  if (mine && (e.end === null || !all.some(({ n }) => n.endsWith('.crdownload')))) { e.file = { path: path.join(dir, mine.n), bytes: mine.s.size }; return `下载好了：${e.file.path}（${e.file.bytes} 字节）。`; }
  return e.end === null && ++e.late > 6 ? `开始下载「${e.name}」，也下完了，「下载」文件夹里没找到它：可能存在别处，或者改了名字。` : null;
}
// 从 since 起开始的，一个个等它落下来，最多 20 秒（占着久了，他喊停没人听）。返回 { said, file 第一个 }
async function fallen(since, now, busy = () => {}) {
  busy();
  const out = [], mine = () => fell.filter((e) => e.t >= since), until = Date.now() + 20000;
  for (;; await now.step(sleep(500))) {
    for (const e of mine()) if (!e.told && (e.told = Boolean(e.is = ended(e)))) out.push(e.is);
    const left = mine().filter((e) => !e.told);
    if (Date.now() > until) for (const e of left) { e.said = true; out.push(`开始下载「${e.name}」，还没下完，下完了会在后面的回话里说。`); } else if (left.length || Date.now() - mine().at(-1).t < 1500) continue;      // 一下子下来几个的，前后差一点
    return { said: out.join(''), file: mine().find((e) => e.file)?.file ?? null };
  }
}
// 上一次回话以后才开始、才下完的，跟着这一次的回话说；是哪一下按出来的，那一步也记上
function owed() {
  return fell.filter((e) => !e.told).map((e) => {
    const is = ended(e), hit = hits.findLast((h) => h.t <= e.t);
    if (e.file && hit?.row && !hit.row.download) add('did.jsonl', Object.assign(hit.row, { download: e.file }));
    if (is || !e.said) { e.told = Boolean(is); e.said = true; return is ?? `开始下载「${e.name}」了，还没下完。`; }
    return '';
  }).join('');
}

// 按一下键。true：按下去了；false：不知道
async function type(h, key, now) {
  try { await touch(now, () => h.press(key, { timeout: PRESS })); return true; } catch (e) {
    if (e.stop) throw e;
    if (!/not attached/.test(e.message)) return false;
    throw new Off('没做：没按上，这一样东西已经不在网页上了。先 look 看现在的页面。');
  }
}

// 点一个勾、开关、单选，打开的下拉、日历里的一项：关卡照填一格办（gate.py 的 ticked），那一行写的是 fill，这边也照填的走
const click = (args, now) => (args.pass && rows('gate.jsonl').some((x) => x.pass === args.pass && x.tool === 'fill') ? fill(args, now) : hit('click', args, now)), press = (args, now) => hit('press', args, now);
// 点一下，或者在一样东西上按一下键：动手以前再看一眼，动完等网页变
async function hit(tool, args, now) {
  const g = passed(tool, args), { step, over } = now, x = await hold(g, now), { i } = x, { key } = g.input;
  if (i.type === 'file') throw new Error('没做：这是上传文件的，用 upload。');      // 点了会在他屏幕上弹出选文件的框
  if (i.options && !/^(Enter|Escape|Tab)$/.test(key)) throw new Error(`没做：这是下拉框，点开了也看不见里面的。用 fill 写要选的那一项，有这些：${listed(i.options)}`);      // 点、按方向键，弹出来的是系统的菜单：快照里没有，还留在他屏幕上
  const name = brief((key && i.label) || i.text || i.label || i.role), last = view, asked = g.decision === 'ask' || g.leaves || g.pay;
  if (asked) await unchanged(g, x, now);
  const before = asked ? view : await take(now), { dug: moving } = diff(last, before), page = nameOf(before);
  if (drifted(g, x, '这一页的名字', g.saw.page, hide(page))) await refuse(turned('这一页的名字', g.saw.page, page), now, before);
  await priced(g, x, before, now);
  const tabs = await step(browser.tabs.list());
  await same(g, x, now, before);
  if (i.role === 'combobox' || i.role === 'textbox') state.opened = { label: i.label, key: keyOf(i) };
  const wants = /下载|导出|download|export/i.test(name);
  let landed = null, bell, did, text;                               // null 还没点；true 点下去了；false 不知道
  // 按下去那一刻它上面写着什么：列表变了、只有数字不一样的照样按，说的要是真按到的那一个
  const tell = () => {
    const moved = !(key && i.label) && String(hidden(mark(x.d, INPUT.includes(i.role), [])).exact) !== String(JSON.parse(g.saw.sig).exact); text = moved ? brief([...new Set([x.d.own, ...x.d.text.split(' / ')])].filter(Boolean).join(' / ')) : name;
    did = (key ? `在「${text}」里按了 ${key}` : `点了「${text}」`) + (moved ? `（看的时候是「${name}」，按的时候是「${text}」）` : '');
  };
  tell();
  const LATER = '过一会儿用 look 看现在的页面，不要直接再点一次。', since = Date.now(), busy = () => clearTimeout(bell);
  const hit = { t: since }, done = (changed, download, said) => { add('did.jsonl', hit.row = { pass: g.pass, text, changed, download }); return said; };
  const flow = async () => {                                        // 点下去、跟到新标签页、等网页变、看一眼
    let to = null; const here = tab;
    pressing = since; hits.push(hit);
    for (let n = 0; landed === null; n++) try { landed = await (key ? type(x.h, key, now) : strike(x.h, x.d.spot, now)); pressed(here.id); warned.key = ''; } catch (e) {
      if (e instanceof Off && n < 3) { await same(g, x, now); tell(); continue; }      // 每秒重画一遍的列表：认出新的那个，再按
      if (!(e instanceof Boxed)) throw e;
      pressed(here.id);
      return done(true, null, `做了：${did}，网页弹出一个框：「${state.dialog.message}」。这是网页的 ${state.dialog.type}，用 answer 点确定或取消。`);
    }
    if (!landed) return `不知道：${did}，不知道${key ? '按' : '点'}上没有。${LATER}`;
    try {
      let shot, fresh = '', gap; const deaf = () => waiting() && !to, moved = () => fresh || gap.real || gap.ticks.length > 0;
      for (let n = 0; n < 5 || (deaf() && !moved() && Date.now() < since + LOAD - 4000); n++) {      // 点完网页不一定马上变：没变就再等一秒，最多五遍；网站还没回话的，接着等
        await step(sleep(1000));
        if (!to && begun(since)) to = await fallen(since, now, busy);
        fresh = await follow(tabs, now) || fresh;
        await step(pageOf(tab).waitForLoadState('domcontentloaded', { timeout: LOAD }));
        const last = shot; shot = await take(now);
        if (last && !gap.real) for (const x of diff(last, shot).dug) moving.add(x);      // 按完以后还接着跳的，是它自己在跳
        const ticked = gap?.ticks.length; gap = diff(before, shot, moving);
        if (fresh || to || (!wants && !deaf() && (gap.real || (ticked && gap.ticks.length)))) break;      // 只有数变了的多看一眼
      }
      const seen = await look(now, shot), changed = Boolean(moved());
      if (deaf() && !changed) return `不知道：${did}，${key ? '按' : '点'}上了，网站还没回话。先等一会儿再 look，不要直接再点一次。`;
      const said = fresh || (to?.file && !changed ? '网页没有动' : gap.real ? '网页变了' : changed ? `网页上只有这几处数字变了：${gap.ticks.slice(0, 5).map((k) => view.shown[k]).filter(Boolean).map((l) => `「${whole(l.trim(), 100)}」`).join('')}` : '网页看着没有变化，别当成办成了');
      const file = to ? `。${to.said}` : wants ? '。还没看到下载开始，可能还在准备：开始了，后面的回话里会说。' : '。';
      return done(changed, to?.file ?? null, `做了：${did}，${said}${file}${deaf() ? '网站还有请求没回完，网页可能还会变，过一会儿再 look。' : ''}现在的页面：\n${seen}`);
    } catch (e) {
      if (e instanceof Boxed) return done(true, null, `做了：${did}，网页弹出一个框：「${state.dialog.message}」。这是网页的 ${state.dialog.type}，用 answer 点确定或取消。`);
      return `不知道：${did}，${key ? '按' : '点'}上了，现在的页面没看成（${whole(String(e?.message ?? e).split('\n')[0], 200)}）。${LATER}`;
    }
  };
  const late = new Promise((ok) => { bell = setTimeout(() => { over(); ok(`不知道：${did}，${landed ? `${key ? '按' : '点'}上了，` : `不知道${key ? '按' : '点'}上没有，`}过了 ${LOAD / 1000} 秒网页还没加载完。${LATER}`); }, LOAD); });
  try { return await Promise.race([flow(), late]); } finally { clearTimeout(bell); }
}

// 传一个文件：把内容直接交给网页的上传格子；按钮后面藏着格子的，点它，接住选文件的框
const MOST = 11 * 2 ** 20;                                          // 扩展一次最多带 16 MB 的话，文件变成字以后大三分之一
const COMING = /(?<![\d.])\d{1,2}(?:\.\d+)?\s*[%％]|正在(?:上传|处理|读取)|(?:上传|处理|读取)中|uploading|processing/i;      // 还在传。100% 不算
const REFUSED = /[太过]大|(?<!不|不得|不能)超[过出]|不支持|不符|格式[不错有]|失败|出错|错误|没有?(?:能)?(?:上)?传|未(?:能)?上传|(?:不能|无法)(?:上传|识别|读取|打开|处理|使用)|重试|拒绝|too (?:large|big)|exceed|unsupported|not (?:supported|allowed|accepted|uploaded)|invalid|fail|error|unable|(?:can(?:no|['’])t|couldn['’]t) (?:be )?(?:upload|read|open|process|accept)|try again|reject/i;
const THERE = /(?<![未没不]|没有|[未没]能|not |n['’]t |yet )(?:上传成功|上传完成|已上传|传好了|upload(?:ed)? (?:successful|complete)|successfully uploaded)(?!\s*[:：]?\s*0(?![\d.]))/i;      // 同一行里还说「如有错误请重新上传」「0 个失败」的，也是传上了；转了折再说没收的（「已上传，但格式不支持」）不是
const FINE = /(?:无|没有)(?:任何)?(?:错误|失败)|(?<![\d.])0\s*[个张份条]?(?:文件)?(?:失败|错误|出错)|(?:失败|错误|errors?|fail(?:ed|ures?)?)\s*[:：]?\s*0(?![\d.])|\b(?:no|without) (?:errors?|failures?)|(?:如有|如果|如遇|若|要是|\bif\b)[^。；;！!\n]*/gi;      // 带着「错误」「失败」，说的不是没传上

async function upload(args, now) {
  const g = passed('upload', args), { step } = now, file = g.input.path.replace(/^~(?=\/)/, os.homedir()), stat = path.isAbsolute(file) ? fs.statSync(file, { throwIfNoEntry: false }) : null;
  if (!stat?.isFile()) throw new Error(`没做：没有这个文件：${file}${path.isAbsolute(file) ? '' : '（写全路径）'}`);
  if (stat.size > MOST) throw new Error(`没做：这个文件 ${(stat.size / 2 ** 20).toFixed(1)} MB，一次最多传 11 MB。能压小的用 run 压小了再传，不能的告诉用户。`);
  const { i, h, d } = await hold(g, now), before = view, buffer = fs.readFileSync(file), name = path.basename(file), what = { name, buffer };
  pressing = Date.now();
  if (i.type === 'file') await touch(now, () => h.setInputFiles(what, { timeout: LOAD }));
  else {
    const choosing = pageOf(tab).waitForEvent('filechooser', { timeout: LOAD }).catch(() => null);
    const hit = await strike(h, d.spot, now), chooser = await step(choosing);
    if (!chooser) throw new Error(`不知道：点了「${brief(i.text || i.label)}」${hit ? '' : '（不知道点上没有）'}，没有弹出选文件的框，文件没有传。先 look 看现在的页面。`);
    await touch(now, () => chooser.setFiles(what, { timeout: LOAD }));
  }
  // 文件名里的字不算网页说的：「杨若涵护照.jpg 上传失败」里的「若」不是如果，「错误报告.pdf」不是说错误
  const { name: stem } = path.parse(name), only = new RegExp(`(?<![a-z0-9])${stem.replace(/[\\^$.*+?()[\]{}|/]/g, '\\$&')}(?![a-z0-9])`, 'giu'), rest = (l) => l.replaceAll(name, ' ').replace(only, ' ');
  // 等到多出来的那几行不再变（文件那一行连数字也不变）、网站也回完了，最多半分钟：一秒的时候写着的多半是「正在上传 6%」。写着传成了的，不管网站还在说别的什么
  const no = (l) => REFUSED.test(rest(l).replace(FINE, '')), there = (all) => all.some((l) => l.includes(stem) && THERE.test(rest(l)) && !no(/(?:但|不过|\bbut\b|however)(.*)/i.exec(rest(l))?.[1] ?? ''));
  let last, is, shot;
  for (const until = pressing + 2 * LOAD; ; last = is) {
    await step(sleep(1000));
    shot = await take(now); const more = diff(before, shot).more.map((k) => shot.flat[k]);
    is = more.map((l) => (l.includes(stem) ? l : dig(l))).join('\n');
    if (Date.now() > until || (last === is && (there(more) || (!waiting() && !more.some((l) => COMING.test(rest(l))))))) break;
  }
  await look(now, shot);
  const held = i.type === 'file' ? await step(h.evaluate((e) => (e.control ?? e).files?.[0]?.name ?? null)).catch(soft(null)) : null;
  const lines = diff(before, view).more.map((k) => view.shown[k]).filter(Boolean).map(worded).filter(Boolean), shown = lines.find((l) => l.includes(stem)) ?? held;
  const to = `把「${name}」（${stat.size} 字节）交给了「${brief(i.label || i.text)}」`, fine = there(lines), bad = !fine && lines.find(no), coming = lines.find((l) => COMING.test(rest(l)));
  if (bad) return `不知道：${to}，网页上写着「${whole(bad, 200)}」，看着没传上，别当成传好了${news(before, g.input.ref)}`;
  if (!fine && (coming || waiting())) return `不知道：${to}，${coming ? `还在传：网页上写着「${whole(coming, 200)}」` : '网站还没收完'}。过一会儿再 look，看传完没有，不要再传一次${news(before, g.input.ref)}`;
  add('did.jsonl', { pass: g.pass, path: file, bytes: stat.size, sha256: createHash('sha256').update(buffer).digest('hex'), shown: shown && whole(shown, 200) });
  return `做了：${to}。${shown ? `网页上现在显示：「${whole(shown, 200)}」` : '网页上没看到这个文件名，别当成传好了'}${news(before, g.input.ref)}`;
}

async function password(args, now) {
  const g = passed('password', args), x = await hold(g, now), { i, h } = x, before = view;
  if (!i.pass) throw new Error('没做：这一格不是密码格。用 fill。');
  const ready = async () => { if (g.pay) await unchanged(g, x, now); await priced(g, x, g.pay ? view : await take(now), now); };      // 支付密码填够位数就付了：值拿到手、正要填的时候再比一遍价钱
  const { said, ...did } = await fillPassword(g, h, { tab: tab.id, cell: cellOf(i), label: `${i.label} ${i.name}`, title: [state.title, state.page, ...state.heads].join(' '), cells: locks() }, { step: now.step, touch: (act) => touch(now, act), signal: now.signal, ready });
  add('did.jsonl', { pass: g.pass, ...did });
  await look(now);
  return `做了：${said}。${news(before, g.input.ref)}`;
}

// 点网页弹的框。关卡看过以后又换了一个框的（几个连着弹），先给它看新的那一个
async function answer(args, now) {
  const g = passed('answer', args), { step } = now, { ok, text } = g.input, asks = tab && await step(asking(now));
  if (!asks) { state.dialog = null; save(); throw new Error('没做：网页上现在没有弹着的框（可能用户自己点了）。先 look。'); }
  const is = { type: asks.type, message: whole(asks.message, 2000) };
  if (box > g.t_ms || JSON.stringify(is) !== JSON.stringify(state.dialog)) { state.dialog = is; save(); throw new Error(`没做：弹着的已经不是刚才那个框了，现在是（${is.type}）「${is.message}」。再 answer 一次。`); }
  const tabs = await step(browser.tabs.list()), said = asks.accept ? `点了「${ok ? '确定' : '取消'}」` : '点掉了它', more = () => `做了：${said}，网页弹出一个框：「${state.dialog.message}」。这是网页的 ${state.dialog.type}，用 answer 点确定或取消。`;
  let next = false;                                                  // 前一个框一关，马上又弹了一个：前一个是点了的
  try { await touch(now, () => (ok && asks.accept ? asks.accept(...(asks.type === 'prompt' ? [text ?? asks.defaultValue ?? ''] : [])) : asks.dismiss())); } catch (e) { if (!(e instanceof Boxed)) throw e; next = true; }      // alert 只有一个钮
  if (!next) { state.dialog = null; save(); }
  add('did.jsonl', { pass: g.pass, ...is, ok });
  if (next) return more();
  try {
    const [r] = stuck ? await step(Promise.allSettled([stuck])) : [], lost = r?.status === 'rejected' && missed(String(r.reason?.message));
    stuck = null;
    await step(sleep(1000)); await follow(tabs, now);
    await step(pageOf(tab).waitForLoadState('domcontentloaded', { timeout: LOAD }));
    return `做了：${said}。${lost ? '弹框以前点的那一下没点上，要再点一次。' : ''}现在的页面：\n${await look(now)}`;
  } catch (e) { if (e instanceof Boxed) return more(); throw e; }
}

async function run(args, now) {
  const g = passed('run', args), { did, said } = await shell(g.input, { id: g.id, signal: now.signal, began: () => now.note('hand') });
  add('did.jsonl', { pass: g.pass, ...did });
  return said;
}
const output = ({ n, wait }, { signal }) => outputOf({ n: Number(n), wait }, { signal });      // 不动网页，不排队

// 难题问 Gemini：只交编号，问话由 expert.py 照关卡记下的那份换代号、查过再发。他按了停（signal）就把它停掉
function ask(args, { signal }) {                                     // 不动网页，不排队
  const g = passed('ask_expert', args);
  return new Promise((ok, no) => execFile('../.venv/bin/python', ['expert.py', g.decision === 'ask' ? 'send' : 'ask', g.ask], { signal, maxBuffer: 2 ** 26 },
    (e, out, err) => (e ? no(new Error(`没做：${err.trim() || e.message}`)) : ok(out.trim()))));
}

// 查办完了没有：gate.py 照记录查，这里只把它打算说的话递过去。它在等什么（stderr 上 WAITING 开头的一行）转给 Qwen Code，用户在终端里看得到。他按了停就停掉
const WAITING = '〔等〕';
function check({ say }, { signal, sendNotification, _meta }) {         // 不动网页，不排队
  return new Promise((ok, no) => {
    const p = execFile('../.venv/bin/python', ['gate.py', 'check'], { signal, maxBuffer: 2 ** 26 },
      (e, out, err) => (e ? no(new Error(`没查成，程序出错了：${err.trim().split('\n').filter((l) => !l.startsWith(WAITING)).at(-1) || e.message}。照实告诉用户没查成。`)) : ok(out.trim())));
    let progress = 0;
    if (_meta?.progressToken !== undefined) createInterface({ input: p.stderr }).on('line', (l) => {
      if (l.startsWith(WAITING)) sendNotification({ method: 'notifications/progress', params: { progressToken: _meta.progressToken, progress: ++progress, message: l.slice(WAITING.length) } }).catch(() => {});      // 对面已经走了
    });
    p.stdin.end(say);
  });
}

// 开一个新标签页。Chrome 一个窗口都没开着的：让系统开一个，再来一次
async function blank(url, { step }) {
  try { return await step(browser.tabs.new()); } catch (e) {
    if (e.stop || !/No current window/i.test(e.message)) throw e;
    await step(new Promise((ok, no) => execFile(`${BIN}/open`, ['-a', 'Google Chrome', url], (x) => (x ? no(x) : ok()))));
    await step(sleep(2000));
    return step(browser.tabs.new());
  }
}

async function open(args, now) {
  const g = passed('open', args), { url } = g.input, { step } = now, host = new URL(url).hostname;
  if (host !== g.at.site) throw new Error(`没做：浏览器会把这个网址读成 ${host}，关卡看的是 ${g.at.site}：不去。告诉用户。`);
  agent ??= await step(setupBrowserRuntime()); browser ??= await step(agent.browsers.get('chrome'));
  if (tab && !(await step(browser.tabs.list())).some((t) => t.id === tab.id)) tab = null;      // 他把那一页关了
  if (tab) await free(now);
  tab ??= await blank(url, now);
  pageOf(tab);                                                      // 先听着，再去：一打开就弹框、就下载的也接得住
  const there = (await step(browser.tabs.list())).find((t) => t.id !== tab.id && t.url === url);
  let got = null;
  if (there) tab = await step(browser.tabs.get(there.id)); else got = await go(url, now);
  const seen = await look(now);
  return got ? `做了：这个网址是一个文件，网页没有动。${got.said}现在的页面：\n${seen}` : seen;
}

const server = new McpServer({ name: 'errand', version: '1' });
// 参数用 passthrough：钩子加的 pass 不在说明里，模型不知道有它，这里收得到
const tool = (name, description, shape, run) => server.registerTool(name, { description, inputSchema: z.object(shape).passthrough() }, async (args, extra) => {
  const say = (s) => ({ content: [{ type: 'text', text: s }] });
  try { return say(hide(whole(await run(args, extra)))); } catch (e) {
    const s = whole(hide(String(e?.message ?? e)), ERROR);          // Playwright 的报错里抄着网页上的字，也会切成半个
    if (/^(没做|不知道)：/.test(s)) return say(s);                  // 说得清的失败，当平常的回话：标成报错的，关卡改不了里面抄的网页上的字
    throw new Error(s);
  }
});
const ref = z.string().describe('页面里 [ref=e12] 中的 e12');
tool('open', '打开一个网址，返回页面上的字和每个东西的 ref。点开了新标签页以后要回到原来那一页：open 原来的网址。', { url: z.string() }, inTurn(open));
tool('look', '再看一遍现在的页面：上面的字、每个东西的 ref、每一格现在的值。正文在前；页面长的一次给不完，写着「还剩 N 行」「用 look(from: N) 看」的，填上 from 接着看，没看完不要说没有。', { from: z.union([z.number(), z.string()]).optional().describe('从第几行接着看；不填就重新看一遍现在的页面') }, inTurn(again));
tool('scroll', '滚一屏再看，只给多出来的那几行：往下滚才画出来、才加载的长列表用它，一屏一屏看到底。', { to: z.enum(['down', 'up', 'top', 'bottom']).describe('往下一屏、往上一屏、最上面、最下面'), ref: ref.optional().describe('要滚的那一块里随便一样东西的 ref；不填滚整页') }, inTurn(scroll));
tool('find', '在刚才那一页的全文里找几个字（折起来的侧栏、没给完的也在里面），给出那几行和前后几行，里面的 ref 都能用。', { text: z.string().min(1).describe('要找的字；几个词用空格隔开，同一行里都有才算') }, inTurn(find));
tool('fill', '填一格：打字、在下拉框里选、选中一个单选、勾上或去掉一个勾、在弹出的列表或日历里挑一项。每一格都要说清依据。密码用 password，文件用 upload。', {
  ref: ref.describe('要填的那一格；单选、弹出的列表里是要选的那一项'),
  value: z.string().min(1).describe('填进去的字。下拉、单选、列表写那一项的字；勾选写「勾上」或「不勾」'),
  basis: z.enum(['said', 'about_me', 'habit', 'page', 'found', 'guess']).describe('这个值是从哪来的：said 用户在对话里说的；about_me “关于我”里的一条；habit “我的习惯”里的一条；page 这个网页上写的；found 你查到的：总账里的记录、文件、命令的输出；guess 原样找不到：是你推的、翻译的，或者没有依据随便选的'),
  source: z.string().min(1).describe('依据：said 抄用户说的那几个字；about_me、habit 写那一条的编号（如 f3、h1，几条用逗号隔开）；page 抄网页上的那句话；found 抄查到的那一处的原文；guess 推的、翻译的写从哪一条（编号，或者用「」引用户的原话）、怎么推的，没有依据的写为什么这么选'),
}, inTurn(fill));
tool('click', '点一下网页上的任何东西：按钮、链接、下拉框、表格的一行、一个单元格、一张图、一段字。提交、发送、删除、同意都直接点；付钱的程序会弹框问用户，你也直接点。回话里写着网页变没变、下载了什么文件。', { ref }, inTurn(click));
tool('upload', '把这台 Mac 上的一个文件传给网页：点名上传的格子，或者「上传」「选择文件」的按钮。', { ref: ref.describe('上传的格子，或者点了会弹出选文件的框的按钮'), path: z.string().min(1).describe('文件的全路径，~/ 开头也行') }, inTurn(upload));
tool('password', '填密码格。密码你看不到，也不用问用户：Chrome 存着的、程序存着的直接填，都没有的程序弹框请他输一次。先把账号那一格填好，再用它。', {
  ref: ref.describe('密码那一格'), account: z.string().describe('登录的账号：邮箱、手机号或者用户名；网页上没有账号的写空的'), make: z.boolean().optional().describe('注册新账号、改密码时，设新密码的那一格写 true：用户说了用哪个的用他说的，没说的程序生成一个强的，存好再填。「再输一遍」的那一格也这样叫') }, inTurn(password));
tool('press', '按一下键：没有按钮的搜索框、聊天框，填好以后在那一格里按 Enter；Escape 关掉弹出来的一层，方向键在列表里挪。', { ref: ref.describe('在哪一样东西上按：刚填的那一格、弹出来的那一层'), key: z.enum(['Enter', 'Escape', 'Tab', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight']) }, inTurn(press));
tool('answer', '点网页弹出来的框（alert、confirm、prompt、要离开这一页）：确定或取消。框开着的时候网页看不了也动不了。', { ok: z.boolean().describe('true 点确定，false 点取消'), text: z.string().optional().describe('prompt 要填的字') }, inTurn(answer));
tool('run', '在这台 Mac 上跑一条命令（zsh，在用户的主目录里）：看文件、找东西、改文件、装软件都行。没有终端，问不了话：要确认的加 -y，要管理员权限的写 sudo -A。删文件用 /usr/bin/trash。', {
  command: z.string().min(1), why: z.string().min(1).describe('为什么跑，一句话'), wait: z.number().int().min(1).optional().describe('最多等几秒，不填是 20，最多也是 20。到点没跑完的转到后台接着跑：别的事先做，后来用 output 看') }, inTurn(run));
tool('output', '看一条命令从上次以后又打了什么、跑完了没有、退出码是多少。命令没跑完的，过一会儿用它看，不用 run 去 tail。', { n: z.union([z.number(), z.string()]).describe('第几条命令，run 的回话里写着'), wait: z.number().int().min(0).optional().describe('最多等几秒，跑完了就不等；不填是 10，最多 20') }, output);
tool('check', '查办完了没有。动过手的，要对用户说最后那段话以前先叫它：程序照记录逐条查他要的办到了没有、你要说的话有没有依据，告诉你差什么。多半一两分钟；本机模型在忙就一直等，用户看得到在等什么。', { say: z.string().min(1).describe('你打算对用户说的整段话，一个字不少') }, check);
if (process.env.LOCAL_HELPER_AGY) tool('ask_expert', '遇到难题问 Gemini：官方规定怎么理解、该选哪一类、网页报的错是什么意思、要写一段长的正式的话。名字号码由程序换成代号再发，回答里换回来。要等几分钟。', {
  question: z.string().min(1).describe('问话。Gemini 看不见网页，也不知道前面说过什么：把网页上的原话、有哪几个选项、你拿不准什么都写进去。背景只写用户说过的、资料里查到的，照原来的说法写，不推断、不补细节；答这个问题要用到、用户却没说过的，写「没说过，不知道」。程序叫你只写编号时，写 g1 这样的编号'),
}, ask);

let left = false;
async function leave() {               // 退出（/quit、关掉终端的窗口）：正做着的作废，还在跑的命令关掉，填到一半的页面留在用户的 Chrome 里
  if (left) return;                                                 // 关窗口的时候几样一起来
  left = true; turn++;
  stopCommands();
  await unveil((p) => p).catch(() => {});                           // 标签页已经关了的，没有要放回去的
  if (tab) await browser.tabs.finalize({ keep: [{ tab, status: 'deliverable' }] });
  await closeBrowserRuntime(); process.exit(0);
}
process.stdin.once('end', leave); process.on('SIGTERM', leave); process.on('SIGHUP', leave);
await server.connect(new StdioServerTransport());
