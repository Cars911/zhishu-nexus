"""把 ``data/users.json`` 的用户平滑迁移到 SQLite（SQLAlchemy User 表）。

用法（在 ai-backend 目录下，使用系统 Python 3.12）::

    python -m migrations.migrate_users_json                 # 迁移 + 自动校验
    python -m migrations.migrate_users_json --dry-run      # 只预校验，不写盘
    python -m migrations.migrate_users_json --verify      # 只比对现有库与 JSON
    python -m migrations.migrate_users_json --force       # 允许覆盖已有差异记录
    python -m migrations.migrate_users_json --db /tmp/x.db

安全约束：
* 写入在单个事务内完成，任何异常整批回滚；
* 迁移前若目标库已存在，先做文件备份；
* 幂等：重复执行不会产生重复行，也不会改动已一致的记录；
* 逐条比对，任何字段不一致都会在校验阶段暴露；
* 不删除 JSON 源文件（保留回滚能力）。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from models import Base, User  # noqa: E402
import user_store  # noqa: E402

DEFAULT_JSON = user_store.DEFAULT_USERS_FILE
DEFAULT_DB = user_store.DEFAULT_DB_PATH
BACKUP_DIR = Path(__file__).resolve().parent / "backups"


class MigrationError(RuntimeError):
    """预校验或一致性校验失败。"""


def load_payload(json_path: Path) -> dict[str, dict[str, Any]]:
    """读取并预校验 JSON，任何脏数据都在写库之前拦下。"""
    try:
        raw = json.loads(Path(json_path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise MigrationError(f"找不到用户文件：{json_path}") from exc
    except (ValueError, OSError) as exc:
        raise MigrationError(f"用户文件不是合法 JSON：{exc}") from exc

    if not isinstance(raw, dict):
        raise MigrationError("用户文件顶层必须是 {username: record} 对象")

    payload: dict[str, dict[str, Any]] = {}
    seen_uids: dict[str, str] = {}
    for username, record in raw.items():
        if not isinstance(username, str) or not username.strip():
            raise MigrationError(f"非法用户名：{username!r}")
        if not isinstance(record, dict):
            raise MigrationError(f"用户 {username!r} 的记录不是对象")
        uid = str(record.get("uid") or "")
        if uid:
            if len(uid) > 20:
                raise MigrationError(f"用户 {username!r} 的 uid 过长：{uid[:30]!r}")
            if uid in seen_uids:
                raise MigrationError(
                    f"uid 重复：{seen_uids[uid]!r} 与 {username!r} 都是 {uid!r}"
                )
            seen_uids[uid] = username
        payload[username] = record
    return payload


def _canonical(username: str, record: dict[str, Any]) -> dict:
    """用模型做一次往返，得到与数据库行完全可比的字典。"""
    return User.from_record(username, record).to_record()


def migrate_payload(
    session: Session,
    payload: dict[str, dict[str, Any]],
    *,
    force: bool = False,
) -> dict[str, int]:
    """在调用方的事务里幂等写入。调用方负责 commit / rollback。"""
    existing = {
        row.username: row
        for row in session.execute(select(User)).scalars().all()
    }
    stats = {"inserted": 0, "skipped": 0, "updated": 0, "total": len(payload)}

    for username, record in payload.items():
        expected = _canonical(username, record)
        row = existing.get(username)
        if row is None:
            session.add(User.from_record(username, record))
            stats["inserted"] += 1
        elif row.to_record() == expected:
            stats["skipped"] += 1
        elif not force:
            raise MigrationError(
                f"用户 {username!r} 在库中已存在且内容不一致；"
                "如需覆盖请加 --force"
            )
        else:
            row.apply_record(record)
            stats["updated"] += 1
    return stats


def verify_database(session: Session, payload: dict[str, dict[str, Any]]) -> dict[str, int]:
    """逐字段比对库内记录与 JSON，返回统计。"""
    rows = {
        row.username: row.to_record()
        for row in session.execute(select(User)).scalars().all()
    }
    extra = sorted(set(rows) - set(payload))
    missing = sorted(set(payload) - set(rows))
    if extra or missing:
        raise MigrationError(f"用户集合不一致，库中多出={extra}，库中缺少={missing}")

    mismatched = [
        username
        for username, record in payload.items()
        if rows[username] != _canonical(username, record)
    ]
    if mismatched:
        raise MigrationError(f"字段内容不一致的用户：{mismatched[:10]}")
    return {"total": len(rows), "mismatched": 0}


def _backup_db(db_path: Path) -> Path | None:
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    target = BACKUP_DIR / f"{db_path.name}.{stamp}.bak"
    shutil.copy2(db_path, target)
    return target


def run(
    json_path: Path = DEFAULT_JSON,
    db_path: Path = DEFAULT_DB,
    *,
    dry_run: bool = False,
    verify_only: bool = False,
    force: bool = False,
) -> dict:
    payload = load_payload(json_path)
    print(f"[预校验] JSON={json_path} 用户数={len(payload)}，uid/字段检查通过")

    if dry_run:
        print("[dry-run] 未写入任何数据")
        return {"total": len(payload), "inserted": 0, "skipped": 0, "updated": 0}

    if not verify_only:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        backup = _backup_db(db_path)
        if backup:
            print(f"[备份] 已备份现有数据库 -> {backup}")

    target_engine = user_store.build_engine(f"sqlite:///{Path(db_path).as_posix()}")
    Base.metadata.create_all(target_engine)

    if verify_only:
        with Session(target_engine) as session:
            result = verify_database(session, payload)
        print(f"[校验] 库中 {result['total']} 条，逐字段比对全部一致")
        return result

    with Session(target_engine) as session:
        try:
            stats = migrate_payload(session, payload, force=force)
            session.commit()
        except Exception:
            session.rollback()
            raise
    print(
        f"[迁移] 新增={stats['inserted']} 跳过(已一致)={stats['skipped']} "
        f"更新={stats['updated']} 合计={stats['total']}"
    )

    with Session(target_engine) as session:
        result = verify_database(session, payload)
    print(f"[校验] 库中 {result['total']} 条，逐字段比对全部一致")
    target_engine.dispose()
    return {**stats, "verified": result["total"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="users.json -> SQLite 迁移")
    parser.add_argument("--json", dest="json_path", type=Path, default=DEFAULT_JSON)
    parser.add_argument("--db", dest="db_path", type=Path, default=DEFAULT_DB)
    parser.add_argument("--dry-run", action="store_true", help="只预校验，不写盘")
    parser.add_argument("--verify", action="store_true", help="只校验现有库")
    parser.add_argument("--force", action="store_true", help="覆盖已有差异记录")
    args = parser.parse_args(argv)

    try:
        run(
            args.json_path,
            args.db_path,
            dry_run=args.dry_run,
            verify_only=args.verify,
            force=args.force,
        )
    except MigrationError as exc:
        print(f"[失败] {exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        print("[完成] 预校验通过，未改动数据库")
    else:
        print("[完成] SQLite 已成为用户数据的唯一真实来源；JSON 保留作回滚备份")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
