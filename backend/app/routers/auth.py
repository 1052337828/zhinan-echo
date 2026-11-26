"""用户认证路由。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import User
from ..schemas import LoginIn, RegisterIn, TokenOut
from ..security import (burn_password_check, create_token, get_current_user, hash_password,
                        needs_rehash, verify_password)
from ..services.ratelimit import client_ip, enforce, get_limiter
from ..services.seed import DEMO_USERNAMES

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _token_out(user: User) -> TokenOut:
    return TokenOut(token=create_token(user.id, user.created_at), nickname=user.nickname,
                    llm_enabled=settings.llm_enabled, embedding_enabled=settings.embedding_enabled)


@router.post("/register", response_model=TokenOut)
def register(body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    if not settings.allow_register:
        raise HTTPException(403, "当前未开放注册，请使用测试账号登录")
    # 按来源 IP 限流：注册每次都要算一遍慢速密码哈希，不能让人随便刷
    enforce(get_limiter("register"), client_ip(request))
    if db.query(User).filter_by(username=body.username).first():
        raise HTTPException(400, "用户名已被注册")
    user = User(username=body.username, password_hash=hash_password(body.password),
                nickname=(body.nickname or "").strip() or body.username, email=body.email)
    db.add(user)
    db.commit()
    return _token_out(user)


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    # 按「来源 IP + 用户名」限流：共用出口 IP（校园网）的同学不会互相拖累
    enforce(get_limiter("login"), f"{client_ip(request)}|{body.username}")
    user = db.query(User).filter_by(username=body.username).first()
    if user is None:
        burn_password_check(body.password)       # 和「密码错误」耗时一致，不暴露用户名是否存在
        raise HTTPException(401, "用户名或密码错误")
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "用户名或密码错误")
    if needs_rehash(user.password_hash):
        # 旧格式（12 万次迭代）的哈希：登录成功后透明地换成新格式
        user.password_hash = hash_password(body.password)
        db.commit()
    return _token_out(user)


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    s = user.settings_dict() if hasattr(user, "settings_dict") else {}
    user_llm_enabled = bool(s.get("llm_api_key")) or settings.llm_enabled
    return {
        "id": user.id, "username": user.username, "nickname": user.nickname,
        "avatar": user.avatar, "is_demo": user.username in DEMO_USERNAMES,
        "llm_enabled": user_llm_enabled, "embedding_enabled": settings.embedding_enabled,
    }
