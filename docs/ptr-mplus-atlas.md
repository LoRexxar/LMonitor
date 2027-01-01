# PTR 大秘境怪物数据库

## 图鉴跟进 PTR 构建

启用现有 PTR 大秘境监控后，每轮采样前检查 Wago 的 wowxptr 英文构建事件。已生成报告和无职业变动的完成事件都参与，按完整构建号比较先后。无需新日志、报告正文或开启冒险手册监控。正式服和未完成事件不参与。此入口不发布手册，也不修改副本计时。

- 在隔离库运行 `python manage.py sync_ptr_mplus_atlas --follow --offline` 可仅用本地源执行升级。该命令会写入图鉴，不是预演，不请求 WCL。去掉 `--offline` 允许自动准备缺失的资料。
- 主表复用 `.cache/wago-instance-changes/wowxptr/完整构建号/zhCN`，补充表与地图素材复用 `.cache/ptr-mplus-atlas/source/完整构建号/assets`。核对分支、来源、构建和清单摘要，准备完再事务切换。缺源、地图不全、已有样本的楼层边界变化或切换期间来源变动时保留原图鉴，下一轮重试。
- 纯资料升级沿用已选场次、控制记录、实测统计及顺序，迁移样本和采集尝试。法术机制取新构建，原名和已有别名仅用于检索。旧译文按原文键复用。
- 同版已发布手册按史诗钥石难度、遭遇、章节和法术补充目录。没有同版手册时先用 DB2。手册晚到或首次接入缺少 `journal_release` 的图鉴时，校验同源资料并补录，仅保存发生变化的副本和发布标识。同一发布再次执行跳过。关联说明不会替代直接技能正文。
- 验收时对照前后八图的入选场次、技能实测和尝试记录，再运行一次确认返回 `unchanged`。单独补录当前手册仍可运行 `python manage.py sync_ptr_mplus_atlas --refresh-journal`。

以下为 12.2 PTR 历史交付记录，示例构建号只用于复现当时的资料。


## 本地预览

- [大秘境怪物数据库](http://127.0.0.1:8796/portal/ptr/mplus/monsters/)
- [巨石之核 · 群体净化](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=725&q=1330552)
- [斯雷加坚守之地 · 手册与底图](http://127.0.0.1:8796/portal/ptr/mplus/monsters/?map=3062)

功能工作树位于 D:/program/LMonitor-ptr-mplus-atlas，分支为 feat/ptr-mplus-atlas，基线为 origin/master 的 b1458f039a6face590920437d5dfe854fcfb6585。Orca 默认创建位置在 C 盘，创建时空间不足，实际用 Git 在 D 盘建立工作树，Orca 可定位该工作树。原仓仍位于 feat/wow-report-loading-ptr，原有五项未跟踪内容保留。

预览使用工作树中独立的 .cache/ptr-mplus-atlas/preview.sqlite3。预览库没有导入正式 MDT 数据，怪物数据库依然能够加载。截图、浏览器断言和验收数据都保存在 .cache/ptr-mplus-atlas。交付保留本地改动及预览，未合并、推送或部署。

## 查询与更新链路

首页 PTR 工具区和共享导航「副本与路线」各有一个独立入口。页面使用同站的匿名访问和登录入口，沿用当前明暗主题。按副本切换数据后可按 NPC 或技能中英文名、ID 及单位、实测类型、学派筛选。选择技能可定位有该技能记录的样本和楼层，地图标记可反查单位和技能。场次链接包含报告代码和战斗号，详细证据显示对应事件类型、次数及首次发生时间。

客户端 DB2 提供名称、正文、基础学派和施法字段、施法距离和效果半径、驱散归类、机制和手册。CASC 切片拼合每层客户端底图，技能图标按客户端文件编号本地读取，首版允许复用对应编号的社区图标缓存。中文暂译与客户端字段分别标注，可展开原文。缺少说明时保留实测事件，伤害数值需要战斗上下文，当前页面没有给出预估。

WCL 样本只存报告和场次元数据，以及按敌方 NPC、技能、事件类型落下的最小证据。按客户端构建和副本保存元数据、按副本和场次去重，并在每个构建、每个副本下分别物化最近 20 场发布前历史观察和最近 20 场发布当时及之后的样本。后续增量保留历史观察的展示容量。读取页面时查询已发布数据与内容寻址图片。其余已归集样本保存在本地数据库，仍可审计。没有保留玩家名单、完整原始事件或完整 DB2。跨上传去重要求同层数、开打相距小于 20 秒、时长差在 2 秒内，以及至少三组首领的击杀序列和相对时间吻合。

既有 PTR 榜单监控完成发现及原快照发布后，怪物数据库在同一客户端和共享 WCL 预算下最多补采 4 场，优先覆盖少、或没有样本的副本。仅查询既有 PtrMplusFight 发现结果。入门缓存包含部分已完成但不符合原排行榜限时或层数要求的样本，在线增量沿用现有发现池的限时和层数口径。配额推迟及不可用场次会保留退避状态。完整事件页校验通过才发布，重复上传按场次阻断后续请求。在线增量同时校验发现记录与 WCL 报告的实际开打时间，接受从所选客户端构建发布时刻起、到下一已登记构建发布时刻之前的场次。显式缓存回放保留发布前的已完成历史样本。前台按场次开打时间与所选构建的发布时间区分历史观察和构建未核实。同一技能跨越发布时间时，两类证据分组统计，客户端资料继续使用所选构建。

## 初始化和增量命令

常规环境使用 python manage.py。先迁移，再指定同一构建的 DB2、CASC 导出与可选的 WCL 公开缓存。

~~~powershell
python manage.py migrate
python manage.py sync_ptr_mplus_atlas --build 12.2.0.71371 --db2 $ptrDb2Export --assets $ptrCascExport --replay $ptrWclRuns
python manage.py sync_ptr_mplus_atlas --fetch 4
~~~

核心 DB2 目录接受项目副本挖掘链路导出和各表的 .csv.manifest.json。补充资源目录需要 builds.json 中的 wowxptr 构建记录，以及地图、法术和生物的同构建 CSV、tiles/ 下按文件编号命名的 BLP 和可用的 icons/ 文件。首版复用已核对的历史原型导出。导入其他 12.2 构建时，在补充资源目录提供 atlas-source.json，填写 branch、product、build、build_config 和 supplemental_db2。后者为补充 CSV 文件名到 SHA-256 的映射，表名由 client_data.py 的 SUPPLEMENTAL_TABLES 给出，另纳入实际提供的 Creature.csv 或 units.csv。核心 DB2 校验构建、语言及文件 SHA-256。首版的次级资源没有逐切片上游签名，使用原型的 CASC 导出和本地生成图像作为核对依据。

配置了 `MEDIA_ROOT` 时，把后续客户端源放在 `MEDIA_ROOT/ptr-mplus-atlas/source/<构建>/` 下的 `db2` 和 `assets`。`MEDIA_ROOT` 为空时，使用 `BASE_DIR/.cache/ptr-mplus-atlas/source/<构建>/` 下的同名目录。定时增量只有在本轮新增了场次且找到 `assets/builds.json` 时才会补齐客户端资料。旧构建及已发布观察保留。预览运行只依赖 Django 数据库和站点静态文件。

Windows 验收使用未跟踪的 .cache/ptr-mplus-atlas/manage_windows.py，选择 settings_test_sqlite，单独设置数据库和媒体目录，并为已有 Unix 文件锁依赖提供仅允许导入的兼容模块。Unix 文件锁不会由此模块模拟。直接执行以下命令可重跑本地导入。

~~~powershell
$ptrDb2Export = 'D:/program/LMonitor/.cache/wago-instance-changes/wowxptr/12.2.0.71371/zhCN'
$ptrCascExport = 'C:/Users/lorex/orca/workspaces/LMonitor/LMonitor/.cache/ptr-atlas'
python -X utf8 .cache/ptr-mplus-atlas/manage_windows.py sync_ptr_mplus_atlas --db2 $ptrDb2Export --assets $ptrCascExport --replay "$ptrCascExport/runs"
python -X utf8 .cache/ptr-mplus-atlas/manage_windows.py check
python -X utf8 .cache/ptr-mplus-atlas/manage_windows.py makemigrations botend --check --dry-run
node --check static/portal/js/ptr-mplus-atlas.js
~~~

## 原型对照

| 副本 | 楼层 | 场次 | 非首领单位 | 非首领技能 | 有客户端说明 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 巨石之核 | 1 | 5 | 22 | 56 | 37 |
| 钢铁码头 | 1 | 5 | 21 | 51 | 41 |
| 地渊孢林 | 2 | 5 | 20 | 39 | 28 |
| 赤红深渊 | 2 | 5 | 23 | 45 | 43 |
| 奥达曼：提尔的遗产 | 2 | 5 | 21 | 45 | 45 |
| 魔导师平台 | 7 | 5 | 19 | 41 | 40 |
| 迈萨拉洞窟 | 1 | 5 | 28 | 66 | 63 |
| 斯雷加坚守之地 | 2 | 0 | 0 | 0 | 0 |
| 合计，技能按全局编号去重 | 18 | 35 | 154 | 342 | 296 |
| 原型同口径 | 18 | 35 | 153 | 341 | 295 |

- 43 个缓存候选保留 35 场，排除 3 场钢铁码头未完成记录及 5 场重复上传。客户端底图覆盖八本，WCL 实战覆盖七本。35 场覆盖北京时间 2026 年 12 月 6 日 18:58:59 至 12 月 15 日 16:14:33，12 月 13 至 15 日仅为巨石之核的范围。客户端构建 12.2.0.71371 于北京时间 12 月 10 日 10:51:04 发布。早于发布的 15 场分别来自赤红深渊、奥达曼：提尔的遗产、魔导师平台，各 5 场。其余 20 场在发布后，WCL 构建仍未核实。342 个非首领技能均有图标，35 个有打断实录，与原型打断技能编号集合相同。
- 魔导师平台的天界漂流者 NPC 241397 在原型被归为首领，WCL 将其列为 NPC，其召唤关系在事件中出现。归为召唤物后增加 1 个非首领单位、1 个有客户端说明的技能 1248015、1 条单位技能关联和 1 个有坐标单位。其余非首领单位与技能编号集合逐项一致。非首领关联数由 372 变为 373，有交战坐标的单位由 139 变为 140。
- 巨石之核 1330552 群体净化归属 NPC 43537。五场共有 59 条开始施法、3 条施法完成、53 条成功打断、74 条伤害事件及 54 条施放驱散记录。成功打断从 WCL 的被打断技能字段统计。客户端的 4 秒施法和 100 码字段单独显示。
- 致盲冰雨 317898 过滤了 296 条目标与来源相同的自施减速。实测缓存中无该技能的敌方归属。原型缓存缺少完整光环生命周期，只可展示敌方施放驱散。增量查询采集光环刷新和移除，按唯一观察来源归集被驱散的光环。
- 钢铁码头五场均有四组首领击杀。最长一场耗时 2,281,469 毫秒，约 38 分 01 秒，按完成场次保留。既有榜单的严格 32 分钟兜底限时规则和回归仍通过。
- 斯雷加坚守之地保留两层底图、3 名手册首领和 29 项手册技能。手册中的楼层占位值没有生成地图标记。现有抽样没有覆盖该副本。
- WCL 缺少可信的客户端构建字段。地图位置证明该场观察点，刷新、巡逻、敌军进度及各技能的未观测表现仍未知。

## 验收证据

- 真实缓存首次导入新增 35 场，再重放新增 0 场。隔离库通过共享预算客户端拉取一场重复上传 Mnwdpa2mvcF3ZCt7 战斗 9，识别为重复，样本仍为 35。紧接着的增量重跑发出 0 次请求。对 12.2.0.71330 误用 71371 核心表时导入退出，既有预览仍返回 200。
- Django 检查通过，模型与迁移一致，9 项定向回归全部通过。回归覆盖事件归属、钢铁码头完成、配额退避和增量发布、构建隔离、缺样本手册、导航、监控衔接及正式 MDT 6.2.20 的原有导入和页面资源。
- 真实 Chrome 验证 1440 × 900 桌面及 390 × 844 手机模拟。检查 18 张 1002 × 668 底图、地图交战点和双向定位、切换楼层与样本、ID 和学派筛选、技能图标和证据链接、深色主题以及触控。正式 MDT 页面返回 200，浏览器脚本无错误。
- 截图位于 .cache/ptr-mplus-atlas/桌面-巨石之核交战图.png、桌面-群体净化证据.png、桌面-斯雷加缺样本.png、手机-深色交战地图.png、手机-群体净化证据.png。同目录的 浏览器验收.json、样本对照.json、增量与回退验收.json 和 django-tests.log 记录验收结果。
- 扩大到完整的旧版 MDT 页面结构测试时有两项失败。在干净的 b1458f03 基线用同一 Windows 启动器和 SQLite 测试设置，仅复跑这两项，得到相同失败。test_direct_route_exists_and_portal_navigation_exposes_mdt 在 SimpleTestCase 中访问首页数据库。test_frontend_sources_expose_core_interactions 断言 dashboard-shell.js 含有 bindUserMenu。两项均为基线原有问题，旧测试保留。证据见 .cache/ptr-mplus-atlas/基线-MDT两项复验.log。定向正式 MDT 导入、资源检查和真实页面验证通过。

## 时间边界复验

- .cache/ptr-mplus-atlas/场次日期核验.json 记录实际预览库 35 场逐场北京时间及对所选构建的分类。重新执行相同缓存回放保留原有 35 场，新增 0 场。正常增量重跑没有候选请求。
- 本次 7 项定向测试通过，覆盖发布前 1 毫秒、发布时刻、下一构建发布时刻和发现时间与报告时间跨过边界的情况。独立的回放测试验证同一技能跨发布时间、历史样本在增量显示达到容量时仍可查阅，客户端正文不受日志日期影响。测试日志为 .cache/ptr-mplus-atlas/时间边界定向测试.log。
- 使用真实 Chrome 复核三本历史观察副本、巨石之核较晚时段、手机技能证据和斯雷加空样本。证据见 .cache/ptr-mplus-atlas/场次标记浏览器复验.json、复验-发布前技能证据.png、复验-手机构建未核实证据.png。

## 变更范围

- botend/services/ptr_mplus_atlas 负责客户端数据、中文词条、WCL 敌方事件、归属及物化。
- botend/models.py 与迁移 0310 至 0312 负责版本、底图、场次、增量退避和导航。
- botend/management/commands/sync_ptr_mplus_atlas.py 提供初始化与补采入口。botend/controller/plugins/portal/PtrMplusMonitor.py 接入既有调度。
- LMonitor/urls.py、botend/portal/ptr_mplus_atlas.py、templates/portal/ptr_mplus_atlas.html、共享头部及同名样式脚本负责页面和资源访问。
- botend/tests/test_ptr_mplus_atlas.py 提供定向回归。正式 MDT 导入、默认版本、路线、地图点位和更新模块无代码改动。

## 钥石手册补齐与旧目录刷新

怪物目录按同副本、同遭遇的史诗钥石难度（8）补齐。展开首领即可查看本体技能与关联机制，召唤物实测仍指向原单位，多人共用技能不指定施法者。选择首领或按首领类别过滤也会保留关联机制。单场和波次只显示该范围的日志，按原单位和技能编号取名称、正文，沿用原统计。章节中文名优先，原法术名和日志名也能搜索。正文无编号的机制保留说明，概览和职责提示仅取明确的法术链接，不收数值宏。

以下命令原子补齐当前八本目录，需已发布同构建手册。建议同时提供经校验的本地 DB2 和素材，以读取原图鉴未收录的链接字段。省略两个目录时只读取已有数据库。命令不请求 WCL、不重选样本，不重算顺序或统计，重复执行可检查各图 changed 是否均为 false。勿遗漏 --refresh-journal，否则会执行完整客户端导入。

```powershell
python manage.py sync_ptr_mplus_atlas --refresh-journal --build 12.2.0.71601 --db2 .cache/wago-instance-changes/wowxptr/12.2.0.71601/zhCN --assets .cache/ptr-mplus-atlas/source/12.2.0.71601/assets
```

71601 核对口径为 30 个遭遇内去重的 236 个直接编号，以及手册正文 34 个额外链接。其中钢铁码头章节 10719、10720 的“集火”链接 168349 指向食物增益，仅作错链说明。1323684 保留章节依据，缺字段时不推断效果。1328538 的效果编号 179 可从原始字段核对。今后完整导入也会解析同难度技能树和原始正文链接。

### 校正跨构建回填的技能文字

图鉴导入和占位名恢复仅使用当前构建的资料。已落库的旧中文不会随代码更新自动消失。以下命令先核对已登记的 DB2、素材和 CASC 来源，按技能编号及字段逐字比对旧中文索引，再以当前构建解析出的原文精确查译文。旧索引可多次指定，包含部分解析的提示文字。无可靠新中文或与本构建直接章节一致的字段保留。

```powershell
python manage.py repair_ptr_atlas_text --build 12.2.0.71601 --old-index 12.2.0.71509 --db2 .cache/wago-instance-changes/wowxptr/12.2.0.71601/zhCN --assets .cache/ptr-mplus-atlas/source/12.2.0.71601/assets
```

默认只读。逐项复核地图、编号、旧值、当前原文及新值后，在原命令末尾加 `--apply 预演摘要`。事务内复核差分，变更则拒绝，重放无差异时不写。仅更新图鉴底稿和已物化目录中的文本及可追溯的引用，旧名称仅作搜索别名。不采集、不重选样本、不重算统计。检查全副本、单场和波次中的新旧名检索及触发技能说明。
