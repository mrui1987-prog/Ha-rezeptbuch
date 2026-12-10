"""Schnittstellen Kennzeichnungspass C2-I (docs/kennzeichnungspass-import.md 8).

Lesen der Kennzeichnung ohne PIN (K04-4), Import, PDF und „Zuordnung lösen“ mit PIN.
"""

from __future__ import annotations

import sqlite3
from urllib.parse import unquote

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import FileResponse

from ..auth.dependencies import require_admin
from ..deps import get_db
from ..receiving.router import pdf_body
from . import service

router = APIRouter(prefix="/api/v1", tags=["labelpass"])
admin = [Depends(require_admin)]


@router.get("/raw-materials/{raw_material_id}/label")
def label(raw_material_id: int, db: sqlite3.Connection = Depends(get_db)):
    return service.get_label(db, raw_material_id)


@router.post("/admin/imports/labelpass/preview", dependencies=admin)
def preview(request: Request, body: bytes = Depends(pdf_body), db: sqlite3.Connection = Depends(get_db)):
    """Ein PDF im Anfragekörper (Kopf X-Dateiname) → Eintrag im Probelauf."""
    name = request.headers.get("x-dateiname")
    return service.preview(db, body, unquote(name)[:200] if name else None)


@router.post("/admin/imports/labelpass/commit", dependencies=admin)
def commit(payload: dict = Body(...), db: sqlite3.Connection = Depends(get_db)):
    return service.commit(db, payload)


@router.delete("/admin/raw-materials/{raw_material_id}/label", status_code=204, dependencies=admin)
def unlink(raw_material_id: int, db: sqlite3.Connection = Depends(get_db)):
    service.unlink(db, raw_material_id)


@router.get("/admin/raw-materials/{raw_material_id}/label.pdf", dependencies=admin)
def label_pdf(raw_material_id: int, db: sqlite3.Connection = Depends(get_db)):
    path = service.label_pdf(db, raw_material_id)
    return FileResponse(path, media_type="application/pdf", filename=f"kennzeichnungspass-{raw_material_id}.pdf")


@router.get("/admin/readers/status", dependencies=admin)
def reader_status():
    return service.reader_status()
