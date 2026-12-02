"""FastAPI 应用: 工作台 API(M4) + 健康检查 + 前端静态资源托管。

启动: python -m uvicorn checkbill.api.main:app --reload --port 8100
前端构建产物(web/dist)存在时由本服务直接托管, 单进程即可运行工作台。
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from checkbill.db import get_engine
from checkbill.errors import DatabaseUnavailableError
from checkbill.log import get_logger, setup_logging

setup_logging()
logger = get_logger(__name__)

app = FastAPI(title="清结算差错治理 Agent API", version="0.4.0")

# 前端 dev server 跨域(vite 5173); 生产直接同源托管, CORS 不生效也无碍
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(
    __import__("checkbill.api.routes", fromlist=["router"]).router
)


@app.get("/health")
def health() -> dict:
    """存活探针: 进程活着即返回 ok。"""
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict:
    """就绪探针: 校验数据库连通性。"""
    checks = {"database": "ok"}
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as e:  # noqa: BLE001 探针必须吞掉异常并降级返回
        checks["database"] = "fail"
        raise DatabaseUnavailableError(f"数据库不可用: {e}") from e
    return {"status": "ok", "checks": checks}


# 前端构建产物托管(放在 API 之后注册, 不覆盖 /api 与 /docs)
_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"
if _DIST.exists():
    app.mount("/", StaticFiles(directory=_DIST, html=True), name="web")
    logger.info("前端静态资源已托管", extra={"ctx": {"dist": str(_DIST)}})
