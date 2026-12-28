# PTR 71601 暂存重算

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
