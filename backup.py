"""Consistent SQLite backups including WAL; local 14-day retention."""
import os, sqlite3, time, sys
from pathlib import Path
from datetime import datetime, timezone, timedelta

def backup():
    source=Path(os.getenv('DB_PATH','data/tasks.sqlite3')); folder=Path('backups');folder.mkdir(exist_ok=True)
    if not source.exists():return
    now=datetime.now(timezone.utc);target=folder/('tasks-'+now.strftime('%Y%m%d-%H%M%S')+'.sqlite3');tmp=target.with_suffix('.tmp')
    src=sqlite3.connect(source,timeout=30);dst=sqlite3.connect(tmp)
    try:
        src.backup(dst)
        if dst.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RuntimeError('Backup integrity check failed')
    finally:dst.close();src.close()
    tmp.replace(target)
    for p in folder.glob('tasks-*.sqlite3'):
        if p.stat().st_mtime<(now-timedelta(days=14)).timestamp():p.unlink()
    print('Backup complete:',target.name,flush=True)
if __name__=='__main__':
    while True:
        try:backup()
        except Exception as e:print('Backup error:',type(e).__name__,flush=True)
        if '--loop' not in sys.argv:break
        time.sleep(86400)
