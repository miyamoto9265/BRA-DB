"""BRA-DB 登録 API

import_bra_project.py の取り込み処理を HTTP から呼べるようにする薄い層。
BRA-DB と同じサーバー上で動かし、nginx などの TLS 終端の後ろに置く想定。

起動例（リポジトリのルートで）:
    uvicorn api.app:app --host 127.0.0.1 --port 8080 --workers 1

設定は環境変数で与える（api/.env.example を参照）。
"""

import hmac
import io
import logging
import os
import re
import sys
import tempfile
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import List, Optional

import psycopg2
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from psycopg2.extras import RealDictCursor

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import import_bra_project as importer  # noqa: E402

API_VERSION = "0.1.0"

SHEETS = ("Project", "References", "Circuits", "Connections", "FRG")
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_.~]{1,100}$")
MAX_ZIP_ENTRIES = 50


# =============================================================================
# 設定
# =============================================================================

def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def db_config() -> dict:
    cfg = {
        "host": os.environ.get("BRA_DB_HOST", "localhost"),
        "port": _env_int("BRA_DB_PORT", 5432),
        "dbname": os.environ.get("BRA_DB_NAME", "bradb"),
        "user": os.environ.get("BRA_DB_USER", ""),
        "password": os.environ.get("BRA_DB_PASSWORD", ""),
    }
    sslmode = os.environ.get("BRA_DB_SSLMODE", "").strip()
    if sslmode:
        cfg["sslmode"] = sslmode
    return cfg


def api_tokens() -> dict:
    """BRA_API_TOKENS="name1:token1,name2:token2" を {token: name} にする。"""
    tokens = {}
    for item in os.environ.get("BRA_API_TOKENS", "").split(","):
        item = item.strip()
        if not item:
            continue
        name, sep, token = item.partition(":")
        if not sep or not name.strip() or len(token.strip()) < 16:
            raise RuntimeError(
                "BRA_API_TOKENS の形式が不正です（name:token をカンマ区切り、token は16文字以上）"
            )
        tokens[token.strip()] = name.strip()
    return tokens


def max_upload_bytes() -> int:
    return _env_int("BRA_API_MAX_UPLOAD_MB", 50) * 1024 * 1024


def import_wait_seconds() -> int:
    return _env_int("BRA_API_IMPORT_WAIT_SEC", 600)


# =============================================================================
# 共通部品
# =============================================================================

app = FastAPI(
    title="BRA-DB 登録 API",
    version=API_VERSION,
    description="BRA データ（シートの CSV 5枚）を BRA-DB に登録する API。",
)

# 取り込み処理はモジュール内の状態（列解決のキャッシュや警告の集計）を使うため、
# 1プロセス内では1件ずつ実行する。
_import_lock = threading.Lock()


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, log: Optional[list] = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.log = log or []


@app.exception_handler(ApiError)
def _api_error_handler(_request, exc: ApiError):
    body = {"error": {"code": exc.code, "message": exc.message}}
    if exc.log:
        body["log"] = exc.log
    return JSONResponse(status_code=exc.status, content=body)


def require_client(authorization: Optional[str] = Header(default=None)) -> str:
    """Authorization: Bearer <token> を確かめ、呼び出し元の名前を返す。"""
    tokens = api_tokens()
    if not tokens:
        raise ApiError(503, "not_configured", "API トークンが設定されていません（BRA_API_TOKENS）")
    scheme, _, presented = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not presented:
        raise ApiError(401, "unauthorized", "Authorization: Bearer <token> が必要です")
    presented = presented.strip()
    for token, name in tokens.items():
        if hmac.compare_digest(token.encode(), presented.encode()):
            return name
    raise ApiError(401, "unauthorized", "トークンが正しくありません")


def _connect():
    try:
        conn = psycopg2.connect(**db_config())
    except psycopg2.OperationalError as e:
        raise ApiError(503, "db_unavailable", f"BRA-DB に接続できません: {e}".strip())
    with conn.cursor() as cur:
        cur.execute('SET search_path = ag_catalog, "$user", public')
    return conn


class _LogCollector(logging.Handler):
    """取り込み中のログを集め、応答に含める。"""

    def __init__(self):
        super().__init__(level=logging.INFO)
        self.records: List[dict] = []

    def emit(self, record):
        self.records.append({"level": record.levelname, "message": record.getMessage()})

    def warnings(self) -> list:
        return [r for r in self.records if r["level"] in ("WARNING", "ERROR", "CRITICAL")]


# =============================================================================
# アップロードの展開
# =============================================================================

def _sheet_of(filename: str, project_id: str) -> Optional[str]:
    """ファイル名 <project_id>_<Sheet>.csv からシート名を返す（大文字小文字は区別しない）。"""
    base = os.path.basename(filename.replace("\\", "/"))
    prefix = f"{project_id}_".lower()
    low = base.lower()
    if not low.startswith(prefix) or not low.endswith(".csv"):
        return None
    middle = low[len(prefix):-4]
    for sheet in SHEETS:
        if middle == sheet.lower():
            return sheet
    return None


def _store(files: dict, sheet: str, data: bytes, origin: str) -> None:
    if sheet in files:
        raise ApiError(400, "bad_upload", f"{sheet} シートの CSV が2つあります（{origin}）")
    files[sheet] = data


def _read_upload(upload: UploadFile, limit: int) -> bytes:
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise ApiError(413, "too_large", f"アップロードが上限 {limit // (1024 * 1024)} MB を超えています")
    return data


def collect_sheets(project_id: str, uploads: List[UploadFile]) -> dict:
    """アップロード（zip または CSV）から {シート名: bytes} を作る。"""
    limit = max_upload_bytes()
    files: dict = {}
    total = 0
    for up in uploads:
        data = _read_upload(up, limit)
        total += len(data)
        if total > limit:
            raise ApiError(413, "too_large", f"アップロードが上限 {limit // (1024 * 1024)} MB を超えています")
        name = up.filename or ""
        if name.lower().endswith(".zip"):
            try:
                zf = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile:
                raise ApiError(400, "bad_upload", f"zip を開けません: {name}")
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > MAX_ZIP_ENTRIES:
                raise ApiError(400, "bad_upload", f"zip 内のファイルが多すぎます（{len(infos)} 件）")
            for info in infos:
                if "__MACOSX/" in info.filename:
                    continue
                sheet = _sheet_of(info.filename, project_id)
                if sheet is None:
                    continue
                if info.file_size > limit:
                    raise ApiError(413, "too_large", f"{info.filename} が大きすぎます")
                with zf.open(info) as f:
                    content = f.read(limit + 1)
                if len(content) > limit:
                    raise ApiError(413, "too_large", f"{info.filename} が大きすぎます")
                _store(files, sheet, content, f"{name}:{info.filename}")
        else:
            sheet = _sheet_of(name, project_id)
            if sheet is None:
                raise ApiError(
                    400, "bad_upload",
                    f"ファイル名が {project_id}_<シート名>.csv の形ではありません: {name}",
                )
            _store(files, sheet, data, name)
    return files


def write_sheets(dirpath: str, project_id: str, files: dict) -> None:
    for sheet, data in files.items():
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ApiError(400, "bad_upload", f"{sheet} シートの CSV が UTF-8 ではありません")
        with open(os.path.join(dirpath, f"{project_id}_{sheet}.csv"), "w",
                  encoding="utf-8", newline="") as f:
            f.write(text)


# =============================================================================
# エンドポイント
# =============================================================================

@app.get("/healthz")
def healthz():
    """API と BRA-DB への接続を確かめる（認証不要）。"""
    try:
        conn = _connect()
    except ApiError as e:
        return JSONResponse(status_code=503, content={"status": "ng", "db": "unavailable",
                                                      "detail": e.message})
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
    finally:
        conn.close()
    return {"status": "ok", "db": "ok", "api_version": API_VERSION,
            "importer_version": importer.SCRIPT_VERSION}


def _bool_form(value: Optional[str], field: str) -> bool:
    if value is None or value == "":
        return False
    low = value.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise ApiError(400, "bad_request", f"{field} は true / false で指定してください")


@app.post("/v1/imports")
def create_import(
    client: str = Depends(require_client),
    files: List[UploadFile] = File(..., description="zip 1つ、または <project_id>_<シート名>.csv を複数"),
    project_id: str = Form(...),
    roi_circuit_id: str = Form(...),
    contributor: str = Form(...),
    tlf: Optional[str] = Form(None),
    project_kind: str = Form("bra"),
    replace: Optional[str] = Form(None),
    allow_shrink: Optional[str] = Form(None),
    dry_run: Optional[str] = Form(None),
    id_format: str = Form("none"),
    roi_label: Optional[str] = Form(None),
    tlf_label: Optional[str] = Form(None),
    cobrac_generated: Optional[str] = Form(None),
    cultivate_source: Optional[str] = Form(None),
):
    """BRA データを取り込む。dry_run=true なら書き込みと検査まで行って ROLLBACK する。"""
    if not PROJECT_ID_RE.match(project_id):
        raise ApiError(400, "bad_request", "project_id に使えない文字があります（英数字と . _ ~ のみ）")
    if project_kind not in ("bra", "bif"):
        raise ApiError(400, "bad_request", "project_kind は bra か bif です")
    if project_kind == "bra" and not (tlf or "").strip():
        raise ApiError(400, "bad_request", "project_kind=bra では tlf が必須です")
    if id_format not in ("none", "layer_first"):
        raise ApiError(400, "bad_request", "id_format は none か layer_first です")
    if cultivate_source not in (None, "", "HARVEST", "GRAFT"):
        raise ApiError(400, "bad_request", "cultivate_source は HARVEST か GRAFT です")

    flags = {
        "replace": _bool_form(replace, "replace"),
        "allow_shrink": _bool_form(allow_shrink, "allow_shrink"),
        "dry_run": _bool_form(dry_run, "dry_run"),
        "cobrac_generated": _bool_form(cobrac_generated, "cobrac_generated"),
    }

    sheets = collect_sheets(project_id, files)
    missing = [s for s in SHEETS if s not in sheets and not (s == "FRG" and project_kind == "bif")]
    if missing:
        raise ApiError(400, "bad_upload", "CSV が足りません: " + ", ".join(
            f"{project_id}_{s}.csv" for s in missing))

    upload_names = ",".join(f.filename or "" for f in files)
    source_label = f"api:{client}:{upload_names}"[:500]

    if not _import_lock.acquire(timeout=import_wait_seconds()):
        raise ApiError(503, "busy", "別の取り込みが実行中です。しばらくしてからやり直してください")
    collector = _LogCollector()
    try:
        if not flags["replace"]:
            conn = _connect()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1 FROM bradb_projects WHERE project_id = %s", (project_id,))
                    exists = cur.fetchone() is not None
            finally:
                conn.close()
            if exists:
                raise ApiError(409, "already_exists",
                               f"project_id={project_id} は登録済みです。入れ直すには replace=true を付けてください")

        importer.logger.addHandler(collector)
        with tempfile.TemporaryDirectory(prefix="bra_api_") as tmp:
            write_sheets(tmp, project_id, sheets)
            args = SimpleNamespace(
                dir=tmp, source_label=source_label,
                project_id=project_id, roi_circuit_id=roi_circuit_id,
                tlf=(tlf or None), contributor=contributor,
                project_kind=project_kind, id_format=id_format,
                roi_label=roi_label or None, tlf_label=tlf_label or None,
                cultivate_source=cultivate_source or None,
                **flags,
            )
            try:
                summary = importer.import_project(args, db_config())
            except ValueError as e:
                raise ApiError(422, "validation_failed", str(e), collector.warnings())
            except psycopg2.OperationalError as e:
                raise ApiError(503, "db_unavailable", str(e).strip(), collector.warnings())
            except psycopg2.Error as e:
                raise ApiError(422, "db_rejected", str(e).strip(), collector.warnings())
            except NotImplementedError as e:
                raise ApiError(400, "bad_request", str(e))
            except RuntimeError as e:
                status = 503 if "接続に失敗" in str(e) else 422
                raise ApiError(status, "import_failed", str(e), collector.warnings())
    finally:
        importer.logger.removeHandler(collector)
        _import_lock.release()

    return {
        "status": "validated" if flags["dry_run"] else "imported",
        "client": client,
        **summary,
        "warnings": collector.warnings(),
        "log": collector.records,
    }


def _row(row: dict) -> dict:
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in row.items()}


@app.get("/v1/projects")
def list_projects(_client: str = Depends(require_client)):
    """登録済みプロジェクトの一覧。"""
    conn = _connect()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM bradb_projects ORDER BY project_id")
            rows = cur.fetchall()
    finally:
        conn.close()
    keep = ("project_id", "project_kind", "roi_circuit_id", "tlf_label", "contributor",
            "import_status", "cobrac_generated", "version", "created_at", "updated_at")
    return {"projects": [_row({k: r[k] for k in keep if k in r}) for r in rows]}


@app.get("/v1/projects/{project_id}")
def get_project(project_id: str, _client: str = Depends(require_client)):
    """1プロジェクトの登録内容と件数、直近の取り込み記録。"""
    conn = _connect()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM bradb_projects WHERE project_id = %s", (project_id,))
            project = cur.fetchone()
            if project is None:
                raise ApiError(404, "not_found", f"project_id={project_id} は登録されていません")
            key = project["project_key"]
            counts = {}
            for label, sql in (
                ("nodes", "SELECT COUNT(*) AS n FROM bradb_bra_nodes WHERE project_key = %s"),
                ("circuits", "SELECT COUNT(*) AS n FROM bradb_local_circuits WHERE origin_project_key = %s"),
                ("connections", "SELECT COUNT(*) AS n FROM bradb_connections WHERE project_key = %s"),
                ("references", "SELECT COUNT(*) AS n FROM bradb_project_literature WHERE project_key = %s"),
            ):
                cur.execute(sql, (key,))
                counts[label] = cur.fetchone()["n"]
            cur.execute(
                "SELECT * FROM bradb_import_log WHERE project_key = %s "
                "ORDER BY imported_at DESC LIMIT 5", (key,))
            imports = cur.fetchall()
    finally:
        conn.close()
    drop = {"sheet_headers", "sheet_meta", "project_key"}
    return {
        "project": _row({k: v for k, v in project.items() if k not in drop}),
        "counts": counts,
        "imports": [_row({k: v for k, v in r.items() if k not in ("project_key", "log_key")})
                    for r in imports],
    }
