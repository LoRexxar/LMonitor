# PTR 71601 暂存重算

## 312 分场纠正

原 reference 命令仅续办 312 的 77 个单体，原确认摘要不变。禁止再投旧八目标。先核旧 152 仍为当前榜，312 处于未发布状态，13 号身份未变。不要先保存或刷新中央场景。用下列专用命令预演，核对 75 个八目标及节点身份，A8 取此次 preview 的 confirm。

```sh
python manage.py rerun_simc_5ed reference8 preview
python manage.py rerun_simc_5ed reference8 withdraw --confirm "$A8"
python manage.py rerun_simc_5ed reference8 queue --confirm "$A8"
python manage.py rerun_simc_5ed reference8 status
python manage.py rerun_simc_5ed reference8 retry --confirm "$A8"
python manage.py rerun_simc_5ed reference8 verify --confirm "$A8"
```

withdraw 在事务中仅将原 312 已核八目标里仍待领取、从未开始、没有任何 Run 的任务标为取消并同步关联记录。返回旧报告编号及跳过数。没有可撤回项也可继续。其余旧任务保留，全部旧八目标排除在新验收之外。新批沿用原资源、署名和修订动作，只替换团辅两字段。预演、首次派发、领取及验收核对实际输入，验收还比对 Run 输入摘要。重试仅用于失败或取消项。

切换需另行审核。两份 verify 均通过后，按原公开报告号拼合 77 与 75 的互斥映射，复核共 152 和同一节点身份。后续切换须在同一事务内核旧索引、归档权限、场景和新版动作摘要，切换八目标中央参数及对应排名指针，保留原档案和可恢复的旧场景、旧索引。不得只修改中央参数或直接标 winner。本命令不执行切换。切换前若停止，保留暂存及当前公开榜，不将旧八目标补回。

## 原单体续办与独立饰品批次

先执行内核核验与切换，核实 13 号维护完成、二进制实测摘要、修订 5ed15ac26a4bc46af5a8047d27c13142d4461f63、原生补丁 1bcc527b7296b5d8497e66caa929645283bd44f7cf2f09910d29505dbcd5c49d 和 PTR 构建 12.2.0.71601。不能用开发机摘要代填。下面两组分别预演、核准，确认值绑定节点实测与输入。

```sh
python manage.py rerun_simc_5ed reference preview
python manage.py rerun_simc_5ed trinket preview
python manage.py rerun_simc_5ed reference queue --confirm "$REF_TOKEN"
python manage.py rerun_simc_5ed trinket queue --confirm "$ITEM_TOKEN"
```

- 资料从当前公开索引读取 308 的 108 个已选报告及 44 个坦克报告，防骑仅单体。保留 126 个天赋编号与原署名，逐项对照原任务和报告。独立新建未入榜结果，不复用同输入旧分。旧公开档案及原资源不写回。
- 面板 34 要求 320 仍公开，310 仅含已结束的部分执行 322。核原资源、场景与候选，使用全量独立执行，32 专精每个单体 300 秒、八目标 120 秒各 10000 次。64 白板及 2084 个候选。只在事务内装入暂存绑定，任务冻结后恢复原面板。已有未结束执行时拒绝首次投递。不得用旧命令补 322。
- 邪恶死亡骑士和守护德采用此版原生 PTR 动作，保留其他非动作字段。其他方案沿用已发布按码动作，包括野性和毁灭。信标、储罐及平衡德限制见内核说明，验收只确认执行身份、范围与产物，不证明游戏机制完整。
- 首次投递后重复 queue 只核对本批。status 不需在线身份。先查看状态，只在失败或取消后按原确认值补缺，未失败时跳过 retry。执行结束后分别验收。

```sh
python manage.py rerun_simc_5ed reference status
python manage.py rerun_simc_5ed trinket status
python manage.py rerun_simc_5ed reference retry --confirm "$REF_TOKEN"
python manage.py rerun_simc_5ed trinket retry --confirm "$ITEM_TOKEN"
python manage.py rerun_simc_5ed reference verify --confirm "$REF_TOKEN"
python manage.py rerun_simc_5ed trinket verify --confirm "$ITEM_TOKEN"
```

命令无切榜功能。中止时停止补投，通过现有取消流程终结本批任务，核对在途归零、320 双指针、旧榜与归档，按内核说明回退。新暂存记录保留，面板同步与旧批写入继续隔离。不要手工改签章、关联或旧分。若节点身份已变化，应停止操作并复核，不能复用确认值。

## 仅发布专精资料（312 单体与 314 八目标）

使用独立命令。先在隔离副本运行预演。预演和验收只读数据，仍会持有维护锁和事务行锁，请避开其他维护操作。

```bash
python manage.py publish_simc_5ed preview
python manage.py publish_simc_5ed publish --confirm "$PUBLIC_TOKEN"
python manage.py publish_simc_5ed verify
```

PUBLIC_TOKEN 取本次预演输出的 confirm。核对 ids 为旧报告号到最终报告号，含 8394→8837、8393→8838、5889→8839。单体只取 312 的 77 条，300 秒全团队增益。八目标只取 314 的 75 条，120 秒嗜血及本职业默认增益。逐条核验原绑定、署名、定版动作、任务与唯一成功执行、实跑节点 13 的冻结凭证、领取输入摘要及报告产物记录。无需节点当前在线。旧 312 八目标和补缺前失败记录均不发布。

发布只切换场景 4 参数、最终结果推荐标记、独立发布记录和对应 PTR 索引。核对底表 77/75、总榜英雄树 66/64；资料页切换单体和八目标，核守护及邪 DK 可读循环和复制内容、坦克同树低分行、旧报告 8395 与新报告的冻结增益和单组标题。旧 152 仅按切换前可读清单和现行同槽授权回看，保留 308 的 251 份归档与 8466/8467 归属检查。常规重建后再次 verify。资料验收使用本命令，旧重算命令依赖切换前索引。饰品 313/323 仍从 310 原计划补缺和验收，不需等待专精或与其共同切换。

回退前保留本版本代码，用同一确认值执行以下命令。核实 active 为 false、原索引可见、新报告不可读，再考虑回退代码。相同状态重复执行不会重新投递或切换。摘要、授权、实跑凭据或索引漂移时停止，按原始记录查因，禁止手改快照或签章。

```bash
python manage.py publish_simc_5ed rollback --confirm "$PUBLIC_TOKEN"
python manage.py publish_simc_5ed preview
```
