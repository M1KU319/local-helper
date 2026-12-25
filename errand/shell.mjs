// run：在这台 Mac 上跑一条命令；output：看一条命令从上次以后又打了什么。browser.mjs 用。
//   · /bin/zsh -c，在他的主目录里跑，报错和输出混在一起；没有终端、标准输入是空的，问不了话。要管理员权限的写 sudo -A：弹框请他输开机密码，那个密码不存。
//   · 输出一边来一边抹掉存着的密码，写进这一次文件夹里的 run-N.log。等了 wait 秒还没完的不杀，接着写，模型后来用 output 看；跑完了在最后添一行。
//     一次最多等 20 秒（WAIT）：Qwen Code 要等这一条消息里的工具都做完，才把他新打的「停下来」交给钩子；占着几分钟，他喊停就几分钟没人听。
//   · runs.jsonl：起来的时候一行 { n, id 这一次调用的编号, pid, command, t_ms }；跑完再一行 { n, code, codes, t_ms }，codes 是最后那条管道每一段的退出码，都是 0 的不写；
//     给关掉的是 { n, killed: true, t_ms }。有头没尾的，就是还在跑的。
//   · 命令从钥匙串里打出来的密码（家里的 Wi-Fi，他叫看的）照样给它看，另记一份在 printed.jsonl（{ id, value }）：gate.py 的 masks 照它抹，不进总账。见 tells。
//   · 他按了停：正等着的那一条整组关掉。前面转到后台的不归这里管：他说「停」，关卡照 runs.jsonl 里的 pid 整组关。退出 ./do、关掉终端的窗口，还在跑的全关掉，工具进程断过一次的，断以前起的也关。自己把输出改去别处、另外起的（nohup … >/dev/null 2>&1 &）不管。
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import { BIN, held, hide, known } from './secret.mjs';

const RUN = process.env.ERRAND_RUN, HALF = 10000, WAIT = 20, runs = new Map();      // HALF：回给模型的输出，头尾各多少字。runs 编号 → { p, command, given 给它看到日志的第几个字, end 退出码, codes, killed, ended }，这个进程起的
let n = Math.max(0, ...fs.readdirSync(RUN).map((f) => Number(/^run-(\d+)\.log$/.exec(f)?.[1] ?? 0)));      // 进程断了重起的，接着往后数
/** 添一行，一次写完；上次写到一半断了、剩下的半行先截掉（gate.py 的 add） */
export function jot(name, x) {
  const f = `${RUN}/${name}`, had = fs.existsSync(f) ? fs.readFileSync(f) : Buffer.alloc(0), end = had.lastIndexOf(10) + 1;
  if (end < had.length) fs.truncateSync(f, end);
  fs.appendFileSync(f, JSON.stringify(x) + '\n');
}
/** 每一行；最后没有换行的一截是写到一半断了的，不算 */
export const rows = (name) => (fs.existsSync(`${RUN}/${name}`) ? fs.readFileSync(`${RUN}/${name}`, 'utf8').split('\n').slice(0, -1).filter(Boolean).map((l) => JSON.parse(l)) : []);
// 命令打的字、起来和完了的那两行：文件夹已经没了的（他把这件事彻底删除了，或者退出的时候钩子先删了）不写，命令照管
const there = (write) => { try { write(); } catch (e) { if (e.code !== 'ENOENT') throw e; } };
const append = (f, s) => there(() => fs.appendFileSync(f, s)), row = (x) => there(() => jot('runs.jsonl', { ...x, t_ms: Date.now() }));
const orphans = rows('runs.jsonl').filter((x, _, all) => x.pid && !all.some((y) => y.n === x.n && !y.pid));      // 有头没尾的：工具进程断以前起的，说不准还在跑

// 命令用他平时的环境：do 为了不经过代理改掉的几个（代理、NO_PROXY）和建文件的权限（umask），原来的值它另存在 ERRAND_HIS_* 里，这里放回去；./do 自己的几个变量不给
const HIS = 'ERRAND_HIS_', OURS = /^(ERRAND_.*|no_proxy|CLI_TITLE|QWEN_RUNTIME_DIR|QWEN_CODE_(LEGACY_MCP_BLOCKING|MCP_TOOL_IDLE_TIMEOUT_MS|SYSTEM_SETTINGS_PATH)|LOCAL_HELPER_AGY)$/i;
const { UMASK = '022', ...his } = Object.fromEntries(Object.entries(process.env).filter(([k]) => k.startsWith(HIS)).map(([k, v]) => [k.slice(HIS.length), v]));
const env = { ...Object.fromEntries(Object.entries(process.env).filter(([k]) => !OURS.test(k))), ...his };

// sudo -A 叫的小脚本：框里写着是哪一条命令要的；10 分钟没人理当取消，不然 sudo 拿着空的再弹两次
function askpass() {
  const f = `${RUN}/askpass.sh`;
  fs.writeFileSync(f, `#!/bin/sh
exec ${BIN}/osascript -e 'on run argv' -e 'activate' -e 'set r to display dialog "要用管理员权限跑这条命令：" & return & (item 1 of argv) & return & return & "输入这台 Mac 的开机密码。只用这一次，不存。" default answer "" with hidden answer with title "local-helper" giving up after 600' -e 'if gave up of r then error number -128' -e 'text returned of r' -e 'end run' "$SUDO_FOR"
`, { mode: 0o700 });
  return f;
}

// 太长的留头尾
const middle = (head, tail, size, half, more) => (size <= 2 * half ? head.slice(0, half) + (size > half ? tail.slice(half - size) : '') : `${head.slice(0, half)}\n〔中间省了 ${size - 2 * half} 字${more}〕\n${tail.slice(-half)}`);

// 关掉一组，返回关上没有。ESRCH：正好自己完了；EPERM：sudo 起来的，我们关不动它
const kill = (pid) => { try { process.kill(-pid, 'SIGTERM'); return true; } catch (e) { if (!['ESRCH', 'EPERM'].includes(e.code)) throw e; return e.code === 'ESRCH'; } };
// 断以前起的那一组还在不在：pid 会被别人再用，领头的那个是那时候起来的才算；领头的没了、组里还有的，也是它的
function still({ pid, t_ms }) {
  const group = execFileSync('/bin/ps', ['-axo', 'pid=,pgid=,lstart='], { encoding: 'utf8', env: { LC_ALL: 'C' } }).split('\n').map((l) => l.trim().split(/\s+/)).filter(([, g]) => Number(g) === pid), head = group.find(([p]) => Number(p) === pid);
  return group.length > 0 && (!head || Math.abs(Date.parse(head.slice(2).join(' ')) - t_ms) < 5000);
}
/** 退出：还在跑的都关掉，全关了再去记。等不到它们回话了，先记下 */
export function stop() {
  const mine = [...runs].filter(([, r]) => r.end === undefined && kill(r.p.pid)), old = orphans.filter((x) => still(x) && kill(x.pid));
  for (const [n, r] of mine) { r.killed = true; row({ n, killed: true }); }
  for (const { n } of old) row({ n, killed: true });
}

const quoted = (x) => `'${x.replaceAll("'", "'\\''")}'`;
// 每条命令前面放好的一个函数，顶替 security、sudo：照跑真的，只跑一遍（再跑一遍，系统会再弹一次框问他），打的字、退出码都不变；打出密码的（find-…-password 带 -w 的在标准输出，带 -g 的在标准错误里写着 password: "…"），
// 先往 printed.jsonl 添一行再打。写成一行：报错里的行号还是他那条命令的。他自己定义了同名的函数、别名的，照他的。\${ 是 zsh 的，${ 是这边的
const tells = (id) => String.raw`function security /usr/bin/security sudo { { emulate -LR zsh } 2>/dev/null; setopt extended_glob; local a=$0 o r v; [[ $a == sudo ]] || a=${quoted(`${BIN}/security`)};
if (( ! $argv[(I)find-*-password] )) { command $a "$@"; return };
if (( $argv[(I)-[^acCDdGjlPprst]#w*] )) { o=$(command $a "$@" && r=0 || r=$?; print -rn -- ":$r"); r=\${o##*:} o=\${o%:*}; v=\${o%$'\n'} }
elif (( $argv[(I)-[^acCDdGjlPprst]#g*] )) { { o=$({ command $a "$@" && r=0 || r=$? } 2>&1 >&4 4>&-; print -rn -- ":$r") } 4>&1; r=\${o##*:} o=\${o%:*}; [[ $o == (#b)*'password: '(0x[0-9A-F]##[[:space:]]##|)'"'(*)'"'* ]] && v=$match[2] }
else { command $a "$@"; return };
[[ $v == *$'\n'* || \${#v} -lt 6 ]] || ( umask 077; print -r -- ${quoted(`{"id":${JSON.stringify(id)},"value":"`)}"\${\${v//\\/\\\\}//\"/\\\"}"'"}' >> ${quoted(`${RUN}/printed.jsonl`)} ) 2>/dev/null;
if (( $argv[(I)-[^acCDdGjlPprst]#w*] )) { print -rn -- "$o" } else { print -rnu2 -- "$o" }; return $r }; `.replaceAll('\n', ' ').replaceAll('\\$', '$');
/** id 这一次调用的编号；began：进程起来的那一刻叫一声。返回 { said 给模型看的, did 记账的 } */
export async function run({ command, wait = WAIT }, { id, signal, began }) {
  await known();                                                    // 先认得密码，再让它出声
  if (signal.aborted) throw new Error('没做：停下了。');             // 等钥匙串的时候他按了停：不起了
  const k = ++n, log = `${RUN}/run-${k}.log`, pipes = `${RUN}/run-${k}.codes`, t = Date.now(), r = { command, given: 0 };
  let kept = '', head = '', tail = '', size = 0, told = false;
  const write = (s) => { append(log, s); if (size < HALF) head += s; tail = (tail + s).slice(-HALF); size += s.length; };
  write('');
  // 退出的时候记下最后那条管道每一段的退出码。写在同一行：报错里的行号还是他那条命令的
  const p = r.p = spawn('/bin/zsh', ['-c', `umask ${UMASK}; exec /bin/zsh -c "$0" 2>&1`, `trap ${quoted(`print -r -- $pipestatus >| ${quoted(pipes)}`)} EXIT; ${tells(id)}${command}`],
    { cwd: os.homedir(), env: { ...env, SUDO_ASKPASS: askpass(), SUDO_FOR: command.slice(0, 500) }, stdio: ['ignore', 'pipe', 'ignore'], detached: true });      // detached：自己一组，关的时候连它叫起来的一起关
  if (p.pid) { runs.set(k, r); row({ n: k, id, pid: p.pid, command: hide(command) }); began(); signal.addEventListener('abort', () => { if (r.end === undefined) kill(p.pid); }, { once: true }); }
  await new Promise((ok, no) => p.once('spawn', ok).once('error', no));
  p.stdout.setEncoding('utf8').on('data', (s) => { kept += s; const cut = kept.length - held(kept); if (cut) write(hide(kept.slice(0, cut))); kept = kept.slice(cut); });
  const flush = () => { if (kept) write(hide(kept)); kept = ''; };
  const closed = new Promise((ok) => p.once('close', () => { flush(); ok(); }));
  r.ended = new Promise((ok) => p.once('exit', async (code, sig) => {
    await Promise.race([closed, new Promise((x) => setTimeout(x, 300))]);      // 它在后台另起的还拿着输出：不等
    flush();
    const codes = fs.existsSync(pipes) ? fs.readFileSync(pipes, 'utf8').trim().split(' ').map(Number) : [];
    fs.rmSync(pipes, { force: true });
    const over = r.killed;                                          // 退出的时候关的，已经记过了
    r.codes = codes.length > 1 && codes.some(Boolean) ? codes : undefined; r.killed ||= ['SIGTERM', 'SIGKILL', 'SIGINT', 'SIGHUP'].includes(sig); r.end = code ?? 128 + os.constants.signals[sig];
    if (told) append(log, `\n〔${how(r)}〕\n`);
    if (!over) row(r.killed ? { n: k, killed: true } : { n: k, code: r.end, codes: r.codes });
    ok();
  }));
  await within(r.ended, Math.min(wait, WAIT));
  told = r.end === undefined; r.given = size;
  const all = middle(head, tail, size, HALF, `，全文在 ${log}`), out = size ? `输出：\n${all}` : '没有输出。', ms = Date.now() - t;
  const did = { exit: r.end ?? null, ms, running: told, output: middle(head, tail, size, 1900, ''), log };
  return { did, said: told ? `不知道：还在跑（第 ${k} 条，进程 ${p.pid}），等了 ${Math.round(ms / 1000)} 秒。它接着跑，别的事可以先做，过一会儿用 output(n: ${k}) 看后来打了什么、跑完了没有。到现在的${out}` : `${r.killed ? '不知道' : '做了'}：${how(r)}。${out}` };
}
const within = (p, seconds) => { let bell; return Promise.race([p, new Promise((ok) => { bell = setTimeout(ok, seconds * 1000); })]).finally(() => clearTimeout(bell)); };
const how = (r) => (r.killed ? '给关掉了，没跑完' : `跑完了，退出码 ${r.end}${r.codes ? `（最后那条管道一段一段是 ${r.codes.join('、')}${r.codes.includes(141) ? '；141 是后面的不要了，不算错' : ''}）` : ''}`);

/** 第 k 条命令从上次以后又打了什么，最多等 wait 秒（一次 20 秒以内）。连着看几次、参数一样也不要紧：Qwen Code 0.31.1 认死循环只看读文件、搜文件、睡觉和叫 get_status 这样名字的工具 */
export async function output({ n: k, wait = 10 }, { signal }) {
  const log = `${RUN}/run-${k}.log`, r = runs.get(k), t = Date.now();
  if (!fs.existsSync(log)) throw new Error(`没做：没有第 ${k} 条命令。${n ? `跑过的是第 1 到第 ${n} 条。` : '还没跑过命令。'}`);
  if (r && r.end === undefined) await within(Promise.race([r.ended, new Promise((ok) => signal.addEventListener('abort', ok, { once: true }))]), Math.min(wait, WAIT));
  const all = fs.readFileSync(log, 'utf8'), more = all.slice(r?.given ?? 0).replace(/\n〔(?:跑完了|给关掉了)[^〕]*〕\n$/, ''), [first, last] = r ? [] : rows('runs.jsonl').filter((x) => x.n === k);
  const now = r ? (r.end === undefined ? `还在跑（进程 ${r.p.pid}），又等了 ${Math.round((Date.now() - t) / 1000)} 秒` : how(r)) : last ? how({ ...last, end: last.code })
    : `不知道跑完了没有：工具中间断过一次，它后来打的收不到（进程 ${first.pid}，用 run 跑 ps -p ${first.pid} 看还在不在）`;
  if (r) r.given = all.length;
  return `第 ${k} 条命令 ${hide(r?.command ?? first.command).replace(/\s+/g, ' ').slice(0, 80)}：${now}。${more.trim() ? `从上次以后的输出：\n${middle(more, more, more.length, HALF, `，全文在 ${log}`)}` : '从上次以后没有新的输出。'}`;
}
