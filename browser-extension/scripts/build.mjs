// 打包：node scripts/build.mjs [free|full|all]
// 输出 dist/<版本>/（可直接「加载未打包的扩展程序」）和 dist/boss-helper-<版本>-<版本号>.zip（上传商店用）。
// 免费版：去掉 AI 设置，可选权限只保留企业微信通知的域名，名称加「免费版」。
import { execFileSync } from 'node:child_process';
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const RUNTIME = ['manifest.json', 'background.js', 'content.js', 'dashboard.html', 'dashboard.css', 'dashboard.js', 'lib', 'icons', 'vendor'];

function build(edition) {
  const out = join(root, 'dist', edition);
  rmSync(out, { recursive: true, force: true });
  mkdirSync(out, { recursive: true });
  for (const f of RUNTIME) cpSync(join(root, f), join(out, f), { recursive: true });

  const editionFile = join(out, 'lib', 'edition.js');
  const src = readFileSync(editionFile, 'utf8');
  const patched = src.replace(/export const EDITION = '[a-z]+';/, `export const EDITION = '${edition}';`);
  if (patched === src && edition !== 'full') throw new Error('没有找到 lib/edition.js 里的 EDITION 声明');
  writeFileSync(editionFile, patched);

  const manifest = JSON.parse(readFileSync(join(out, 'manifest.json'), 'utf8'));
  if (edition === 'free') {
    manifest.name += '（免费版）';
    manifest.description = '在 BOSS 直聘上按条件搜索岗位、读 JD 规则筛选、用模板写招呼语，人工审核后逐条发送。不含 AI。';
    // 免费版只保留企业微信通知所需的域名，不能访问其他网站。
    manifest.optional_host_permissions = ['https://qyapi.weixin.qq.com/*'];
  }
  writeFileSync(join(out, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n');

  const zip = join(root, 'dist', `boss-helper-${edition}-${manifest.version}.zip`);
  rmSync(zip, { force: true });
  try {
    execFileSync('zip', ['-qr', zip, '.'], { cwd: out });
    console.log(`${edition}: ${out}\n      ${zip}`);
  } catch {
    console.log(`${edition}: ${out}（系统没有 zip 命令，未生成压缩包）`);
  }
}

const arg = process.argv[2] || 'all';
const editions = arg === 'all' ? ['free', 'full'] : [arg];
for (const e of editions) {
  if (!['free', 'full'].includes(e)) throw new Error('用法：node scripts/build.mjs [free|full|all]');
  build(e);
}
