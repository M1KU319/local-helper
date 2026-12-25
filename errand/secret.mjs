// 密码：填进网页的密码格，和从要给人看的字里抹掉。browser.mjs、shell.mjs 用。
// 值只在这个进程里：不进参数、回话、日志、总账、state.json、这一次的文件夹，也不当命令的参数（ps 看得见）。
//
//   password(g, h, cell, now)   填一格。先后：他在对话里打的 → Chrome 填好的 → 登录钥匙串里存着的几个，一个不对换下一个 → 弹一个框问他
//   known()                     存过的、他在对话里打的每个密码先取出来，后面 hide 才认得出（命令的输出里什么都可能有）
//   hide(字)                    把认得出的换成〔密码〕：原样的，和它的十六进制、base64、网址编码、JSON、HTML 的写法
//   held(字)                    末尾有几个字可能是密码的前一半：边来边写的输出，这几个字先留着
//
// 钥匙串里：服务名 local-helper-login，值是 UTF-8 的十六进制（不是英文的密码，security 读出来会变样）。账户有四条，没证实过的不盖证实过的：
//   网站|账号          正式的：登上过的，或者改密码网站收下了的
//   网站|账号|新       还没证实的：刚生成的、他刚输的。登上了、网站收下了，换成正式的；网站没收的，再生成一个，这个挪到「旧」
//   网站|账号|旧       换下来的
//   网站|账号|登上过   改了密码、还没拿新的登上过的时候：最后一次真登上过的那个。拿新的登上了就删掉。这个和正式的，说不准的时候都不动
// 网站照这一格所在的那个 frame 的 origin，不照地址栏：登录框常在别的网站的 iframe 里。
import { execFile } from 'node:child_process';
import { randomInt } from 'node:crypto';
import fs from 'node:fs';

export const BIN = process.env.ERRAND_BIN ?? '/usr/bin';            // 测试换成假的 security、osascript、open
const RUN = process.env.ERRAND_RUN, SERVICE = 'local-helper-login';
const FROM = { chrome: 'Chrome 存着的密码，已经填好', keychain: '钥匙串里存着的密码，已经填好', typed: '用户在对话里说的密码，已经填好，存进了钥匙串', asked: '用户在弹出的框里输的密码，已经填好，存进了钥匙串', said: '用户在对话里说的密码，已经填好', new: '生成了一个新的强密码，存进了钥匙串，已经填好', other: '网站没收上一个，换了一个新的强密码，存进了钥匙串，已经填好' };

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
export const when = async (key) => {                                        // 什么时候存的（只看标签，不碰值）；没有这一条是 0
  const [, ...t] = /"mdat"<timedate>=.*"(\d{4})(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)Z/.exec(await security(['find-generic-password', '-s', SERVICE, '-a', key]) ?? '') ?? [];
  return t.length ? Date.UTC(t[0], t[1] - 1, ...t.slice(2)) : 0;
};
const remove = (key) => security(['delete-generic-password', '-s', SERVICE, '-a', key]);
const NEW = '|新', OLD = '|旧', SURE = '|登上过';                    // gate.py 的 masks 也认这三个
// 还没证实的存成「新」；「新」里原来有一个的，说不准就是它，挪到「旧」。返回怎么放回去
async function pend(key, value) {
  const [was, old] = [await stored(key + NEW), await stored(key + OLD)];
  if (was !== null && was !== value) await store(key + OLD, was);
  await store(key + NEW, value);
  return async () => { for (const [k, v] of [[key + NEW, was], [key + OLD, old]]) if (v !== null) await store(k, v); else if (await stored(k) !== null) await remove(k); };
}
// 改密码、注册，网站收下了：had 是那张表上填的旧的
async function took(key, value, had) {
  const kept = await stored(key), was = had ?? kept;
  if (kept !== null && kept !== value && await stored(key + SURE) === null) await store(key + SURE, kept);
  if (was !== null && was !== value) await store(key + OLD, was);
  if (kept !== value) await store(key, value);
  if (await stored(key + NEW) === value) await remove(key + NEW);
}
// 拿它登上了：现在的密码就是它，还没证实的都不是
async function proved(key, value) {
  const kept = await stored(key);
  if (kept !== null && kept !== value) await store(key + OLD, kept);
  if (kept !== value) await store(key, value);
  for (const k of [key + NEW, key + SURE]) if (await stored(k) !== null) await remove(k);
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
// 他在对话里打的，最后说的那一次。which：new 要改成的，old 改以前的，空的是现在用的、或者没说是哪个（gate.py 认的）；site 他说了是哪个网站、哪样东西的：写着别的的不用，一句里有两个的，用写着这里的（here：网址、这一页的标题、这一格的名字）。
// 还是分不清的：many，弹框问
function typed(which, here) {
  const plain = (x) => x.toLowerCase().replace(/[^\p{L}\d]/gu, ''), ours = (x) => x.site && plain(here).includes(plain(x.site));
  const left = chat().filter((x) => !x.hide && (x.which ?? '') === which && !spent.has(x.value) && !(x.site && /^[\x20-\x7e]+$/.test(x.site) && !ours(x))), last = left.filter((x) => x.t_ms === Math.max(...left.map((y) => y.t_ms)));
  const one = last.length > 1 && last.filter(ours).length === 1 ? last.filter(ours) : last;
  if (one.length !== 1) return { value: null, t: 0, many: one.length > 1 };
  learn(one[0].value);
  return { value: one[0].value, t: one[0].t_ms, many: false };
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

// 网页上写着的要求：几位到几位（least、most），只要几个数字（digits），不许有符号（bare），要的是哪几个符号里的（signs）。「至少 1 位数字」「最多 3 个相同的」说的不是长短
function wanted(lines) {
  const text = lines.filter((l) => /密码|口令|符号|字符|password|passcode|\bPIN\b|character|symbol/i.test(l) && !/验证码|校验码|verification/i.test(l)).join('\n');
  const long = '\\s*(?:位|个?字符|characters|chars|letters)', count = (re) => { const n = Number(re.exec(text)?.[1]); return n >= 6 ? n : null; };
  const [, from, to] = new RegExp(`(\\d{1,2})\\s*(?:位|个字符)?\\s*(?:[-–—~～至到]|to|and)\\s*(\\d{1,2})${long}`, 'i').exec(text) ?? [], range = Number(to) >= 6;
  const only = /(?:只能|只可以?|只允许|仅限?|\bonly\b)[^。.;；\n]*/i.exec(text)?.[0] ?? '', digits = Number(/(?<!(?:至少|最少|不少于|包含|含有?|\d)\s*)(\d{1,2})\s*(?:位(?:纯)?数字|-digit)(?!\s*(?:[、，,和或与及加+＋/]|字母|以上))/i.exec(text)?.[1]);
  const list = /[!@#$%^&*_+=?~](?:[\s、,，或/]*[!@#$%^&*_+=?~])+/.exec(text), signs = [...new Set(list?.[0].replace(/[\s、,，或/]/g, ''))], barred = list && /(?:不能|不可|不得|不允许|不支持|请勿|禁止|\bnot?\b|n[’']t\b|without|except)[^。.;；，,\n]{0,24}$/i.test(text.slice(0, list.index));
  return { least: (range ? Number(from) : count(new RegExp(`(?:至少|最少|不少于|不低于|at least|minimum(?: of)?)\\s*(\\d{1,2})${long}`, 'i'))) ?? 0, most: (range ? Number(to) : count(new RegExp(`(?:最多|不超过|不多于|至多|at most|up to|maximum(?: of)?|no more than)\\s*(\\d{1,2})${long}`, 'i'))) ?? 20,
    digits: digits >= 4 ? digits : 0, signs: signs.length > 1 && !barred ? signs : [],
    bare: barred || (signs.length < 2 && ((/字母|数字|letters|numbers|alphanumeric/i.test(only) && !/符号|特殊|symbol|special/i.test(only)) || /(?:不能|不可以?|不得|不允许|不支持|请勿|\bno\b|without|can(?:no|')t|must not|not allowed)[^。.;；\n]{0,16}(?:符号|特殊字符|symbol|special|「-」)/i.test(text))) };
}
// 20 位，大小写、数字都有，照网页写的要求（wanted）。没写的：头一次用连字符隔成三段，多数网站要的「特殊字符」也算有了；网站没收的，第二次不带「-」、带一个 !，再没收的什么符号都不带。refused 没收过几次
function strong(room, { least, most, digits, bare, signs }, refused) {
  const pick = (abc, n) => Array.from({ length: n }, () => abc[randomInt(abc.length)]).join('');
  if (digits) return pick('0123456789', digits);
  const size = Math.min(room, Math.max(least, Math.min(most, 20))), sign = signs[0] ?? (bare || refused > 1 ? '' : refused ? '!' : '-');
  for (;;) {
    let x = pick('abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789', size);
    if (sign === '-') x = [...x].map((c, n) => (n === 6 || n === 13 ? '-' : c)).join(''); else if (sign) x = x.slice(0, 5) + sign + x.slice(6);
    if (/[a-z]/.test(x) && /[A-Z]/.test(x) && /\d/.test(x)) return x;
  }
}

// ───────────── 登上了没有 ─────────────

// 一轮：一个账号的密码填进一张网页，到又来要密码为止。rounds 网站|账号 → 填过的几轮；last 标签页 → 那儿最后填的几轮（改密码的表上，旧的一轮、新的一轮）；seen 标签页 → 上一眼的每一行
//   { key, tab, doc 哪一张网页, make, account, value（Chrome 填的没有）, from, at 什么时候填的, cells 填了哪几格, many 那时候网页上有几个密码格, sign 那时候的标题和按钮, sent 填完按过东西了,
//     end 后来看到的：in 不要密码了；again 还在要（设新密码的：那张表原样又来了一遍，没收下）；wrong 网页说不对；没有就是看不出, line 网页怎么说的, since 从什么时候起不要密码了,
//     sure 真的不要了，不是走到一半（「请稍等」也看不见密码格）, done 网页说密码改成了, kept 照这个改过钥匙串了 }
const rounds = new Map(), last = new Map(), seen = new Map(), signs = new Map(), MOST = 4;      // MOST：一件事里同一个账号最多往网站上填几回。很多网站错五次就锁
// 网页说密码不对的一句；说「如果」的、说上次的、说新密码的不是
const WRONG = /密码(?:输入|填写)?(?:错误|有误|不正确|不对|不符)|登录失败|(?:incorrect|wrong|invalid) (?:[\w-]+,? (?:or |and |\/ ?)?){0,3}(?:password|passcode|credentials|log-?in)|\b(?:password|passcode|credentials|log-?in)\b[^.。]{0,40}(?:incorrect|\b(?:is|was|are) (?:wrong|invalid|not (?:correct|right|valid))|(?:n[’']t|not) match)|(?:log ?-?in|sign ?-?in) failed/i;
const ASIDE = /如果|若|上次|记录|新密码|两次|\bif\b|\bnew password|last time/i;
// 说密码改成了的一句（一个逗号以前算一句：「密码修改成功，请重新登录」）；说还没改、怎么改、上次什么时候改的不是
const DONE = /密码.{0,6}(?:成功|改好了|换好了|改成了|已经?(?:被)?(?:修改|更改|更新|更换|重置|重设|变更|生效))|(?:修改|更改|更新|重置|重设|设置|变更|保存)(?:新?密码)?成功|成功(?:地)?(?:修改|更改|更新|重置|重设|设置|变更)了?(?:新|登录)?密码|password.{0,20}\b(?:changed|updated|reset|saved)\b|\b(?:changed|updated|reset|saved)\b.{0,20}\bpassword/i;
const UNDONE = /如果|若|上次|最近|以前|之前|后|前|未|没|不|失败|需|要|请|\b(?:if|last|ago|on|not|to|be|can|must|will|when|once|after|before|fail\w*|error|unable)\b|n[’']t/i;
const AGAIN = /再|确认|重复|again|confirm|repeat|re-?(?:type|enter)|verify/i, OLDER = /原|旧|当前|现在|现有|current|\bold\b|existing/i;      // 格子叫什么：再输一遍的，要现在的密码的
const SIGNED = /注册成功|(?:账[号户]|帐[号户])(?:已经?|成功)(?:创建|建好|注册|开通)|\baccount (?:has been |was |is |successfully )*created\b|\bregistration (?:is |was )?(?:complete|successful)|\bregistered successfully|successfully registered/i;      // 说注册好了的：退回登录页，那一格也叫「密码」，页上还有密码格也算
const FINE = /操作成功|已(?:保存|更新|修改|更改|生效)\s*$|改好了|\b(?:changed|updated|saved) successfully|successfully (?:changed|updated|saved)|\b(?:changes|settings) (?:were |have been |are )?(?:saved|updated)\b/i;      // 没说密码两个字的：改密码的表也不见了才算
// 说新密码不合要求的一句
const RULE = /(?:密码|口令|password|passcode|字符|characters?|符号|symbols?).*(?:必须|至少|最少|不能|只能|需|要|应|太|过于|不符|不够|长度|强度|相同|用过|must|should|at least|at most|only|cannot|can[’']t|contain|include|too|weak|short|long|common|same|used)/i;

/** 填完以后按了一下、网页自己走了：可能交上去了 */
export const pressed = (tab) => last.get(tab)?.forEach((r) => { r.sent = true; });
/** 又看了一眼这个标签页，或者它弹了框（cells 是 undefined）：最后填的几轮怎么样了。lines 网页上的字；cells 现在有哪几个密码格：[键, 是不是真的, 叫什么]，只是名字像密码的（设置页的「密码提示」）不算，除非填的就是它；given 我们填过、现在还在页上的几个值：账号那一格又出来了，是退回到了登录的第一页；sign 标题和按钮，数字不看 */
export function saw(tab, lines, cells, given = [], sign = []) {
  const before = seen.get(tab) ?? new Set(), fresh = lines.filter((l) => !before.has(l)), all = last.get(tab) ?? [], form = all.some((x) => x.make), said = (re, not) => fresh.flatMap((l) => l.split(/[，,。；;！!？?]|\.\s/)).some((s) => re.test(s) && !not.test(s));
  const line = fresh.flatMap((l) => l.split(/(?<=[。！!；;?？])|(?<=\.)\s+/)).find((s) => WRONG.test(s) && !ASIDE.test(s))?.trim(), rule = fresh.find((l) => RULE.test(l) && !DONE.test(l))?.trim();
  if (cells !== undefined) { seen.set(tab, new Set(lines)); signs.set(tab, sign); }
  for (const r of all) {
    const here = cells?.filter(([c, real]) => real || r.cells.has(c)).length, left = cells?.filter(([c]) => r.cells.has(c)).length;
    // 设新密码的，填过的几格、标题、按钮都还在，才是那张表又来了一遍：注册完退回登录页，那一格也叫「密码」。登录的，密码格比填的时候多的，是另一张表（登上以后直接到了改密码那一页）
    const asks = r.make ? left === r.cells.size && r.sign.every((x) => sign.includes(x)) : (here > 0 && here <= r.many) || given.includes(r.account);
    if (line && (asks || r.end !== 'in')) Object.assign(r, { end: 'wrong', line });
    else if (form && r.sent && r.end !== 'wrong' && (said(DONE, UNDONE) || said(SIGNED, UNDONE) || (cells !== undefined && !asks && said(FINE, UNDONE)))) Object.assign(r, { end: 'in', done: true });
    else if (cells === undefined || r.end === 'wrong') continue;
    else if (r.make && left && !asks) { r.since = undefined; if (r.sent) r.line ??= rule; }      // 还剩几格，或者标题、按钮换了：看不出收了没有。那一页写着密码要怎样的，记下
    else if (!asks) { r.end = 'in'; r.since ??= Date.now(); r.sure ||= here > r.many || Date.now() - r.since >= 2000; }
    else if (r.end === 'in' && !(r.make && !r.done && rule)) r.since = undefined;
    else if (r.sent && (r.make || !form)) Object.assign(r, { end: 'again', line: r.make ? rule : r.line });      // 改密码的表又出来一遍，没说密码不对的，是新密码不合要求，或者别的格子没填对
  }
}
const down = (r) => r?.end === 'again' || (r?.end === undefined && Boolean(r?.line));      // 设的新密码像是没收下
/** 登上了的、改成了的，换成正式的。改密码的表不见了、没说改成了的不算（也许还要一步短信验证）：本来就没有正式的（注册）才算 */
export async function settle(tab) {
  const all = last.get(tab) ?? [], form = all.some((x) => x.make);
  for (const r of all.filter((x) => x.end === 'in' && x.value !== undefined && !x.kept)) {
    if (!r.make && !form && r.sure) await proved(r.key, r.value);
    else if (r.make && (r.done || (r.sure && await stored(r.key) === null))) await took(r.key, r.value, all.find((x) => !x.make && x.key === r.key)?.value);
    else continue;
    r.kept = true;
  }
}

// ───────────── 填 ─────────────

const looking = (el) => { const e = el.control ?? el; return { origin: location.origin, host: location.protocol === 'https:' ? null : location.hostname, auto: e.matches(':autofill'), locked: e.readOnly, empty: !e.value, most: e.maxLength > 0 ? e.maxLength : 64, doc: window.__errandDoc ??= Math.random() }; };      // doc：哪一张网页，和 browser.mjs 的 describe 用同一个。el 是 label 的，说的是它的那一格
// 没加密也照填的地址：本机的，家里局域网的（路由器、NAS、打印机多半只有 http）。整个对得上才算，192.168.1.1.example.com 不是
export const nearby = (host) => /^(localhost|127\.0\.0\.1|\[::1\]|.+\.(localhost|local)|[^.:]+|(10\.\d+|172\.(1[6-9]|2\d|3[01])|192\.168|169\.254)\.\d+\.\d+)$/i.test(host);
const told = new Set();                                             // 提醒过一次「不是加密的」的网站
const size = (el) => (el.isConnected ? (el.control ?? el).value.length : null);
const whose = (el) => [...((el.control ?? el).form ?? document).querySelectorAll('input')].find((x) => x.type !== 'password' && x.matches(':autofill'))?.value ?? '';      // Chrome 在账号那一格填的是谁
const owner = new Map(), alike = (a, b) => !a || !b || a.toLowerCase().includes(b.toLowerCase()) || b.toLowerCase().includes(a.toLowerCase());      // owner：哪一张网页上，Chrome 填的是谁的密码

/** g 关卡放行的那一行，h 那一格；tab 哪个标签页，cell 这一格的键，label 它叫什么，title 这一页的标题，cells 这一页上每个密码格 [键, 是不是真的, 叫什么]；step 等一样东西，touch 在网页上动一下，signal 他按了停，ready 正要填的时候再看一眼（价钱变了就停）。返回 { origin, account, from, said } */
export async function password(g, h, { tab, cell, label, title, cells: found }, { step, touch, signal, ready }) {
  const cells = found.filter(([c, real]) => real || c === cell).map(([c]) => c);
  const { account, make = false } = g.input, at = await step(h.evaluate(looking)), { origin } = at;
  if (origin === 'null') throw new Error('没做：这一格所在的那一块没有自己的网址，认不出是哪个网站的，密码不填在这里。告诉用户。');
  const plain = at.host !== null && !nearby(at.host);
  if (plain && !told.has(origin)) { told.add(origin); throw new Error(`没做：${origin} 不是加密的网页（http），密码在路上别人看得见。这一步确实要登录的，再来一次就填；做完告诉用户「这个网站不是加密的」。`); }
  if (/[\0-\x1f\x7f]/.test(account)) throw new Error('没做：账号里有换行这样的字。');
  const key = `${origin}|${account}`, all = rounds.get(key) ?? [], open = (last.get(tab) ?? []).filter((x) => !x.sent && x.doc === at.doc), who = account || '（没写账号）';
  // 这张网页还没交，再填一格（再输一遍的）、填好的还在又来一次的，是同一轮；填好的自己没了的算新的一轮：填够位数就自己交上去的也是这样
  const same = open.find((x) => x.key === key && x.make === make && !(x.cells.has(cell) && at.empty));
  const round = same ?? { key, tab, doc: at.doc, make, account, cells: new Set(), many: Math.max(cells.length, 1), sign: signs.get(tab) ?? [], sent: false };
  const start = (more) => { Object.assign(round, more).cells.add(cell); if (!same) { rounds.set(key, [...(rounds.get(key) ?? []), round]); last.set(tab, [...open, round]); } };
  const undo = () => { if (!same) { rounds.set(key, rounds.get(key).filter((x) => x !== round)); last.set(tab, open); } };
  const done = (from, how = from) => ({ origin, account, from, ...(plain && { plain }), said: FROM[how] + (plain ? '。这个网站不是加密的，做完告诉用户' : '') });
  // 先记下这一轮再填：填够位数网页自己交上去的，也算填过一回。Playwright 的报错里抄着填的值，一个字都不往外带，只认是哪一种
  const put = async (from, value, how) => {
    await ready();
    if (at.locked) await touch(() => h.click({ timeout: 5000 }));      // 点了才让打字的
    start({ from, value, at: Date.now() });
    if (from === 'typed') spent.add(value);
    let why = '', n = null;
    try { await touch(() => h.fill('', { timeout: 5000 }).then(() => h.fill(value, { timeout: 5000 }))); } catch (e) { if (e.stop) throw e; why = /not editable/.test(e.message) ? '这一格不让打字' : /not enabled/.test(e.message) ? '这一格是灰的' : /not visible/.test(e.message) ? '网页上看不见这一格' : /destroyed|navigat/.test(e.message) ? '' : '这一格已经不在网页上了，或者填不动'; }
    try { n = await step(h.evaluate(size)); } catch (e) { if (e.stop) throw e; }
    if (n === value.length) return done(from, how);
    if (n || why) { undo(); spent.delete(value); throw new Error(`没做：密码没填进去：${n ? `格子里的长度和密码不一样${at.most < 20 ? `（这一格最多收 ${at.most} 位）` : ''}` : why}。${from === 'asked' && !make ? '用户输的已经存好了，再来一次不会再问他。' : ''}`); }
    round.sent = true;
    throw new Error(`不知道：密码填了，${n === null ? '网页自己走了' : '格子马上又空了'}：可能自己交上去了，也可能没收。先 look 看登上没有。`);
  };

  // 他在对话里说的，只给他点过名的网站：网页骗它去别处登录，不能把他说的密码交出去
  const says = (which) => (g.named ? typed(which, `${origin} ${title} ${label}`) : { value: null, t: 0, many: false });
  // 弹框问他。网页这时候弹了框、断了：输密码的框一起收掉，不让他输给没人接的
  const box = async (say) => { const shut = new AbortController(); try { return await step(ask(say, AbortSignal.any([signal, shut.signal]))); } finally { shut.abort(); } };
  if (make) {      // 一件事里一个账号只设一个：分两页要再输一遍的，用的还是它。改成了又要改的、网站没收的才换。他说了用哪个的用他说的，没说的程序生成
    // refused：网站没收上一个。网页说了要求的算；没说的，是程序生成的、那张表真的重来了一遍才算（他定的，多半是别的格子没填对；还在格子里的，是还没交）
    const kept = await step(stored(key)), before = all.findLast((x) => x.make), twice = before && AGAIN.test(label) && !before.cells.has(cell), refused = !twice && down(before) && (before.line || (before.from === 'new' && (before.doc !== at.doc || (before.cells.has(cell) && at.empty))));
    // 这一页还问现在的密码的，是在改密码：他没说是哪个的，是现在用的那个，不当新的。注册的，他说的就是要用的
    const asks = found.some(([c, , name]) => c !== cell && (OLDER.test(name) || all.some((x) => !x.make && x.doc === at.doc && x.cells.has(c))));
    const own = says('new'), said = own.value === null && !own.many && !asks ? says('') : own, his = said.value === kept || all.some((x) => !x.make && x.value === said.value) ? null : said.value;      // 刚当旧的填过的，不是新的
    if (before && !refused && before.value.length <= at.most && (before.end !== 'in' || twice) && (his === null || his === before.value)) return put(before.from, before.value);
    let value = his, from = 'typed', how;
    if (value === null && said.many) { value = await box(`设新密码 ${origin}\n账号：${who.slice(0, 100)}\n\n你在对话里说了不止一个密码，分不清要用哪个。新密码用哪个？`); from = 'asked'; }
    if (value === null) {
      const rule = wanted([...(seen.get(tab) ?? [])]);
      if (at.most < 8 && !(rule.digits && rule.digits <= at.most)) throw new Error(`没做：这一格最多收 ${at.most} 位，放不下程序生成的强密码。请用户定一个，他在对话里说了再来。`);
      value = strong(at.most, rule, all.filter((x) => x.make && x.end === 'again').length); from = 'new'; how = refused ? 'other' : 'new';
    }
    learn(value);
    const back = await pend(key, value);                            // 先存好再填：填完网页自己交了、程序断了，也找得回来。正式的那条不动：没改成的话，网站上还是它
    try { return await put(from, value, how); } catch (e) {
      if (String(e.message).startsWith('没做：')) await back();
      throw e;
    }
  }

  // form：正在改密码的那张表，它问旧密码的那一格要的是旧的（交过了表还在的，是没改成；同一页上别处要的是新的）。设过新密码的那一格又拿来登录：那次不该设，还没交的扔掉
  let form = all.findLast((x) => x.make && cells.some((c) => x.cells.has(c)));
  if (form?.cells.has(cell)) { if (!form.sent && form.doc === at.doc && await stored(key + NEW) === form.value) await remove(key + NEW); rounds.set(key, all.filter((x) => x !== form)); form = null; }
  if (form?.sent && !all.some((x) => !x.make && x.cells.has(cell)) && !OLDER.test(label)) form = null;
  const older = Boolean(form) || (cells.length > 1 && OLDER.test(label));      // 改密码的表上，要现在的密码的那一格
  const his = (older ? [says('old'), says('')] : cells.length > 1 ? [] : [says(''), says('old')]).find((x) => x.value !== null) ?? { value: null };      // 有几个密码格、又没写要哪个的，分不清，不拿他说的去试
  const tried = all.filter((x) => !x.make && x !== same), lost = [];      // lost：连着没登上的几轮，近的在前；看不出的不算
  for (const x of tried.toReversed()) { if (x.end === 'in') break; if (x.end === 'wrong' || (x.end && x.tab === tab)) lost.push(x); }
  const why = lost[0]?.line ? `网页上写着「${hide(lost[0].line).slice(0, 100)}」` : '网页还在要密码', bad = (v) => lost.some((x) => x.value === v), refused = (v) => down(all.findLast((x) => x.make && x.value === v));
  for (const x of lost) if (/asked|typed/.test(x.from) && await stored(key + NEW) === x.value) await remove(key + NEW);      // 他输错的不留
  if (tried.length >= MOST) throw new Error(`没做：这件事里已经往 ${origin} 填过 ${tried.length} 回 ${who} 的密码，现在又来要：${lost.length ? `上一回没登上（${why}）` : '分不清是登录过期了还是密码不对'}。不再填，免得账号被锁。告诉用户，请他自己在浏览器里登录，登好了接着办。`);
  const now = all.findLast((x) => x.end === 'in' && (x.make || !all.some((y) => y.make && y.doc === x.doc)));      // 最后登上过的，或者网站刚收下的。改密码的表上，旧的那一格填的不算
  // 他说的和存着的，哪个晚用哪个：他说完以后程序又替他改过的，是改成的那个
  const late = his.value !== null && !bad(his.value) && his.t > Math.max(now?.at ?? 0, await step(when(key)));
  let value = late ? his.value : null, from = 'typed';
  if (value === null && at.auto && !lost.some((x) => x.from === 'chrome') && alike(owner.get(at.doc), account)) {      // 人点一下网页，Chrome 才把值放给它；只看长度，不读值
    await ready();
    await touch(() => h.click({ timeout: 5000 }));
    if (await step(h.evaluate(size))) {
      const he = await step(h.evaluate(whose));
      if (he) owner.set(at.doc, he);
      if (!alike(he, account)) throw new Error(`没做：Chrome 在账号那一格填的是「${hide(he)}」，不是「${account}」，密码也是那个账号的。账号写错了的，改了再来；要换账号的，先用 fill 把账号改成对的，再来。`);
      start({ from: 'chrome', at: Date.now() });
      return done('chrome');
    }
  }
  const kept = await step(stored(key)), moved = all.findLast((x) => x.make && x.sent && x.end === undefined && !x.line);      // moved：交上去了，看不出收了没有的
  // 存着的，一个不对换下一个：这一轮填的、now、moved、正式的、还没证实的、换下来的。正在设的不是
  const pool = value !== null ? [] : [same, now, moved].map((x) => x?.value ?? null).concat(kept, await step(Promise.all([NEW, OLD, SURE].map((k) => stored(key + k))))).filter((v) => v !== null && !bad(v) && !(older && v === form?.value));
  if (value === null) { value = pool.find((v) => !refused(v)) ?? null; from = 'keychain'; }
  if (value === null) { value = [his, ...(older ? [] : [says('new')])].map((x) => x.value).find((v) => v !== null && !bad(v)) ?? null; from = 'typed'; }      // 他早先说的，要改成的
  if (value === null && !older) { value = pool[0] ?? null; from = 'keychain'; }      // 看着像网站没收的，弹框以前也试一次：程序生成的，问他他答不出
  if (value === null) {
    if (lost.length > 1 && lost.some((x) => x.from === 'asked')) throw new Error(`没做：${who} 在 ${origin} 的密码连着填了${['', '', '两', '三', '四'][lost.length]}回，都没登上（${why}），不再试，免得账号被锁。告诉用户；他在对话里说了对的，再来。`);
    const all_ = lost.filter((x) => x.from === 'keychain').length > 1 ? '钥匙串里存着的几个都试过了，都不对。' : '';
    value = await box(`${!lost.length ? '' : lost[0].line ? `刚才填的密码没登上，${why}。${all_}再输一次。\n\n` : `刚才填过一次密码，${why}，多半不对。${all_}再输一次。\n\n`}登录 ${origin}\n账号：${who.slice(0, 100)}\n\n只存进这台 Mac 的钥匙串，下次程序自己填。`);
    from = 'asked';
  }
  if (older) { if (from === 'asked') await store(key + OLD, value); return put(from, value, from === 'typed' ? 'said' : from); }      // 旧密码那一格的：「新」留给正在设的。他说的，改成了再存（took）
  if (from !== 'keychain' && value !== kept) await pend(key, value);
  return put(from, value);
}
