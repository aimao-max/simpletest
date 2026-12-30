"""拾光选择题 · 仅保存可用码，交卷时一次删除，不接收答题内容。"""
import os
import secrets
import psycopg
from fastapi.responses import JSONResponse

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, StrictInt

DB = os.getenv("DATABASE_URL", "").strip()
KEY = os.getenv("ADMIN_KEY", "")
ORIGIN = os.getenv("SITE_URL", "").strip().rstrip("/")
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

def connect():
    """无参数，返回独立连接；未指定库名时使用 postgres，连接异常由调用方处理。"""
    return psycopg.connect(DB, connect_timeout=5)


if not DB.startswith(("postgresql://", "postgres://")):
    raise RuntimeError("请设置 PostgreSQL 内网连接串 DATABASE_URL")
try:
    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS shiguang_codes (code TEXT PRIMARY KEY NOT NULL)")
except psycopg.Error:
    raise RuntimeError("数据库初始化失败，请检查内网、连接串和建表权限") from None

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
# 本地 HTML 的来源为 null。生成权限只由管理密钥校验，不能依赖来源。
app.add_middleware(
    CORSMiddleware, allow_origins=["null", ORIGIN] if ORIGIN else ["null"],
    allow_methods=["GET", "POST"], allow_headers=["X-Admin-Key", "Content-Type"]
)


@app.exception_handler(psycopg.Error)
async def unavailable(request, exc):
    """框架传入请求和异常，统一返回 503，避免暴露数据库连接信息。"""
    return JSONResponse(status_code=503, content={"detail": "数据库暂不可用"})


class Batch(BaseModel):
    """每批默认一条，防止误填超大数量。"""
    count: StrictInt = Field(1, ge=1, le=1000)


class Ticket(BaseModel):
    """顾客页面只提交链接中的八位兑换码。"""
    code: str = Field(pattern=r"^[A-Z0-9]{8}$")


@app.get("/health")
def health():
    """无参数，返回部署配置状态，不返回密钥或验证码。"""
    with connect() as db:
        db.execute("SELECT code FROM shiguang_codes LIMIT 0")
    return {"ok": True, "admin_ready": len(KEY) >= 32, "site_ready": bool(ORIGIN)}


@app.post("/api/admin/generate")
def generate(body: Batch, x_admin_key: str = Header(default="")):
    """body 必填，count 为 1 至 1000，省略为 1。x_admin_key 缺失或错误返回 403。
    密钥未设置或太短时返回 503。成功时返回新码和已配置的顾客链接。
    """
    if len(KEY) < 32:
        raise HTTPException(503, "请配置至少32位随机管理密钥")
    if not secrets.compare_digest(KEY.encode(), x_admin_key.encode()):
        raise HTTPException(403, "管理密钥不正确")
    codes = []
    with connect() as db:
        while len(codes) < body.count:
            batch = ["".join(secrets.choice(ALPHABET) for _ in range(8))
                     for _ in range(body.count - len(codes))]
            # 活跃码碰撞时重新生成，整批一次提交。
            rows = db.execute("INSERT INTO shiguang_codes(code) SELECT unnest(%s::text[]) "
                              "ON CONFLICT DO NOTHING RETURNING code", (batch,))
            codes.extend(row[0] for row in rows)
    return {"codes": codes, "links": [f"{ORIGIN}/#{code}" for code in codes] if ORIGIN else []}


@app.post("/api/redeem")
def redeem(body: Ticket):
    """body 必填，仅接收八位大写字母数字码。删除一行返回成功，未删到记录返回 409。"""
    with connect() as db:
        # 不先查再删。以本次实际删除行数为准，同一条记录只能核销成功一次。
        changed = db.execute("DELETE FROM shiguang_codes WHERE code = %s", (body.code,)).rowcount
    if not changed:
        raise HTTPException(409, "验证码无效或已使用")
    return {"ok": True}
