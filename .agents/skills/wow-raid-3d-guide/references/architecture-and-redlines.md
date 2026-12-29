# 架构、沙盘契约与视觉/动作铁律

本文档沉淀 LMonitor 团本 3D 攻略系统的核心技术契约，供编排新首领沙盘、升级正式服首领及编写回归测试时查阅。

---

## 一、双轨运行架构（PTR 与正式服统一体验）

| 轨道 | 覆盖首领 | 实时 3D 入口 | Mode 0（机制教学） | Mode 1（完整录像 / 机制练习） |
| :--- | :--- | :--- | :--- | :--- |
| **12.2 PTR** | `2902`–`2910`（9 王 / 18 场） | `static/portal/raid3d/ptr/viewer.js` | `stage.js` + `ptr-skin.js` + `demo-registry.js` 内置「前 68% 沙盘 → 后 32% 实战」 | `ptr/viewer.js` 全程回放 + `ptr/practice.js` |
| **12.1 正式服 · 烈毒之渊** | `41, 50, 59, 64, 69, 71, 77, 78`（8 王 / 16 场） | `static/portal/raid3d/player.js` | 挂载共享 **`ptr/sandbox-host.js`**：前 68% 播独立沙盘，后 32% 无缝交还 `player.js` 实战画面；统一暗玻璃 `.ptr-tools`、左团队框、右因果机制卡 | 100% 保留原有 `player.js` + `assignments.js` / `avoidance.js` / `hazards.js` / `egg-contact.js` 交互练习 |
| **12.1 正式服 · 单王团本** | `3379` 潮缚石窟、`3513` 基希克斯破封（2 王 / 4 场） | `static/portal/raid3d/log-lesson.js` | 挂载共享 **`ptr/sandbox-host.js`**：前 68% 播独立沙盘，后 32% 无缝交还 `combat_replay_3d.js` 实战画面；统一暗玻璃 `.ptr-tools`、左团队框、右因果机制卡 | 100% 保留原有 `log-lesson.js` + `log-drills.js` / `log-practice.js` 交互练习 |

> **关键原则**：正式服改造绝不破坏既有 `assignments.js`、`log-practice.js`、`raid_replay_cycles.json`  CHRONOLOGY 与 `raid_replay_voices.json` 分速音轨；`apply_courses()` 需保留 `cue.get('acts')`、`cue.get('role')`、`cue.get('tip')` 与 `cue.get('logic')`。

---

## 二、独立机制沙盘数据契约（`demo-helpers.js` + `demo-<bossId>.js`）

### 1. 槽位与时间轴
- 每个章节对应一个独立槽位 `slot = 0 .. N-1`：
  - `DEMO_SLOT_STRIDE_MS = 20000`，`DEMO_SLOT_DUR_MS = 12000`，槽位绝对时间 `[S, S + 12000]`（`S = slot * 20000`）。
  - 12 人标准教学示范团：`0 = 首领`，`1/2 = 坦克`，`3/4 = 近战`，`5..10 = 远程`，`11/12 = 治疗`。
  - 通过 `createSlotContext(slot)` + `finalizeBossDemoData(...)` 生成标准 `demoData`，并在 `demo-registry.js` 注册 `{ build, camera }`。

### 2. 坐标与朝向铁律（严禁漂移与倒走）
- `stage.js` 坐标读取约定：`x = -p[2]`，`z = p[1]`，`yaw = -p[3]`。
- `buildTrackSamples()` 必须把世界朝向 `worldYaw = Math.atan2(dx, dz)` **取反后**写入 `p[3]`（`-worldYaw`）。
- **静止朝向规则**（`pickStationaryWorldYaw`）：
  - 首领（`uid === 0`）：活跃 `demoCones` / `demoSlams` / 发射自首领的 `demoBeams` 优先面朝施法方向；否则面朝最近存活坦克（`uid = 1, 2`）。
  - 团员（`uid >= 1`）：若 `slotCfg.faceNearestProp` 开启（如 2909 心灵折磨转身直面梦魇）或首领距 >16 码且身旁有活跃敌方 `wraith`/`add`/`echo`，面朝最近威胁；否则面朝首领。
- **动作状态机规则**（`ptr-skin.js` + `director.js`）：
  - 仅当首领未升空（不在 `air` 区间）且坦克/近战处于近战攻击距（或贴近敌方小怪）时才错峰交替 `Attack` / `Stand`，外圈待命、换坦撤出或首领升空一律保持 `Stand`；
  - 远程/治疗按编号错峰 `CastReady → Cast`，动画交叉融合 `0.18s`；
  - 暂停立即传入 `paused` 停步，移动速度统一按真实 `simDtSec × 播放速率比` 计算；
  - 首领腾空机制必须写入 `ctx.air.push([S + a, S + b])`，严禁贴地伪装升空。

### 3. 通用暴雪级 GLSL 特效字段（与 `ptr-skin.js` 严格对齐）
| 字段 | 典型结构 | 渲染效果 / 对象池配额 |
| :--- | :--- | :--- |
| `demoZones` | `{ a, b, x, z, r, rEnd?, kind: 'soak'\|'danger'\|'fissure'\|'void'\|'holy'\|'arcane'\|'eclipse', color? }` | 六弧符文绿圈 / 危险警示圈 / FBM 有机黑水熔岩裂隙（上限 `>= 24`） |
| `demoCones` | `{ a, impact, end, x, z, dirX, dirZ, length, arc, color?, kind? }` | 预警填充 + 裂纹喷发扇形（上限 `>= 6`） |
| `demoBeams` | `{ a, lockAt?, fireStart, fireEnd, x0, z0, x1?, z1?, targetUid?, width?, color? }` | 锁定细激光 + 螺旋核芯高能光束（上限 `>= 6`） |
| `demoOrbs` | `{ a, b, x0, z0, x1, z1, y0?, y1?, r?, color?, style }` | 抛物/直飞晶体、彗焰陨石、虚空球、艾泽里特球（上限 `>= 12`） |
| `demoProps` | `{ a, b, x, z, xEnd?, zEnd?, y?, r?, rEnd?, h?, kind, color?, crackedAt?, shatteredAt? }` | `wraith`/`add`/`echo` 自动复用真实暴雪 3D 生物 GLB（走 `Run` / 站 `Stand`）；`dome`/`rift`/`blackhole`/`crystal`/`matrix`/`portal`/`hammer`/`cannon` 走对应 GLSL 实体（上限 `>= 18`） |
| `demoWaves` | `{ a, b, x, z, r0, r1, color? }` | 扩散冲击波环（上限 `>= 8`） |
| `demoLines` | `{ a, b, p0: {x,z}\|{uid}, p1: {x,z}\|{uid}, color?, width? }` | 动态能量连线/锁链（上限 `>= 10`） |
| `labels3d` | `{ a, b, uid?, pos?, text, color }` | 3D 投影注释标签，强制避让 HUD 禁区 |

### 4. HUD 禁区与交互规范
- 左团队框禁区：`x < 306`；右机制卡禁区：`x > 936`；顶横幅禁区：`y < 114`；底部字幕禁区：`y > 604`。
- `demoLabeledUids` 自动去重底层 `drawUnitBadges`，禁止叠字。
- 工具栏采用 `.ptr-tools` 暗玻璃分组胶囊；左侧团队框支持单击选中（高亮 + 脚下目标环 + 紧凑目标卡）与双击跟随；单击画布空白处切换播放/暂停并弹出轻提示；切换章节或模式自动清除旧手动平移与环视锁。

---

## 三、自动化几何、朝向与对象池验收断言

每次新增首领沙盘后，必须在 `botend/tests/js/raid-replay-ptr-director.test.mjs` 追加覆盖：
1. **槽位完整性**：`slotCount >= boss.rows.length`（英雄与史诗双难度分别验证）。
2. **对象池配额**：每槽位同时活跃的 `demoZones / demoCones / demoBeams / demoOrbs / demoProps / demoWaves / demoLines` 不超 `ptr-skin.js` 池上限。
3. **几何零穿帮**：扇形/重击生效时刻所有非分摊安全队员 100% 在扇形外；分摊/接圈结算时刻目标队员 100% 在圈内；激光发射时刻原锁定引导玩家已侧步撤离 ≥ 5 码。
4. **朝向与动作对齐**：移动样本 `|deltaYaw(actual, velocity)| < 0.35 rad`（零倒走/侧飘）；静止样本面朝首领/施法方向/近身威胁；`maxRate <= 1.45`（导演播速上限）。
