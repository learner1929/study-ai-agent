"""SQLAlchemy 引擎与会话管理: 连接池 + 连接预检。"""

from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from checkbill.config import get_settings


@lru_cache # 缓存，保证 get_engine() 无论调用多少次都返回同一个引擎（单例模式）。
def get_engine():
    """全局引擎(单例)。pool_pre_ping 防止 PG 重启后的失效连接。"""
    settings = get_settings() # 获取配置
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_timeout=10,
    )


@lru_cache # sessionmaker 是“会话工厂”，也做成单例。expire_on_commit=False 表示 commit 后已查出的对象不过期，不用再查库
def get_session_factory():
    return sessionmaker(bind=get_engine(), expire_on_commit=False, class_=Session)


def get_session() -> Session:
    """每次业务操作新建会话, 由调用方负责 close(commit/rollback)。"""
    return get_session_factory()()
