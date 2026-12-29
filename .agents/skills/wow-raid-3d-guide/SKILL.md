---
name: wow-raid-3d-guide
description: >-
  将魔兽世界团本 3D 攻略回放（正式服或 PTR 赛季首领）按 12.2 黄金标准设计与落地：包含冷启动机制审阅、非线性的「先独立 3D 机制沙盘（68%）、后实战日志印证（32%）」两段式教学、三段式因果解说卡（① 机制是什么 / ② 为什么关键 / ③ 如何应对）、暴雪级 GLSL 技能特效、严格对齐的角色朝向与动作状态机、无卡顿 1.00x 在线语音与瘦身码率封装，以及自动化几何/单测/WebGL 实景截图与生产部署验收。适用于新赛季团本攻略构建、正式服旧首领全量升级或单首领教学品质返工。
---

# 魔兽团本 3D 攻略「沙盘 → 实战」黄金标准流水线

本技能将 LMonitor（`wowdaily.cn/portal/raid-replays/`）在 12.2 全部 9 大首领打磨定型的整套 3D 机制教学架构、视觉与动作铁律、语音平滑流水线和验收门禁固化为可重复执行的标准作业流程，同时兼容 **PTR（`ptr/viewer.js`）** 与 **正式服（`player.js` / `log-lesson.js` + `ptr/sandbox-host.js`）** 双轨道。

## 10 条不可妥协的设计铁律（总纲）

1. **冷启动机制与因果核验**：每只首领动手前必核对官方地下城手册、英雄/史诗差异与实战时间轴；每章强制输出三段因果 `logic: [① 机制是什么, ② 为什么关键, ③ 如何应对]` 与 4 职责分工 `acts`（坦/近/远/治），写明易伤倍率、触发阈值、换坦/打断限制与致死因果。
2. **放弃线性硬播，采用「沙盘 → 实战」两段式教学**：默认每章前 **68%** 播放 12 秒独立 3D 机制沙盘（与实战日志完全解耦），后 **32%** 无缝切换真实战斗日志印证；工具栏提供 `沙盘→实战` / `仅机制沙盘` / `仅实战日志` 三态切换。
3. **专属电影运镜锁定机制主体**：刷分身/水晶/裂隙/门/小怪时先特写生成源头；引射线/撞球/搬运/风筝时镜头紧跟执行机制的队员；分摊/换坦时完整构图覆盖双方站位与安全半场。
4. **沙盘几何与站位数学级零穿帮**：危险扇形、射线、落石、黑水、波浪与 12 人示范团坐标严格对齐——该躲的人 100% 撤离（激光锁定后发射前至少侧步 ≥ 6 码），该接圈/分摊/挡线的人 100% 站进中心，并由自动化 JS 几何单测强制断言。
5. **人物与首领朝向/动作状态机严丝合缝**：严格遵守 `stage.js` 取反符号约定（轨迹写入 `-worldYaw`）；禁止倒走、侧飘与 25 码外隔空挥刀；静止时首领面朝施法方向或主坦、团员面朝首领或近身小怪；沙盘小怪复用真实暴雪 3D 生物 GLB，升空阶段填写 `air` 区间。
6. **实战印证「不画假扇形、不丢核心元素」**：实战录像模式严禁叠加猜测型假头前扇形；同时对日志缺坐标的核心实体，基于真实日志事件与安全通道还原视觉，绝不出现「切回实战一片空」。
7. **暴雪级 GLSL 特效与零 HUD 遮挡**：统一使用 `ptr-skin.js` 升级版 GLSL Shader（FBM 有机黑水/熔岩、六弧符文绿圈、裂纹扇形、螺旋光束、菲涅尔幽影/通透穹顶）；3D 标签强制避让左团队框（`x >= 306`）、右机制卡（`x <= 936`）与顶栏（`y >= 114`）。
8. **魔兽直觉交互样式**：暗玻璃分组胶囊 `.ptr-tools`；左侧团队框支持**单击选目标 + 双击跟随**；鼠标悬停变手型；单击空白播放/暂停弹出轻提示；切换章节或模式自动释放旧平移/环视锁。
9. **1.00x 在线流畅语音与瘦身码率**：仅使用在线 1.00x 自然语速（禁止 `atempo` 加速或离线机械音）；执行**句中静音平滑收紧**（`>0.34s → 0.26s`，20ms 余弦交叉淡变，严守 `maxRate ≤ 1.45` 时长下限）；视频压制至 `~550 kbps` + `+faststart` 彻底杜绝缓冲卡顿。
10. **无头 Edge `real3d` 截图 + 全套门禁验收**：每波上线必过全量 JS 单测（含几何/朝向/导播断言）、精确 Django 不变量、Edge WebGL `assert style == 'real3d'` 截图肉眼复核、`guardrail_check.py`、`git diff --check`，以及 `首尔1` 生产部署与公网逐字节/Range-206/Playwright 验真。

## 标准 6 步执行流程

1. **盘点与冷启动审阅**
   - 盘点目标首领的 `raid_replays.json`（及正式服 `raid_replay_cycles.json` / `raid_replay_live.json`）、`models.js` 资产映射与官方机制描述。
   - 按首领核对每章核心技能、英雄/史诗差异、是否已有真实 GLB 模型与场地，并规划波次（每波 2–4 只首领，独立可部署验收）。
2. **补齐三段式因果文案与职责分工**
   - 为每章编写 `logic: [① 机制是什么, ② 为什么关键, ③ 如何应对]` 与 4 职责 `acts`（正式服 `raid_replay_cycles.json` 需确保 `apply_courses` 保留 `logic`/`acts`）。
3. **编排独立 3D 机制沙盘与运镜**
   - 详见 [架构、沙盘契约与视觉铁律](./references/architecture-and-redlines.md)。
   - 新增 `static/portal/raid3d/ptr/demo-<bossId>.js`（复用 `demo-helpers.js`），并在 `demo-registry.js` 注册；如需新首领实景配置，在 `models.js` 补齐 `BOSS_CONFIGS[<bossId>]`。
   - 正式服首领通过共享宿主 `ptr/sandbox-host.js` 挂载到 `player.js` / `log-lesson.js` 的 Mode 0（机制教学），100% 保留 Mode 1（完整录像与全部既有机制练习 `assignments.js` / `log-practice.js`）。
4. **语音平滑收紧与视频/音轨封装（如涉及音视频更新）**
   - 详见 [语音平滑、码率瘦身与发布验收规范](./references/audio-and-delivery.md)。
   - 正式服单 Boss（`3379`、`3513`）需保持 `row['b'] - row['a'] == row['e'] - row['s']`，收紧句中静音时将释放的时长平滑补至章尾气口，不破坏章节时长不变量。
5. **自动化单测、Edge 实景截图与门禁校验**
   - 在 `botend/tests/js/raid-replay-ptr-director.test.mjs` 追加新首领的几何零穿帮、朝向/动作与对象池配额断言。
   - 全量跑通 `botend/tests/js/raid-replay-*.test.mjs`、精确复刻 Django 全部测试不变量、`guardrail_check.py` 与 `git diff --check`。
   - 跑无头 Edge WebGL 实景截图（强制 `assert style == 'real3d'`）并逐张查看关键机制帧与交互 HUD。
6. **清理临时文件、白名单提交与生产验收**
   - 清空 `scratch/` 临时媒体与脚本（残留 `0 B`），严格按文件白名单 `git add`（禁止 `git add -A`），递增受影响的 `?v=` 缓存版本号。
   - 推送 `origin/master` 后派发 `首尔1` Hermes 执行隔离 Linux Django + Node 回归、`./deploy.sh`、公网静态资源逐字节校验、OSS Range 206 抽检与 Playwright 真实登录验真。

## 深入参考文档

- [架构、沙盘契约与视觉铁律](./references/architecture-and-redlines.md)：`demo-helpers.js` 字段契约、`-worldYaw` 与动作状态机规则、GLSL Shader 池配额、HUD 避让区、正式服 `sandbox-host.js` 双轨挂载规范。
- [语音平滑、码率瘦身与发布验收规范](./references/audio-and-delivery.md)：MiMo 1.00x 音频平滑收紧参数、`crf 26 / maxrate 480k / +faststart` 瘦身参数、Django/JS 不变量清单、缓存版本递增表与 `首尔1` 部署派单模板。
