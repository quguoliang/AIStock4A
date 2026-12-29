# 分歧过滤＋动态止盈仓

独立模拟 100 万元，首个信号日为 2026-12-28。启动前校验上一交易日的分歧过滤仓为同本金、无持仓、无候选。每次只接受连续的已收盘交易日。共同候选复用分歧过滤仓已保存的判断，独有候选沿用相同的分歧过滤规则。

在原退出规则上增加一项保护。收盘浮盈达到 5% 后，若收盘涨幅降至此前最高收盘涨幅的一半或以下，计划在下一交易日开盘卖出余仓。停牌和开盘封跌停时顺延。原有清仓理由优先，只有新增理由实际成交才计入动态止盈笔数。

## 部署边界

- 在 `/opt/aistock4a-profit/backend/filter_lab/` 安装本项目 `backend/filter_lab` 里的六个 Python 文件，包括 `__init__.py`。保留原有 `/opt/aistock4a-filter` 和 `/opt/aistock4a-paper7` 的版本。新进程复用后者的 Python 环境。
- 由 `aistockpaper` 运行。新目录 `/var/lib/aistock4a-profit/private` 权限为 `0700`，`public` 属组为 `www-data`、权限为 `2750`。交易日账本只追加到 `private/profit_sessions/`。网页只读 `public/profit.json`。
- 安装此目录的服务、路径监视和定时器到 `/etc/systemd/system/`。首次运行先核对报表，再启用路径监视和定时器。原分歧报表更新即触发，工作日北京时间 21:35 和 22:45 补核。无需运行原模拟任务或发送消息。
- 将 `aistock4a-profit.conf` 放在 `/etc/nginx/snippets/`，在已有实验室管理员校验的站点内引入一次。备份站点与页面，运行 `nginx -t` 通过后平滑重载。仅发布 `frontend/strategy-lab.{css,js,html}`，最后替换 HTML。常规主站发布脚本不会安装这个独立服务。

## 验证与停用

```sh
systemctl show aistock4a-profit.service -p Result -p ExecMainStatus -p ReadWritePaths
systemctl is-active aistock4a-profit.path aistock4a-profit.timer
systemctl list-timers aistock4a-profit.timer
sudo -u www-data test -r /var/lib/aistock4a-profit/public/profit.json
sudo -u www-data test ! -x /var/lib/aistock4a-profit/private
```

未登录请求 `/api/strategy-profit` 应返回 401，写入请求应被拒绝。核对新报表与分歧报表的收盘日、每日对照净值和开户日。日期不一致时页面暂时隐藏新仓明细，原账户仍可查看。源记录或策略版本改变时先排查差异，保留原账本。

暂停自动结算只需停用 `aistock4a-profit.path` 和 `aistock4a-profit.timer`。需要撤下页面时先恢复三个页面文件，再移除新站点引入行，检查配置并平滑重载。保留新仓私有账本和已有账户数据。
