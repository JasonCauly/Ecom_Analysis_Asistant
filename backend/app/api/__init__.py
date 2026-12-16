from fastapi import APIRouter

from app.api.auth import router as auth_router
from app.api.chat import router as chat_router
from app.api.ecommerce import router as ecommerce_router
from app.api.files import router as files_router
from app.api.patrol import router as patrol_router
from app.api.runs import router as runs_router
from app.api.user import router as user_router

api = APIRouter(prefix="/api")

api.include_router(auth_router)
api.include_router(user_router)
api.include_router(files_router)
api.include_router(ecommerce_router)
api.include_router(patrol_router)
api.include_router(chat_router)
api.include_router(runs_router)
