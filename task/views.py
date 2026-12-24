import logging
import os
import sys

from apscheduler.schedulers.background import BackgroundScheduler
from django_apscheduler.jobstores import DjangoJobStore, register_events

logger = logging.getLogger('main')


def ping():
    logger.info('pong!!')


# 定时器
scheduler = BackgroundScheduler()
scheduler.configure(timezone='Asia/Shanghai')
_started = False


def start_scheduler():
    """启动后台调度器。

    django-apscheduler 新版本在 add_job 时会立即写 django_apscheduler_djangojob 表，
    因此只在真正提供服务（runserver）或显式设置 WEBMONITOR_START_SCHEDULER=1 时启动，
    避免 migrate / shell 等管理命令在表尚未创建时报错。
    """
    global _started
    if _started:
        return scheduler
    scheduler.add_jobstore(DjangoJobStore(), 'default')
    scheduler.add_job(func=ping,
                      trigger='interval',
                      minutes=1,
                      id='ping',
                      replace_existing=True)
    register_events(scheduler)
    scheduler.start()
    _started = True
    logger.info('调度器已启动')
    # 稍后恢复任务：此刻可能是「task.utils.scheduler -> task.views」的循环导入过程中，
    # 等模块加载完成后再统一按数据库任务状态注册定时任务
    import threading

    timer = threading.Timer(1.0, _restore_jobs)
    timer.daemon = True
    timer.start()
    return scheduler


def _restore_jobs():
    """按数据库里的任务状态重新注册活跃任务，保证重启后定时任务不丢失。"""
    try:
        from task.models import RSSTask, Task, TaskStatus
        from task.utils.scheduler import add_job
        for status in TaskStatus.objects.all():
            if status.task_status != 0:
                continue
            try:
                if status.task_type == 'html':
                    task = Task.objects.get(pk=status.task_id)
                    add_job(task.id, task.frequency)
                elif status.task_type == 'rss':
                    rss_task = RSSTask.objects.get(pk=status.task_id)
                    add_job(rss_task.id, rss_task.frequency, 'rss')
            except Exception as e:  # noqa: BLE001
                logger.warning('恢复定时任务 task_%s 失败: %r', status.task_id, e)
    except Exception as e:  # noqa: BLE001
        logger.warning('恢复定时任务跳过: %r', e)


def _should_autostart():
    if os.environ.get('WEBMONITOR_START_SCHEDULER') == '1':
        return True
    return any(arg in ('runserver', 'runfcgi') for arg in sys.argv[1:])


if _should_autostart():
    try:
        start_scheduler()
    except Exception as e:  # noqa: BLE001
        logger.error('调度器启动失败: %r', e)
