# 全站联动验收

使用 Python 3.10 以上版本的标准库，在仓库根目录运行。直接访问真实 HTTP 页面和接口，不导入 Django、不建测试数据库。单测验证代码行为，这里核对已发布的内容、分支、专精归属和跨页面数据。默认匿名，不创建任务或保存配置。公开 POST 仅用于天赋编码及 SimC 文本解析。

## 发版后运行

```powershell
python site_verify/run.py --base-url https://wowdaily.cn --workers 4 --json-out verify.json --md-out verify.md
python site_verify/run.py --list-suites
python site_verify/run.py --suite s02_talents
python site_verify/run.py --suite s01,s03 --suite s06 --layer l2 --strict
python site_verify/run.py --base-url http://127.0.0.1:18000 --layer l1
python site_verify/run.py --suite s03 --full-panels
python -m unittest discover -s site_verify -p "test_*.py" -v
```

默认站点为 https://wowdaily.cn，默认执行全部八套 L1 页面与接口检查、L2 动态钻取与语义检查。并发默认 4，可选 1 至 8，单次网络超时默认 25 秒，可用 `--timeout` 调整。只读请求遇超时或断连最多重试一次。正常网络下目标一分钟，实际耗时取决于网络和快照大小。SimC 默认遍历每个公开面板，按网站 `selected=1` 请求当前展示结果，检查返回的所有 DPS。加 `--full-panels` 获取全部坐标，单面板可能超过 200 MB，需预留时间和内存。收益差值允许为负或零，绝对 DPS 须为有限正数。

天赋检查使用 `oracles/talent_anchors.json` 独立核对两个分支的 40 个专精。版本变化时应由维护者根据技能和物理节点复核锚点，不能根据当前站点自动生成期望值。

## 可选登录

只对 s08 开启。推荐通过受保护的环境变量注入 `SITE_VERIFY_COOKIE`（完整 Cookie 请求头值）或 `SITE_VERIFY_USERNAME` 与 `SITE_VERIFY_PASSWORD`，随后执行 `python site_verify/run.py --suite s08`。也支持以下参数，注意命令行可能被进程列表记录。

```powershell
python site_verify/run.py --suite s08 --cookie "<会话头值>"
python site_verify/run.py --suite s08 --username "<用户名>" --password "<密码>"
```

同名参数优先于环境变量，Cookie 优先于密码登录。只向可信站点提供凭据，非本机必须 HTTPS。密码登录会创建登录会话。匿名边界检查始终使用独立无凭据会话。未提供凭据的登录检查记 SKIP。报告不记录响应正文、请求头、导入串或密码。

## 报告和扩展

终端和 Markdown 提供计数、耗时与异常明细，JSON 包含每个检查的请求地址、方法、状态码与耗时。套件并行执行，耗时不能直接相加。退出码 0 表示没有失败，1 表示存在 FAIL 或严格模式下存在 WARN，2 表示参数错误。SKIP 不阻塞发版。

套件通过 `suites.SUITES` 注册，使用 `register(s)` 添加分层检查。`--layer l3` 预留给二期 Playwright 浏览器层，当前返回 2，后续可复用检查结果和报告接口。
