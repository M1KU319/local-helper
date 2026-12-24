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
// 他在对话里打的（gate.py 写的 secrets.json）
const chat = () => (fs.existsSync(`${RUN}/secrets.json`) ? JSON.parse(fs.readFileSync(`${RUN}/secrets.json`, 'utf8')) : []);

// ───────────── 从哪儿来 ─────────────

const spent = new Set();                                            // 他在对话里打的、已经用过的：不再拿去填别的网站
// 他在对话里打的，最后说的那一次。一句里有两个的，分不清哪个是这个网站的：弹框问
function typed() {
  const left = chat().filter((x) => !spent.has(x.value)), last = left.filter((x) => x.t_ms === Math.max(...left.map((y) => y.t_ms)));
  if (last.length !== 1) return null;
  learn(last[0].value);
  return last[0].value;
}

const BOX = `on run argv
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

// ───────────── 填 ─────────────

// 网站|账号 → 填过的几轮。同一页上换了一格再来的（再输一遍的确认格）是同一轮；别的都是又试一次
const rounds = new Map();
const looking = (e) => ({ origin: location.origin, safe: location.protocol === 'https:' || /^(localhost|127\.0\.0\.1|\[::1\]|.+\.localhost)$/.test(location.hostname), auto: e.matches(':autofill'), most: e.maxLength > 0 ? e.maxLength : 20, doc: window.__errandDoc ??= Math.random() });      // doc：哪一张网页，和 browser.mjs 的 describe 用同一个
const size = (e) => e.value.length;

/** g 关卡放行的那一行，h 那一格，cell 它的键；now：step 等一样东西，touch 在网页上动一下，signal 他按了停。返回 { origin, account, from, said } */
export async function password(g, h, cell, { step, touch, signal }) {
  const { account, make = false } = g.input, at = await step(h.evaluate(looking));
  if (!at.safe || at.origin === 'null') throw new Error(`没做：${at.origin} 不是加密的网页（https），密码不填在这里。告诉用户。`);
  if (/[\0-\x1f\x7f]/.test(account)) throw new Error('没做：账号里有换行这样的字。');
  const key = `${at.origin}|${account}`, past = rounds.get(key) ?? [], twin = past.findLast((x) => x.value && x.doc === at.doc && x.make === make), done = (from) => ({ origin: at.origin, account, from, said: FROM[from] });
  const put = async (value) => {
    try { await touch(() => h.fill('', { timeout: 5000 }).then(() => h.fill(value, { timeout: 5000 }))); } catch (e) { if (e.stop) throw e; }      // Playwright 的报错里抄着填的值，一个字都不往外带；填没填上看下面的长度
    return await step(h.evaluate(size)) === value.length;
  };
  const failed = `没做：密码没填进去：格子里的长度和密码不一样${at.most < 20 ? `（这一格最多收 ${at.most} 位）` : ''}。`;

  if (twin && !twin.cells.has(cell)) {      // 再输一遍的那一格
    if (!(await put(twin.value))) throw new Error(failed);
    twin.cells.add(cell);
    return done(twin.from);
  }
  const round = { doc: at.doc, make, cells: new Set([cell]) }, start = (more) => { rounds.set(key, [...past, { ...round, ...more }]); return done(more.from); };
  if (make) {
    const had = await stored(key), value = strong(at.most);
    learn(value);
    if (had) await store(`${key}|旧`, had);                         // 改密码没改成的话，网站上还是旧的那个
    await store(key, value);                                        // 先存好再填：填完网页自己交了、程序断了，也找得回来
    if (!(await put(value))) { await (had ? store(key, had) : security(['delete-generic-password', '-s', SERVICE, '-a', key])); throw new Error(failed); }
    return start({ value, from: 'new', had });
  }
  const tries = past.filter((x) => !x.make).length, newer = past.findLast((x) => x.make && x.doc === at.doc && x.had);
  if (tries > 1) throw new Error(`没做：${account} 在 ${at.origin} 的密码这次已经填过两回，都没登上，不再试，免得账号被锁。告诉用户。`);
  if (!tries && at.auto) {                                          // 人点一下网页，Chrome 才把值放给它；只看长度，不读值
    await touch(() => h.click({ timeout: 5000 }));
    if (await step(h.evaluate(size))) return start({ from: 'chrome' });
  }
  let value = tries ? null : newer?.had ?? await step(stored(key)), from = 'keychain';
  if (value === null && g.named) { value = typed(); from = 'typed'; }      // 只给他点过名的网站：网页骗它去别处登录，不能把他说的密码交出去
  if (value === null) {
    value = await step(ask(`${tries ? '刚才填的密码没登上，再输一次。\n\n' : ''}登录 ${at.origin}\n账号：${account.slice(0, 100)}\n\n只存进这台 Mac 的钥匙串，下次程序自己填。`, signal));
    from = 'asked';
  }
  if (from !== 'keychain') await store(key, value);
  if (from === 'typed') spent.add(value);
  if (!(await put(value))) throw new Error(failed);
  return start({ value, from });
}
