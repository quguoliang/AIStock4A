# 两套模拟账户的云端运行说明

任务只维护趋势基准和一席埋伏组合。两套模拟账本从 2026-12-21 的本机收盘切片接续，初始各 100 万元虚拟资金。所有买卖均在本地模拟器中按日线复核，云端部署包没有券商下单代码、实盘持仓和业务数据库。研究规则和风险边界见[第七阶段记录](../../docs/paper-dual.md)。

2026-12-21 云端首次完整核验用时约 13 分钟，内存峰值 440.5 MiB，未使用交换空间。覆盖 5,575 只股票，首日两账户的净值和模拟记录与本机一致。同日正式任务运行两次均静默，冻结文件哈希一致，投递回执为零。飞书卡片采用禁网模拟回执测试，尚无实际动作可供验证群内送达。本机旧任务已暂停，后续以云端账本为准。

## 看提醒

北京时间周一至周五 20:45 执行，交易日历决定是否开市。21:45 再检查一次。已经记账时只校验冻结切片并复用当日结果。缺行情时不发送旧计划，缺失日补记时不补发。若两次均失败，当晚可能没有消息，运行状况要以服务日志和状态文件为准。

- 只使用现有飞书机器人。标题明确标识模拟账户和次日计划日期。退出和减仓排在前面，再列最多三条模拟候选。重复持仓动作按股票、数量、理由和等待状态合并。相同股票候选若两个账户预算不同，则各自列出。
- 无动作、纯收益变化、只有状态提示、已被拦截的候选不发。达到账户保护线需要退出或上次未能卖出时，仍会列出待处理动作。模拟候选只代表预算上界，开盘价、可用现金、整手和交易限制会影响最终模拟成交。
- 每个交易日每个通道只有一个发送名额。先创建独占回执再访问飞书。飞书明确成功时记录 `sent`。发送超时、异常或中途退出时保留 `unconfirmed` 或 `attempted`，不自动重发。需人工核对机器人记录，避免一条消息被发送两次。
- `webhook.json` 和每日冻结记录里的 `webhook` 保留原研究预览，不能用来判断飞书已经送达。云端仅从已校验的当日账户动作重新生成卡片，实际投递以 `delivery/YYYY-MM-DD-feishu.json` 为准。没有外发时不创建投递回执。收件人以现有飞书机器人所在会话为准。

## 隔离和文件

| 项目 | 云端位置或设置 |
| --- | --- |
| 运行用户 | 无登录的 `aistockpaper` |
| 程序和虚拟环境 | `/opt/aistock4a-paper7/backend` 和 `/opt/aistock4a-paper7/venv` |
| 每日冻结记录 | `/var/lib/aistock4a-paper7/paper7/sessions/` |
| 最新日报、净值 | 同级 `today.md`、`equity.csv`、`latest.json` |
| 任务状态与回执 | 同级 `status.json`、`delivery/` |
| 市场缓存 | `/var/lib/aistock4a-paper7/cache/paper7/` |
| 限制 | 单核 65% CPU 配额，内存软限制 440 MiB、硬上限 560 MiB，低 CPU 与磁盘调度优先级 |
| 调度 | 独立 systemd 服务和定时器，不注册到实盘应用内的调度器，不监听端口 |

运行用户只能写自己的数据目录和私有临时目录。服务进程无法访问实盘安装目录。systemd 启动时把已有通知配置、交易日历、股票名称及独立保存的行情密钥作为只读凭据提供。飞书地址随线上配置更新，在下一次任务启动时重新读取。若更换行情 API 密钥，需要同步更新模拟专用的 `/etc/aistock4a-paper7/market`，文件仅 root 可读写。不得将密钥、机器人地址和签名参数放进仓库或日志。

全市场数据按股票代码连续分为 32 批，逐批复用冻结的复权、阶段、关注池和入场规则。保留生成目标日期所需的历史动作和前收数据。缓存每天同步近十个交易日及复权数据，累积至少五个新交易日后，逐日检查连续性、代码重复和行数，原子更新独立全量缓存。长期停机造成增量断档时要核对完整历史，不能跳过缺失日期。

合并缓存时 DuckDB 保持单线程和 128 MB 内存限制。读取大行组时关闭预取，流式写入目标大小为 8,192 行的 Zstd 压缩行组。先写入同目录下的私有临时文件，复核总行数、末日和增量各日行数与代码数后才替换全量文件。任何一步失败都保留旧文件，等后续正常调度再检查。

## 判断哪一步出了问题

正式任务在持锁期间一次性更新 `status.json`，避免触发多次报表刷新。三项分别记录 `ok` 和 `state`，失败时只记录异常类型。未执行的步骤为 `skipped`，对应 `ok` 为 `null`。

| 字段 | 状态含义 |
| --- | --- |
| `accounting` | `recorded` 已记账并通过核验，`verified` 已核验当日已有记录。失败时跳过推送和缓存维护。 |
| `delivery` | `quiet` 无需推送，`sent` 接口确认，`duplicate` 已有成功回执。遇到 `attempted` 或 `unconfirmed` 必须先核实，不自动重发。 |
| `cache` | `merged` 已合并，`not_due` 新增不足五日，`failed` 维护失败。推送异常不妨碍已记账行情的维护。 |

顶层 `ok` 和服务退出码反映记账、推送是否完成。仅缓存失败时保留这两项结果并在日志中记录维护告警。策略实验室的收盘失败提示只看 `accounting.ok`，旧版文件回退到顶层 `ok`。核验模式单独写 `audit.json`。排查时保留原状态文件和回执，避免手工改写触发下游。

## 查询和停用

以下命令在云端执行。先检查最新成功日期、是否发生补记，再查看动作或送达情况。运行中的 oneshot 服务会显示 activating，结束后显示 inactive，周期由 timer 保持。任务状态 `quiet` 表示静默，`sent` 表示飞书接口确认，`duplicate` 表示同日已成功发送，`holiday` 表示休市。

```bash
systemctl list-timers aistock4a-paper7.timer --no-pager
systemctl show aistock4a-paper7.service -p Result -p ExecMainStatus -p MemoryPeak
sudo journalctl -u aistock4a-paper7.service -n 30 --no-pager
sudo cat /var/lib/aistock4a-paper7/paper7/status.json
sudo cat /var/lib/aistock4a-paper7/paper7/today.md
sudo ls -l /var/lib/aistock4a-paper7/paper7/delivery/
```

如需暂停，停用下列独立定时器即可。若当次任务也须中止，再停止同名 service。不得清空账本或回执。恢复前确认本机旧的定时任务未重复启动。

```bash
sudo systemctl disable --now aistock4a-paper7.timer
sudo systemctl enable --now aistock4a-paper7.timer
```

## 发布边界

从项目根目录运行 `.venv/bin/python -B deploy/paper7/bundle.py /private/tmp/paper7-new.tar.gz` 生成白名单增量包。仅首次迁移、且目标账本为空时使用 `--seed`，其中只含模拟收盘切片与沪深 300 历史日历。初次部署另需校验完整日线文件。服务器使用 Python 3.12 和独立环境中的 duckdb 2.0.1。校验 `SHA256SUMS`，仅更新模拟目录下的代码和同名 systemd 单元。常规实盘发布脚本不用于模拟部署。变更冻结的策略文件或本金时，版本校验会阻止旧账继续推进，要先完成兼容性验证或新建账本。

`jobs.paper_cloud --audit` 只在与已冻结记录同一交易日核对独立数据和信号，禁止发送。正式任务使用 `--deliver`，只允许在专用数据路径运行。投递测试须隔离网络，拦截传输层返回模拟回执，不发送虚构操作。禁止将实际配置复制到开发环境。

## 策略实验室和 10 万跟随仓

官网从「研究与跟踪 → 策略实验室」进入，移动端点「全部功能」。页面路径为 `/static/strategy-lab.html`。三个模拟账户共用一份只读投影。管理员可查看，未登录和普通用户无权读取。访问页面不触发计算、推送或交易。

- 两套 100 万对照账户沿用原账本。10 万跟随仓于 2026-12-22 建立，初始空仓。每日首次确认后记录在 `paper7/follow/<日期>.json`，开盘暂记保存在 `paper7/open/<日期>.json`。首日收盘前由开户参数展示初始余额。
- 飞书投递模块在原回执增加 `valid_for` 和 `combo_orders`，只记录消息正文前三条中属于一席组合的趋势或埋伏候选。共用买点只记一次，基准独有、未显示、历史补记、无回执和发送未确认的候选都不会开仓。每次投递仍按原有规则去重。首轮缺回执时等同日重试。
- 跟随仓按独立净值、可用现金、整手、冲击限额和回撤约束计算实际股数，沿用一席组合的退出与减仓规则。三本账的持仓和成交可能不同。买入不追单，卖出无法成交则继续等待。模拟费率和涨跌停判断是估算，15% 是风控阈值。
- `aistock4a-lab.path` 监听盘后任务写入的 `paper7/status.json`。定时器在工作日北京时间 09:31、09:36、10:00、14:00、22:25 检查。有当日计划才申请开盘报价，全部相关报价有效后一次性暂记，重跑直接读取暂记。盘后用冻结日线核对并代替暂记，成交差异标注在每日决策。开盘行情不完整则保留上次确认状态等候核对。
- 通过 `aistock4a-lab.service` 运行 `jobs.paper_lab`。该任务没有飞书凭据，收盘切片挂载只读。需预先创建 `/var/lib/aistock4a-lab`，属主和属组为 `aistockpaper:www-data`，模式 2750。导出文件 `report.json` 模式 0640，写入后原子替换。原始账本不得放入静态目录。
- 在原 HTTPS 站点的 server 内包含 `deploy/paper7/lab.nginx.conf`，依赖 Nginx auth_request 模块和现有管理员接口。内部子请求固定使用 GET，只检查鉴权状态。发布时核对线上首页差异，单独更新 `frontend/index.html` 的导航和 `frontend/strategy-lab.{html,css,js}`。无需重启实盘后端。
- 仅重建报表时使用 `sudo systemctl start aistock4a-lab.service`。查看 `systemctl status aistock4a-lab.path aistock4a-lab.timer` 以及 `sudo journalctl -u aistock4a-lab.service -n 20`。临时停用跟随展示任务可停用该 path 和 timer，保留原盘后任务与全部历史账本。检查页面时禁用真实投递测试。
