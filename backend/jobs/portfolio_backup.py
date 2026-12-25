"""本机私有业务备份。只读 SQLite 在线快照和白名单，不包含环境变量及通知密钥。"""
import json
import os
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import date
from pathlib import Path

SIGNATURE = b"AIStock4A-daily-v1"
FOLDERS = ("portfolio", "alerts", "tracking", "signal_history", "calendar")


def verify(archive):
    with zipfile.ZipFile(archive) as z:
        if z.comment != SIGNATURE or z.testzip() is not None:
            raise ValueError("归档校验失败")
        if not isinstance(json.loads(z.read("portfolio/holdings.json")), list):
            raise ValueError("持仓清单格式异常")
        return len(z.namelist())


def create(root, day, database=None):
    root = Path(root)
    folder = root/"health"/"backups"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.resolve().parent.parent != root.resolve():
        raise ValueError("备份目录异常")
    target = folder/("portfolio-"+date.fromisoformat(day).isoformat()+".zip")
    if target.exists():
        return verify(target)
    with tempfile.TemporaryDirectory(dir=folder) as work:
        tmp = Path(work)/"new.zip"
        with zipfile.ZipFile(tmp, "x", compression=zipfile.ZIP_DEFLATED) as z:
            z.comment = SIGNATURE
            for name in FOLDERS:
                for p in sorted((root/name).rglob("*.json")):
                    rel = p.relative_to(root)
                    if ("backup" in rel.parts or any(x.startswith(".") for x in rel.parts)
                            or p.is_symlink() or p.resolve() != root.resolve()/rel):
                        continue
                    z.write(p, rel.as_posix())
            if database and database != ":memory:":
                db = Path(database).resolve()
                if db.is_file():
                    copy = Path(work)/"astock.db"
                    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as src, \
                            closing(sqlite3.connect(copy)) as dest:
                        src.backup(dest)
                        if dest.execute("PRAGMA quick_check").fetchone() != ("ok",):
                            raise ValueError("SQLite 备份校验失败")
                    z.write(copy, "astock.db")
        os.chmod(tmp, 0o600)
        count = verify(tmp)
        # 只新增，绝不替换已有同日归档。
        os.link(tmp, target)
    # 仅轮换此任务的归档，不清理业务原件或用户自行制作的备份。
    for old in sorted(folder.glob("portfolio-????-??-??.zip"))[:-14]:
        if old.is_file() and not old.is_symlink() and zipfile.is_zipfile(old):
            with zipfile.ZipFile(old) as z:
                owned = z.comment == SIGNATURE
            if owned:
                old.unlink()
    return count
