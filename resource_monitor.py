"""仅统计当前服务和本项目的持久化目录。"""

import shutil
import os
import psutil
from database import DB, MB
from screenshot_manager import managed_files


def usage(db=DB, capture_pid=None):
    def size(folder):
        total = 0
        for f in managed_files(db.root, folder):
            try:
                total += f.stat().st_size
            except OSError:
                continue
        return round(total / MB, 3)

    def rss(pid):
        try:
            return round(psutil.Process(pid).memory_info().rss / MB, 2) if pid else 0
        except psutil.Error:
            return None

    with db.tx() as c:
        counts = dict(c.execute("SELECT state,count(*) FROM screenshots GROUP BY state"))
        last = c.execute("SELECT value FROM metadata WHERE key='last_cleanup'").fetchone()
    storage = db.config["storage"]
    runtime = size(db.runtime)
    images = size(db.images)
    database = db.path.stat().st_size
    try:
        database += db.path.with_name(db.path.name + "-wal").stat().st_size
    except FileNotFoundError:
        pass
    database = round(database / MB, 3)
    free = shutil.disk_usage(db.root).free // MB
    warnings = []
    if database >= storage["database_warning_mb"]:
        warnings.append("数据库达到预警容量")
    if images >= storage["screenshot_warning_mb"]:
        warnings.append("任务截图达到预警容量，未清理受保护截图")
    if runtime >= db.config["cleanup"]["runtime_limit_mb"]:
        warnings.append("运行目录超过软上限")
    if free < storage["minimum_free_space_mb"]:
        warnings.append("磁盘可用空间不足")
    return dict(
        server_pid=os.getpid(),
        server_rss_mib=rss(os.getpid()),
        capture_pid=capture_pid,
        capture_rss_mib=rss(capture_pid),
        database_mib=database,
        runtime_mib=runtime,
        screenshots_mib=images,
        backup_mib=size(db.data / "backups"),
        free_mib=free,
        image_states=counts,
        warnings=warnings,
        last_cleanup=float(last[0]) if last else None,
    )
