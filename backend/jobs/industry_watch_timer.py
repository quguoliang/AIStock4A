"""独立日程入口，仅处理行业追踪任务，与 Web 调度共用自然日去重记录。"""
from __future__ import annotations

from datetime import datetime
import os


def main():
    import env_loader
    env_loader.load_env()
    if os.getenv("SCHEDULER_ENABLED", "").strip().lower() not in ("1", "true", "yes"):
        return
    from scheduler import calendar
    from scheduler.core import Scheduler

    scheduler = Scheduler()
    if scheduler.dry_run:
        return
    job = scheduler._all_defs()["industry_watch"]
    if job.get("custom") or job["job_type"] != "industry_watch":
        raise RuntimeError("行业追踪任务被同名自定义任务覆盖")
    now = datetime.now(calendar.CN_TZ)
    if not scheduler._due_today(job["cron"], now):
        return
    result = scheduler._run("industry_watch")
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
