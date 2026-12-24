// run：在这台 Mac 上跑一条命令。browser.mjs 用。
//   · /bin/zsh -c，在他的主目录里跑，报错和输出混在一起；没有终端、标准输入是空的，问不了话。要管理员权限的写 sudo -A：弹框请他输开机密码，那个密码不存。
//   · 输出一边来一边抹掉存着的密码，写进这一次文件夹里的 run-N.log。等了 wait 秒还没完的不杀，接着写，模型后来自己去 tail；跑完了在最后添一行。
//   · 他按了停、退出 ./do：还在跑的整组关掉。自己把输出改去别处、另外起的（nohup … >/dev/null 2>&1 &）不管。
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import { BIN, held, hide, known } from './secret.mjs';

const RUN = process.env.ERRAND_RUN, HALF = 10000, going = new Set();      // 回给模型的输出，头尾各多少字；还在跑的
let n = 0;

// 命令用他平时的环境：do 为了不经过代理改掉的几个（代理、NO_PROXY）和建文件的权限（umask），原来的值它另存在 ERRAND_HIS_* 里，这里放回去；./do 自己的几个变量不给
const HIS = 'ERRAND_HIS_', OURS = /^(ERRAND_.*|no_proxy|CLI_TITLE|QWEN_RUNTIME_DIR|QWEN_CODE_LEGACY_MCP_BLOCKING|LOCAL_HELPER_AGY)$/i;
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

const kill = (p) => { if (going.has(p)) try { process.kill(-p.pid, 'SIGTERM'); } catch (e) { if (!['ESRCH', 'EPERM'].includes(e.code)) throw e; } };      // ESRCH：正好自己完了；EPERM：sudo 起来的，我们关不动它
export const stop = () => going.forEach(kill);

/** began：进程起来的那一刻叫一声。返回 { said 给模型看的, did 记账的 } */
export async function run({ command, wait = 60 }, { signal, began }) {
  await known();                                                    // 先认得密码，再让它出声
  if (signal.aborted) throw new Error('没做：停下了。');             // 等钥匙串的时候他按了停：不起了
  const id = ++n, log = `${RUN}/run-${id}.log`, t = Date.now();
  let kept = '', head = '', tail = '', size = 0, end = null, told = false;
  const write = (s) => { fs.appendFileSync(log, s); if (size < HALF) head += s; tail = (tail + s).slice(-HALF); size += s.length; };
  write('');
  const p = spawn('/bin/zsh', ['-c', `umask ${UMASK}; exec /bin/zsh -c "$0" 2>&1`, command], { cwd: os.homedir(), env: { ...env, SUDO_ASKPASS: askpass(), SUDO_FOR: command.slice(0, 500) }, stdio: ['ignore', 'pipe', 'ignore'], detached: true });      // detached：自己一组，关的时候连它叫起来的一起关
  if (p.pid) { going.add(p); began(); signal.addEventListener('abort', () => kill(p), { once: true }); }
  await new Promise((ok, no) => p.once('spawn', ok).once('error', no));
  p.stdout.setEncoding('utf8').on('data', (s) => { kept += s; const cut = kept.length - held(kept); if (cut) write(hide(kept.slice(0, cut))); kept = kept.slice(cut); });
  const flush = () => { if (kept) write(hide(kept)); kept = ''; };
  const closed = new Promise((ok) => p.once('close', () => { going.delete(p); flush(); ok(); }));
  const ended = new Promise((ok) => p.once('exit', async (code, sig) => {
    await Promise.race([closed, new Promise((r) => setTimeout(r, 300))]);      // 它在后台另起的还拿着输出：不等
    flush(); end = code ?? 128 + os.constants.signals[sig];
    if (told) fs.appendFileSync(log, `\n〔跑完了，退出码 ${end}〕\n`);
    ok();
  }));
  let bell;
  await Promise.race([ended, new Promise((ok) => { bell = setTimeout(ok, wait * 1000); })]);
  clearTimeout(bell);
  told = end === null;
  const all = middle(head, tail, size, HALF, `，全文在 ${log}`), out = size ? `输出：\n${all}` : '没有输出。', ms = Date.now() - t;
  const did = { exit: end, ms, running: told, output: middle(head, tail, size, 1900, ''), log };
  return { did, said: told ? `不知道：还在跑（编号 ${id}，进程 ${p.pid}），等了 ${Math.round(ms / 1000)} 秒。它接着往 ${log} 里写，过一会儿用 run 去 tail 看；最后有一行〔跑完了，退出码 …〕才是跑完了。到现在的${out}`
    : `做了：跑完了，退出码 ${end}。${out}` };
}
