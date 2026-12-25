# 个股风险评测

本模块改编自 [imdodd/AIStock4A 的买点评测](https://github.com/imdodd/AIStock4A/commit/683542a237a000b6b264b21d63843baaec35eb4f)。
参考 risk_analysis.py 的五类信号、单维封顶和等级分界，保留项目 [许可证](../../LICENSE)。
入选只表示来源名单包含该标的。评测不控制交易、实盘提醒、模拟组合和跟随仓。

## 部署边界

- 将 `backend/risk_review/` 放在 `/opt/aistock4a-risk/risk_review/`，以官网 Python 环境从 `/opt/aistock4a/backend` 执行。系统单元设置独立的 PYTHONPATH、ASTOCK_DATA_DIR 和时区。
- `/var/lib/aistock4a-risk/public` 目录为 aistock:www-data、模式 2750，私有目录 `private` 为 aistock:aistock、模式 0700。public 仅供受认证的 nginx 别名读取，不应映射为公开静态目录。private 保存网络缓存、写锁和投递标记。
- 系统服务对官网文件系统只读，不能访问策略实验室和模拟账户目录。仅允许写入上述两个独立目录。当前输入适配官网文件存储，若切换为数据库主读，应先适配持仓源再启用。
- 官网增加 `frontend/risk-review.{html,css,js}` 和首页入口。站点引入 `risk.nginx.conf`，先用 `nginx -t` 校验再平滑加载。接口通过站内管理员鉴权，仅对日期和预览名提供读取。没有写接口。
- 安装同目录 service 和 timer 后执行 `systemctl daemon-reload` 与 `systemctl enable --now aistock4a-risk.timer`。暂停新报告只需停用该定时器。历史报告独立保存，不应删除。
- 回退入口时按当前版本撤回新增导航与风险链接，移除专用 nginx include 并重新校验加载。无需重启官网、实盘监控或模拟账户。

## 报告生命周期

交易日北京时间 17:15 生成（留足龙虎榜与盘后数据发布窗口）。19:15 再检查一次，已发布的正式报告不会重新采集或覆盖。
运行前后比对行情批次、关注池、持仓代码与异动数据。跨日、输入变化、行情覆盖低于 80% 时停止发布，保留上一期。
公告和财报以实际披露日为上限。当前估值、新闻与异动仅作为当日背景。首期 `--preview` 只接受前一交易日行情和生成时持仓，不加入历史，也不能推送。
报告中的买点可以来自此前交易日，页面同时展示信号日和评测日。原始日线和交易引擎不接收评测结果。

每个维度最高 20 分，已识别总分 30 分起中风险，60 分起高风险。资料完整度为五维观测比例的平均数，和已触发风险分分开显示。近两段各 20 个交易日的均价用成交金额除以成交股数，若单位或复权口径异常则不计。可选筹码数据路径为 `reports/chips/YYYY-MM-DD/<code>.json`，字段为 code、date、profit_rate 和 concentration90，后二者均使用百分数。缺失时不推算。
持仓趋势取最近 20 个正式评测日内实际持有的记录，评测日期菜单可查看已归档的每日明细。

## 提醒与检查

`RISK_FEISHU=0` 保持风险摘要仅在站内预览。只有明确要求启用额外风险提醒时，才将该独立单元环境变量改为 1。启用后只向现有飞书通道发送资料较齐且新进入高风险区间的持仓摘要。发送前独占登记，单个交易日最多一条，结果不明不重投。与模拟账户送达回执完全分开。

```sh
systemctl list-timers aistock4a-risk.timer
journalctl -u aistock4a-risk.service --since today
node --test frontend/tests/risk-review.test.cjs
cd backend && ../.venv/bin/python -B -m unittest discover -s tests -p test_risk_review.py
```

验收时未登录访问 `/api/risk-review` 和分日报告都应拒绝。开启持仓隐私时默认不加载报告。若当天上游未就绪，查看上次报告日期及单元日志，避免用今天的资料回填历史。
