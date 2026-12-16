import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from starlette.middleware.cors import CORSMiddleware

from app.agent import graph
from app.api import api
from app.common.exceptions import (
    BusinessException,
    business_exception_handler,
    global_excpetion_hadler,
    http_excpetion_hadler,
    validation_excpetion_hadler,
)
from app.config import UPLOAD_DIR
from app.database import Base, engine, ensure_action_idempotency_schema
from app.models.alert_notification import AlertNotification
from app.models.checkpoint import AgentCheckpoint, AgentCheckpointWrite
from app.models.diagnosis_report import DiagnosisReport
from app.models.run import AgentFeedback, AgentRun, AgentRunStep, AgentRunUsage
from app.models.order import Order
from app.models.product import Product
from app.models.review import Review
from app.models.user import User

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

# 启动时在多实例安全锁内统一建表（含检查点表）并为既有动作表补齐幂等字段与唯一索引。
ensure_action_idempotency_schema(engine, Base.metadata)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期钩子:接收请求前初始化全局编译图与持久化检查点."""
    graph.get_analysis_graph()
    yield


app = FastAPI(lifespan=lifespan)

origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api)

app.add_exception_handler(BusinessException, business_exception_handler)
app.add_exception_handler(HTTPException, http_excpetion_hadler)
app.add_exception_handler(RequestValidationError, validation_excpetion_hadler)
app.add_exception_handler(Exception, global_excpetion_hadler)

app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")


@app.get("/", summary="健康检查", description="验证后端 FastAPI 服务是否正常运行.")
def root():
    """返回服务运行提示."""
    return {"message": "FastAPI工程正在运行中"}
