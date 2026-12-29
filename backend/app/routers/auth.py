from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import User, get_db
from app.security import create_token, get_current_user, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    account: str
    password: str
    role: str = "patient"


class RegisterRequest(BaseModel):
    account: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=6)
    display_name: str = Field(default="", max_length=40)


@router.post("/register")
def register(body: RegisterRequest, db: Session = Depends(get_db)):
    account = body.account.strip()
    if not account:
        raise HTTPException(status_code=400, detail="请填写手机号或账号")
    if db.query(User).filter_by(account=account).first():
        raise HTTPException(status_code=409, detail="该账号已注册")
    label = body.display_name.strip() or f"用户 {account[-4:] if len(account) >= 4 else account}"
    user = User(account=account, display_name=label, role="patient", password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_token(user.id, user.role, user.display_name)
    return {"token": token, "user": {"id": user.id, "account": user.account, "name": user.display_name, "role": user.role}}


@router.post("/login")
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter_by(account=body.account.strip()).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="账号或密码错误")
    if body.role and body.role in {"patient", "doctor"} and user.role != body.role:
        raise HTTPException(status_code=403, detail=f"该账号不是{'医生' if body.role == 'doctor' else '患者'}账号，请切换角色后登录")
    token = create_token(user.id, user.role, user.display_name, user.department)
    return {
        "token": token,
        "user": {"id": user.id, "account": user.account, "name": user.display_name, "role": user.role, "department": user.department},
    }


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    return {
        "id": user["sub"],
        "account": user.get("account", ""),
        "name": user.get("name", ""),
        "role": user.get("role", "patient"),
        "department": user.get("dept", ""),
    }
