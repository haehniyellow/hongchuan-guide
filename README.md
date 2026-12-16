# 红船数字人讲解工坊（S1 稿件生成 + S2 史实核查 + S3 视频合成 + S4 对比实验）

课程作业：大模型生成讲解稿 + 小模型逐句史实核查。内容以嘉兴南湖及南湖革命纪念馆为主。成品标注“AI 生成”，非官方网站。

## 快速启动（一条命令）
- Windows（cmd / PowerShell / 双击）：`start.bat`
- Git Bash / macOS / Linux：`bash start.sh`

两者都会同时启动后端（FastAPI，http://127.0.0.1:8000）和前端（Vite，http://localhost:5173），并自动打开浏览器。停止：在跑前端的终端按 `Ctrl+C`（会一并关掉后端）。

> 前提：已按下面“首次安装”装好依赖，并在项目根目录 `.env` 填好 API Key（不填则为模拟模式）。

## 首次安装
1. 复制根目录 `.env.example` 为 `.env`，填入 API Key（不填则为模拟模式）。Key 只放 `.env`，不提交、不打印。
2. 后端依赖（在 `backend/` 下，torch 用 CPU 版）
   ```bash
   python -m venv .venv
   .venv/Scripts/activate            # Windows Git Bash；macOS/Linux: source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. 前端依赖（在 `frontend/` 下）
   ```bash
   npm install
   ```

## 手动分别启动（不用 start.sh 时）
- 后端（`backend/` 下）：`uvicorn app.main:app --reload --port 8000`
- 前端（`frontend/` 下，另开终端）：`npm run dev`
- 打开 http://localhost:5173

## 小模型（核查器）训练与校准
模型权重和数据文件不入库（见 `.gitignore`），克隆后需自行生成：
```bash
# 1) 训练小模型：下载 OCNLI(clue/clue) + BGE-small-zh，CPU 约 6 分钟
backend/.venv/Scripts/python.exe models/train.py
# 2) 生成博物馆核查样本（AI 预标注，100 条候选）
backend/.venv/Scripts/python.exe models/make_samples.py
# 3) 用人工复核后的样本校准阈值并在测试集出指标
backend/.venv/Scripts/python.exe models/calibrate.py
```
- 样本 CSV 在 `data/museum_samples/`：`tune_60.csv`（调阈值集）、`test_40.csv`（测试集），UTF-8 带 BOM，列：资料句、待判句、预标签、人工复核。
- 标签为 AI 预标注，**测试集须人工复核后才能用于出指标**；阈值只在调阈值集上选。

## 测试
在 `backend/` 下运行 `python -m pytest`（当前 26 项通过）。

## 当前状态
- 已实现并验证（S1+S2+S3）：向量检索（BGE，阈值 0.5）、规则核查（年份/数字/人名须在所引资料）+ 小模型核查、未通过带原因退回重写（≤2 次）、人工修改后重新核查、用户确认放行并做标记（F5）、页面显示核查状态与未通过原因；真实大模型与真实小模型路径均已跑通。
- S3 视频（F6/F7）：edge-tts 逐句配音；Pillow 画帧（二维讲解员按音量开合嘴、逐句字幕、南湖红船配图、右上“AI 生成”水印）；FFmpeg 合成 1280×720 MP4 并出封面，可下载 MP4 与封面。FFmpeg 由 imageio-ffmpeg 自带，无需系统安装；edge-tts 需能访问微软服务（联网）。存在未通过且未放行的句子时不能生成；已人工放行的未通过句允许生成。
- 小模型指标（测试集 40 条人工标签；线上阈值 0.5，按“误放行代价更高”在看过测试集后选定，调阈值集 60 条人工标签校准，详见 docs/06）：准确率 0.725，F1(支持) 0.686 / F1(不支持) 0.756，误放行 3 / 误拦截 8。小模型在博物馆抽象表述上区分力有限，规则层主要拦截编造的数字/人名。用 OCNLI+tune_60 重训的模型 test 准确率 0.775 但误放行 5，按“最少误放行”优先，**已定不部署**，线上仍为原始模型 + 阈值 0.5。
- S4 对比实验（`eval/`，3 主题 × 2 模式，真实大小模型，每模式 15 句；无依据与否由用户人工标注 30/30，脚本只统计）：仅大模型 无依据 1/15=6.7%、耗时 16.2s；大模型+小模型 无依据 0/15=0%、耗时 44.9s（约 2.8 倍）。样本极小，不具统计显著性；核查闸门误拦明显（B 模式 5 句最终未通过，人工看均有依据），重写对已忠于资料的句子无效。详见 docs/06 第 10 节。
- 资料库目前只有 4 条，其他主题需在页面补充资料（须附来源链接）。
