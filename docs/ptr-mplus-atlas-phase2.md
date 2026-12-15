# PTR 大秘境怪物数据库二期复验

## 本地试用

预览沿用原地址和独立 SQLite 库。代码保留于 D:/program/LMonitor-ptr-mplus-atlas 的 feat/ptr-mplus-atlas 分支，基线为 b1458f03。二期没有新增迁移。

- [巨石之核第一波 · 怪物与技能速查](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&run=29D4TQ38yLWjrh6n-2&wave=1)
- [巨石之核第二十波 · 战士法反实证](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&run=29D4TQ38yLWjrh6n-2&wave=20&reflect=confirmed)
- [奥达曼 · 中毒 DoT](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=2451&effect=dot&dispel=%E4%B8%AD%E6%AF%92)
- [地渊孢林 · 疾病 DoT](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=1841&effect=dot&dispel=%E7%96%BE%E7%97%85)

默认显示全副本技能清单。复盘可切换场次、上一波和下一波，或查看整场和未归波次。波次构成中的怪物和地图标记可以用于筛选，具体怪物可按名称、编号多选。切换场次和波次时保留当前筛选，清除筛选后仍留在当前范围。技能详情可展开客户端基础字段、触发关系以及当前所选范围的 WCL 时间证据。历史场次仍按发布时间标注，斯雷加坚守之地继续提供手册和两层底图。

## 35 场重建

同一批 43 份公开缓存筛定 35 场。再次回放新增 0 场，保留原有场次标识和客户端范围。原有非首领单位 154 个、唯一技能 342 个、单位技能关联 373 条，重建后均一致。

| 统计项 | 结果 |
| --- | ---: |
| WCL 窗口 | 514 |
| 有可归属敌方实例的窗口 | 499 |
| 缺活动证据的窗口 | 15 |
| 可分配到唯一波次的技能事件 | 153,309 |
| 未归波次的技能事件 | 4,704 |
| 首领窗口 | 144 |
| 同场同一首领的后续交战窗口 | 14 |

事件数排除普攻和范围标志的二次计数。保留 WCL 原始拉怪和首领起止窗口，按报告内敌方实例、定向施法及真实活动归集，只取唯一可归属的窗口。召唤物按自身活动和明确的召唤关系记录，避免视为固定刷新。短窗口保留原编号，连续两波在相接时间点不会重复计数。旧缓存不能核实所有减益拖尾、跨波持续事件或完全没有活动的窗口，因此单列未归事件。例如巨石之核实证场第 13 波只有两毫秒且无可归属活动，前台显示缺活动证据。相同首领多次开启由 WCL 的首领窗口分别记录，未击杀和重试可区分，是否团灭仍取决于记录。

514 个窗口中有 169 个长于或等于 150 秒。赤红深渊样本 BwCZ3p9V4j8QKqMJ 第 1 场第 4 波长 447.845 秒，保留 WCL 窗口并按实例首次活动时间展示构成，便于查连拉和转场。缺少 WCL 窗口时，只在可识别敌方实例的定向施法建立交战、且参与实例均有死亡记录闭合时推断区间。历史缓存无完整死亡数据，35 场没有凭空新增推断波次。

在线补采已实际拉取公开巨石之核报告 29D4TQ38yLWjrh6n 的第 2 场。现有共享 WCL 客户端使用 2 次分页请求取得 11,996 条必要记录，识别 20 个窗口，归入 4,412 条技能事件，保留 105 条未归事件。在线查询包含拉怪起止、友方玩家标识、敌方死亡和战士法反，仍沿用既有场次发现、预算及去重。该在线复验只读取并解析，验收库 35 场覆盖仍来自缓存重放。

## 技能与证据口径

35 场中实际出现过、客户端效果符合目标 DoT 条件的 81 个技能，按同一光环的驱散字段分为魔法 12、疾病 5、中毒 1、诅咒 2、未归入常规驱散类型 61。不同效果来源保留独立标识，跨技能筛选仅从 DB2 明确关联的触发子技能匹配该子技能自己的条件。伤害的学派、流血机制和驱散分类各自显示。客户端位置字段「任意地点」按原字段含义显示。周期伤害、周期吸取、周期治疗和地面周期伤害从 DB2 效果类型、光环、周期和目标字段区分。字段尚不足以确认持续施加到目标时归为周期伤害待核。游戏服务端脚本可能进一步决定实际触发。 [客户端效果定义](https://github.com/TrinityCore/TrinityCore/blob/master/src/server/game/Miscellaneous/SharedDefines.h) · [周期光环定义](https://github.com/TrinityCore/TrinityCore/blob/master/src/server/game/Spells/Auras/SpellAuraDefines.h)

| 样例 | 区分结果 |
| --- | --- |
| 邪恶拥抱 266265 | 暗影学派，魔法 DoT |
| 腐烂蔓延 1327783 | 自然学派，疾病 DoT |
| 毒液喷吐 1328072 | 自然学派，中毒 DoT，持续 12 秒，每 1 秒一跳 |
| 暗影烈焰笼罩 451224 | 暗影学派，诅咒 DoT |
| 岩石冲击 1228473 | 自然学派，流血机制 |

战士法反否定证据来自本构建 SpellMisc.Attributes_1 的 0x80 禁止反射位。截至本次复验，35 场出现的技能中有 270 个编号命中该位。示例为欧泽鲁克的源质重拳 1228357，SpellMisc 记录 782873。DB2 缺少禁止位时维持未知，除非另有日志证据。若同一技能的禁止位与实战配对冲突，单独标为来源冲突。 [No Reflection 字段定义](https://github.com/TrinityCore/TrinityCore/blob/master/src/server/game/Miscellaneous/SharedDefines.h#L446)

正向例为艾苏尔的暗影烈焰冲击 1326283。公开报告第 2 场有四组配对，原施法明确指向战士，随后 23920 光环被消耗，战士以 23920 向原施法者返伤。该报告的 WCL 返伤行只保留 23920，原技能由重复出现的定向施法和光环移除配对核对，页面注明「实战配对可反」和报告证据。灼烧 1323494 仅有一组较宽时间窗，标为候选。群体净化 1330552 有打断实录，法反仍未知。这两条人工核对结果仅适用于当前版本的样本查询，不外推到未核实的其他构建或其他法术。 [公开报告配对片段](https://www.warcraftlogs.com/reports/29D4TQ38yLWjrh6n#fight=2&start=3909800&end=3911200) · [战士技能 23920](https://pullcall.com/retail/db/spell/23920-spell-reflection) · [战斗日志事件定义](https://warcraft.wiki.gg/wiki/API_COMBAT_LOG_EVENT_UNFILTERED)

## 验收与执行命令

10 项定向 Django 测试覆盖事件归属、时间边界、构建隔离、重叠波次、同 NPC 多实例、漏波保留、首领重试、明确死亡闭合、周期分类和法反候选。真实 Chrome 验证桌面 1440 × 900 和手机 390 × 844，覆盖选场、选波、怪物编号多选、不同 DoT 驱散类型和法反筛选、追溯报告、前后切换、地图、清除、历史标记和无样本手册。

~~~powershell
$atlas = 'C:/Users/lorex/orca/workspaces/LMonitor/LMonitor/.cache/ptr-atlas'
$db2 = 'D:/program/LMonitor/.cache/wago-instance-changes/wowxptr/12.2.0.71371/zhCN'
python -X utf8 .cache/ptr-mplus-atlas/manage_windows.py sync_ptr_mplus_atlas --db2 $db2 --assets $atlas --replay "$atlas/runs"
python -X utf8 .cache/ptr-mplus-atlas/manage_windows.py test botend.tests.test_ptr_mplus_atlas --noinput
python -X utf8 .cache/ptr-mplus-atlas/manage_windows.py check
node --check static/portal/js/ptr-mplus-atlas.js
python -X utf8 .cache/ptr-mplus-atlas/phase2_browser.py
~~~

本地证据位于 .cache/ptr-mplus-atlas。二期35场重放对照.json 保存全量逐场统计，二期在线管线验收.json 保存真实 WCL 管线结果，二期真实浏览器验收.json 保存浏览器断言。截图为 二期-桌面选波怪物与技能.png、二期-法反证据.png 和 二期-手机中毒DoT筛选.png。第一阶段的历史时间验证及基线测试日志同目录保留，旧版 MDT 测试源码与正式 MDT 业务代码均未修改。本地预览和工作树改动供复核。
