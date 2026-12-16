"""
OSPAT Psilocybin-Assisted Therapy Web Application - FastAPI Backend
Provides full REST APIs, material dispatching to Telegram, real-time session tracking, and clinical tools.
"""

import os
import re
import html
import json
import logging
from typing import Dict, Any, List, Optional
from fastapi import FastAPI, HTTPException, Request, Form, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from . import database
from . import telegram_service
from . import materials_data

# Logging setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ospat_app")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
UPLOADS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "storage")

os.makedirs(STATIC_DIR, exist_ok=True)
os.makedirs(TEMPLATES_DIR, exist_ok=True)
os.makedirs(UPLOADS_DIR, exist_ok=True)

# Initialize DB on load
database.init_db()

app = FastAPI(title="OSPAT Therapy Control Center", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------------- MODELS ----------------

class SettingUpdate(BaseModel):
    key: str
    value: str

class ClientCreate(BaseModel):
    name: str
    phone: Optional[str] = ""
    telegram_id: Optional[str] = ""
    telegram_username: Optional[str] = ""
    emergency_contact: Optional[str] = ""
    stage: Optional[str] = "preparation"
    medical_notes: Optional[str] = ""
    intention: Optional[str] = ""
    notes: Optional[str] = ""

class ClientUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    telegram_id: Optional[str] = None
    telegram_username: Optional[str] = None
    emergency_contact: Optional[str] = None
    stage: Optional[str] = None
    medical_notes: Optional[str] = None
    intention: Optional[str] = None
    notes: Optional[str] = None

class SessionCreate(BaseModel):
    client_id: int
    session_date: Optional[str] = ""
    substance: Optional[str] = "Псилоцибин (сухие плодовые тела)"
    dose: Optional[str] = "2.5 - 3.5 г"
    intention: Optional[str] = ""
    notes: Optional[str] = ""

class SessionUpdate(BaseModel):
    phase: Optional[str] = None
    status: Optional[str] = None
    dose: Optional[str] = None
    substance: Optional[str] = None
    intention: Optional[str] = None
    notes: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None

class SessionLogCreate(BaseModel):
    session_id: int
    elapsed_seconds: int
    phase: str
    event_type: str
    note: str

class AssessmentCreate(BaseModel):
    client_id: int
    assessment_type: str  # 'wcs_baseline', 'wcs_integration', 'screening'
    stage: str
    score_self: float = 0
    score_others: float = 0
    score_world: float = 0
    score_total: float = 0
    data: Dict[str, Any] = {}

class TelegramSendRequest(BaseModel):
    client_id: Optional[int] = None
    chat_id: str
    material_id: Optional[str] = None
    custom_text: Optional[str] = None
    caption: Optional[str] = None
    lang: Optional[str] = "ru"  # Language code: ru / en / bg


# ---------------- ROUTES: FRONTEND ----------------

@app.get("/", response_class=HTMLResponse)
async def serve_index():
    index_path = os.path.join(TEMPLATES_DIR, "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            return f.read()
    return "<h1>OSPAT Therapy Web App</h1><p>Template not found.</p>"


# ---------------- ROUTES: SETTINGS & TELEGRAM ----------------

@app.get("/api/settings")
async def get_settings():
    return database.get_all_settings()

@app.post("/api/settings")
async def save_setting(item: SettingUpdate):
    database.set_setting(item.key, item.value)
    return {"status": "ok", "key": item.key}

@app.get("/api/telegram/status")
async def check_telegram_status():
    token = database.get_setting("telegram_bot_token", "")
    if not token:
        return {"configured": False, "connected": False, "message": "Токен бота не настроен"}
    
    ok, info = await telegram_service.check_bot_token(token)
    if ok:
        return {
            "configured": True,
            "connected": True,
            "bot_username": info.get("username", ""),
            "bot_name": info.get("first_name", ""),
            "bot_id": info.get("id", "")
        }
    else:
        return {
            "configured": True,
            "connected": False,
            "error": info.get("error", "Не удалось связаться с Telegram")
        }

@app.get("/api/telegram/recent-chats")
async def get_recent_telegram_chats():
    token = database.get_setting("telegram_bot_token", "")
    if not token:
        return []
    return await telegram_service.get_recent_chats(token)

@app.get("/api/telegram/history")
async def get_telegram_history():
    return database.get_telegram_history(limit=50)

def _markdown_to_telegram_html(md_text: str) -> str:
    """Convert embedded markdown into Telegram-safe HTML."""
    escaped = html.escape(md_text or "")
    lines = []
    for line in escaped.splitlines():
        stripped = line.strip()
        if stripped == "---":
            lines.append("──────────")
            continue
        m_head = re.match(r"^#{1,3}\s+(.*)$", stripped)
        if m_head:
            lines.append(f"<b>{m_head.group(1)}</b>")
            continue
        if stripped.startswith("&gt; "):
            lines.append(f"<i>{stripped[5:]}</i>")
            continue
        line_fmt = re.sub(r"^- \[ \]\s+", "☐ ", line)
        line_fmt = re.sub(r"^- \[x\]\s+", "☑ ", line_fmt, flags=re.IGNORECASE)
        line_fmt = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line_fmt)
        line_fmt = re.sub(r"\*(.+?)\*", r"<i>\1</i>", line_fmt)
        lines.append(line_fmt)
    return "\n".join(lines)


@app.post("/api/telegram/send")
async def send_to_telegram(req: TelegramSendRequest):
    token = database.get_setting("telegram_bot_token", "")
    if not token:
        raise HTTPException(status_code=400, detail="Токен Telegram бота не настроен. Перейдите во вкладку 'Telegram' и сохраните токен.")

    chat_id = req.chat_id.strip()
    if not chat_id:
        raise HTTPException(status_code=400, detail="Не указан Chat ID получателя.")

    # If sending a catalog material (always embedded localized text)
    if req.material_id:
        lang = req.lang or "ru"
        materials = materials_data.get_materials_catalog(lang=lang)
        material = next((m for m in materials if m["id"] == req.material_id), None)
        if not material:
            raise HTTPException(status_code=404, detail="Материал не найден в каталоге")

        raw_text = materials_data.get_material_content(req.material_id, lang=lang) or ""
        header = req.caption or material.get("default_caption") or f"<b>{html.escape(material.get('title', ''))}</b>"
        body_html = _markdown_to_telegram_html(raw_text)
        full_text = f"{header}\n\n{body_html}".strip()
        if len(full_text) > 4000:
            full_text = full_text[:3990] + "\n…"

        ok, msg = await telegram_service.send_message(token, chat_id, full_text)
        status = "success" if ok else "error"
        database.log_telegram_message(
            client_id=req.client_id,
            chat_id=chat_id,
            message_type="text",
            file_name=material.get("id"),
            caption=material.get("title"),
            status=status,
            error="" if ok else msg
        )
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"status": "ok", "message": msg}

    # If sending custom text
    elif req.custom_text:
        ok, msg = await telegram_service.send_message(token, chat_id, req.custom_text)
        database.log_telegram_message(
            client_id=req.client_id,
            chat_id=chat_id,
            message_type="text",
            file_name="custom_message",
            caption=req.custom_text[:50],
            status="success" if ok else "error",
            error="" if ok else msg
        )
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"status": "ok", "message": msg}

    raise HTTPException(status_code=400, detail="Не указан ни материал, ни текст для отправки.")


# ---------------- ROUTES: CLIENTS ----------------

@app.get("/api/clients")
async def list_clients():
    return database.get_clients()

@app.get("/api/clients/{client_id}")
async def get_client_detail(client_id: int):
    client = database.get_client(client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Клиент не найден")
    
    sessions = database.get_sessions(client_id=client_id)
    assessments = database.get_assessments(client_id=client_id)
    return {
        "client": client,
        "sessions": sessions,
        "assessments": assessments
    }

@app.post("/api/clients")
async def add_client(c: ClientCreate):
    cid = database.create_client(
        name=c.name,
        phone=c.phone or "",
        telegram_id=c.telegram_id or "",
        telegram_username=c.telegram_username or "",
        emergency_contact=c.emergency_contact or "",
        stage=c.stage or "preparation",
        medical_notes=c.medical_notes or "",
        intention=c.intention or "",
        notes=c.notes or ""
    )
    return {"status": "ok", "id": cid}

@app.put("/api/clients/{client_id}")
async def edit_client(client_id: int, c: ClientUpdate):
    data = {k: v for k, v in c.dict().items() if v is not None}
    database.update_client(client_id, **data)
    return {"status": "ok"}

@app.delete("/api/clients/{client_id}")
async def remove_client(client_id: int):
    database.delete_client(client_id)
    return {"status": "ok"}


# ---------------- ROUTES: SESSIONS ----------------

@app.get("/api/sessions")
async def list_sessions(client_id: Optional[int] = None):
    return database.get_sessions(client_id=client_id)

@app.get("/api/sessions/{session_id}")
async def get_session_detail(session_id: int):
    sess = database.get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Сессия не найдена")
    logs = database.get_session_logs(session_id)
    return {"session": sess, "logs": logs}

@app.post("/api/sessions")
async def start_session(s: SessionCreate):
    sid = database.create_session(
        client_id=s.client_id,
        session_date=s.session_date or "",
        substance=s.substance or "Псилоцибин",
        dose=s.dose or "",
        intention=s.intention or "",
        notes=s.notes or ""
    )
    # Log session start
    database.add_session_log(
        session_id=sid,
        elapsed_seconds=0,
        phase="ascent",
        event_type="Начало сессии",
        note="Сессия официально начата. Фаза входа (Ascent)."
    )
    # Update client stage
    database.update_client(s.client_id, stage="session_day")
    return {"status": "ok", "id": sid}

@app.put("/api/sessions/{session_id}")
async def edit_session(session_id: int, s: SessionUpdate):
    data = {k: v for k, v in s.dict().items() if v is not None}
    database.update_session(session_id, **data)
    return {"status": "ok"}

@app.post("/api/sessions/{session_id}/log")
async def add_log(session_id: int, log_item: SessionLogCreate):
    lid = database.add_session_log(
        session_id=session_id,
        elapsed_seconds=log_item.elapsed_seconds,
        phase=log_item.phase,
        event_type=log_item.event_type,
        note=log_item.note
    )
    return {"status": "ok", "id": lid}

@app.get("/api/sessions/{session_id}/logs")
async def get_logs(session_id: int):
    return database.get_session_logs(session_id)


# ---------------- ROUTES: ASSESSMENTS (WCS, ETC.) ----------------

@app.get("/api/assessments")
async def list_assessments(client_id: Optional[int] = None):
    return database.get_assessments(client_id=client_id)

@app.post("/api/assessments")
async def save_assessment_record(a: AssessmentCreate):
    aid = database.save_assessment(
        client_id=a.client_id,
        assessment_type=a.assessment_type,
        stage=a.stage,
        score_self=a.score_self,
        score_others=a.score_others,
        score_world=a.score_world,
        score_total=a.score_total,
        data=a.data
    )
    return {"status": "ok", "id": aid}


# ---------------- ROUTES: MATERIALS & CLINICAL REPO ----------------

@app.get("/api/materials")
async def list_materials(lang: str = "ru"):
    return materials_data.get_materials_catalog(lang=lang)


@app.get("/api/materials/{material_id}/content")
async def get_material_content(material_id: str, lang: str = "ru"):
    materials = materials_data.get_materials_catalog(lang=lang)
    m = next((item for item in materials if item["id"] == material_id), None)
    if not m:
        raise HTTPException(status_code=404, detail="Материал не найден")

    content = materials_data.get_material_content(material_id, lang=lang)
    if content is None:
        raise HTTPException(status_code=404, detail="Содержимое материала не найдено")

    return {"id": m["id"], "title": m["title"], "content": content}


@app.get("/api/materials/{material_id}/download")
async def download_material(material_id: str, lang: str = "ru"):
    content = materials_data.get_material_content(material_id, lang=lang)
    if content is None:
        raise HTTPException(status_code=404, detail="Материал не найден")

    filename = f"{material_id}_{lang}.md"
    return Response(
        content=content.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


# ---------------- ROUTES: SUMMARY REPORT EXPORT ----------------

@app.get("/api/clients/{client_id}/report")
async def generate_client_report(client_id: int):
    client = database.get_client(client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Клиент не найден")
    
    sessions = database.get_sessions(client_id=client_id)
    assessments = database.get_assessments(client_id=client_id)
    
    detailed_sessions = []
    for s in sessions:
        logs = database.get_session_logs(s["id"])
        detailed_sessions.append({
            "session": s,
            "logs": logs
        })
    
    return {
        "client": client,
        "sessions": detailed_sessions,
        "assessments": assessments
    }
