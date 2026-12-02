"""Safe copy of the live SQLite database (a plain file copy could be incomplete). Keeps the newest 30."""
import os
import sqlite3
import time
from pathlib import Path

data = Path(os.environ['DATA_DIR'])
source = data / 'db.sqlite3'
if source.exists() and source.stat().st_size:
    folder = data / 'backups'
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / f'db-{time.strftime("%Y%m%d-%H%M%S")}.sqlite3'
    partial = target.with_suffix('.partial')
    src, dst = sqlite3.connect(source, timeout=30), sqlite3.connect(partial)
    src.backup(dst)
    result = dst.execute('PRAGMA integrity_check').fetchone()[0]
    src.close()
    dst.close()
    if result != 'ok':
        raise SystemExit(f'Backup failed its check: {result}')
    partial.rename(target)
    for old in sorted(folder.glob('db-*.sqlite3'))[:-30]:
        old.unlink()
    print(f'Backed up to {target}')
