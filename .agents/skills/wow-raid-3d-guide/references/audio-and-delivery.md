# 语音平滑、码率瘦身与发布验收规范

---

## 一、语音生成与静音平滑收紧规范

### 1. 配音铁律
- **仅使用在线 1.00x 自然语速**（如小米 MiMo `mimo-v2.5-tts` 音色 `茉莉`），整章整段直接送入 TTS，严禁 `atempo` 加速压时长或回退离线机械音。
- **句中静音平滑收紧**（解决在线 TTS 句号/分号处 `0.85s–1.24s` 死寂卡顿）：
  - 以 `16 kHz / 20ms hop` 计算帧 RMS dB，检测章内非首尾静音段（阈值 `< -30 dB` 至 `-32 dB`）；
  - 对长度 `> 0.34s` 的句中静音段，使用 **20ms 余弦交叉淡变（cosine crossfade）** 平滑收紧至自然气口 `0.26s`，0 变速、0 爆音、0 变调；
  - **两类时长策略**：
    - **PTR（`.bin` + `raid_replays.json`）**：章长随收紧自然微缩，但对实战章强制保底 `min_dur = max(4.0, span_sec / 1.32)`（确保 `director.js` 的 `maxRate <= 1.45` 永不越界），随后同步更新 `.bin` 的 `r['帧']` 与 `raid_replays.json` 的 `r['a']`/`r['b']`/`times[0]`。
    - **正式服（`3379`/`3513` 与 `venomous-abyss`）**：受限于 `test_single_boss_courses_match_log_arenas`（要求 `row['b'] - row['a'] == row['e'] - row['s']`）及 `raid_replay_cycles.json` / `lesson-plans.js` 强绑定，**必须保持每章 `a`/`b` 总时长不变**——收紧句中异常死寂后，将释放出的微小静音补到章尾自然气口（或两句切分后半段尾息），既消除句中卡壳又 100% 保持原时间轴与 `split` 契约。

### 2. 视频码率瘦身参数（防隐藏 `<video>` 缓冲卡顿）
- 3D 模式下若依赖隐藏 `<video>` 供音（PTR），高码率原片（`crf 18`，`1.8–2.1 Mbps`）会逼近 OSS 单流带宽上限（`~280 KB/s`）引发播放中途缓冲卡顿。
- 统一重压参数：
  ```text
  -c:v libx264 -crf 26 -maxrate 480k -bufsize 960k -preset fast -pix_fmt yuv420p
  -c:a aac -b:a 128k -movflags +faststart
  ```
- 目标结果：总码率 `~550 kbps`（约 `70 KB/s`，仅为 OSS 带宽 1/4），体积缩减 ~3.4 倍，同时保持 720p 可清晰下载/回退播放。
- 正式服 3D 实时音频轨道为轻量化 `.m4a`（`aac 128k` + `+faststart`，单场仅 `1.5–3 MB`），若更新正式服 `.m4a`，须同步更新对应 `raid_replay_live.json`、`raid_replay_cycles.json`（及 `raid_replay_voices.json`、`lesson-plans.js` 引用摘要，如变动）。

---

## 二、本地全量验收清单（每次提交前必跑）

1. **全量 JS 单测（全绿）**：
   ```powershell
   $files = Get-ChildItem D:\program\LMonitor\botend\tests\js\raid-replay-*.test.mjs | ForEach-Object { $_.FullName }
   node --test $files
   ```
2. **精确复刻 Django 不变量**（Windows 本机缺少 Linux `fcntl` 时用 Python 精准校验，随后由 `首尔1` 在隔离 Linux SQLite 跑真 Django 测试）：
   - `test_single_boss_courses_match_log_arenas`（`3379`/`3513`：`a==0, s==0`, `b-a == e-s`, `acts` 4 项非空，`cycles` 匹配 `phase` 变化）；
   - `test_stage_lessons_keep_chronology_and_the_original_encounter`（`venomous-abyss`：`original` 递增完整、`0 < split < b-a`、`a == prev.b`、`s == prev.e + skip`、`voices` 6 档齐全）；
   - `test_ptr_evidence_and_media` 与 `test_ptr_training_spans_are_independent_of_video_cuts`（PTR：`total=197, live=134, past>=100`，`a/30 ≈ row['a']` 误差 `<= 0.001`，所有 `锚点`/`出手` 在 `实战` 内）。
3. **无头 Edge `real3d` WebGL 截图审阅**：
   - 启动本地静态/测试服加载页面，强制 `assert style == 'real3d'`（严禁静默降级 `pixel`），对每只新升级首领截取沙盘演示帧 + 实战印证帧 + HUD 交互帧，通过 `read_file` 肉眼确认零穿帮、零遮挡、模型朝向与特效清晰。
4. **架构门禁与卫生**：
   - `python D:\program\LMonitor\.agent_collab\guardrail_check.py --repo D:\program\LMonitor`（禁止改 `settings.py`、禁源码 grep 测试、禁宽泛 `except Exception`）；
   - `git -C D:\program\LMonitor diff --check`；
   - 清空 `scratch/` 临时媒体/截图/脚本（`0 B`）；
   - 仅 `git add` 本次白名单文件，**严禁 `git add -A`**；
   - 递增所有改动的静态资源 `?v=` 缓存版本号（`raid_replays.html`、`raid_replays.js`、`player.js`、`log-lesson.js`、`ptr/viewer.js`、`ptr/sandbox-host.js`、`demo-registry.js` 等）。

---

## 三、`首尔1` Hermes 生产发布与验真模板

推送 `origin/master` 后，使用 `D:\program\LMonitor\.agent_collab\dispatch_orca.ps1 -Target deploy` 派发部署（派发后立即删除临时正文文件）：
1. **部署前隔离回归**：Linux SQLite 跑 `botend.tests.test_raid_replays.RaidReplaysTests` 相关测试 + `node --test botend/tests/js/raid-replay-*.test.mjs`。
2. **生产发布**：直接完整执行一次 `./deploy.sh`（不等待 `WowDataUpdateRun` / `WowDataVersionMonitor`；若直连 GitHub 超时，授权单提交增量 bundle 双端 SHA256 验真，发布后清理两端临时包、保持 `origin` 不变）。
3. **上线后验真**：
   - `HEAD`、`origin/master`、`migrate --check`、`manage.py check`、`lmweb`/`lmback`/`lmsimc` 存活、内外首页 200；
   - 本次改动并递增版本号的关键公网静态资源全部 200 且与目标 Git blob 逐字节一致；
   - 如有新上传 OSS 音视频，抽检代表性 URL `Range 206`（前 64 字节含 `ftyp`）；
   - Playwright 真实登录 `/portal/raid-replays/` 200、唯一引用新 `raid_replays.js?v=...`、JS/控制台错误 0；
   - 单次只读 `site_verify/run.py --base-url https://wowdaily.cn --workers 4`。
- **注意**：收到 `首尔1` 的 `(status)` 回执邮件后，直接向用户汇报，**绝不回复 status 邮件**。
