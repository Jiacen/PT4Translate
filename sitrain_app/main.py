from __future__ import annotations

import asyncio
import json
import io
import os
import re
import threading
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from PIL import Image

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __build__, __release__, __version__, db
from . import task_progress, file_memory
from . import file_replace
from .config import ROOT, ensure_data_dirs
from .documents import render_preview, word_page_objects
from .ppt_review import page_objects
from .review_versions import (apply_same_source, current_version, preview_source, reopen_review,
                              review_context, save_edit, save_review_memory, serialized, sync_review_available, is_word_text_review)
from .glossary_excel import export_global_terms, parse_global_terms
from .pipeline import (add_version, auto_repair_missing_terms, confirm_manual_term_exceptions, prepare_file, publish, refresh_machine_version,
                       release_qa_units, revalidate_terminology_qa, run_translation, schedule_project_translation,
                       schedule_translation, start_automatic_translation, start_project_translation, retry_chapter_translation)
from .providers import ProviderError, TranslationRequest, translate
from .storage import checksum, file_dir, safe_filename, save_upload, upload_checksum
from .sync import (_latest, apply_sync, create_mappings, pending_review, chapter_needs_sync,
                   save_mapping_decision, sync_needs_apply, word_page_index)
from .terminology import normalize
from .teacher_config import configure_teacher_provider
from .file_lifecycle import restore_file, trash_file

STATIC = Path(__file__).parent/"static"
SOURCE_LANGUAGES = {"auto", "Chinese", "English", "German", "French", "Italian", "Spanish"}
TARGET_LANGUAGES = {"Chinese", "English"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # One lock per server lifespan/event loop. Release it before Office
    # preflight runs; only the import's check-and-save sequence is serialized.
    _app.state.package_import_lock = asyncio.Lock()
    ensure_data_dirs(); db.init_db()
    configure_teacher_provider()
    for task in db.rows("""SELECT t.id FROM tasks t LEFT JOIN files f ON f.id=t.file_id
                         WHERE t.status='queued' AND t.task_type='translate' AND f.project_id IS NULL AND f.status<>'deleted'"""):
        schedule_translation(task["id"])
    for file in db.rows("SELECT id FROM files WHERE status='preflight'"):
        threading.Thread(target=prepare_file,args=(file["id"],),daemon=True).start()
    for file in db.rows("SELECT id FROM files WHERE status='ready' AND project_id IS NULL"):
        threading.Thread(target=start_automatic_translation,args=(file["id"],),daemon=True).start()
    for project in db.rows("SELECT id FROM projects WHERE workflow_status='translating'"):
        # Queued tasks are the one already-released chapter; submit those first.
        for task in db.rows("""SELECT t.id FROM tasks t JOIN files f ON f.id=t.file_id
                             WHERE f.project_id=? AND f.status<>'deleted' AND t.status='queued' AND t.task_type='translate'""", (project["id"],)):
            schedule_translation(task["id"])
        schedule_project_translation(project["id"])
    yield


def require_active_resources(request: Request):
    """A stale tab must not edit, translate or download a removed file."""
    if request.url.path.endswith("/restore") or request.method == "DELETE":
        return
    params = request.path_params
    file_ids = [params["file_id"]] if "file_id" in params else []
    for parameter, table in (("unit_id", "translation_units"), ("version_id", "file_versions")):
        if parameter in params:
            record = db.row(f"SELECT file_id FROM {table} WHERE id=?", (params[parameter],))
            if record:
                file_ids.append(record["file_id"])
    if "mapping_id" in params:
        record = db.row("SELECT ppt_file_id,word_file_id FROM ppt_word_mappings WHERE id=?", (params["mapping_id"],))
        if record:
            file_ids.extend((record["ppt_file_id"], record["word_file_id"]))
    for file_id in file_ids:
        if db.row("SELECT id FROM files WHERE id=? AND status='deleted'", (file_id,)):
            raise HTTPException(410, "此文件已删除，可在教材项目的“已删除文件”中恢复")


app = FastAPI(title="SITRAIN 教材智能翻译与校对平台",version=__version__,lifespan=lifespan,
              dependencies=[Depends(require_active_resources)])


@app.middleware('http')
async def revalidate_frontend(request, call_next):
    response = await call_next(request)
    if request.url.path == '/' or request.url.path.endswith(('.html', '.js', '.css')):
        response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return response


class ProjectIn(BaseModel):
    name: str = Field(min_length=1,max_length=120)
    description: str = Field(default="",max_length=1000)


class ChapterIn(BaseModel):
    name: str = Field(min_length=1,max_length=120)


class StructureChapterIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    file_ids: list[str] = Field(default_factory=list)


class ProjectStructureIn(BaseModel):
    chapters: list[StructureChapterIn] = Field(min_length=1, max_length=200)


class UnitPatch(BaseModel):
    human_text: str | None = None
    status: str | None = None
    revision: int


class PptTextPatch(BaseModel):
    base_version: str
    object_id: str = Field(max_length=80)
    paragraphs: list[str] = Field(max_length=200)


class ReviewObjectAction(BaseModel):
    base_version: str
    object_id: str = Field(max_length=80)


class ProviderIn(BaseModel):
    name: str
    protocol: str
    base_url: str = ""
    api_key: str | None = None
    model: str = ""
    enabled: bool = True
    is_default: bool = False
    is_fallback: bool = False
    config: dict = {}


class ProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    base_url: str = Field(min_length=8, max_length=500)
    model: str = Field(min_length=1, max_length=160)
    api_key: str | None = None


class TermIn(BaseModel):
    project_id: str | None = None
    source: str
    target: str
    aliases: list[str] = []
    chinese_aliases: list[str] = []
    mode: str = "required"
    case_sensitive: bool = False


class MappingPatch(BaseModel):
    slide_number: int = Field(ge=1)
    confirmed: bool = True


class FileReplaceIn(BaseModel):
    find_text: str = Field(min_length=1, max_length=1000)
    replace_text: str = Field(max_length=2000)
    case_sensitive: bool = True
    preview_token: str | None = Field(default=None, min_length=64, max_length=64)


class MappingDecision(BaseModel):
    slide_number: int | None = Field(default=None, ge=1)
    keep_original: bool = False


def _chapter_key(filename: str) -> str:
    stem = Path(filename).stem.casefold()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "_", stem).strip("_") or "unnamed"


def _file_kind(extension: str) -> str:
    return {".pptx":"powerpoint", ".ppt":"powerpoint", ".docx":"word", ".doc":"word", ".xlsx":"excel", ".xls":"excel", ".pdf":"pdf"}.get(extension, "text")


def _chapter_sync_gate(chapter_id: str, files: list[dict]) -> dict | None:
    """Return the teacher action that must precede delivery for a Word+PPT pair."""
    word = next((file for file in files if file["kind"] == "word"), None)
    ppt = next((file for file in files if file["kind"] == "powerpoint"), None)
    if not word or not ppt or word["status"] != "published" or ppt["status"] != "published":
        return None
    # A paired Word without embedded pictures has nothing to synchronize.
    if (word.get("preflight") or {}).get("images") == 0:
        return None
    if not chapter_needs_sync(chapter_id, word['id']):
        return None
    sync = db.row("SELECT * FROM file_versions WHERE file_id=? AND version_type='sync_review' ORDER BY sequence DESC LIMIT 1",
                  (word["id"],))
    if not sync or sync_needs_apply(chapter_id, sync):
        return {"code": "mapping", "label": "请确认图文对应", "action": "请确认 Word 图片与 PPT 页的对应关系。"}
    if not (sync.get("metadata") or {}).get("sync_review_confirmed"):
        return {"code": "sync_review", "label": "请校验同步结果", "action": "请检查 PPT 图片更新后的 Word 页面。"}
    return None


def _project_teacher_status(project: dict) -> dict:
    """Return only the state and next action useful to a teacher.

    Internal extraction, OCR and worker phases deliberately stay out of this
    contract; troubleshooting remains available through per-file errors.
    """
    files = db.rows("SELECT * FROM files WHERE project_id=? AND status<>'deleted'", (project["id"],))
    if not files:
        return {"code": "waiting_files", "label": "等待上传", "action": "请导入教材文件，或从已删除文件中恢复。"}
    if any(file["status"] == "preflight" for file in files):
        return {"code": "organizing", "label": "正在整理文件", "action": "请稍候，系统正在整理教材文件。"}
    if project.get("workflow_status") == "structure_review":
        return {"code": "confirm_structure", "label": "请确认结构", "action": "请检查章节顺序、配对和文件归属。"}
    if project.get("workflow_status") == "waiting_start":
        return {"code": "waiting_start", "label": "等待开始", "action": "结构已确认，等待您开始翻译。"}
    if any(file["status"] == "failed" for file in files):
        return {"code": "needs_attention", "label": "需要处理", "action": "有章节需要重试或跳过；其他章节会继续准备。"}
    for chapter in db.rows("SELECT id FROM chapters WHERE project_id=? ORDER BY position,created_at", (project["id"],)):
        gate = _chapter_sync_gate(chapter["id"], [file for file in files if file.get("chapter_id") == chapter["id"]])
        if gate:
            return gate
    running = db.row("""SELECT c.position,c.name FROM tasks t JOIN files f ON f.id=t.file_id
                     JOIN chapters c ON c.id=f.chapter_id
                     WHERE f.project_id=? AND f.status<>'deleted' AND t.status IN ('queued','running')
                     ORDER BY c.position LIMIT 1""", (project["id"],))
    if running:
        return {"code": "translating", "label": "翻译中", "action": f"正在翻译第 {int(running['position']) + 1} 章：{running['name']}。"}
    if any(file["status"] == "review" for file in files):
        return {"code": "review", "label": "请校对", "action": "已有章节初稿准备就绪，请进入校对。"}
    if files and all(file["status"] == "published" for file in files):
        return {"code": "download", "label": "可下载", "action": "全部章节均已完成，可下载项目交付包。"}
    return {"code": "waiting_start", "label": "等待开始", "action": "结构已确认，等待开始翻译。"}


@app.get("/api/health")
def health():
    active = db.row("SELECT name,model,api_key,last_test_status FROM providers WHERE enabled=1 AND is_default=1 LIMIT 1")
    if not active:
        llm = {"status":"neutral", "label":"LLM 未选择"}
    elif not active["api_key"]:
        llm = {"status":"neutral", "label":"LLM 未配置"}
    else:
        state = active.get("last_test_status", "untested")
        status = {"success":"online", "failed":"error"}.get(state, "warning")
        text = {"online":"已验证", "error":"连接失败", "warning":"待测试"}[status]
        llm = {"status":status, "label":active["name"]}
    return {"ok":True,"version":__version__,"build":__build__,"release":__release__,"llm":llm}


@app.get("/api/dashboard")
def dashboard():
    result = {"projects":db.rows("SELECT p.*,(SELECT COUNT(*) FROM chapters c WHERE c.project_id=p.id) chapter_count FROM projects p ORDER BY updated_at DESC"),
            "files":db.rows("SELECT * FROM files WHERE status<>'deleted' ORDER BY updated_at DESC LIMIT 100"),
            "tasks":db.rows("SELECT t.*,f.original_name,f.extension,f.kind FROM tasks t LEFT JOIN files f ON f.id=t.file_id WHERE t.status IN ('queued','running') AND (f.id IS NULL OR f.status<>'deleted') ORDER BY t.created_at LIMIT 50"),
            "counts":{"pending_review":db.scalar("SELECT COUNT(*) FROM files WHERE status='review'"),
                      "published":db.scalar("SELECT COUNT(*) FROM files WHERE status='published'")}}
    for task in result['tasks']:
        task['runtime'] = task_progress.describe(task)
    for file in result['files']:
        if file['status'] not in {'review', 'published', 'failed'}:
            file['translation_progress'] = task_progress.for_file(file['id'])
    return result


@app.post("/api/projects")
def project_create(body: ProjectIn):
    pid,now = db.new_id(),db.utcnow()
    db.execute("INSERT INTO projects(id,name,description,created_at,updated_at) VALUES(?,?,?,?,?)",(pid,body.name,body.description,now,now))
    db.execute("INSERT INTO project_members(project_id,user_id,role) VALUES(?,?,?)",(pid,"local-admin","owner"))
    return db.row("SELECT * FROM projects WHERE id=?",(pid,))


@app.get("/api/projects/{project_id}")
def project_get(project_id: str):
    project = db.row("SELECT * FROM projects WHERE id=?",(project_id,))
    if not project: raise HTTPException(404,"教材项目不存在")
    project["deleted_file_count"] = db.scalar("SELECT COUNT(*) FROM files WHERE project_id=? AND status='deleted'", (project_id,))
    project["teacher_status"] = _project_teacher_status(project)
    project["chapters"] = db.rows("SELECT * FROM chapters WHERE project_id=? ORDER BY position,created_at",(project_id,))
    for chapter in project["chapters"]:
        chapter["files"] = db.rows("SELECT * FROM files WHERE chapter_id=? AND status<>'deleted' ORDER BY created_at",(chapter["id"],))
        for file in chapter["files"]:
            if file['status'] not in {'review', 'published', 'failed'}:
                file['translation_progress'] = task_progress.for_file(file['id'])
            review = db.row("SELECT * FROM file_versions WHERE file_id=? AND version_type='sync_review' ORDER BY sequence DESC LIMIT 1", (file["id"],))
            if review and sync_review_available(file["id"], review):
                file["sync_review"] = {"id": review["id"], **(review.get("metadata") or {})}
        statuses = [file["status"] for file in chapter["files"]]
        active_count = db.scalar("""SELECT COUNT(*) FROM tasks t JOIN files f ON f.id=t.file_id
                                  WHERE f.chapter_id=? AND f.status<>'deleted' AND t.status IN ('queued','running')""", (chapter["id"],))
        if any(status == "preflight" for status in statuses):
            chapter["teacher_status"] = {"code":"organizing", "label":"正在整理文件", "action":"请稍候"}
        elif any(status == "failed" for status in statuses):
            chapter["teacher_status"] = {"code":"needs_attention", "label":"需要处理", "action":"请查看原因后重试或跳过"}
        elif active_count:
            task = db.row("""SELECT t.detail FROM tasks t JOIN files f ON f.id=t.file_id
                             WHERE f.chapter_id=? AND f.status<>'deleted' AND t.status IN ('queued','running')
                             ORDER BY CASE t.status WHEN 'running' THEN 0 ELSE 1 END,t.updated_at DESC LIMIT 1""", (chapter['id'],))
            detail = (task or {}).get('detail') or '系统正在生成初稿'
            waiting = '接口' in detail and any(word in detail for word in ('等待', '排队'))
            chapter["teacher_status"] = {"code":"translating", "label":"等待接口额度" if waiting else "翻译中", "action":detail}
        elif statuses and all(status == "published" for status in statuses):
            chapter["teacher_status"] = _chapter_sync_gate(chapter["id"], chapter["files"]) or {"code":"download", "label":"可下载", "action":"本章已完成"}
        elif any(status == "review" for status in statuses):
            chapter["teacher_status"] = {"code":"review", "label":"请校对", "action":"本章初稿已就绪"}
        else:
            chapter["teacher_status"] = {"code":"waiting_start", "label":"等待开始", "action":"等待前一章完成翻译"}
    return project


@app.delete("/api/projects/{project_id}/files/{file_id}")
def project_file_delete(project_id: str, file_id: str):
    return trash_file(project_id, file_id)


@app.get("/api/projects/{project_id}/deleted-files")
def project_deleted_files(project_id: str):
    if not db.row("SELECT id FROM projects WHERE id=?", (project_id,)):
        raise HTTPException(404, "教材项目不存在")
    return {"files": db.rows("""SELECT f.id,f.original_name,f.extension,t.chapter_name,t.deleted_at
                              FROM files f JOIN file_trash t ON t.file_id=f.id
                              WHERE f.project_id=? AND f.status='deleted' ORDER BY t.deleted_at DESC""", (project_id,))}


@app.post("/api/projects/{project_id}/files/{file_id}/restore")
def project_file_restore(project_id: str, file_id: str):
    return restore_file(project_id, file_id)


@app.post("/api/projects/{project_id}/chapters")
def chapter_create(project_id: str,body: ChapterIn):
    if not db.row("SELECT id FROM projects WHERE id=?",(project_id,)): raise HTTPException(404,"教材项目不存在")
    cid,now = db.new_id(),db.utcnow(); pos=db.scalar("SELECT COALESCE(MAX(position),-1)+1 FROM chapters WHERE project_id=?",(project_id,))
    db.execute("INSERT INTO chapters(id,project_id,name,position,created_at,updated_at) VALUES(?,?,?,?,?,?)",(cid,project_id,body.name,pos,now,now))
    return db.row("SELECT * FROM chapters WHERE id=?",(cid,))


@app.put("/api/projects/{project_id}/structure")
@serialized
def project_structure_update(project_id: str, body: ProjectStructureIn):
    project = db.row("SELECT * FROM projects WHERE id=?", (project_id,))
    if not project:
        raise HTTPException(404, "教材项目不存在")
    if project.get("workflow_status") == "translating":
        raise HTTPException(409, "项目已经开始翻译；请先完成当前翻译章节后再调整后续结构")
    files = db.rows("SELECT id FROM files WHERE project_id=? AND status<>'deleted'", (project_id,))
    valid_ids = {file["id"] for file in files}
    assigned = [file_id for chapter in body.chapters for file_id in chapter.file_ids]
    if len(assigned) != len(set(assigned)) or set(assigned) != valid_ids:
        raise HTTPException(422, "每个已上传文件必须且只能归入一个章节")
    existing = {chapter["id"]: chapter for chapter in db.rows("SELECT * FROM chapters WHERE project_id=?", (project_id,))}
    requested_ids = {chapter.id for chapter in body.chapters if chapter.id}
    if not requested_ids.issubset(existing):
        raise HTTPException(422, "章节不属于当前项目")
    now = db.utcnow()
    with db.connect() as conn:
        for position, chapter in enumerate(body.chapters):
            chapter_id = chapter.id or db.new_id()
            if chapter.id:
                conn.execute("UPDATE chapters SET name=?,position=?,updated_at=? WHERE id=?", (chapter.name, position, now, chapter_id))
            else:
                conn.execute("INSERT INTO chapters(id,project_id,name,position,created_at,updated_at) VALUES(?,?,?,?,?,?)", (chapter_id, project_id, chapter.name, position, now, now))
            conn.executemany("UPDATE files SET chapter_id=?,mode='chapter',updated_at=? WHERE id=?", [(chapter_id, now, file_id) for file_id in chapter.file_ids])
        for chapter_id in set(existing) - requested_ids:
            conn.execute("DELETE FROM chapters WHERE id=?", (chapter_id,))
        conn.execute("UPDATE projects SET workflow_status='waiting_start',updated_at=? WHERE id=?", (now, project_id))
    # Commit the structure snapshot before re-reading it through a separate
    # SQLite connection for the API response.
    return project_get(project_id)


@app.post("/api/projects/{project_id}/translate")
def project_translate_start(project_id: str):
    try:
        start_project_translation(project_id)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return project_get(project_id)


@app.post('/api/chapters/{chapter_id}/retry-translation')
def chapter_retry_translation(chapter_id: str):
    try:
        return retry_chapter_translation(chapter_id)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/files/upload")
async def upload(background: BackgroundTasks,upload: UploadFile=File(...),project_id: str|None=Form(None),chapter_id: str|None=Form(None),source_language: str=Form("auto"),target_language: str=Form("Chinese")):
    if source_language not in SOURCE_LANGUAGES:
        raise HTTPException(422, "源语言仅支持自动识别、中文、英文、德文、法文、意大利文或西班牙文")
    if target_language not in TARGET_LANGUAGES:
        raise HTTPException(422, "目标语言仅支持中文或英文")
    if source_language != "auto" and source_language == target_language:
        raise HTTPException(422, "源语言与目标语言不能相同；混合语言文档请使用自动识别")
    if bool(project_id) != bool(chapter_id): raise HTTPException(400,"教材模式必须同时指定项目和章节")
    if chapter_id and not db.row("SELECT id FROM chapters WHERE id=? AND project_id=?",(chapter_id,project_id)): raise HTTPException(404,"章节不存在或不属于该项目")
    fid,now = db.new_id(),db.utcnow(); path=await save_upload(upload,fid); ext=path.suffix.lower()
    kind=_file_kind(ext)
    db.execute("INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,source_language,target_language,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               (fid,project_id,chapter_id,path.name,ext,kind,"chapter" if chapter_id else "standalone","preflight",source_language,target_language,now,now))
    add_version(fid,"original",path,{"immutable":True})
    if project_id:
        db.execute("UPDATE projects SET workflow_status='structure_review',updated_at=? WHERE id=?", (db.utcnow(), project_id))
    background.add_task(prepare_file,fid)
    return {"id":fid,"status":"preflight","name":path.name}


@app.post("/api/projects/{project_id}/package-import")
async def package_import(project_id: str, background: BackgroundTasks,
                         word_files: list[UploadFile] = File(default=[]),
                         ppt_files: list[UploadFile] = File(default=[]),
                         source_language: str = Form("auto"), target_language: str = Form("Chinese")):
    async with app.state.package_import_lock:
        return await _import_package(project_id, background, word_files, ppt_files,
                                     source_language, target_language)


async def _import_package(project_id: str, background: BackgroundTasks,
                          word_files: list[UploadFile], ppt_files: list[UploadFile],
                          source_language: str, target_language: str):
    if not db.row("SELECT id FROM projects WHERE id=?", (project_id,)):
        raise HTTPException(404, "教材项目不存在")
    if not word_files and not ppt_files:
        raise HTTPException(422, "请至少选择一个 Word 或 PPT 文件")
    if source_language not in SOURCE_LANGUAGES or target_language not in TARGET_LANGUAGES:
        raise HTTPException(422, "语言设置无效")
    if source_language != "auto" and source_language == target_language:
        raise HTTPException(422, "源语言与目标语言不能相同")
    incoming = [("word", upload) for upload in word_files] + [("ppt", upload) for upload in ppt_files]
    keys: dict[str, dict[str, list[UploadFile]]] = {}
    for family, upload in incoming:
        extension = Path(upload.filename or "").suffix.lower()
        allowed = {".doc", ".docx"} if family == "word" else {".ppt", ".pptx"}
        if extension not in allowed:
            raise HTTPException(415, f"{upload.filename or '文件'} 不属于{'Word' if family == 'word' else 'PPT'}栏允许的格式")
        key = _chapter_key(upload.filename or "")
        keys.setdefault(key, {"word": [], "ppt": []})[family].append(upload)
    duplicates = [key for key, group in keys.items() if len(group["word"]) > 1 or len(group["ppt"]) > 1]
    if duplicates:
        raise HTTPException(409, f"发现同一栏目中的重复章节文件：{', '.join(duplicates[:5])}")

    # A second click, a retry after a lost response, or a later re-import must
    # reuse the same original. Check project-wide so manual chapter moves and
    # renaming cannot accidentally turn an unchanged file into a new task.
    originals = db.rows("""SELECT f.*, v.checksum AS original_checksum FROM files f
                         LEFT JOIN file_versions v ON v.file_id=f.id AND v.version_type='original'
                         WHERE f.project_id=? AND f.status<>'deleted' ORDER BY f.created_at""", (project_id,))
    by_name: dict[str, list[dict]] = {}
    for file in originals:
        by_name.setdefault(file["original_name"].casefold(), []).append(file)
    pending, skipped = [], []
    reused_chapters = {}
    for family, upload in incoming:
        name = safe_filename(upload.filename or "upload")
        candidates = by_name.get(name.casefold(), [])
        if not candidates:
            pending.append((family, upload))
            continue
        digest = await upload_checksum(upload)
        match = next((file for file in candidates
                      if file["original_checksum"] == digest
                      and file["source_language"] == source_language
                      and file["target_language"] == target_language), None)
        if not match:
            raise HTTPException(409, f"项目中已存在同名文件“{name}”，但内容或翻译语言不同。"
                                "本次未导入任何文件，也未覆盖原件；请核对后更换文件名或新建项目。")
        skipped.append({"id": match["id"], "chapter": match["chapter_id"], "family": family, "name": name})
        reused_chapters[_chapter_key(upload.filename or "")] = match["chapter_id"]

    existing = { _chapter_key(chapter["name"]): chapter for chapter in db.rows("SELECT * FROM chapters WHERE project_id=?", (project_id,)) }
    created: dict[str, str] = {}
    chapters_created = 0
    for key in dict.fromkeys(_chapter_key(upload.filename or "") for _, upload in pending):
        group = keys[key]
        if reused_chapters.get(key):
            created[key] = reused_chapters[key]
            continue
        chapter = existing.get(key)
        if not chapter:
            label = Path((group["word"] or group["ppt"])[0].filename or key).stem
            pos = db.scalar("SELECT COALESCE(MAX(position),-1)+1 FROM chapters WHERE project_id=?", (project_id,))
            chapter_id, now = db.new_id(), db.utcnow()
            db.execute("INSERT INTO chapters(id,project_id,name,position,created_at,updated_at) VALUES(?,?,?,?,?,?)", (chapter_id, project_id, label, pos, now, now))
            chapters_created += 1
        else:
            chapter_id = chapter["id"]
        created[key] = chapter_id
    saved = []
    for family, upload in pending:
        key, fid, now = _chapter_key(upload.filename or ""), db.new_id(), db.utcnow()
        path = await save_upload(upload, fid)
        ext = path.suffix.lower()
        db.execute("INSERT INTO files(id,project_id,chapter_id,original_name,extension,kind,mode,status,source_language,target_language,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (fid, project_id, created[key], path.name, ext, _file_kind(ext), "chapter", "preflight", source_language, target_language, now, now))
        add_version(fid, "original", path, {"immutable": True, "package_family": family})
        background.add_task(prepare_file, fid)
        saved.append({"id": fid, "chapter": created[key], "family": family, "name": path.name})
    if saved:
        db.execute("UPDATE projects SET workflow_status='structure_review',updated_at=? WHERE id=?", (db.utcnow(), project_id))
    paired = sum(1 for group in keys.values() if group["word"] and group["ppt"])
    return {"files": saved, "skipped_files": skipped, "chapters_created": chapters_created, "paired_chapters": paired,
            "word_only": sum(1 for group in keys.values() if group["word"] and not group["ppt"]),
            "ppt_only": sum(1 for group in keys.values() if group["ppt"] and not group["word"])}


@app.get("/api/files/{file_id}")
def file_get(file_id: str):
    item=db.row("SELECT * FROM files WHERE id=?",(file_id,))
    if not item: raise HTTPException(404,"文件不存在")
    item["versions"]=db.rows("SELECT id,version_type,sequence,size,checksum,metadata_json,created_at FROM file_versions WHERE file_id=? ORDER BY created_at",(file_id,))
    review = db.row("SELECT * FROM file_versions WHERE file_id=? AND version_type='sync_review' ORDER BY sequence DESC LIMIT 1", (file_id,))
    if review and sync_review_available(file_id, review):
        item["sync_review"] = {"id": review["id"], **(review.get("metadata") or {})}
    item["unit_counts"]={r["status"]:r["n"] for r in db.rows("SELECT status,COUNT(*) n FROM translation_units WHERE file_id=? GROUP BY status",(file_id,))}
    return item


@app.get("/api/files/{file_id}/units")
def units(file_id: str,status: str|None=None):
    sql="SELECT * FROM translation_units WHERE file_id=?"; params=[file_id]
    if status: sql+=" AND status=?"; params.append(status)
    return {"units":db.rows(sql+" ORDER BY page,CAST(stable_key AS INTEGER),stable_key",params)}


@app.get("/api/files/{file_id}/preview/{page_number}")
def file_preview(file_id: str,page_number: int,version_id: str|None=None):
    file=db.row("SELECT * FROM files WHERE id=?",(file_id,))
    if not file: raise HTTPException(404,"文件不存在")
    if page_number < 1 or page_number > max(1, int((file.get('preflight') or {}).get('pages') or 1)):
        raise HTTPException(404, "页码超出范围")
    version=db.row("SELECT * FROM file_versions WHERE id=? AND file_id=?", (version_id,file_id)) if version_id else current_version(file_id)
    if not version: raise HTTPException(404, "文件版本不存在")
    source,cache=preview_source(version,page_number)
    try: path=render_preview(source,page_number,cache)
    except RuntimeError as exc: raise HTTPException(409,str(exc)) from exc
    return FileResponse(path,media_type="image/png")


@app.get("/api/files/{file_id}/pages/{page_number}/objects")
def ppt_objects(file_id: str, page_number: int):
    version = current_version(file_id)
    source = Path(version["path"])
    if source.suffix.lower() != '.pptx':
        raise HTTPException(415, "当前原位编辑仅支持 PowerPoint 文件")
    try:
        result = page_objects(str(source), source.stat().st_mtime_ns, page_number)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {**result, "version_id": version["id"]}


@app.get("/api/files/{file_id}/pages/{page_number}/word-objects")
def word_objects(file_id: str, page_number: int):
    file = db.row("SELECT * FROM files WHERE id=?", (file_id,))
    if not file or file["kind"] != "word":
        raise HTTPException(415, "当前页面对象编辑仅支持 Word 文件")
    version = current_version(file_id)
    source, cache = preview_source(version, page_number)
    units = db.rows("SELECT * FROM translation_units WHERE file_id=?", (file_id,))
    try:
        result = word_page_objects(source, page_number, cache, units)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {**result, "version_id": version["id"]}


@app.get("/api/files/{file_id}/pages/{page_number}/review-context")
def ppt_review_context(file_id: str, page_number: int, object_id: str):
    return review_context(file_id, page_number, object_id)


@app.post("/api/files/{file_id}/reopen-review")
def file_reopen_review(file_id: str):
    return reopen_review(file_id)


@app.post('/api/files/{file_id}/replace/preview')
def file_replace_preview(file_id: str, body: FileReplaceIn):
    try:
        return file_replace.preview(file_id, body.find_text, body.replace_text, body.case_sensitive)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(422, '无法读取当前文件进行替换；原文件和已有版本已保留') from exc


@app.post('/api/files/{file_id}/replace/apply')
def file_replace_apply(file_id: str, body: FileReplaceIn):
    if not body.preview_token:
        raise HTTPException(422, '请先预览替换结果')
    try:
        return file_replace.apply(file_id, body.find_text, body.replace_text, body.case_sensitive, body.preview_token)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(422, '本次替换未完成；请重新打开文件检查，已有发布版本保持不变') from exc


@app.patch("/api/files/{file_id}/pages/{page_number}/text")
def ppt_text(file_id: str, page_number: int, body: PptTextPatch):
    return save_edit(file_id, page_number, body.object_id, body.base_version, paragraphs=body.paragraphs)


@app.post("/api/files/{file_id}/pages/{page_number}/image")
def ppt_image(file_id: str, page_number: int, base_version: str=Form(...), object_id: str=Form(...), upload: UploadFile=File(...)):
    content = upload.file.read(10*1024*1024+1)
    if len(content) > 10*1024*1024:
        raise HTTPException(413, "图片不能超过 10 MB")
    return save_edit(file_id, page_number, object_id, base_version, image=content)


@app.post("/api/files/{file_id}/pages/{page_number}/apply-same-source")
def ppt_apply_same_source(file_id: str, page_number: int, body: ReviewObjectAction):
    return apply_same_source(file_id, page_number, body.object_id, body.base_version)


@app.post("/api/files/{file_id}/pages/{page_number}/translation-memory")
def ppt_save_review_memory(file_id: str, page_number: int, body: ReviewObjectAction):
    return save_review_memory(file_id, page_number, body.object_id, body.base_version)


@app.patch("/api/units/{unit_id}")
@serialized
def unit_patch(unit_id: str,body: UnitPatch,background: BackgroundTasks):
    current=db.row("SELECT * FROM translation_units WHERE id=?",(unit_id,))
    if not current: raise HTTPException(404,"翻译单元不存在")
    if db.row("SELECT id FROM files WHERE id=? AND status='deleted'", (current["file_id"],)):
        raise HTTPException(410, "文件已删除，请先在教材项目中恢复")
    file = db.row("SELECT * FROM files WHERE id=?", (current['file_id'],))
    if file['kind'] == 'word' and file['status'] != 'review':
        raise HTTPException(409, "Word 已发布，请先点击“继续校对”再修改")
    review = db.row("SELECT * FROM file_versions WHERE file_id=? AND version_type='review' ORDER BY sequence DESC LIMIT 1", (current['file_id'],))
    if review and not is_word_text_review(review):
        raise HTTPException(409, "请在页面内编辑，避免覆盖已有的原位校对修改")
    if current["revision"]!=body.revision: raise HTTPException(409,"该译文已被其他修改更新，请刷新后重试")
    text=body.human_text if body.human_text is not None else current.get("human_text")
    status=body.status or ("modified" if body.human_text is not None else current["status"])
    db.execute("UPDATE translation_units SET human_text=?,status=?,revision=revision+1,updated_at=? WHERE id=?",(text,status,db.utcnow(),unit_id))
    if status=="confirmed" and text:
        file_memory.remember(current['file_id'], current['source_text'], text, unit_id)
    background.add_task(refresh_machine_version, current["file_id"])
    return db.row("SELECT * FROM translation_units WHERE id=?",(unit_id,))


@app.post("/api/files/{file_id}/translate")
@serialized
def translate_start(file_id: str,background: BackgroundTasks,provider_id: str|None=None):
    file=db.row("SELECT * FROM files WHERE id=?",(file_id,))
    if not file or file["status"] not in {"ready","review","failed"}: raise HTTPException(409,"文件尚未完成预检或当前状态不可翻译")
    if file.get("project_id"):
        raise HTTPException(409, "教材项目请先确认结构，再使用“开始翻译项目”按章节执行")
    if db.row("SELECT id FROM file_versions WHERE file_id=? AND version_type='review'", (file_id,)):
        raise HTTPException(409, "此文件已有人工校对版本；如需重新翻译，请另行上传原件")
    key=f"translate:{file_id}:{db.scalar('SELECT COALESCE(MAX(revision),0) FROM translation_units WHERE file_id=?',(file_id,))}:{provider_id or 'default'}"
    existing=db.row("SELECT * FROM tasks WHERE idempotency_key=?",(key,))
    if existing and existing["status"] in {"queued","running","completed"}: return existing
    tid,now=db.new_id(),db.utcnow(); db.execute("INSERT INTO tasks(id,file_id,task_type,status,idempotency_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",(tid,file_id,"translate","queued",key,now,now))
    background.add_task(schedule_translation,tid,provider_id)
    return db.row("SELECT * FROM tasks WHERE id=?",(tid,))


@app.post("/api/files/{file_id}/publish")
def file_publish(file_id: str):
    try: vid=publish(file_id)
    except RuntimeError as exc: raise HTTPException(409,str(exc)) from exc
    return {"version_id":vid}


@app.get("/api/files/{file_id}/qa-blockers")
def file_qa_blockers(file_id: str):
    if not db.row("SELECT id FROM files WHERE id=?", (file_id,)):
        raise HTTPException(404, "文件不存在")
    blockers = []
    for unit in release_qa_units(file_id):
        if unit["status"] == "confirmed":
            continue
        for issue in unit.get("qa") or []:
            if issue.get("severity") == "blocker":
                blockers.append({"unit_id": unit["id"], "page": unit.get("page"), "object_ref": unit.get("object_ref"),
                                 "source_text": unit["source_text"], "target_text": unit.get("human_text") or unit.get("machine_text") or "",
                                 "code": issue.get("code"), "message": issue.get("message", "需要校对")})
    return {"blockers": blockers}


@app.post("/api/files/{file_id}/repair-terms")
def file_repair_terms(file_id: str):
    try:
        return auto_repair_missing_terms(file_id)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/files/{file_id}/confirm-manual-term-exceptions")
def file_confirm_manual_term_exceptions(file_id: str):
    try:
        return confirm_manual_term_exceptions(file_id)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/versions/{version_id}/download")
def download(version_id: str):
    version=db.row("SELECT * FROM file_versions WHERE id=?",(version_id,))
    if not version: raise HTTPException(404,"版本不存在")
    path=Path(version["path"])
    if not path.exists(): raise HTTPException(410,"版本文件已丢失")
    return FileResponse(path,filename=path.name)


@app.get("/api/providers")
def provider_list():
    records=db.rows("SELECT * FROM providers WHERE id<>'custom' ORDER BY CASE id WHEN 'qwen-mt' THEN 1 WHEN 'deepseek' THEN 2 WHEN 'kimi' THEN 3 ELSE 4 END,name")
    for r in records:
        r["api_key_configured"]=bool(r.pop("api_key", "")); r.pop("api_key",None)
        r["is_active"] = bool(r["enabled"] and r["is_default"])
    return {"providers":records}


@app.put("/api/providers/{provider_id}")
def provider_save(provider_id: str,body: ProviderIn):
    current=db.row("SELECT * FROM providers WHERE id=?",(provider_id,))
    if not current or provider_id == "custom": raise HTTPException(404,"Provider 不存在")
    key=current["api_key"] if body.api_key is None or body.api_key=="" else body.api_key
    activate = bool(body.enabled and body.is_default)
    if activate and not key:
        raise HTTPException(422,"请先填写 API Key，才能设为当前翻译服务")
    settings = dict(body.config)
    if body.protocol == 'qwen_mt':
        limits = {'rpm': (1,60000,60), 'tpm': (1000,100000000,18000), 'concurrency': (1,8,4), 'max_output_tokens': (256,8192,8192)}
        for name, (lower, upper, default) in limits.items():
            value = settings.get(name, default)
            try:
                parsed = int(value)
                valid = not isinstance(value, bool) and float(value) == parsed and lower <= parsed <= upper
            except (ValueError, TypeError, OverflowError):
                valid = False
            if not valid:
                labels = {'rpm':'每分钟请求次数','tpm':'每分钟 Token 预算','concurrency':'文件内并发数','max_output_tokens':'单次译文长度上限'}
                raise HTTPException(422, f'{labels[name]}必须为 {lower}～{upper} 范围内的整数')
            settings[name] = parsed
    with db.connect() as conn:
        if activate:
            conn.execute("UPDATE providers SET enabled=0,is_default=0 WHERE id<>?",(provider_id,))
        conn.execute("UPDATE providers SET name=?,protocol=?,base_url=?,api_key=?,model=?,enabled=?,is_default=?,is_fallback=?,config_json=?,updated_at=? WHERE id=?",
                     (body.name,body.protocol,body.base_url,key,body.model,int(activate),int(activate),int(body.is_fallback),json.dumps(settings,ensure_ascii=False),db.utcnow(),provider_id))
    return {"ok":True}


@app.post("/api/providers")
def provider_create(body: ProviderCreate):
    provider_id = f"custom-{db.new_id()[:12]}"
    db.execute("INSERT INTO providers(id,name,protocol,base_url,api_key,model,enabled,is_default,is_fallback,config_json,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (provider_id,body.name,"openai_chat",body.base_url.rstrip("/"),body.api_key or "",body.model,0,0,0,
                json.dumps({"temperature":0.1,"batch_size":20,"concurrency":2,"rpm":0,"timeout":120,"retries":3,"backoff":2,"structured_output":True,"headers":{},"prompt":"Translate each item faithfully from {source_lang} into {target_lang}. Return only a JSON object using the same keys."},ensure_ascii=False),db.utcnow()))
    return {"id":provider_id}


@app.delete("/api/providers/{provider_id}")
def provider_delete(provider_id: str):
    provider = db.row("SELECT id,is_default FROM providers WHERE id=?", (provider_id,))
    if not provider or not provider_id.startswith("custom-"):
        raise HTTPException(404, "仅可删除自定义 Provider")
    db.execute("DELETE FROM providers WHERE id=?", (provider_id,))
    return {"ok": True, "was_active": bool(provider["is_default"])}


@app.post("/api/providers/{provider_id}/test")
def provider_test(provider_id: str):
    provider = db.row("SELECT * FROM providers WHERE id=?",(provider_id,))
    if not provider or provider_id == "custom": raise HTTPException(404,"Provider 不存在")
    if not provider.get("api_key"):
        raise HTTPException(422,"尚未配置 API Key")
    try:
        translate(provider,TranslationRequest([("connection-check","Connection test")],"English","Chinese",[],[]))
    except ProviderError as exc:
        db.execute("UPDATE providers SET last_test_status='failed',last_tested_at=?,last_test_message=?,updated_at=? WHERE id=?",
                   (db.utcnow(),str(exc)[:300],db.utcnow(),provider_id))
        raise HTTPException(502,f"连接失败：{exc}") from exc
    db.execute("UPDATE providers SET last_test_status='success',last_tested_at=?,last_test_message='',updated_at=? WHERE id=?",
               (db.utcnow(),db.utcnow(),provider_id))
    return {"ok":True,"message":"连接成功"}


@app.get("/api/glossary")
def glossary(project_id: str|None=None):
    return {"terms":db.rows("SELECT * FROM glossary_terms WHERE project_id IS ? ORDER BY LENGTH(source) DESC",(project_id,))}


@app.post("/api/glossary")
def glossary_add(body: TermIn):
    tid=db.new_id(); db.execute("INSERT INTO glossary_terms(id,project_id,source,target,aliases_json,chinese_aliases_json,mode,case_sensitive,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                               (tid,body.project_id,body.source,body.target,json.dumps(body.aliases,ensure_ascii=False),json.dumps(body.chinese_aliases,ensure_ascii=False),body.mode,int(body.case_sensitive),db.utcnow()))
    term = db.row("SELECT * FROM glossary_terms WHERE id=?",(tid,))
    return {**term, "revalidation": revalidate_terminology_qa(body.project_id)}


@app.put("/api/glossary/{term_id}")
def glossary_update(term_id: str, body: TermIn):
    current = db.row("SELECT * FROM glossary_terms WHERE id=?", (term_id,))
    if not current:
        raise HTTPException(404, "术语不存在")
    siblings = db.rows("SELECT id,source FROM glossary_terms WHERE project_id IS ? AND id<>?",
                       (current.get("project_id"), term_id))
    if any(normalize(item["source"]) == normalize(body.source) for item in siblings):
        raise HTTPException(409, "同一术语库中已存在相同英文术语")
    db.execute("UPDATE glossary_terms SET source=?,target=?,aliases_json=?,chinese_aliases_json=?,mode=?,case_sensitive=?,updated_at=? WHERE id=?",
               (body.source, body.target, json.dumps(body.aliases, ensure_ascii=False),
                json.dumps(body.chinese_aliases, ensure_ascii=False), body.mode,
                int(body.case_sensitive), db.utcnow(), term_id))
    term = db.row("SELECT * FROM glossary_terms WHERE id=?", (term_id,))
    return {**term, "revalidation": revalidate_terminology_qa(current.get("project_id"))}


@app.delete("/api/glossary/{term_id}")
def glossary_delete(term_id: str):
    current = db.row("SELECT * FROM glossary_terms WHERE id=?", (term_id,))
    if not current:
        raise HTTPException(404, "术语不存在")
    db.execute("DELETE FROM glossary_terms WHERE id=?", (term_id,))
    return {"ok": True, "revalidation": revalidate_terminology_qa(current.get("project_id"))}


@app.get("/api/glossary/export")
def glossary_export():
    terms = db.rows("SELECT * FROM glossary_terms WHERE project_id IS NULL ORDER BY LENGTH(source) DESC")
    return StreamingResponse(iter([export_global_terms(terms)]),
                             media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={
                                 "Content-Disposition": "attachment; filename=SITRAIN-global-glossary-v2.xlsx",
                                 # A downloaded glossary must never be served from an earlier UI schema.
                                 "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                                 "Pragma": "no-cache",
                                 "Expires": "0",
                             })


@app.post("/api/glossary/import")
async def glossary_import(upload: UploadFile = File(...)):
    if Path(upload.filename or "").suffix.lower() != ".xlsx":
        raise HTTPException(415, "请上传 .xlsx 格式的术语表")
    terms, errors = parse_global_terms(await upload.read())
    existing = {normalize(term["source"]) for term in db.rows("SELECT source FROM glossary_terms WHERE project_id IS NULL")}
    added = skipped = 0
    with db.connect() as conn:
        for term in terms:
            source = str(term["source"])
            key = normalize(source)
            if key in existing:
                skipped += 1
                continue
            conn.execute("INSERT INTO glossary_terms(id,project_id,source,target,aliases_json,chinese_aliases_json,mode,case_sensitive,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         (db.new_id(), None, source, str(term["target"]), json.dumps(term["aliases"], ensure_ascii=False), json.dumps(term["chinese_aliases"], ensure_ascii=False), "required", 0, db.utcnow()))
            existing.add(key)
            added += 1
    revalidation = revalidate_terminology_qa() if added else {"files": 0, "units": 0, "blockers": 0}
    return {"added": added, "skipped": skipped, "invalid": len(errors), "errors": errors[:20], "revalidation": revalidation}


@app.post("/api/chapters/{chapter_id}/sync/map")
def sync_map(chapter_id: str):
    try:
        mappings = create_mappings(chapter_id)
        return {"mappings": mappings, 'no_sync_required': not mappings}
    except RuntimeError as exc: raise HTTPException(409,str(exc)) from exc


@app.post("/api/chapters/{chapter_id}/sync/apply")
def sync_apply(chapter_id: str):
    try:
        version_id = apply_sync(chapter_id)
        version = db.row("SELECT * FROM file_versions WHERE id=?", (version_id,))
        return {"version_id":version_id, "word_file_id":version.get("file_id"), "mapping_count":(version.get("metadata") or {}).get("mapping_count", 0),
                "unmapped_count":(version.get("metadata") or {}).get("unmapped_count", 0),
                "pending_count":(version.get("metadata") or {}).get("pending_count", 0),
                "changed_pages":(version.get("metadata") or {}).get("changed_pages", [])}
    except RuntimeError as exc: raise HTTPException(409,str(exc)) from exc


@app.post("/api/files/{file_id}/sync-review/confirm")
def sync_review_confirm(file_id: str):
    version = db.row("SELECT * FROM file_versions WHERE file_id=? AND version_type='sync_review' ORDER BY sequence DESC LIMIT 1", (file_id,))
    if not version:
        raise HTTPException(409, "当前 Word 没有待确认的同步后校验版")
    file = db.row("SELECT * FROM files WHERE id=?", (file_id,))
    if file['status'] != 'published' or not sync_review_available(file_id, version):
        raise HTTPException(409, "Word 正在校对或同步版本已过期，请先完成校对发布并重新生成同步 Word")
    if file and file.get("chapter_id") and sync_needs_apply(file["chapter_id"], version):
        raise HTTPException(409, "图片对应关系尚未全部确认，或已发生变化；请完成确认并重新生成同步 Word")
    metadata = version.get("metadata") or {}
    metadata["sync_review_confirmed"] = True
    metadata["sync_review_confirmed_at"] = db.utcnow()
    db.execute("UPDATE file_versions SET metadata_json=? WHERE id=?", (json.dumps(metadata, ensure_ascii=False), version["id"]))
    return {"version_id": version["id"], "changed_pages": metadata.get("changed_pages") or []}


def _chapter_delivery_versions(chapter_id: str) -> list[dict]:
    files = db.rows("SELECT * FROM files WHERE chapter_id=? AND status<>'deleted'", (chapter_id,))
    gate = _chapter_sync_gate(chapter_id, files)
    if gate and gate["code"] == "mapping":
        raise HTTPException(409, "本章尚未确认 Word 图片与 PPT 页的对应关系；请先点击“确认图文对应”")
    if gate and gate["code"] == "sync_review":
        raise HTTPException(409, "本章同步后的 Word 尚未校验；请先完成“确认同步后 Word 交付”")
    versions = []
    for file in files:
        sync = db.row("SELECT * FROM file_versions WHERE file_id=? AND version_type='sync_review' ORDER BY sequence DESC LIMIT 1", (file["id"],))
        if sync and not sync_review_available(file["id"], sync):
            sync = None
        if sync and not (sync.get("metadata") or {}).get("sync_review_confirmed"):
            raise HTTPException(409, f"{file['original_name']} 的 PPT 图片更新后尚未校验，请先打开 Word 完成“确认同步后 Word 交付”")
        if sync and (sync.get("metadata") or {}).get("sync_review_confirmed"):
            versions.append(sync)
            continue
        published = db.row("SELECT * FROM file_versions WHERE file_id=? AND version_type='published' ORDER BY sequence DESC LIMIT 1", (file["id"],))
        if published:
            versions.append(published)
    return versions


@app.patch("/api/mappings/{mapping_id}")
def sync_mapping_confirm(mapping_id: str, body: MappingPatch):
    if not body.confirmed:
        raise HTTPException(409, "请通过待确认图片页面明确确认对应关系")
    return sync_mapping_decision(mapping_id, MappingDecision(slide_number=body.slide_number))


@app.get("/api/chapters/{chapter_id}/sync/pending")
def sync_pending(chapter_id: str, limit: int | None = None):
    try:
        return pending_review(chapter_id, max(1, min(limit, 1000)) if limit is not None else None)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/chapters/{chapter_id}/sync/word-pages")
def sync_word_pages(chapter_id: str):
    mapping = db.row("SELECT word_file_id FROM ppt_word_mappings WHERE chapter_id=? LIMIT 1", (chapter_id,))
    if not mapping:
        raise HTTPException(409, "请先建立图片对应关系")
    try:
        return word_page_index(mapping["word_file_id"], generate=True)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/mappings/{mapping_id}/word-image")
def sync_word_image(mapping_id: str):
    mapping = db.row("SELECT * FROM ppt_word_mappings WHERE id=?", (mapping_id,))
    if not mapping:
        raise HTTPException(404, "图片映射不存在")
    source = Path(_latest(mapping["word_file_id"], "working", "original")["path"])
    try:
        with zipfile.ZipFile(source) as archive:
            image = Image.open(io.BytesIO(archive.read(mapping["media_part"])))
            if image.format in {"WMF", "EMF"}:
                image.load(dpi=240)
            image.thumbnail((3200, 2400), Image.Resampling.LANCZOS)
            if image.mode == "RGBA":
                background = Image.new("RGB", image.size, "white")
                background.paste(image, mask=image.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
        output = io.BytesIO(); image.save(output, "PNG")
    except Exception as exc:
        raise HTTPException(422, f"无法渲染 Word 图片：{exc}") from exc
    return Response(output.getvalue(), media_type="image/png")


@app.post("/api/mappings/{mapping_id}/decision")
def sync_mapping_decision(mapping_id: str, body: MappingDecision):
    mapping = db.row("SELECT * FROM ppt_word_mappings WHERE id=?", (mapping_id,))
    if not mapping:
        raise HTTPException(404, "图片映射不存在")
    try:
        return save_mapping_decision(mapping_id, body.slide_number, body.keep_original)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/chapters/{chapter_id}/package")
def chapter_package(chapter_id: str):
    chapter=db.row("SELECT * FROM chapters WHERE id=?",(chapter_id,))
    if not chapter: raise HTTPException(404,"章节不存在")
    versions = _chapter_delivery_versions(chapter_id)
    if not versions: raise HTTPException(409,"章节尚无发布版本")
    target=file_dir(chapter_id)/f"{chapter['name']}_交付包.zip"
    if target.exists(): target=target.with_name(f"{target.stem}_{db.new_id()[:8]}.zip")
    with zipfile.ZipFile(target,"x",zipfile.ZIP_DEFLATED) as archive:
        for v in versions: archive.write(v["path"],Path(v["path"]).name)
        report={"chapter":chapter["name"],"generated_at":db.utcnow(),"files":[{"name":Path(v["path"]).name,"sha256":v["checksum"]} for v in versions]}
        archive.writestr("QA-交付清单.json",json.dumps(report,ensure_ascii=False,indent=2))
    return FileResponse(target,filename=target.name)


@app.get("/api/projects/{project_id}/package")
def project_package(project_id: str):
    project = db.row("SELECT * FROM projects WHERE id=?", (project_id,))
    if not project:
        raise HTTPException(404, "教材项目不存在")
    versions = []
    for chapter in db.rows("SELECT * FROM chapters WHERE project_id=? ORDER BY position, created_at", (project_id,)):
        versions.extend([{**version, "chapter_name": chapter["name"]} for version in _chapter_delivery_versions(chapter["id"])])
    if not versions:
        raise HTTPException(409, "项目尚无可交付的发布版本")
    target = file_dir(project_id) / f"{project['name']}_整体交付包.zip"
    if target.exists():
        target = target.with_name(f"{target.stem}_{db.new_id()[:8]}.zip")
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as archive:
        for version in versions:
            archive.write(version["path"], str(Path(version["chapter_name"]) / Path(version["path"]).name))
        report = {"project": project["name"], "generated_at": db.utcnow(),
                  "files": [{"chapter": v["chapter_name"], "name": Path(v["path"]).name,
                             "sha256": v["checksum"]} for v in versions]}
        archive.writestr("QA-整体交付清单.json", json.dumps(report, ensure_ascii=False, indent=2))
    return FileResponse(target, filename=target.name)


app.mount("/",StaticFiles(directory=STATIC,html=True),name="static")
