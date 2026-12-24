// TransOnce 桌面客户端主进程。
// 思路：前端零改动 —— 通过自定义 app:// 协议加载 trans-once-web-ui 的
// 构建产物（dist/），并把 /api、/asr 请求在主进程内代理到本地后端，
// 对页面来说一切请求仍是同源相对路径。
const {app, BrowserWindow, Menu, ipcMain, net, protocol, shell} = require('electron');
const {spawn} = require('node:child_process');
const http = require('node:http');
const {pathToFileURL} = require('node:url');
const fs = require('node:fs');
const path = require('node:path');

const DEV = process.argv.includes('--dev');
const SMOKE = process.argv.includes('--smoke');
// --screenshot=/path/to.png：加载完成后截图并退出（冒烟/留证用）。
const SCREENSHOT = (process.argv.find((a) => a.startsWith('--screenshot=')) || '').slice(13) || '';
const AUTOSTART = process.argv.includes('--autostart') || process.env.TRANSONCE_AUTOSTART === '1';

const BACKEND = process.env.TRANSONCE_BACKEND || 'http://127.0.0.1:9005';
const ASR = process.env.TRANSONCE_ASR || 'http://127.0.0.1:8001';
const DEV_URL = process.env.TRANSONCE_START_URL || 'http://localhost:3002';
// 等待后端就绪的窗口：默认 15s；开启自动拉起后端时放宽（迁移 + 种子需要时间）。
const BOOT_TIMEOUT_MS = Number(process.env.TRANSONCE_BOOT_TIMEOUT_MS || (AUTOSTART ? 90000 : 15000));

const repoRoot = path.resolve(__dirname, '..', '..');
// 开发运行直接引用仓库内的 dist/；打包后由 electron-builder 放到 resources/web-ui。
const webRoot = app.isPackaged
  ? path.join(process.resourcesPath, 'web-ui')
  : path.join(repoRoot, 'trans-once-web-ui', 'dist');

// app:// 需在 ready 前注册为标准安全协议，fetch/相对路径才能正常工作。
protocol.registerSchemesAsPrivileged([
  {scheme: 'app', privileges: {standard: true, secure: true, supportFetchAPI: true, corsEnabled: false, stream: true}},
]);

// 仅透传与后端相关的头，避免把 Origin/Referer/Host 之类带过去。
const PROXY_HEADERS = ['accept', 'accept-language', 'authorization', 'content-type'];

function proxyTo(target, req) {
  const url = new URL(req.url);
  const headers = {};
  for (const name of PROXY_HEADERS) {
    const value = req.headers.get(name);
    if (value) headers[name] = value;
  }
  const init = {method: req.method, headers};
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    init.body = req.body;
    init.duplex = 'half'; // 透传请求流（JSON/上传体）必需。
  }
  return net.fetch(target + url.pathname + url.search, init);
}

function serveStatic(req) {
  const rel = decodeURIComponent(new URL(req.url).pathname).replace(/^\/+/, '');
  const indexFile = path.join(webRoot, 'index.html');
  if (!fs.existsSync(indexFile)) {
    return page(`<h1>前端构建产物缺失</h1><p>请先执行 <code>cd trans-once-web-ui && npm run build</code>，或改用开发模式 <code>npm run dev</code>。</p>`, 500);
  }
  // 路径穿越防护 + SPA 兜底：未命中的无扩展名路径回落到 index.html。
  const candidate = rel ? path.normalize(path.join(webRoot, rel)) : indexFile;
  if (candidate !== webRoot && !candidate.startsWith(webRoot + path.sep)) {
    return new Response('forbidden', {status: 403});
  }
  let file = candidate;
  if (!fs.existsSync(file) || fs.statSync(file).isDirectory()) {
    if (path.extname(file)) return new Response('not found', {status: 404});
    file = indexFile;
  }
  return net.fetch(pathToFileURL(file).toString());
}

function page(body, status = 200) {
  return new Response(`<!doctype html><meta charset="utf-8"><title>TransOnce</title>
<style>body{margin:0;height:100vh;display:grid;place-items:center;background:#18181b;color:#e4e4e7;
font:14px/1.7 -apple-system,"PingFang SC",sans-serif}code{background:#27272a;padding:1px 6px;border-radius:4px}
.spin{width:28px;height:28px;margin:0 auto 16px;border:3px solid #3f3f46;border-top-color:#e4e4e7;border-radius:50%;
animation:r 1s linear infinite}@keyframes r{to{transform:rotate(360deg)}}</style>
${body}`, {status, headers: {'content-type': 'text/html; charset=utf-8'}});
}

// Response 的 body 流是一次性的（只能被读一次）：不能在模块级缓存 Response
// 对象，否则关窗后再次 boot() 复用同一对象会抛 "ReadableStream is locked"，
// 页面加载失败。因此这里保存 HTML 字符串，每次请求用 page() 现建 Response。
const LOADING_HTML = `<div style="text-align:center"><div class="spin"></div>
<p>正在连接 TransOnce 后端<br><code>${BACKEND}</code></p></div>`;

// 自主构建进行中的提示页（前端产物缺失 → 自动 npm run build）。
const BUILDING_HTML = `<div style="text-align:center">
<h1 style="font-size:18px;margin:0 0 8px">正在构建前端产物</h1>
<p>未检测到 <code>${path.basename(webRoot)}/index.html</code>，正在自动执行构建<br>
<code>cd trans-once-web-ui && npm run build</code></p>
<div class="spin"></div>
<p style="color:#a1a1aa;font-size:12px">构建完成后自动进入应用…</p></div>`;

// 自主构建失败的引导页：给出原因与手动命令。
const BUILD_FAIL_HTML = (reason, log) => `<div style="text-align:center;max-width:560px;padding:0 16px">
<h1 style="font-size:18px;margin:0 0 8px">前端构建失败</h1>
<p>${reason}</p><p>请手动构建后重试：<code>cd trans-once-web-ui && npm run build</code></p>
${log ? `<pre style="text-align:left;background:#27272a;border-radius:6px;padding:10px;font-size:11px;white-space:pre-wrap;word-break:break-all">${log
  .replace(/&/g, '&amp;').replace(/</g, '&lt;')}</pre>` : ''}</div>`;

// 后端未就绪时的引导页：自动轮询健康检查，恢复后跳回应用。
const ERROR_HTML = `<div style="text-align:center">
<h1 style="font-size:18px;margin:0 0 8px">无法连接后端</h1>
<p>请确认后端已启动：<code>cd trans-once && ./start.sh</code><br>目标地址：<code>${BACKEND}</code></p>
<p style="color:#a1a1aa;font-size:12px">连接恢复后将自动进入应用…</p>
<script>
const tick = async () => {
  try { const s = await (await fetch('/__desktop/health')).json(); if (s.ok) location.replace('/'); } catch {}
};
setInterval(tick, 2000); tick();
</script></div>`;

async function backendUp() {
  try {
    return (await net.fetch(`${BACKEND}/api/health`)).ok;
  } catch {
    return false;
  }
}

// --- 前端产物自主构建 -------------------------------------------------------
// 产物（dist/index.html）缺失时，不直接停在报错页：先探测前端项目结构
// （package.json 的 build 脚本 + vite 输出目录 + node_modules），确认可
// 自主构建后自动执行 npm run build，成功则继续正常启动。
const webUiDir = path.join(repoRoot, 'trans-once-web-ui');

function distReady() {
  return fs.existsSync(path.join(webRoot, 'index.html'));
}

/** 读项目结构判断能否自主构建：build 脚本存在、依赖已装、能定位输出目录。 */
function detectBuildable() {
  const pkgPath = path.join(webUiDir, 'package.json');
  if (!fs.existsSync(pkgPath)) return {ok: false, reason: '找不到前端项目（trans-once-web-ui/package.json）'};
  let pkg;
  try {
    pkg = JSON.parse(fs.readFileSync(pkgPath, 'utf8'));
  } catch {
    return {ok: false, reason: '前端 package.json 解析失败'};
  }
  const buildScript = pkg.scripts && pkg.scripts.build;
  if (!buildScript) return {ok: false, reason: '前端项目缺少 build 脚本'};
  // vite/webpack 的输出目录都从 config 里读；找不到就按惯例用 dist。
  let outDir = 'dist';
  for (const cfg of ['vite.config.ts', 'vite.config.js', 'webpack.config.js']) {
    const p = path.join(webUiDir, cfg);
    if (!fs.existsSync(p)) continue;
    const text = fs.readFileSync(p, 'utf8');
    const m = text.match(/outDir['"]?\s*[:=]\s*['"]([^'"]+)['"]/);
    if (m) { outDir = m[1]; break; }
  }
  if (outDir !== path.basename(webRoot)) {
    return {ok: false, reason: `构建输出目录（${outDir}）与加载目录（${path.basename(webRoot)}）不一致`};
  }
  const hasDeps = fs.existsSync(path.join(webUiDir, 'node_modules'));
  return {ok: true, needInstall: !hasDeps, buildScript, outDir};
}

/** 执行自主构建；npm 依赖缺失时先 install。返回 {ok, log}。 */
async function buildWebUi(buildable) {
  const npm = process.platform === 'win32' ? 'npm.cmd' : 'npm';
  const run = (args) => new Promise((resolve) => {
    const child = spawn(npm, args, {cwd: webUiDir, shell: false});
    let log = '';
    const onChunk = (d) => { log += d.toString(); };
    child.stdout && child.stdout.on('data', onChunk);
    child.stderr && child.stderr.on('data', onChunk);
    child.on('error', (err) => resolve({code: -1, log: `${log}\n${err}`}));
    child.on('close', (code) => resolve({code, log}));
  });
  let step = '';
  if (buildable.needInstall) {
    step = 'npm install ';
    const install = await run(['install', '--no-audit', '--no-fund']);
    if (install.code !== 0) return {ok: false, log: `${step}失败（exit ${install.code}）\n${install.log}`};
  }
  step = 'npm run build ';
  const build = await run(['run', 'build']);
  const ok = build.code === 0 && distReady();
  return {ok, log: `${step}${ok ? '成功' : `失败（exit ${build.code}）`}\n${(build.log || '').split('\n').slice(-8).join('\n')}`};
}

// 可选：启动时拉起仓库内的后端脚本（本机 conda 环境方式，见 trans-once/start.sh）。
function autostartBackend() {
  const script = path.join(repoRoot, 'trans-once', 'start.sh');
  if (!fs.existsSync(script)) return;
  spawn('/bin/bash', [script], {detached: true, stdio: 'ignore', cwd: path.dirname(script)}).unref();
}

// 本地工作台「运行」预览：沙箱 iframe（opaque origin，无 Origin 头）直连
// http://127.0.0.1:<dev port>。Vite 等 dev server 对无 Origin 的跨源 module
// 请求不回 Access-Control-Allow-Origin → <script type=module> 被 CORS 拦 →
// 页面白屏。这里给本机回环响应注入 ACAO:* 放行（只影响 localhost/127.0.0.1，
// 且沙箱 iframe 本来就是 opaque origin，不会借平台身份发跨站请求）。
function installDevPreviewCorsHook() {
  const {session} = require('electron');
  const filter = {urls: ['http://127.0.0.1/*', 'http://localhost/*']};
  session.defaultSession.webRequest.onHeadersReceived(filter, (details, cb) => {
    const headers = details.responseHeaders || {};
    headers['access-control-allow-origin'] = ['*'];
    cb({responseHeaders: headers});
  });
}

function handleApp(req) {
  const p = decodeURIComponent(new URL(req.url).pathname);
  if (p === '/__desktop/loading') return page(LOADING_HTML);
  if (p === '/__desktop/building') return page(BUILDING_HTML);
  if (p === '/__desktop/build-fail') return buildFailResponse;
  if (p === '/__desktop/error') return page(ERROR_HTML);
  if (p === '/__desktop/health') {
    return backendUp().then((ok) => new Response(JSON.stringify({ok}), {headers: {'content-type': 'application/json'}}));
  }
  if (p === '/api' || p.startsWith('/api/')) return proxyTo(BACKEND, req);
  if (p === '/asr' || p.startsWith('/asr/')) return proxyTo(ASR, req);
  return serveStatic(req);
}

let win = null;

// 构建失败页内容动态生成（含构建日志）；不能模块级缓存 Response（body 流
// 一次性），存 HTML 字符串按请求现建。
let buildFailResponse = null;

function openExternal(url) {
  if (/^https?:\/\//.test(url)) shell.openExternal(url);
}

function isAllowedOrigin(url) {
  return url.startsWith('app://') || url.startsWith(DEV_URL);
}

// --- OAuth 本机回环登录（RFC 8252）-----------------------------------------
// app:// 页面无法注册重定向 URI：主进程在 127.0.0.1 随机端口起一次性监听，
// 用系统浏览器打开授权页，身份服务带着 code+state 跳回本机端口，主进程换取
// 平台会话后回传渲染进程。后端 /start|callback 接受任意 http(s) 回调并签进
// state，无需为此改造。

const OAUTH_TIMEOUT_MS = 5 * 60 * 1000;

function loopbackPage(title, detail) {
  return page(`<div style="text-align:center"><div style="font-size:40px">✅</div>
<h2 style="font-size:18px;margin:12px 0 8px">${title}</h2>
<p style="color:#a1a1aa;font-size:13px">${detail}</p></div>`);
}

async function apiJson(pathname, body) {
  const res = await net.fetch(BACKEND + pathname, {
    method: 'POST',
    headers: {'content-type': 'application/json'},
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `后端请求失败（${res.status}）`);
  return data;
}

function waitForLoopbackCode(server, deadline) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error('登录超时或已取消，请重试'));
      server.close();
    }, deadline - Date.now());
    server.once('request', (req, res) => {
      const url = new URL(req.url, 'http://127.0.0.1');
      const code = url.searchParams.get('code');
      const state = url.searchParams.get('state');
      const error = url.searchParams.get('error_description') || url.searchParams.get('error');
      clearTimeout(timer);
      res.writeHead(200, {'content-type': 'text/html; charset=utf-8'});
      res.end(error ? loopbackPage('未完成登录', '可关闭本页回到 TransOnce 重新发起。')
                    : loopbackPage('登录成功', '请回到 TransOnce 应用，正在自动进入…'));
      server.close();
      if (error) reject(new Error(`登录失败：${error}`));
      else if (code && state) resolve({code, state});
      else reject(new Error('身份服务未返回授权码，请重试'));
    });
  });
}

async function oauthLogin(provider) {
  if (provider !== 'microsoft' && provider !== 'oidc') {
    throw new Error('未知的登录方式');
  }
  const server = http.createServer(); // 请求处理挂在 waitForLoopbackCode 的 once('request')
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  const redirectUri = `http://127.0.0.1:${port}/callback`;
  const waiting = waitForLoopbackCode(server, Date.now() + OAUTH_TIMEOUT_MS);
  try {
    const {url} = await apiJson(`/api/auth/${provider}/start`, {redirectUri});
    await shell.openExternal(url);
    const {code, state} = await waiting;
    return await apiJson(`/api/auth/${provider}/callback`, {code, state});
  } catch (err) {
    server.close();
    throw err instanceof Error ? err : new Error(String(err));
  }
}

ipcMain.handle('oauth-login', (_event, provider) => oauthLogin(provider));

function createWindow() {
  win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1080,
    minHeight: 680,
    backgroundColor: '#18181b',
    title: 'TransOnce',
    show: !SMOKE, // 冒烟模式静默运行，不弹窗。
    autoHideMenuBar: process.platform !== 'darwin',
    webPreferences: {preload: path.join(__dirname, 'preload.js')},
  });
  win.once('ready-to-show', () => win.show());
  // 外部链接交给系统浏览器打开，页面自身只在 app:// / 开发服务器内导航。
  win.webContents.setWindowOpenHandler(({url}) => {
    openExternal(url);
    return {action: 'deny'};
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (!isAllowedOrigin(url)) {
      event.preventDefault();
      openExternal(url);
    }
  });
  return win;
}

// 冒烟验证：应用页面加载后，在页面内走一次真实登录（验证 app:// 静态资源 + /api 代理），
// 结果以 JSON 打到 stdout，退出码 0/1。
function smokeCheck() {
  win.webContents.once('did-finish-load', async () => {
    try {
      const result = await win.webContents.executeJavaScript(`(async () => {
        await new Promise((r) => setTimeout(r, 1000)); // 等 React 挂载
        const res = await fetch('/api/auth/login', {
          method: 'POST',
          headers: {'content-type': 'application/json'},
          body: JSON.stringify({email: 'admin@transonce.local', password: 'admin123'}),
        });
        return {loginStatus: res.status, mounted: !!document.getElementById('root')?.childElementCount, title: document.title};
      })()`);
      console.log(JSON.stringify(result));
      app.exit(result.loginStatus === 200 && result.mounted ? 0 : 1);
    } catch (err) {
      console.error('smoke failed:', err);
      app.exit(1);
    }
  });
  win.loadURL('app://local/');
}

let appProtocolReady = false;

async function boot() {
  // app:// 处理器每个应用只能注册一次：macOS 关窗不退出进程，再次激活会
  // 重新进入 boot()，重复注册会抛异常导致窗口无法再打开。
  if (!appProtocolReady) {
    protocol.handle('app', handleApp);
    appProtocolReady = true;
  }
  createWindow();
  // 验证模式 --screenshot=/path/to.png：应用页渲染后截图留证并自动退出。
  if (SCREENSHOT) {
    win.webContents.on('did-finish-load', async () => {
      const url = win.webContents.getURL();
      if (url.includes('__desktop') || !(url.startsWith('app://local/') || url.startsWith(DEV_URL))) return;
      await new Promise((resolve) => setTimeout(resolve, 1500)); // 等 React 渲染稳定
      try {
        fs.writeFileSync(SCREENSHOT, (await win.webContents.capturePage()).toPNG());
        console.log('screenshot saved:', SCREENSHOT);
      } catch (err) {
        console.error('screenshot failed:', err);
      }
      app.exit(0);
    });
  }
  if (DEV) return win.loadURL(DEV_URL);

  // 产物缺失 → 先看前端项目结构，能自主构建就构建（打包态 resources 只读，
  // 只在开发运行时对仓库 dist/ 生效）。
  if (!distReady() && !app.isPackaged) {
    const buildable = detectBuildable();
    if (!buildable.ok) {
      buildFailResponse = page(BUILD_FAIL_HTML(buildable.reason, ''), 500);
      return win.loadURL('app://local/__desktop/build-fail');
    }
    await win.loadURL('app://local/__desktop/building');
    const result = await buildWebUi(buildable);
    if (!result.ok) {
      buildFailResponse = page(BUILD_FAIL_HTML('自动构建未成功，日志摘录如下：', result.log), 500);
      return win.loadURL('app://local/__desktop/build-fail');
    }
    console.log('web-ui auto-built:', result.log.split('\n')[0]);
  }

  await win.loadURL('app://local/__desktop/loading');
  const deadline = Date.now() + BOOT_TIMEOUT_MS;
  let healthy = await backendUp();
  if (!healthy && AUTOSTART) autostartBackend();
  while (!healthy && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 800));
    healthy = await backendUp();
  }
  if (SMOKE) return smokeCheck();
  return win.loadURL(healthy ? 'app://local/' : 'app://local/__desktop/error');
}

function setupMenu() {
  Menu.setApplicationMenu(
    Menu.buildFromTemplate([
      ...(process.platform === 'darwin' ? [{role: 'appMenu'}] : []),
      {role: 'editMenu'},
      {role: 'viewMenu'},
      {role: 'windowMenu'},
    ])
  );
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });
  app.whenReady().then(() => {
    setupMenu();
    installDevPreviewCorsHook();
    return boot();
  });
  // 应用退出：通知后端回收移动预览资源（flutter run 进程 + 视频流 +
  // 模拟器——软渲染模拟器常驻 20-40% CPU，不关会一直占着）。
  // 无认证调内部停机端点（本机回环 + 生命周期性接口，非业务操作）；
  // 失败静默（后端可能已先停）。macOS 关窗不退出，走 will-quit（真正退出）。
  app.on('will-quit', () => {
    try {
      const req = net.request(`${BACKEND}/api/workspace/shutdown`, { method: 'POST' });
      req.on('error', () => {});
      req.end();
      // 同步等一小会儿让请求真正发出（Electron 退出不等 pending 请求）。
      const until = Date.now() + 1200;
      while (Date.now() < until) { /* 自旋 1.2s：HTTP 往返本机 <50ms */ }
    } catch { /* 后端缺席静默 */ }
  });
  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin') app.quit();
  });
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) return boot();
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });
}
