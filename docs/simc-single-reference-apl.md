# PTR 单方案更换独立 APL

适用于已发布且仍公开的 5ed 资料批次系统方案。以当前报告号定位唯一专精、角色、天赋、场景和原 APL。仅接受 UTF-8 纯动作文件，每行一条 actions 指令。使用原任务申请人、原节点、原版本与原参数，保持天赋默认循环和发布矩阵。新资源来源为 ptr_result，每个原报告只创建一份，同一专精的不同报告可各自发布和回退。已发布的旧专用项沿用原唯一键和验收凭据。专用循环不能在普通工作台选择。没有数据库迁移。

## 操作顺序

以下命令由有权管理发布的运维人员在应用环境运行。先核对目标报告、环境和文件，设置变量。两次确认分别取自本次预演和实跑验收。

```sh
python manage.py single_reference_apl preview --original "$REPORT" --name "$NAME" --apl "$FILE"
python manage.py single_reference_apl submit --original "$REPORT" --name "$NAME" --apl "$FILE" --confirm "$PREVIEW"
python manage.py single_reference_apl verify --original "$REPORT"
python manage.py single_reference_apl publish --original "$REPORT" --confirm "$VERIFIED"
python manage.py single_reference_apl verify --original "$REPORT"
```

1. 预演逐项检查原授权、冻结签名、版本内容、实测身份、原运行输入及 HTML 回执。用同一输出文件名比较合成前后的非动作指令，检查动作摘要，在已核对的后端用受限原生校验器预检。输出中的 validation_input 是统一验证文件名后的摘要，proof 中的输入摘要对应真实原报告文件名。
2. 提交重新预检，事务内一次性建立独立 APL、冻结版本、任务与待验结果。新任务合成全文必须等于预检输入。相同请求重复执行返回原记录。等待原节点领取和常规维护写回成绩。排队、失败或凭据不符时禁止发布，命令不会补投。失败保留原榜位和全部证据，需另行审查。
3. 验收核唯一完成记录、节点双证、DPS、HTML 元数据及实跑输入摘要。核对新报告、任务与 APL 编号，审阅原生报告。通过后才用验收返回的 confirm 发布。发布仅刷新对应专精的索引，公开结果集合只允许指定的一进一出。对比新旧两代历史、当前报告、资料页名称与复制正文、另一场景和混合榜。切换与回退均需原资源、授权及证据仍完整，无需当前节点在线。

## 接续已发布的专用循环

将 REPORT 设为当前公开的专用报告号，使用新的名称和动作文件，照上面的顺序执行。每个直接前任只允许创建一份后继。预演输出 original 是即将替换的报告，root 是最初获得授权的原报告，prior 记录前任的验收摘要。请逐项核对这三个字段。首次替换时 original 与 root 相同，prior 为空。

接续继续使用授权根的公开组合和冻结参数，另验直接前任的版本、原生输入、运行证据和回执。新建独立循环和任务，不把前任加入通用循环矩阵。发布时只切换本场当前报告，保留各代原始记录。每份报告单独保存 REPORT 和 VERIFIED，不能交换两场的确认值。

发布后用提交时的 REPORT 再次验收。核对原授权根、更早报告、历代已发布前任和新报告均能按原权限打开。确认未发布、已撤回和跨服访问均不可见。重建后本场只列最新成绩，其他场景、专精和混合排名组不变。

## 回退

```sh
python manage.py single_reference_apl rollback --original "$REPORT" --confirm "$VERIFIED"
python manage.py single_reference_apl verify --original "$REPORT"
```

使用发布这一步时的 REPORT 和 VERIFIED，核对 active 已为 false，直接前任恢复当前可见，前代历史仍按原授权可读，撤回结果不再公开。不得跳过当前后继直接回退更早版本。资源、任务、实测和凭据保留。相同凭据可再次切换，不会产生新的跑分。
