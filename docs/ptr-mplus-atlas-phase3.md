# PTR 大秘境怪物数据库三期本地验收

2026-12-15，分支 `feat/ptr-mplus-atlas`，基线 `a91faff2`。仅刷新本地 8796 的二期预览库，沿用 JSON，无数据库迁移。未部署或更新生产资产。

## 复盘入口

- [结晶之土第 6 波](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&run=29D4TQ38yLWjrh6n-2&wave=6&npc=278100&style=cast&target=enemy&kick=observed&received=stun&reflect=likely) 的大地箭 1328087 在巨石之核该 NPC 全本有 72 次成功打断，本波 10 次，下一波 5 次。[奥达曼 Earthen Weaver](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=2451&npc=186420&kick=likely&q=1328087) 全本 342 次，[第 4 波](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=2451&npc=186420&kick=likely&q=1328087&run=njqavRKBHcpPTrXk-4&wave=4) 16 次、第 6 波 15 次。414 次为跨副本合计。打开怪物受控记录可追到玩家法术、实例和 WCL 时间段。
- [第 20 波实战配对](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&run=29D4TQ38yLWjrh6n-2&wave=20&reflect=confirmed) 中 1326283 四次配对，[1323494](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&run=29D4TQ38yLWjrh6n-2&wave=20&reflect=candidate) 仅候选。两者客户端都推定可反，属于首领，未计入下表。
- [1328072 仅防御且中毒](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=2451&q=1328072&reflect=defends&effect=dot&dispel=中毒)，[76711 禁反](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&q=76711&reflect=blocked)，[1330552 范围目标](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&q=1330552) 法反未知，有 53 次打断。

## 全量对照

本地缓存选入 35 场，跳过重复 5、未完成 3，新增 0。共 8 本、18 层、514 个窗口、154 个非首领单位、373 对怪物与技能、342 个非首领技能编号。斯雷加坚守之地沿用手册。复核前后剔除独立控场字段的 35 场原始样本哈希完全相同。逐项复算二期对照文件无差异，原始事件归波 153309 条、未归波 4704 条。

| 按非首领技能去重 | 实测 | 与调查基线的关系 |
| --- | --- | --- |
| 法反 | 禁止 146，仅防御 5，推定可反 17，未知 174 | 允许位 0 命中。推定中 15 有施法或读条，另两个仅见效果。与 18 / 16 的差额为 1257088，伤害选取 6 但链式目标数为 3，85 次施放见 247 条伤害，按多目标保留未知 |
| 打断 | 推定可打断 37，推定不可 61，无适用读条 195，未知 49 | 实证 35 个、2412 次全部覆盖，仅 1325286、1326035 缺成功记录。未知含 48 个缺判定行或条件、1 个缺施法属性 |
| 引导且 InterruptFlags 为零 | 1322120、1330587、1326020、1254010 | 分别成功打断 26、52、1、22 次 |

难度 8 逐表回退，效果逐索引回退。判定使用本技能的选取目标、直接伤害、能力、被动、无视免疫、防御类型和反射标志。打断检查沉默位、施法时间、引导属性和特殊位，普通受伤中断与主动打断效果独立。客户端推断不保证实战结果。[TrinityCore 枚举](https://github.com/TrinityCore/TrinityCore/blob/master/src/server/game/Miscellaneous/SharedDefines.h) 只作字段解释参考。Stun 12 与 Daze 27 分开。日志构建未核实，沿用发布前历史标记。详情展开可见回退行、标志和原始效果。

在 [SpellDefines.h](https://github.com/TrinityCore/TrinityCore/blob/master/src/server/game/Spells/SpellDefines.h) 与 [CanBeInterrupted](https://github.com/TrinityCore/TrinityCore/blob/master/src/server/game/Spells/SpellInfo.cpp) 的参考逻辑中，0x10 为玩家专用受伤取消，0x20 为近战，引导 0x80000 为离开世界。排除误用后，57 个有读条或引导且缺少沉默及特殊打断位的技能由未知改为推定不可打断。常规施法受伤取消 0x400、引导受伤 0x2 或进入战斗 0x10000000 若是唯一线索，主动打断保留未知。运行时免疫和特殊光环无法仅凭静态表确认。

真实 Chrome 逐本按非首领编号去重，客户端推定可打断筛选为 37 个，当前范围成功打断为 35 个。两者均可查到大地箭，只有前者可查到 [1325286](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&kick=likely&q=1325286) 和 [1326035](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&kick=likely&q=1326035)，两者详情均无成功记录。冲突单列。

## 控场补证

共用现有 WCL 客户端和预算，按报告及场次校验区域、副本和时间。仅采集已列出的玩家及其宠物对敌控制，完整分页后独立写入样本。仅同 NPC、实例和唯一时间窗参与波次统计，未唯一归波的 54 条只计入整场和全本。复用巨石之核两场，另六本各取最近开打的一场，每场一页，无预算延期。共覆盖七本八场，其余 27 场没有补证。空页无观察，失败可重试，已保存的场次跳过。单次免疫无法证明常驻免疫，光环落地无法证明打断读条。

| 报告 | 请求页 | 光环落地 | 免疫 | 仅见拉拽施放 | 唯一归波 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [29D4TQ38yLWjrh6n-2](https://www.warcraftlogs.com/reports/29D4TQ38yLWjrh6n#fight=2) | 1 | 250 | 31 | 14 | 251 |
| [RJGrn1ax8phvYbCc-3](https://www.warcraftlogs.com/reports/RJGrn1ax8phvYbCc#fight=3) | 1 | 75 | 8 | 0 | 79 |
| [钢铁码头 ZBw7gqyQmTr4b6RD-2](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=1195&run=ZBw7gqyQmTr4b6RD-2&wave=all&received=applied) | 1 | 61 | 16 | 32 | 105 |
| [地渊孢林 Xr2Dztw91yhnMRAv-8](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=1841&run=Xr2Dztw91yhnMRAv-8&wave=all&received=applied) | 1 | 68 | 5 | 0 | 72 |
| [赤红深渊 qdtr273GKhPfcAjQ-3](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=2284&run=qdtr273GKhPfcAjQ-3&wave=all&received=applied) | 1 | 19 | 5 | 0 | 24 |
| [奥达曼：提尔的遗产 njqavRKBHcpPTrXk-4](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=2451&run=njqavRKBHcpPTrXk-4&wave=all&received=applied) | 1 | 51 | 16 | 0 | 67 |
| [魔导师平台 cYPh2n6fBWg9kdap-12](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=2811&run=cYPh2n6fBWg9kdap-12&wave=all&received=applied) | 1 | 15 | 1 | 12 | 28 |
| [迈萨拉洞窟 HXFBAWrTG4JvaRmg-1](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=2874&run=HXFBAWrTG4JvaRmg-1&wave=all&received=applied) | 1 | 159 | 16 | 13 | 187 |
| 合计 | 8 | 698 | 98 | 71 | 813 |

两份原始探针中显式免疫与 hitType 10 分别吻合 31、9 条。第二场 853 的混合效果免疫行未归为控制免疫。八场共昏迷落地 572、迷惑落地 115、瘫痪落地 11，另有 8 条未核实记录未计入。恐惧和击退缺有效样本。逐本核对页面控场聚合对应的报告、场次与结果次数，均与各自样本一致。拉拽无实际位移结论。

## 可复跑命令与资产

在本工作树 PowerShell 使用现有隔离启动器。初始化与补证可独立执行，补证一次最多指定六场。无须清库。

```powershell
$m = '.cache/ptr-mplus-atlas/manage_windows.py'
$a = 'C:/Users/lorex/orca/workspaces/LMonitor/LMonitor/.cache/ptr-atlas'
$d = 'D:/program/LMonitor/.cache/wago-instance-changes/wowxptr/12.2.0.71371/zhCN'
python -X utf8 $m sync_ptr_mplus_atlas --db2 $d --assets $a --replay "$a/runs"
python -X utf8 $m sync_ptr_mplus_atlas --control 29D4TQ38yLWjrh6n-2 --control RJGrn1ax8phvYbCc-3
python -X utf8 $m sync_ptr_mplus_atlas --control ZBw7gqyQmTr4b6RD-2 --control Xr2Dztw91yhnMRAv-8 --control qdtr273GKhPfcAjQ-3 --control njqavRKBHcpPTrXk-4 --control cYPh2n6fBWg9kdap-12 --control HXFBAWrTG4JvaRmg-1
python -X utf8 $m test botend.tests.test_ptr_mplus_atlas
```

构建 wowxptr 12.2.0.71371，沿用原 CASC、核心表及补充表。增加可选 SpellInterrupts.csv，旧包缺此表时仍可加载，依赖该表的否定推断保留未知。使用 atlas-source.json 的资产包需使 supplemental_db2 与实际文件一致。完整来源及文件哈希在本地 audit3.json 的 sources 中。

| 补充资产 | SHA-256 |
| --- | --- |
| SpellInterrupts.csv（新增） | `0800b97d5164586f98b17d24f8fd68ddb4f079642e44936830484560baf7af80` |
| SpellCategories.csv（沿用） | `225b660e8cfb07e77da267114ffd3897c6ba9df9d41435a2f2c0178cb6d4a2ed` |

## 验收材料

本地目录 `.cache/ptr-mplus-atlas/`。复核后 Django 14 项通过，见 test-result4.log。before4.json 与 after4.json 保存本次逐场哈希及分类，sync4.log 保存六场补证结果，browser4.json 和三期复核-725.png、三期复核-2451.png 保存浏览器结果。复核前两次重放的 first3.json 与 audit3.json 的 SHA-256 均为 `9292a9d761e559210a687c63992bf03117f135ff6e794bff019aa375df9ffc5b`。原始核对见 phase3-control-probe-2.json、phase3-control-probe-3.json。

真实 Chrome 桌面 1440×900、深色手机模拟 390×844 通过组合筛选、跨波次数、切场、证据展开和横向溢出检查。截图为三期桌面筛选.png、三期桌面证据.png、三期手机筛选.png、三期手机证据.png、三期怪物受控.png。三期兼容真实浏览器验收.json 记录旧链接、多选、地图、历史和三类 DoT 驱散回归。冲突和缺字段快照使用浏览器内模拟响应，未写入真实样本。

## 怪物优先交互复验

[无参入口](http://127.0.0.1:8796/portal/ptr/mplus/monsters/) 先显示巨石之核的 26 种怪物，默认没有展开项。点击同一行收起，点击其他行切换。首领随交战顺序排列，同名熔火流星以 277227、277296 分行。暮光信徒 279535 保留无技能提示。[斯雷加](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=3062) 按手册展示 3 位首领，全部技能可查 29 条。搜索、多选、组合筛选和旧链接直接展示匹配技能。

- 全副本从既有复盘实例取每个 NPC 每场最早活动毫秒数，除以该场时长后取中位数。未归波实例参与整场，已选波次仅计算该波实例。无时间时排后，同值按 NPC 编号稳定排序。没有历史排序字段的旧投影可继续查看，需重新物化才有全本进度。
- [巨石之核首波](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&run=29D4TQ38yLWjrh6n-2&wave=1) 的无拘的狂怒土元素 43662 有 4 个实例，14.791 秒首次活动，排在 5 个实例、16.812 秒首次活动的巨石之核狂战士 43430 之前。整场最早为米尔豪斯 43391，2.196 秒。
- [展开米尔豪斯](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&open=43391) 可见暗影护体 1326606 为瞬发，烈焰风暴 1326037 为钢条（推定），奥术飞弹 1326020 为施法条并有 1 次成功打断。触发伤害 1326021 无施放记录，不标瞬发。钢条依赖客户端否定推断，普通施法条不保证可打断。冲突优先级通过模拟响应验证，未改实库。
- 原库八本已调用 project_dungeon 重新物化，未重抓日志。复算七本 191 个有样本单位的中位数全部吻合，514 波无未匹配单位。35 场、八场补证、2412 次打断和二期统计不变。部署时可用上文初始化命令省去 --replay 刷新同构建旧库，当前仅做了本地验证。
- Chrome 桌面 1440×900 和暗色手机模拟 390×844 验证无参入口、切本、展开收起、同名与缺技能、多选、地图点选、切场切波、技能详情与返回、组合筛选清除、DoT 和法反旧链接、无样本手册、标签顺序和横向溢出。材料位于本地 .cache/ptr-mplus-atlas/，包括 finalbrowser5.py、验收5.json、桌面怪物表5.png、手机怪物表5.png、桌面施法标签5.png、手机施法标签5.png、手机瞬发5.png 和手机首波5.png。after4.json 与 check54.json 哈希相同，verify5.py 可独立核对顺序。
- 交互调整后 Django 定向测试 15 项通过，见 test-result5.log。
