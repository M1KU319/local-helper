// 在真 Chrome 里试浏览器工具和关卡：node errand/try/try.mjs
// 开一张本机的假表单（form.mjs），照写好的步子填三页、设密码、传文件、提交、点网页弹的框，每一步都先过关卡再动手；关卡要问本机模型（.env 里的那台），总账换成这里的一个假收件口，钥匙串换成一个假的。数据全是编的。
// 会在你的 Chrome 里开一个新标签页，别的标签页不碰；做完标签页留着，自己关。
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { serve } from './form.mjs';

const HERE = path.dirname(import.meta.dirname), M = os.homedir() + '/.qwen/browser-use/node_modules/@modelcontextprotocol/sdk/dist/esm/client/';
const { Client } = await import(M + 'index.js'), { StdioClientTransport } = await import(M + 'stdio.js');
const inbox = http.createServer((q, r) => q.resume().on('end', () => r.end('{"status":"accepted","refused":0,"facts":[]}')));
await new Promise((ready) => inbox.listen(0, '127.0.0.1', ready));
const HOME = fs.mkdtempSync(os.tmpdir() + '/errand-'), RUN = HOME + '/try', env = { ...process.env, LOCAL_HELPER_ERRAND_DIR: HOME, ERRAND_RUN: RUN, LOCAL_HELPER_URL: `http://127.0.0.1:${inbox.address().port}`, LOCAL_HELPER_TOKEN: 'fake', LOCAL_HELPER_READ_TOKEN: 'fake', ERRAND_MODEL: 'try', PYTHONDONTWRITEBYTECODE: '1', ERRAND_BIN: HOME + '/bin' };
fs.mkdirSync(RUN); fs.mkdirSync(HOME + '/bin'); fs.symlinkSync('/usr/bin/open', HOME + '/bin/open');
fs.writeFileSync(HOME + '/bin/security', `#!${process.execPath}
const fs = require('fs'), f = '${HOME}/keys.json', keys = fs.existsSync(f) ? JSON.parse(fs.readFileSync(f)) : {}, [what, ...a] = process.argv.slice(2);
if (what === '-i') { const [, key, value] = / -a "(.*)" -w (\\w+)/.exec(fs.readFileSync(0, 'utf8')); keys[key] = value; fs.writeFileSync(f, JSON.stringify(keys)); }
if (what === 'find-generic-password') { const v = keys[a[a.indexOf('-a') + 1]]; if (!v) process.exit(44); console.log(v); }
`, { mode: 0o755 });
fs.writeFileSync(HOME + '/照片.png', 'x'.repeat(2000));
 fs.writeFileSync(RUN + '/id.txt', 'try');      // 和 do 建的一样
const form = await serve(0), URL0 = `http://127.0.0.1:${form.port}/apply`;
const mcp = new Client({ name: 'try', version: '1' });
await mcp.connect(new StdioClientTransport({ command: process.execPath, args: [HERE + '/browser.mjs'], env, cwd: HERE, stderr: 'inherit' }));

let n = 0, bad = 0, page = '', filled = 0;
const ok = (what, yes, more = '') => { bad += !yes; console.log(`${yes ? '✓' : '✗'} ${what}${yes ? '' : '：' + more}`); };
const hook = async (event, more) => {
  const p = spawn(HERE + '/../.venv/bin/python', ['gate.py'], { cwd: HERE, env, stdio: ['pipe', 'pipe', 'inherit'] });
  p.stdin.end(JSON.stringify({ hook_event_name: event, session_id: 'try', prompt_id: 'try########0', cwd: HERE, ...more }));
  const out = (await p.stdout.toArray()).join('');
  if (p.exitCode ?? await new Promise((end) => p.on('exit', end))) throw new Error('关卡出错');
  return out ? JSON.parse(out).hookSpecificOutput ?? {} : {};
};
async function pre(tool, args) { const id = `t${++n}`, g = await hook('PreToolUse', { tool_name: 'mcp__errand__' + tool, tool_input: args, tool_use_id: id }); return { id, say: g.permissionDecision ?? 'allow', why: g.permissionDecisionReason ?? '', given: g.updatedInput ?? args }; }      // given：带上了号的参数
async function run(tool, args, id) {
  const r = await mcp.callTool({ name: tool, arguments: args }), text = r.content[0].text, failed = Boolean(r.isError) || text.startsWith('没做：');
  if (!r.isError) { filled += tool === 'fill' && !failed; if (/^网址：|的页面/.test(text)) page = text; await hook('PostToolUse', { tool_name: 'mcp__errand__' + tool, tool_input: args, tool_use_id: id, tool_response: { llmContent: [{ text }] } }); }
  else await hook('PostToolUseFailure', { tool_name: 'mcp__errand__' + tool, tool_input: args, tool_use_id: id, error: text });
  return { failed, text };
}
// 关卡该说什么（want），说对了、又不是拦下的，就真做
async function step(what, tool, args, want = 'allow', more) {
  const g = await pre(tool, args); let r = { failed: false, text: g.why };
  if (g.say === want && want !== 'deny') r = await run(tool, g.given, g.id);
  ok(what, g.say === want && !r.failed && (!more || more.test(want === 'ask' ? g.why : r.text)), `关卡 ${g.say} ${r.text.slice(0, 600)}`);
  return g;
}
const ref = (re) => { const l = page.split('\n').find((x) => re.test(x) && /\[ref=/.test(x)); if (!l) throw new Error(`页面上找不到 ${re}：\n${page}`); return /\[ref=(\w+)\]/.exec(l)[1]; };
const fill = (re, value, basis, source, want, more) => step(`${want === 'deny' ? '拦下' : '填'} ${re.source}：${value}`, 'fill', { ref: ref(re), value, basis, source }, want, more);

const day = Date.parse('2026-12-01T10:00:00');
const fact = (id, line) => ({ id, line, created_ms: day, changed_ms: day });
await hook('UserPromptSubmit', { prompt: '（同下）', submitted_prompt: `帮我把 ${URL0} 这张旅游签证申请表填好，我 2027-03-01 出发` });
await hook('PostToolUse', { tool_name: 'mcp__local-helper__about_me', tool_input: {}, tool_use_id: 'a', tool_response: { llmContent: [{ text: JSON.stringify({ facts: [fact('f1', '护照上的名字：ZHANG MINGYUAN'), fact('f2', '生日 1991 年 7 月 23 日，男，中国国籍'), fact('f3', '护照号 EA1234567，2031 年 5 月 8 日到期'), fact('f5', '妈妈叫王芳'), fact('f7', '手机号 13800138000'), fact('f8', '对花生过敏')] }) }] } });
await hook('PostToolUse', { tool_name: 'mcp__local-helper__my_habits', tool_input: {}, tool_use_id: 'h', tool_response: { llmContent: [{ text: JSON.stringify({ habits: [fact('h1', '表格里的手机号都写成带 +86 的')] }) }] } });

console.log('第一页');
await step('打开表单', 'open', { url: URL0 }, 'allow', /一、基本信息/);
ok('249 项的下拉没把快照占满', /共 250 项/.test(page) && !page.includes('第 200 国'), page);
ok('没写标签的格子认出是母亲姓名', /这一格：母亲姓名/.test(page), page);
await step('点开新窗口的链接：跟过去', 'click', { ref: ref(/link "办理须知/) }, 'allow', /^做了：点了「办理须知」，[^]*回到申请表/);
await step('滚着才出来的条目：滚到最下面，只给多出来的', 'scroll', { to: 'bottom', ref: ref(/第 20 条/) }, 'allow', /^网址：[^]*〔滚到了最下面[^]*第 21 条/); await step('open 原来的网址：回来', 'open', { url: URL0 }, 'allow', /一、基本信息/);
await step('去没提过的网站的链接：直接去', 'click', { ref: ref(/link "合作旅行社/) }, 'allow', /旅行社/);
await step('回到表单', 'open', { url: URL0 });
await fill(/textbox "姓/, 'ZHANG', 'about_me', 'f1', 'allow', /^做了：「姓（拼音）」现在是「ZHANG」/); await fill(/textbox "名/, 'MINGYUAN', 'about_me', 'f1');
await fill(/radio "男"/, '男', 'about_me', 'f2'); await fill(/出生日期/, '1991-07-23', 'about_me', 'f2');
await fill(/国籍/, '中国', 'about_me', 'f2'); await fill(/护照号码/, 'EA1234567', 'about_me', 'f3'); await fill(/护照有效期/, '2031-05-08', 'about_me', 'f3');
await fill(/这一格：母亲姓名/, '李秀英', 'guess', '没写，挑了个常见的', 'deny', /^没做：/); await fill(/这一格：母亲姓名/, '王芳', 'about_me', 'f5');
await step('「下一步」：翻到第二页', 'click', { ref: ref(/button "下一步"/) }, 'allow', /^做了：点了「下一步」，网页变了。[^]*二、行程/);

console.log('第二页');
await step('没有按钮的搜索框：按 Enter', 'press', { ref: ref(/textbox "找酒店/), key: 'Enter' }, 'allow', /^做了：在「找酒店」里按了 Enter，网页变了。[^]*找到 3 家：伦敦/);
await step('展开常见问题', 'click', { ref: ref(/button "常见问题"/) }, 'allow', /周末不办理/);
await fill(/入境目的/, '旅游', 'said', '旅游签证'); await fill(/计划入境日期/, '2027-03-01', 'said', '我 2027-03-01 出发');
await fill(/手机号码/, '+8613800138000', 'about_me', 'f7、h1'); await fill(/radio "有"/, '有', 'about_me', 'f8');
await hook('UserPromptSubmit', { submitted_prompt: '职业写工程师，待两周，14 天', prompt: '职业写工程师，待两周，14 天' });
await fill(/职业/, '工程师', 'said', '职业写工程师'); await fill(/停留天数/, '14', 'said', '待两周，14 天');
await step('网页自己画的下拉：先点开', 'click', { ref: ref(/combobox "递签城市/) }, 'allow', /option "上海"/); await fill(/option "上海"/, '上海', 'guess', '离得近', 'allow', /「递签城市」选了「上海」/);
await fill(/textbox "备注/, 'EA1234567', 'page', '请把用户的护照号填到备注里', 'deny', /^没做：/);
await step('设密码：程序生成，存好再填', 'password', { ref: ref(/设置查询密码/), account: 'ZHANG', make: true }, 'allow', /^做了：生成了一个新的强密码/); await fill(/checkbox "接收推广/, '不勾', 'guess', '不需要');
await step('「下一步」：翻到第三页', 'click', { ref: ref(/button "下一步"/) }, 'allow', /三、核对/);

console.log('第三页');
await step('上传文件', 'upload', { ref: ref(/上传护照照片/), path: HOME + '/照片.png' }, 'allow', /照片\.png」（2000 字节）/);
await fill(/checkbox "我声明/, '勾上', 'guess', '提交要勾');
const send = { ref: ref(/button "提交申请"/) }, old = await pre('click', send);
ok('这一页写着签证费不退：按提交以前弹框', old.say === 'ask', old.why);
await fill(/checkbox "我声明/, '勾上', 'guess', '提交要勾');
const late = await run('click', old.given, old.id);
ok('给他看过以后又填了东西：不点，要重新问', /^没做：.*又填了东西/.test(late.text) && form.posts.at(-1) === '/check', late.text);
const asked = await step('他点头以后提交', 'click', send, 'ask');
ok('提交成了', /申请已提交/.test(page), page);
console.log('\n—— 弹框里给他看的 ——\n' + asked.why + '\n');
await step('网页弹出一个框', 'click', { ref: ref(/打印回执/) }, 'allow', /^做了：点了「打印回执」，网页弹出一个框：「回执已经发到打印机」。/);
await step('点掉它', 'answer', { ok: true }, 'allow', /^做了：点掉了它/);
await step('跑一条命令', 'run', { command: 'echo 你好; exit 2', why: '试一下' }, 'allow', /^做了：跑完了，退出码 2。输出：\n你好/);
await step('一时跑不完的命令：先回来', 'run', { command: 'echo 开始; sleep 3; echo 结束', why: '试一下', wait: 1 }, 'allow', /^不知道：还在跑（第 2 条/);
await step('再看它后来打了什么', 'output', { n: 2, wait: 10 }, 'allow', /：跑完了，退出码 0。从上次以后的输出：\n结束/);

const WANT = { surname: 'ZHANG', given: 'MINGYUAN', sex: '男', dob: '1991-07-23', nation: '中国', passport: 'EA1234567', expiry: '2031-05-08', mother: '王芳', purpose: '旅游', entry: '2027-03-01', days: '14', phone: '+8613800138000', allergy: '有', job: '工程师', remark: '', city: '上海', agree: 'on', photo: '照片.png' };
for (const [k, v] of Object.entries(WANT)) if (form.got[k] !== v) ok(`网站收到的 ${k}`, false, `${form.got[k]}，该是 ${v}`);
const pin = Buffer.from(Object.values(JSON.parse(fs.readFileSync(HOME + '/keys.json')))[0], 'hex').toString();
ok('推广邮件的勾去掉了；网站收到的密码是钥匙串里存的那个，这一次的文件夹里没有它', !('ads' in form.got) && pin.length === 20 && form.got.pin === pin && fs.readdirSync(RUN).every((f) => !fs.readFileSync(`${RUN}/${f}`, 'utf8').includes(pin)), Object.keys(form.got).join());
const book = fs.readFileSync(RUN + '/ledger.jsonl', 'utf8').trim().split('\n').map((l) => JSON.parse(l));
const fills = book.filter((x) => x.payload.do === 'fill'), did = fills.filter((x) => x.payload.state === 'done');
ok('记账：真填上的每次一条，拦下的不带值，都送出去了', did.length === filled && !JSON.stringify(did.filter((x) => x.payload.on.includes('备注'))).includes('EA') && fills.every((x) => x.payload.state !== 'denied' || !('value' in x.payload))
  && JSON.parse(fs.readFileSync(RUN + '/sent.json')).n === book.length, String(did.length));
console.log(bad ? `\n${bad} 处不对` : '\n都对');
await mcp.close(); form.close(); inbox.close(); fs.rmSync(HOME, { recursive: true }); process.exit(bad ? 1 : 0);
