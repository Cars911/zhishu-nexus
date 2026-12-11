"""用户数据的 SQLAlchemy Session 存储层（数据库层，独立模块）。

隔离边界
--------
* 不改动、不覆盖既有 ``database.py``（原生 sqlite3，管 conversations 等表）；
* 使用独立的 SQLite 文件 ``data/users.db``，可用 ``USERS_DATABASE_URL`` 覆盖；
* 所有读写都经 ``sqlalchemy.orm.Session``，JSON 只作为一次性迁移来源。

测试兼容
--------
存量测试会把 ``auth.USERS_FILE`` monkeypatch 到临时 ``users.json``。为了不修改
那些测试（也不碰 conftest.py），这里保留一条**仅在重定向时生效**的窄适配层：
为该临时路径分配一台独立的 ``sqlite:///:memory:`` 引擎，把 JSON 作为种子灌入，
读写仍走 Session，并在写回时镜像到该 JSON 文件。生产路径（默认 users.json）
永远不会读 JSON，只读 SQLite。

并发保护
--------
``WRITE_LOCK`` 是可重入锁，跨 ``load -> modify -> save`` 串行化写流程；
数据库层另有 username / uid 唯一约束兜底，冲突抛 ``DuplicateUserError``。
"""
from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from dotenv import load_dotenv
from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from models import Base, User

BASE_DIR = Path(__file__).parent
DEFAULT_USERS_FILE = BASE_DIR / "data" / "users.json"
DEFAULT_DB_PATH = BASE_DIR / "data" / "users.db"

load_dotenv(BASE_DIR / ".env")

DATABASE_URL = (
    os.getenv("USERS_DATABASE_URL", "").strip()
    or f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"
)

# 跨 load/modify/save 的写流程锁；RLock 允许同一线程内嵌套调用。
WRITE_LOCK = threading.RLock()
_JSON_MIRROR_LOCK = threading.Lock()
_INIT_LOCK = threading.RLock()

_LEGACY_ENGINES: dict[str, Engine] = {}
_SESSION_FACTORIES: dict[int, sessionmaker] = {}
_INITIALIZED: set[int] = set()


class DuplicateUserError(Exception):
    """唯一约束冲突（username 或 uid 重复）。"""


def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    """SQLite 连接级设置：外键 + 写锁等待 + WAL（内存库会返回 memory，无害）。"""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.execute("PRAGMA journal_mode=WAL")
    finally:
        cursor.close()


def build_engine(url: str | None = None, *, memory: bool = False) -> Engine:
    """构造一台 SQLAlchemy 引擎。memory=True 时返回独立 ``sqlite:///:memory:``。"""
    target_url = url or DATABASE_URL
    if memory:
        target_url = "sqlite:///:memory:"
        engine = create_engine(
            target_url,
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
    else:
        if target_url.startswith("sqlite:///") and not target_url.endswith(":memory:"):
            raw_path = target_url[len("sqlite:///") :]
            if raw_path and raw_path != ":memory:":
                Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            target_url,
            connect_args={"check_same_thread": False},
            pool_pre_ping=True,
            future=True,
        )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    return engine


def build_memory_engine() -> Engine:
    """给测试用：一台全新的、与其他状态完全隔离的内存 SQLite 引擎。"""
    return build_engine(memory=True)


# 生产引擎（懒初始化，避免在模块导入期就写磁盘）。
engine: Engine = build_engine()
SessionLocal: sessionmaker = sessionmaker(
    bind=engine, expire_on_commit=False, autoflush=False, future=True
)
_SESSION_FACTORIES[id(engine)] = SessionLocal


def session_factory_for(target: Engine) -> sessionmaker:
    with _INIT_LOCK:
        factory = _SESSION_FACTORIES.get(id(target))
        if factory is None:
            factory = sessionmaker(
                bind=target, expire_on_commit=False, autoflush=False, future=True
            )
            _SESSION_FACTORIES[id(target)] = factory
        return factory


def _read_json(path: Path) -> dict:
    """迁移/测试种子读取：文件缺失或损坏一律视为空，绝不抛到业务层。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def atomic_write_json(path: Path, data: dict) -> None:
    """原子写 JSON（仅测试兼容态的镜像输出使用）。"""
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    with _JSON_MIRROR_LOCK:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, target)


def seed_from_json(target: Engine, *, json_path: Path | None = None) -> int:
    """把 JSON 种子全量灌入指定引擎（仅在表为空时生效，返回写入条数）。"""
    data = _read_json(json_path or DEFAULT_USERS_FILE)
    with session_scope(target, write=True) as session:
        count = session.query(User).count()
        if count:
            return 0
        inserted = 0
        for username, record in data.items():
            if isinstance(record, dict):
                session.add(User.from_record(username, record))
                inserted += 1
    return inserted


def init_db(bind: Engine | None = None, *, auto_seed: bool = True) -> Engine:
    """建表；首次访问生产库时自动从 users.json 完成一次平滑迁移。"""
    target = bind or engine
    key = id(target)
    with _INIT_LOCK:
        if key not in _INITIALIZED:
            Base.metadata.create_all(target)
            _ensure_profile_columns(target)
            _INITIALIZED.add(key)
            if auto_seed and target is engine and DEFAULT_USERS_FILE.exists():
                seed_from_json(target)
    return target


@contextmanager
def session_scope(bind: Engine | None = None, *, write: bool = False) -> Iterator[Session]:
    """Session 上下文：写事务自动 commit，异常自动 rollback。"""
    target = init_db(bind)
    session: Session = session_factory_for(target)()
    try:
        if write:
            with WRITE_LOCK:
                yield session
                session.commit()
        else:
            yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _is_production_path(path: Path) -> bool:
    try:
        return Path(path).resolve() == DEFAULT_USERS_FILE.resolve()
    except OSError:
        return False


def _legacy_engine(path: Path) -> Engine:
    """测试态：为被重定向的 USERS_FILE 分配独立内存库，并以 JSON 作种子。"""
    key = str(Path(path))
    with _INIT_LOCK:
        target = _LEGACY_ENGINES.get(key)
        if target is None:
            target = build_memory_engine()
            Base.metadata.create_all(target)
            _SESSION_FACTORIES[id(target)] = sessionmaker(
                bind=target, expire_on_commit=False, autoflush=False, future=True
            )
            _LEGACY_ENGINES[key] = target
            _INITIALIZED.add(id(target))
            with session_scope(target, write=True) as session:
                for username, record in _read_json(path).items():
                    if isinstance(record, dict):
                        session.add(User.from_record(username, record))
        return target


def _resolve_engine(users_file: Path | None, bind: Engine | None) -> Engine:
    if bind is not None:
        return bind
    path = Path(users_file) if users_file is not None else DEFAULT_USERS_FILE
    return engine if _is_production_path(path) else _legacy_engine(path)


def load_users(users_file: Path | None = None, *, bind: Engine | None = None) -> dict:
    """Session 查询全部用户，返回 ``{username: record}``（结构不变）。"""
    target = _resolve_engine(users_file, bind)
    with session_scope(target) as session:
        rows = session.execute(select(User).order_by(User.id)).scalars().all()
        return {row.username: row.to_record() for row in rows}


def find_by_username(
    username: str, users_file: Path | None = None, *, bind: Engine | None = None
) -> Optional[dict]:
    """按 username 做单行 Session 查询。"""
    if not username:
        return None
    target = _resolve_engine(users_file, bind)
    with session_scope(target) as session:
        row = session.execute(
            select(User).where(User.username == username)
        ).scalars().first()
        return row.to_record() if row else None


def find_by_uid(
    uid: str, users_file: Path | None = None, *, bind: Engine | None = None
) -> Optional[dict]:
    """按业务 uid 做单行 Session 查询，返回含 ``username`` 的记录。"""
    if not uid:
        return None
    target = _resolve_engine(users_file, bind)
    with session_scope(target) as session:
        row = session.execute(select(User).where(User.uid == uid)).scalars().first()
        return {**row.to_record(), "username": row.username} if row else None


def uid_exists_db(uid: str, *, bind: Engine | None = None) -> bool:
    """uid 占用检查（Session EXISTS 查询）。"""
    return find_by_uid(uid, bind=bind) is not None


def _replace_all(session: Session, users: dict) -> None:
    """事务内 upsert：保留既有行主键，删掉已不存在的用户。"""
    existing = {
        row.username: row
        for row in session.execute(select(User)).scalars().all()
    }
    kept: set[str] = set()
    for username, record in users.items():
        if not isinstance(record, dict):
            continue
        uname = str(username)
        kept.add(uname)
        row = existing.get(uname)
        if row is None:
            session.add(User.from_record(uname, record))
        else:
            row.apply_record(record)
    for uname, row in existing.items():
        if uname not in kept:
            session.delete(row)


def save_users(
    users: dict,
    users_file: Path | None = None,
    *,
    bind: Engine | None = None,
) -> None:
    """事务化写回用户表；唯一约束冲突转成 DuplicateUserError。"""
    path = Path(users_file) if users_file is not None else DEFAULT_USERS_FILE
    target = _resolve_engine(path, bind)
    try:
        with session_scope(target, write=True) as session:
            _replace_all(session, users)
    except IntegrityError as exc:
        raise DuplicateUserError(f"用户名或 uid 已存在：{exc.orig}") from exc

    # 仅测试态（USERS_FILE 被重定向）才镜像 JSON，生产库不回写 JSON。
    if bind is None and not _is_production_path(path):
        atomic_write_json(path, users)


def count_users(
    users_file: Path | None = None, *, bind: Engine | None = None
) -> int:
    target = _resolve_engine(users_file, bind)
    with session_scope(target) as session:
        return int(session.query(User).count())


_PROFILE_COLUMNS = (
    # create_all 只建表不改表：线上 users.db 是迁移前建的，必须显式补列，
    # 否则读个人资料会直接 no such column。
    ("nickname", "nickname VARCHAR(64) NOT NULL DEFAULT ''"),
    ("avatar_url", "avatar_url TEXT NOT NULL DEFAULT ''"),
)


def _ensure_profile_columns(bind: Engine) -> None:
    """给老库补 ``nickname`` / ``avatar_url`` 两列（幂等）。"""
    try:
        with bind.connect() as conn:
            existing = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(users)")}
            if not existing:
                return
            for name, ddl in _PROFILE_COLUMNS:
                if name not in existing:
                    conn.exec_driver_sql(f"ALTER TABLE users ADD COLUMN {ddl}")
            conn.commit()
    except Exception:  # pragma: no cover - 迁移失败不该把服务打挂
        import logging

        logging.getLogger(__name__).warning("users 表补列失败", exc_info=True)


def update_profile(
    username: str,
    *,
    nickname: str | None = None,
    avatar_url: str | None = None,
    users_file: Path | None = None,
) -> dict:
    """更新昵称 / 头像并返回更新后的记录；用户不存在抛 ``KeyError``。

    只改传入的字段：``nickname=None`` 表示不动昵称，``avatar_url=""`` 表示清空头像。
    """
    target = _resolve_engine(users_file, None)
    with session_scope(target, write=True) as session:
        row = session.execute(select(User).where(User.username == username)).scalars().first()
        if row is None:
            raise KeyError(username)
        if nickname is not None:
            row.nickname = nickname
        if avatar_url is not None:
            row.avatar_url = avatar_url
        session.flush()
        return row.to_record()
