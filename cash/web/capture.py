"""Capture immutable PDFs and create their logical inbox records."""

from __future__ import annotations

from datetime import datetime, timezone

import hashlib
import json
import uuid

from flask import (Blueprint, abort, current_app, g, render_template, request,
                   send_file)

from .. import document_jobs, prep
from ..commands import ValidationFailure
from .app import admin_required, err, ok
from .documents import (LIMITS, normalize_document_parts, upload_display_name,
                        document_rel_path, reserve_document_ids,
                        document_thumbnail, store_document)
from . import qr_capture
from .document_delivery import (document_url, page_image as document_page_image,
                                serve_document, verified_document)

bp = Blueprint("capture", __name__)


def _enqueue(document_id, rel_path, meta, captured_at):
    """Models run only in the worker."""
    if current_app.config["QR_ENABLED"]:
        document_jobs.enqueue(g.db, document_id, rel_path, meta["sha256"], captured_at)


def _capture_retry(upload_id, source_hash):
    row = g.db.execute("SELECT command_kind, state, response_json FROM submissions WHERE submission_id=?",
                       (upload_id,)).fetchone()
    if row is None:
        return None
    if row["command_kind"] != "capture_upload" or row["state"] != "committed":
        raise ValidationFailure("upload_id_conflict", "Upload ID is already in use")
    saved = json.loads(row["response_json"])
    if saved["source_sha256"] != source_hash:
        raise ValidationFailure("upload_id_conflict", "Upload ID belongs to different file contents")
    return saved["result"]


@bp.post("/api/documents/capture")
@admin_required
def capture():
    files = request.files.getlist("files")
    if not files:
        return err("no_files", "No files", 422)
    if len(files) > LIMITS["documents_per_request"]:
        return err("too_many_documents", "Document limit", 422)
    upload_id = request.headers.get("X-Upload-ID")
    source_hash = None
    if upload_id:
        try:
            upload_id = str(uuid.UUID(upload_id))
        except ValueError:
            return err("bad_upload_id", "Upload ID must be a UUID", 422)
        fingerprints = []
        for uploaded in files:
            digest = hashlib.sha256()
            size = 0
            while block := uploaded.stream.read(1024 * 1024):
                size += len(block)
                if size > LIMITS["file_bytes"]:
                    return err("file_too_large", "File exceeds capture limit", 422)
                digest.update(block)
            uploaded.stream.seek(0)
            fingerprints.append((uploaded.filename, digest.hexdigest()))
        source_hash = hashlib.sha256(json.dumps(fingerprints).encode()).hexdigest()
        previous = _capture_retry(upload_id, source_hash)
        if previous is not None:
            return ok(previous)
    captured_at = datetime.now(timezone.utc)
    document_ids = reserve_document_ids(g.db, len(files))
    created = []
    published = []
    records = []
    try:
        for position, (f, document_id) in enumerate(
                zip(files, document_ids), start=1):
            display_name = upload_display_name(f.filename)
            rel_path = document_rel_path(document_id, display_name, captured_at,
                                         position if len(files) > 1 else None)
            meta = normalize_document_parts([f.stream], current_app.config["DATA_ROOT"] / "documents",
                                            rel_path)
            published.append(current_app.config["DATA_ROOT"] / rel_path)
            records.append((document_id, rel_path, meta, display_name))
            created.append({"document_id": document_id,
                            "display_name": display_name,
                            "sha256": meta["sha256"],
                            "size": meta["size"], "pages": meta["pages"]})
        g.db.execute("BEGIN IMMEDIATE")
        if upload_id:
            previous = _capture_retry(upload_id, source_hash)
            if previous is not None:
                g.db.execute("ROLLBACK")
                for path in published:
                    path.unlink(missing_ok=True)
                return ok(previous)
        for item, record in zip(created, records):
            document_id, rel_path, meta, display_name = record
            g.db.execute(
                "INSERT INTO documents (document_id, rel_path, sha256,"
                " size_bytes, page_count, display_name, state)"
                " VALUES (?,?,?,?,?,?, 'inbox')",
                (document_id, rel_path, meta["sha256"],
                 meta["size"], meta["pages"], display_name))
            _enqueue(document_id, rel_path, meta, captured_at)
            item["processing"] = document_jobs.metadata(g.db, document_id)
            item["qr"] = None
        result = {"documents": created}
        if upload_id:
            result["upload_id"] = upload_id
            g.db.execute("INSERT INTO submissions (submission_id, command_kind, state, response_json, committed_at)"
                         " VALUES (?, 'capture_upload', 'committed', ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
                         (upload_id, json.dumps({"source_sha256": source_hash, "result": result})))
        g.db.execute("COMMIT")
    except Exception:
        if g.db.in_transaction:
            g.db.execute("ROLLBACK")
        for path in published:
            path.unlink(missing_ok=True)
        raise
    return ok(result)


@bp.post("/api/documents/capture-merge")
@admin_required
def capture_merge():
    """One capture card from several files in order (spec 9)."""
    files = request.files.getlist("files")
    if not files:
        return err("no_files", "No files", 422)
    document_id, display_name, meta = store_document(
        g.db, current_app.config["DATA_ROOT"], files, state="inbox", on_insert=_enqueue)
    return ok({"document_id": document_id, "pages": meta["pages"],
               "display_name": display_name, "qr": None,
               "processing": document_jobs.metadata(g.db, document_id)})


def inbox_destination(document_id, qr):
    """Open the report for its special papers, otherwise review the actual scan."""
    target = (qr or {}).get("review_url")
    if target and target.startswith("/FY"):
        return target
    return f"/review?document={document_id}"


def available_inbox():
    rows = g.db.execute(
        "SELECT document_id, sha256, size_bytes, page_count, state,"
        " display_name, created_at FROM documents WHERE state='inbox'"
        " ORDER BY created_at DESC, document_id DESC").fetchall()
    hidden = prep.staged_document_ids(g.db)
    return [row for row in rows if row["document_id"] not in hidden]


def inbox_item(row):
    did = row["document_id"]
    qr = qr_capture.metadata(g.db, did)
    return dict(row, qr=qr, url=inbox_destination(did, qr),
                stream_url=document_url(did), processing=document_jobs.metadata(g.db, did))


@bp.get("/api/documents/inbox")
@admin_required
def inbox():
    return ok({"documents": [inbox_item(row) for row in available_inbox()]})


@bp.get("/api/documents/<document_id>/<filename>.pdf")
@admin_required
def document(document_id, filename):
    return serve_document(document_id, filename + '.pdf')


def _preview_back():
    target = request.args.get("back", "")
    if (target.startswith("/") and not target.startswith("//")
            and "\\" not in target and "\r" not in target and "\n" not in target):
        return target
    return "/capture"


@bp.get("/documents/<document_id>/preview")
@admin_required
def preview(document_id):
    row = g.db.execute(
        "SELECT display_name, page_count FROM documents WHERE document_id = ?",
        (document_id,)).fetchone()
    if row is None:
        abort(404)
    back = _preview_back()
    labels = {"/capture": "Back to Capture", "/overview": "Back to Overview",
              "/review": "Back to Review", "/ledger": "Back to Ledger",
              "/reports": "Back to Reports", "/settings": "Back to Settings"}
    return render_template(
        "document_preview.html", name=row["display_name"],
        document_id=document_id, page_count=row["page_count"] or 1,
        back=back, back_label=labels.get(back.split("?", 1)[0], "Back"),
        stream_url=document_url(document_id))


@bp.post("/api/documents/<document_id>/discard")
@admin_required
def discard(document_id):
    with g.db:
        g.db.execute("BEGIN IMMEDIATE")
        if document_id in prep.staged_document_ids(g.db) or not g.db.execute(
                "UPDATE documents SET state='discarded' WHERE document_id=? AND state='inbox'",
                (document_id,)).rowcount:
            return err("not_in_inbox", "Document not in inbox", 409)
    return ok({"document_id": document_id})


@bp.get("/api/documents/<document_id>/pages/<int:page_number>")
@admin_required
def page_image(document_id, page_number):
    return document_page_image(document_id, page_number)


@bp.get("/api/documents/<document_id>/thumbnail")
@admin_required
def thumbnail(document_id):
    verified, failure = verified_document(document_id)
    if failure is not None:
        return failure
    path, digest = verified
    try:
        out = document_thumbnail(path)
    except Exception:
        return err("thumbnail_unavailable", "Open the PDF to view this document", 404)
    response = send_file(out, mimetype="image/jpeg", etag=digest)
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response
