# 指定修订的内核核验与回退

仅供人工执行。网站需使用本批代码，保留隔离源码、Git 工作树登记、构建日志及旧后端副本。不要运行全量同步。先只读确认生产后端 1 是 6555dfda，Live 12.1.7.71586、PTR 12.2.0.71601，暂停其他维护，固定使用受控构建产物。以下命令在应用根目录执行。BINARY_SHA 取独立核实的二进制摘要，TICKET 和 TOKEN 分别取首次输出的 ticket 和 confirm。

```sh
R=/home/lighthouse/candidate-5ed15ac-cd90ab82
K=5ed15ac26a4bc46af5a8047d27c13142d4461f63-b1d48c80cd6cdb98
C="$R/app/.cache/simc-candidates/$K"
python manage.py kernel_simc_5ed adopt --source "$C/source" --binary "$C/build-cli/simc" --confirm "$BINARY_SHA"
python manage.py kernel_simc_5ed check --ticket "$TICKET" --confirm "$TOKEN"
```

目录尾为旧缓存键。必须确认已用原构建预算增量编译新契约。核验读取独立源码的 Git 对象及工作树账本，88 件整链 ad24ebb6f3ba2c89814e1f40366f37b2e37822557c603bcf6badbdff0ebb697d，70 文件后像 2448dce8e6077c17d440ca7dc9840eac943fe8db41993576d7d715daae48206e。无外部候选时可用 build 替代 adopt，此时才要求本地源仓已有目标对象。保留旧源码检出位置。核验旧新二进制双服构建、伤害范围导出、33 专精公开原料、原英雄树和动作。257 绑定排除已核断链的 816，预期 256，守护 1424 以原生激活树 24 为准。凭据仅对原公开关系及资源指纹生效，不改原同步字段。新动作仅用于专用重算。

确认没有在途执行、后台本地领取关闭，再按维护窗口执行。保留凭据与旧副本，避免其他进程并发替换二进制。数据库事务与文件替换无法跨进程崩溃原子提交，中断需先核二进制摘要、后端登记与凭据再恢复。

```sh
python manage.py kernel_simc_5ed promote --ticket "$TICKET" --confirm "$TOKEN"
```

切换后先按原有固定修订维护 13 号，核实双服版本、节点实际二进制与原生补丁，再做专用预演。需退回时先停止投递并等在途归零，恢复后端再按原修订维护节点并复核。待验收期间没有在途任务时不会阻止每日滚动维护，跨窗须重新核实身份。

```sh
python manage.py kernel_simc_5ed rollback --ticket "$TICKET" --confirm "$TOKEN"
```

保留上游猎人、邪恶死亡骑士、圣骑士与饰品已有实现，站内保留凤凰之刃、梦涌拼写、增强与野性修正及毁灭八目标条件。梦涌完整机制和虚空火焰估算未加入。信标和储罐的触发与承伤机制未经确证，不将分数作为完整收益。
