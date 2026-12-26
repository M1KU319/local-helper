// 原生提交地址只存在浏览器内存。关卡在提议时需要结合刚取得的私密资料核验查询参数。
// 快照只绑定本机进程的随机路由与摘要，不把 URL 参数、授权票据写入文件。
import { createHash, randomBytes } from 'node:crypto';
import fs from 'node:fs';
import net from 'node:net';

const route = randomBytes(16).toString('hex');
const dir = '/tmp/lh-form-' + route, path = dir + '/address';
let listening;

export function reference(settings, address) {
  if (!address || !(address.includes('?') || address.includes('#'))) return null;
  return { route, digest: createHash('sha256').update(settings).update(address).digest('hex') };
}

// 私有 UNIX socket，不监听 TCP。只回答本次进程当前快照的 64 字节摘要请求。
export function serve(current) {
  listening ??= new Promise((ready, fail) => {
    fs.mkdirSync(dir, {mode: 0o700});
    const server = net.createServer(client => {
      client.setTimeout(1500, () => client.destroy());
      client.on('error', () => client.destroy());
      let id = '';
      client.setEncoding('ascii');
      client.on('data', part => {
        id += part;
        if (id.length < 64) return;
        client.pause();
        client.end(id.length === 64 ? current(id) ?? '' : '');
      });
    });
    process.once('exit', () => {
      try { fs.unlinkSync(path); } catch { /* 已关闭 */ }
      try { fs.rmdirSync(dir); } catch { /* 只清空目录 */ }
    });
    server.on('error', fail);
    server.listen(path, () => {
      fs.chmodSync(path, 0o600);
      server.unref();
      ready();
    });
  });
  return listening;
}
