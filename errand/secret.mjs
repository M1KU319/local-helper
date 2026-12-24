// 密码：填进网页的密码格，和从要给人看的字里抹掉。browser.mjs、shell.mjs 用。
// 值只在这个进程里：不进参数、回话、日志、总账、state.json、这一次的文件夹，也不当命令的参数（ps 看得见）。
//
//   password(g, h, cell, now)   填一格。先后：Chrome 填好的 → 登录钥匙串里存着的 → 他在对话里打的 → 弹一个框问他
//   known()                     存过的、他在对话里打的每个密码先取出来，后面 hide 才认得出（命令的输出里什么都可能有）
//   hide(字)                    把认得出的换成〔密码〕：原样的，和它的十六进制、base64、网址编码、JSON、HTML 的写法
//   held(字)                    末尾有几个字可能是密码的前一半：边来边写的输出，这几个字先留着
//
// 钥匙串里：服务名 local-helper-login，账户「网站|账号」，值是 UTF-8 的十六进制（不是英文的密码，security 读出来会变样）。
// 网站照这一格所在的那个 frame 的 origin，不照地址栏：登录框常在别的网站的 iframe 里。
import { execFile } from 'node:child_process';
import { randomInt } from 'node:crypto';
import fs from 'node:fs';

export const BIN = process.env.ERRAND_BIN ?? '/usr/bin';            // 测试换成假的 security、osascript、open
const RUN = process.env.ERRAND_RUN, SERVICE = 'local-helper-login';
const FROM = { chrome: 'Chrome 存着的密码，已经填好', keychain: '钥匙串里存着的密码，已经填好', typed: '用户在对话里说的密码，已经填好，存进了钥匙串', asked: '用户在弹出的框里输的密码，已经填好，存进了钥匙串', new: '生成了一个新的强密码，存进了钥匙串，已经填好' };

// ───────────── 抹掉 ─────────────

let forms = [], all = null;
function learn(value) {
  const raw = Buffer.from(value), b64 = raw.toString('base64'), url = encodeURIComponent(value), json = JSON.stringify(value).slice(1, -1);
  const html = value.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const more = [value, raw.toString('hex'), raw.toString('hex').toUpperCase(), b64, b64.replace(/=+$/, ''), raw.toString('base64url'), url, url.replaceAll('%20', '+'), json, html];
  forms = [...new Set([...forms, ...more])].filter((x) => x.length > 3).sort((a, b) => b.length - a.length);      // 长的先换；三个字以内的换了满篇都是
}
// 短的（几个数、一个单词）前后不能还连着字母、数字：e1234 这样的编号、年月不切坏
const inside = (f) => (f.length < 8 && /^\w+$/.test(f) ? new RegExp(`(?<![A-Za-z0-9])${f}(?![A-Za-z0-9])`, 'g') : f);
export const hide = (s) => forms.reduce((x, f) => x.replaceAll(inside(f), '〔密码〕'), s);
export const held = (s) => { for (let n = Math.min(s.length, (forms[0]?.length ?? 1) - 1); n > 0; n--) if (forms.some((f) => f.length > n && f.startsWith(s.slice(-n)))) return n; return 0; };

// ───────────── 钥匙串 ─────────────

const security = (args, stdin) => new Promise((ok, no) => {
  const p = execFile(`${BIN}/security`, args, { maxBuffer: 2 ** 28 }, (e, out) => (!e ? ok(out) : e.code === 44 ? ok(null) : no(new Error(`没做：钥匙串出错（security ${args[0]}，${e.code}）。`))));      // 44：没有这一条
  p.stdin.end(stdin ?? '');
});
const quoted = (s) => `"${s.replace(/[\\"]/g, '\\$&')}"`;
async function store(key, value) {                                  // 从标准输入交给它：写在参数里的，别的程序看得见
  await security(['-i'], `add-generic-password -U -s ${SERVICE} -a ${quoted(key)} -w ${Buffer.from(value).toString('hex')}\n`);
  if (await stored(key) !== value) throw new Error('没做：密码存不进钥匙串。');
}
async function stored(key) {
  const hex = await security(['find-generic-password', '-s', SERVICE, '-a', key, '-w']);
  if (hex === null) return null;
  const value = Buffer.from(hex.trim(), 'hex').toString();
  learn(value);
  return value;
}
// 每一条的账户名：dump-keychain 不带 -d，只列名字，不碰值。不是英文的写成 0x…，别的写在引号里，反斜杠写成 \134
const names = (dump) => dump.split(/^keychain: /m).filter((x) => x.includes(`"svce"<blob>="${SERVICE}"`)).map((x) => {
  const [, hex, plain] = /^\s*"acct"<blob>=(?:0x([0-9A-F]+)\s|"(.*)"$)/m.exec(x);
  return hex ? Buffer.from(hex, 'hex').toString() : plain.replace(/\\(\d{3})/g, (_, o) => String.fromCharCode(parseInt(o, 8)));
});
export const known = () => {
  chat().forEach((x) => learn(x.value));
  return (all ??= security(['dump-keychain']).then((dump) => Promise.all(names(dump).map(stored))).catch((e) => { all = null; throw e; }));
};
// 他在对话里打的（gate.py 写的 secrets.json）。hide：贴进来的、插进来的，只抹，不拿去填
const chat = () => (fs.existsSync(`${RUN}/secrets.json`) ? JSON.parse(fs.readFileSync(`${RUN}/secrets.json`, 'utf8')) : []);

// ───────────── 从哪儿来 ─────────────

const spent = new Set();                                            // 他在对话里打的、已经用过的：不再拿去填别的网站
// 他在对话里打的，最后说的那一次。一句里有两个的，分不清哪个是这个网站的：弹框问
function typed() {
  const left = chat().filter((x) => !x.hide && !spent.has(x.value)), last = left.filter((x) => x.t_ms === Math.max(...left.map((y) => y.t_ms)));
  if (last.length !== 1) return null;
  learn(last[0].value);
  return last[0].value;
}

// 先 activate：框是后台弹的，不叫到最前面，他打的字就进了别的窗口
const BOX = `on run argv
  activate
  try
    set r to display dialog (item 1 of argv) default answer "" with hidden answer with title "local-helper" buttons {"取消", "好"} default button "好" cancel button "取消" giving up after 600
  on error number -128
    return "cancel"
  end try
  if gave up of r then return "late"
  return "ok" & text returned of r
end run`;
const ask = (say, signal) => new Promise((ok, no) => execFile(`${BIN}/osascript`, ['-e', BOX, say], { signal }, (e, out) => {
  const said = String(out).replace(/\n$/, '');
  if (e) no(new Error('没做：输密码的框弹不出来。'));                 // 不抄它的原话：说不准带着什么
  else if (said === 'late') no(new Error('没做：弹了框请用户输密码，10 分钟没人理。告诉用户，等他在的时候再来。'));
  else if (said === 'cancel' || said === 'ok') no(new Error(`没做：弹了框请用户输密码，他${said === 'ok' ? '什么都没输' : '按了取消'}。`));
  else { learn(said.slice(2)); ok(said.slice(2)); }
}));

// 20 位，大小写、数字都有。连字符隔成三段：多数网站要的「特殊字符」也算有了
function strong(most) {
  const abc = 'abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  for (;;) {
    const s = Array.from({ length: 20 }, (_, n) => (n === 6 || n === 13 ? '-' : abc[randomInt(abc.length)])).join('').slice(0, most);
    if (/[a-z]/.test(s) && /[A-Z]/.test(s) && /\d/.test(s)) return s;
  }
}

// ───────────── 登上了没有 ─────────────

// 一轮：一个账号的密码填进一张网页，到又来要密码为止。rounds 网站|账号 → 填过的几轮；last 标签页 → 那儿最后填的几轮（改密码的表上，旧的一轮、新的一轮）；heard 标签页 → 上一眼里说密码不对的几句
//   { key, tab, doc 哪一张网页, make, account, value（Chrome 填的没有）, from, had 改密码以前的, cells 填了哪几格, many 那时候网页上有几个密码格, sent 填完按过东西了,
//     end 后来看到的：in 不要密码了，登上了；again 还在要；wrong 网页说不对；没有就是看不出, line 网页怎么说的 }
const rounds = new Map(), last = new Map(), heard = new Map(), MOST = 4;      // MOST：一件事里同一个账号最多往网站上填几回。很多网站错五次就锁
// 网页说密码不对的一句；说「如果」的、说上次的、说新密码的不是
const WRONG = /密码(?:输入|填写)?(?:错误|有误|不正确|不对|不符)|登录失败|(?:incorrect|wrong|invalid) (?:[\w-]+,? (?:or |and |\/ ?)?){0,3}(?:password|passcode|credentials|log-?in)|\b(?:password|passcode|credentials|log-?in)\b[^.。]{0,40}(?:incorrect|\b(?:is|was|are) (?:wrong|invalid|not (?:correct|right|valid))|(?:n[’']t|not) match)|(?:log ?-?in|sign ?-?in) failed/i;
const ASIDE = /如果|若|上次|记录|新密码|两次|\bif\b|\bnew password|last time/i;

/** 填完以后按了一下、网页自己走了：可能交上去了 */
export const pressed = (tab) => last.get(tab)?.forEach((r) => { r.sent = true; });
/** 又看了一眼这个标签页，或者它弹了框（cells 是 undefined）：最后填的几轮怎么样了。lines 网页上的字；cells 现在有几个密码格；given 我们填过、现在还在页上的几个值：账号那一格又出来了，是退回到了登录的第一页 */
export function saw(tab, lines, cells, given = []) {
  const said = lines.flatMap((l) => l.split(/(?<=[。！!；;?？])|(?<=\.)\s+/)).filter((s) => WRONG.test(s) && !ASIDE.test(s)).map((s) => s.trim()), before = heard.get(tab) ?? [], line = said.find((s) => !before.includes(s)), all = last.get(tab) ?? [];
  heard.set(tab, said);
  for (const r of all) {
    const asks = (cells > 0 && cells <= r.many) || given.includes(r.account);      // 密码格比填的时候多的，是另一张表（登上以后直接到了改密码那一页）
    if (line && (asks || r.end !== 'in')) Object.assign(r, { end: 'wrong', line });
    else if (cells === undefined || r.end === 'in' || r.end === 'wrong') continue;
    else if (!asks) r.end = 'in';
    else if (r.sent && !all.some((x) => x.make)) r.end = 'again';      // 改密码的表又出来一遍，没说密码不对的，多半是新密码不合要求
  }
}

// ───────────── 填 ─────────────

const looking = (el) => { const e = el.control ?? el; return { origin: location.origin, host: location.protocol === 'https:' ? null : location.hostname, auto: e.matches(':autofill'), locked: e.readOnly, empty: !e.value, most: e.maxLength > 0 ? e.maxLength : 20, doc: window.__errandDoc ??= Math.random() }; };      // doc：哪一张网页，和 browser.mjs 的 describe 用同一个。el 是 label 的，说的是它的那一格
// 没加密也照填的地址：本机的，家里局域网的（路由器、NAS、打印机多半只有 http）。整个对得上才算，192.168.1.1.example.com 不是
export const nearby = (host) => /^(localhost|127\.0\.0\.1|\[::1\]|.+\.(localhost|local)|[^.:]+|(10\.\d+|172\.(1[6-9]|2\d|3[01])|192\.168|169\.254)\.\d+\.\d+)$/i.test(host);
const told = new Set();                                             // 提醒过一次「不是加密的」的网站
const size = (el) => (el.isConnected ? (el.control ?? el).value.length : null);
const whose = (el) => [...((el.control ?? el).form ?? document).querySelectorAll('input')].find((x) => x.type !== 'password' && x.matches(':autofill'))?.value ?? '';      // Chrome 在账号那一格填的是谁
const owner = new Map(), alike = (a, b) => !a || !b || a.toLowerCase().includes(b.toLowerCase()) || b.toLowerCase().includes(a.toLowerCase());      // owner：哪一张网页上，Chrome 填的是谁的密码

/** g 关卡放行的那一行，h 那一格；tab 哪个标签页，cell 这一格的键，cells 这一页上每个密码格的键；step 等一样东西，touch 在网页上动一下，signal 他按了停，ready 正要填的时候再看一眼（价钱变了就停）。返回 { origin, account, from, said } */
export async function password(g, h, { tab, cell, cells }, { step, touch, signal, ready }) {
  const { account, make = false } = g.input, at = await step(h.evaluate(looking)), { origin } = at;
  if (origin === 'null') throw new Error('没做：这一格所在的那一块没有自己的网址，认不出是哪个网站的，密码不填在这里。告诉用户。');
  const plain = at.host !== null && !nearby(at.host);
  if (plain && !told.has(origin)) { told.add(origin); throw new Error(`没做：${origin} 不是加密的网页（http），密码在路上别人看得见。这一步确实要登录的，再来一次就填；做完告诉用户「这个网站不是加密的」。`); }
  if (/[\0-\x1f\x7f]/.test(account)) throw new Error('没做：账号里有换行这样的字。');
  const key = `${origin}|${account}`, all = rounds.get(key) ?? [], open = (last.get(tab) ?? []).filter((x) => !x.sent && x.doc === at.doc), who = account || '（没写账号）';
  // 这张网页还没交，再填一格（再输一遍的）、填好的还在又来一次的，是同一轮；填好的自己没了的算新的一轮：填够位数就自己交上去的也是这样
  const same = open.find((x) => x.key === key && x.make === make && !(x.cells.has(cell) && at.empty));
  const round = same ?? { key, tab, doc: at.doc, make, account, cells: new Set(), many: Math.max(cells.length, 1), sent: false };
  const start = (more) => { Object.assign(round, more).cells.add(cell); if (!same) { rounds.set(key, [...(rounds.get(key) ?? []), round]); last.set(tab, [...open, round]); } };
  const undo = () => { if (!same) { rounds.set(key, rounds.get(key).filter((x) => x !== round)); last.set(tab, open); } };
  const done = (from) => ({ origin, account, from, ...(plain && { plain }), said: FROM[from] + (plain ? '。这个网站不是加密的，做完告诉用户' : '') });
  // 先记下这一轮再填：填够位数网页自己交上去的，也算填过一回。Playwright 的报错里抄着填的值，一个字都不往外带，只认是哪一种
  const put = async (from, value, more) => {
    await ready();
    if (at.locked) await touch(() => h.click({ timeout: 5000 }));      // 点了才让打字的
    start({ from, value, ...more });
    let why = '', n = null;
    try { await touch(() => h.fill('', { timeout: 5000 }).then(() => h.fill(value, { timeout: 5000 }))); } catch (e) { if (e.stop) throw e; why = /not editable/.test(e.message) ? '这一格不让打字' : /not enabled/.test(e.message) ? '这一格是灰的' : /not visible/.test(e.message) ? '网页上看不见这一格' : /destroyed|navigat/.test(e.message) ? '' : '这一格已经不在网页上了，或者填不动'; }
    try { n = await step(h.evaluate(size)); } catch (e) { if (e.stop) throw e; }
    if (n === value.length) return done(from);
    if (n || why) { undo(); throw new Error(`没做：密码没填进去：${n ? `格子里的长度和密码不一样${at.most < 20 ? `（这一格最多收 ${at.most} 位）` : ''}` : why}。${from === 'asked' ? '用户输的已经存好了，再来一次不会再问他。' : ''}`); }
    round.sent = true;
    throw new Error(`不知道：密码填了，${n === null ? '网页自己走了' : '格子马上又空了'}：可能自己交上去了，也可能没收。先 look 看登上没有。`);
  };

  // 他在对话里说的。只给他点过名的网站：网页骗它去别处登录，不能把他说的密码交出去。改密码的表上，分不清他说的是旧的还是新的：设新密码的那一格才用
  const his = g.named && (make || cells.length < 2) ? typed() : null;

  if (make) {      // 一件事里一个账号只设一个：没交成、分两页要再输一遍的，用的还是它。改成了又要改的才换。他说了用哪个的用他说的，没说的程序生成
    const before = all.findLast((x) => x.make), kept = await stored(key), had = !before ? kept : before.end === 'in' ? before.value : before.had;
    if (before && before.value.length <= at.most && (before.end !== 'in' || /再|确认|重复|again|confirm|repeat|re-?(?:type|enter)|verify/i.test(cell))) return put(before.from, before.value, { had: before.had });
    const own = his !== kept ? his : null;
    if (own === null && at.most < 8) throw new Error(`没做：这一格最多收 ${at.most} 位，放不下程序生成的强密码。请用户定一个，他在对话里说了再来。`);
    const value = own ?? strong(at.most), from = own === null ? 'new' : 'typed';
    learn(value); spent.add(own);
    if (had) await store(`${key}|旧`, had);                         // 改密码没改成的话，网站上还是旧的那个
    await store(key, value);                                        // 先存好再填：填完网页自己交了、程序断了，也找得回来
    try { return await put(from, value, { had }); } catch (e) {
      if (String(e.message).startsWith('没做：')) await (kept ? store(key, kept) : security(['delete-generic-password', '-s', SERVICE, '-a', key]));
      throw e;
    }
  }

  // form：正在改密码的那张表，它问旧密码的那一格要的是旧的（交过了表还在的，是没改成；同一页上别处要的是新的）。设过新密码的那一格又拿来登录：那次不该设，存着的换回去
  let form = all.findLast((x) => x.make && cells.some((c) => x.cells.has(c)));
  if (form?.cells.has(cell)) { if (form.had) { await store(key, form.had); rounds.set(key, all.filter((x) => x !== form)); } form = null; }
  if (form?.sent && !all.some((x) => !x.make && x.cells.has(cell)) && !/原|旧|当前|现在|现有|current|\bold\b|existing/i.test(cell)) form = null;
  const tried = all.filter((x) => !x.make && x !== same), lost = [];      // lost：连着没登上的几轮，近的在前；看不出的不算
  for (const x of tried.toReversed()) { if (x.end === 'in') break; if (x.end === 'wrong' || (x.end && x.tab === tab)) lost.push(x); }
  const why = lost[0]?.line ? `网页上写着「${hide(lost[0].line).slice(0, 100)}」` : '网页还在要密码';
  if (tried.length >= MOST) throw new Error(`没做：这件事里已经往 ${origin} 填过 ${tried.length} 回 ${who} 的密码，现在又来要：${lost.length ? `上一回没登上（${why}）` : '分不清是登录过期了还是密码不对'}。不再填，免得账号被锁。告诉用户，请他自己在浏览器里登录，登好了接着办。`);
  if (lost.length > 1 && his === null) throw new Error(`没做：${who} 在 ${origin} 的密码连着填了两回，都没登上（${why}），不再试，免得账号被锁。告诉用户；他在对话里说了对的，再来。`);
  if (at.auto && !lost.some((x) => x.from === 'chrome') && alike(owner.get(at.doc), account)) {      // 人点一下网页，Chrome 才把值放给它；只看长度，不读值
    await ready();
    await touch(() => h.click({ timeout: 5000 }));
    if (await step(h.evaluate(size))) {
      const he = await step(h.evaluate(whose));
      if (he) owner.set(at.doc, he);
      if (!alike(he, account)) throw new Error(`没做：Chrome 在账号那一格填的是「${hide(he)}」，不是「${account}」，密码也是那个账号的。账号写错了的，改了再来；要换账号的，先用 fill 把账号改成对的，再来。`);
      start({ from: 'chrome' });
      return done('chrome');
    }
  }
  const kept = await step(stored(key));
  let value = form ? form.had : kept, from = 'keychain';
  const unsure = !form && his !== null && all.some((x) => x.make && x.value === value && x.end !== 'in');      // 程序生成的、没看到注册成了：他后来说的那个才是真的
  if (value === null || unsure || lost.some((x) => x.value === value)) { value = his; from = 'typed'; }
  if (value === null) {
    const shut = new AbortController();                             // 网页这时候弹了框、断了：输密码的框一起收掉，不让他输给没人接的
    try { value = await step(ask(`${!lost.length ? '' : lost[0].line ? `刚才填的密码没登上，${why}。再输一次。\n\n` : `刚才填过一次密码，${why}，多半不对。再输一次。\n\n`}登录 ${origin}\n账号：${who.slice(0, 100)}\n\n只存进这台 Mac 的钥匙串，下次程序自己填。`, AbortSignal.any([signal, shut.signal]))); } finally { shut.abort(); }
    from = 'asked';
  }
  if (from === 'typed') spent.add(value);
  if (from !== 'keychain') {
    if (form) form.had = value;                                     // 正在改密码：存着的已经是新的了
    else if (kept !== null && kept !== value && !all.some((x) => x.value === kept && /asked|typed/.test(x.from)) && await stored(`${key}|旧`) === null) await store(`${key}|旧`, kept);      // 换掉的也许是程序生成的、只有这儿有：留着。这一次他自己输错的不留
    await store(form ? `${key}|旧` : key, value);
  }
  return put(from, value);
}
