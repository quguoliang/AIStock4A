# 风险过滤仓与分歧过滤仓

策略实验室的两个独立过滤对照账户（均不改动原模拟账本、不发飞书推送、不进入 10 万跟随仓）：

1. **风险过滤仓**（第 4 账户，版本 `early-filter-v1`）：本金 100 万元，自 2026-12-22 起记录。
2. **分歧过滤仓**（第 5 账户，版本 `early-tail-v1`）：本金 100 万元，自 2026-12-25 起记录，仅依据截至信号日收盘的前复权日线判定「当日炸板」或「近 3 日涨停且今日未封板并伴随放量 ≥ 2.0 倍 / 振幅 ≥ 8.0% / 上影 ≥ 3.0%」（`post_zt_div`）。优先复用同日正式风险报告中的 `tail_risk`，未覆盖或无报告时直接用同花顺盘后前复权日线补算；日线不足 21 日或行情异常时按原规则处理。

两个账户均在开户前一交易日的一席埋伏组合为全现金、零持仓、无待买信号时启动；若起点变化，任务会停止发布，不会回填起点之前的买卖。

## 对照约定

- 使用原组合冻结的盘后切片、趋势优先级、埋伏周名额、整手、费用、成交限制、仓位和退出规则。独立核算资金。首次拦截前逐项核对两本账。在原规则允许的计划中，只对新买入做筛选，不回收已使用的周名额。
- 只接收同日 16 时后、已生成的 `risk-1` 正式评测。未列入报告的候选尝试当晚补评。五类均有分值、关键资料齐全、完整度至少 80%、风险至少 60 分且分级为高风险时跳过。预览、已过期、资料不全或事后补记都不触发拦截。每日决定只写一次，重试不使用新资料改写旧决定。
- 过滤仓计划在次日开盘按原规则模拟成交，盘后读取冻结日线确认。原组合确实买入，且单独取消该笔拦截后过滤仓也能成交的买点才进入直接归因。原组合整笔退出后按含减仓和费用的盈亏统计避损、错过利润。持仓变化、后续资金再投入等综合影响看净值和最大回撤差。
- 以复权开盘价为基准，观察含买入日的 20 个交易日收盘。跌幅达到 15% 或至少连续两个开盘受跌停限制计入重挫，涨幅达到 20% 计入大涨，两者可重叠。开盘能否卖出按原模拟引擎估计，不还原盘中盘口。两项分母分别为原组合所有可观察的重挫和大涨买点。行情有缺口、未满期或信号事后补记的买点不纳入这两项比例。单笔跌幅和账户回撤分别统计。
- 只有获得真实前瞻样本后才评价效果。需同时查看评分覆盖、完整样本数量、原组合与过滤仓各自的收益和回撤。缺少样本时保持空值。不要用演练结果评估收益。

## 运行与隔离

服务 `aistock4a-filter.service` 使用原模拟的 Python 和引擎，原模拟目录以只读方式挂载。`aistock4a-filter.path` 监听原模拟的 `status.json`，另由 `aistock4a-filter.timer` 在工作日北京时间 21:25 和 22:35 复核。任务只加载行情、证券名称和日历，不加载交易或推送凭据。无须启动原模拟任务。

- 代码在 `/opt/aistock4a-filter/backend`，包含 `filter_lab/*.py`、`integrity.py`、`risk_review` 下的 `__init__、scoring、sources` 和 `datasource` 下的 `__init__、base、fallback、hithink、nethttp、netproxy、tencent` 模块。引擎从只读的 `/opt/aistock4a-paper7/backend` 引入。
- 数据根目录为 `/var/lib/aistock4a-filter`。私有目录 `private` 属主 `aistockpaper:aistockpaper`，权限 0700，逐日记录分别独立存放在 `sessions`（`early-filter-v1`）和 `tail_sessions`（`early-tail-v1`）。发布目录 `public` 属主 `aistockpaper:www-data`，权限 2750，仅原子替换 `comparison.json`（顶层保留 `early-filter-v1`，附加 `tail_guard` 字段），文件权限 0640。
- 在已有实验室认证片段的 HTTPS 站点中引入 `filter.nginx.conf`。`/api/strategy-filter` 复用管理员权限校验。页面先加载原三账户，再校验过滤仓日期和逐日对照净值。过滤仓缺失或不同步时保留原三账户展示。
- 前端包括 `frontend/strategy-lab.{html,js,css}`、`frontend/strategy-filter.js` 和首页实验室链接版本号。发布前逐文件核对线上差异，勿从混合工作区全量覆盖。部署不需要重启主应用，也不修改原模拟任务。

## 检查和停用

在仓库根目录执行以下测试。

```sh
(cd backend && ../.venv/bin/python -B -m unittest discover -s tests -p 'test_filter_lab.py')
(cd backend && ../.venv/bin/python -B -m unittest discover -s tests -p 'test_tail_guard.py')
node --test frontend/tests/strategy-filter.test.cjs
```

云端用 `systemctl status aistock4a-filter.path aistock4a-filter.timer` 查看调度，用 `sudo journalctl -u aistock4a-filter.service -n 20` 查看执行结果。单次任务完成后服务处于 inactive 状态是正常的，需核对 `Result=success`、最近结算日和页面展示。

如需停用，单独停用该 path 和 timer，保留独立账本。恢复备份中的实验室页面和首页入口，移除本站点对过滤仓片段的引用，检查 `nginx -t` 通过后平滑重载。保留原有实验室、风险评测与实盘配置。
