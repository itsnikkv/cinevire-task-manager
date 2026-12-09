"""Prevent duplicate processes using the same database on one host."""
from pathlib import Path
import os

def acquire(db):
    lock=Path(str(db)+'.lock');f=open(lock,'a+b');f.seek(0,2)
    if not f.tell():f.write(b'0');f.flush()
    f.seek(0)
    try:
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError:
        f.close();raise SystemExit('Another bot process is using this database. Stop it first.')
    return f
