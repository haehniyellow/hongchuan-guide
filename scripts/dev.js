// 根目录一键启动：同时拉起后端(FastAPI:8000)与前端(Vite:5173)，任一退出或 Ctrl+C 时一并收尾。
// 前提：backend/.venv 已装依赖、frontend/node_modules 已装依赖、根目录 .env 已配置（不填走模拟模式）。
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const isWin = process.platform === 'win32';
const pythonExe = path.join(ROOT, 'backend', '.venv', isWin ? 'Scripts/python.exe' : 'bin/python');
const viteBin = path.join(ROOT, 'frontend', 'node_modules', 'vite', 'bin', 'vite.js');

if (!fs.existsSync(pythonExe)) {
  console.error(`未找到后端 Python 虚拟环境: ${pythonExe}\n请先在 backend/ 下创建 venv 并安装 requirements.txt（见 README 首次安装）。`);
  process.exit(1);
}
if (!fs.existsSync(viteBin)) {
  console.error(`未找到前端 Vite: ${viteBin}\n请先在 frontend/ 下运行 npm install 安装前端依赖。`);
  process.exit(1);
}

const children = new Set();
let shuttingDown = false;

function shutdown() {
  if (shuttingDown) return;
  shuttingDown = true;
  for (const child of children) {
    try { child.kill(); } catch { /* 子进程可能已退出 */ }
  }
}

function launch(command, args, options) {
  const child = spawn(command, args, { stdio: 'inherit', ...options });
  children.add(child);
  child.on('exit', (code) => {
    children.delete(child);
    if (!shuttingDown) {
      shutdown();
      process.exit(code && code !== 0 ? code : 0);
    }
  });
  child.on('error', (err) => {
    console.error(`启动失败: ${command} ${args.join(' ')} (${err.message})`);
    shutdown();
    process.exit(1);
  });
  return child;
}

process.on('SIGINT', () => { shutdown(); process.exit(130); });
process.on('SIGTERM', () => { shutdown(); process.exit(143); });

launch(pythonExe, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'], {
  cwd: path.join(ROOT, 'backend'),
  env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
});
launch(process.execPath, [viteBin, '--host', '127.0.0.1', '--port', '5173', '--open'], {
  cwd: path.join(ROOT, 'frontend'),
});
