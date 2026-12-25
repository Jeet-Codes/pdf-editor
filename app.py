"""Local PDF Editor server. Runs only on this computer; files never leave it."""
from __future__ import annotations

import glob
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import uuid
import zipfile
import webbrowser

import fitz
from flask import Flask, abort, jsonify, redirect, request, send_file, send_from_directory

from engine import Document, EditError, PasswordRequired, picture_to_pdf

PORT = int(os.environ.get("PDF_EDITOR_PORT", 8765))
# The Docker image listens on 0.0.0.0 inside the container; run it with -p 127.0.0.1:8765:8765.
HOST = os.environ.get("PDF_EDITOR_HOST", "127.0.0.1")
ALLOWED_HOSTS = {"127.0.0.1", "localhost"} | {
    h.strip().lower() for h in os.environ.get("PDF_EDITOR_ALLOWED_HOSTS", "").split(",") if h.strip()}
# On a website the editor needs a password; at home it doesn't. Render sets its own address here.
PASSWORD = os.environ.get("PDF_EDITOR_PASSWORD", "")
MIN_PASSWORD = 10
RENDER_HOST = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip().lower()
if RENDER_HOST:
    ALLOWED_HOSTS.add(RENDER_HOST)
HERE = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GB
lock = threading.RLock()  # the PDF library is not thread-safe
docs: dict[str, Document] = {}  # every open tab
# Kept outside OneDrive on purpose, so private documents are not synced to the cloud.
LIBRARY_DIR = (os.path.join(os.environ["PDF_EDITOR_DATA"], "recent") if os.environ.get("PDF_EDITOR_DATA")
               else os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "PDF Editor", "recent"))
RECENT_LIMIT = 12  # PDFs the user chose to save are never removed automatically
# Handwritten signatures the user keeps for signing, next to the PDF library.
SIGNATURE_DIR = os.path.join(os.path.dirname(LIBRARY_DIR), "signatures")
SIGNATURE_LIMIT = 50


# ------------------------------------------------------------------ library
def write_meta(item_id, meta):
    tmp = os.path.join(LIBRARY_DIR, item_id + ".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f)
    os.replace(tmp, os.path.join(LIBRARY_DIR, item_id + ".json"))


def remember(doc: Document):
    """Keep the latest state of an edited PDF so it can be continued later."""
    os.makedirs(LIBRARY_DIR, exist_ok=True)
    doc.recent_id = doc.recent_id or uuid.uuid4().hex
    path = os.path.join(LIBRARY_DIR, doc.recent_id + ".pdf")
    doc.doc.save(path + ".tmp", garbage=0, deflate=True)
    os.replace(path + ".tmp", path)
    write_meta(doc.recent_id, {"name": doc.name, "time": time.time(),
                               "pages": doc.doc.page_count, "saved": doc.saved, "unlocked": doc.unlocked})
    open_ids = {d.recent_id for d in docs.values()}
    extra = [i for i in library_items() if not i.get("saved") and i["id"] not in open_ids]
    for old in extra[RECENT_LIMIT:]:
        forget(old["id"])


def library_items():
    items = []
    if os.path.isdir(LIBRARY_DIR):
        for entry in os.listdir(LIBRARY_DIR):
            if entry.endswith(".json") and os.path.exists(os.path.join(LIBRARY_DIR, entry[:-5] + ".pdf")):
                try:
                    with open(os.path.join(LIBRARY_DIR, entry), encoding="utf-8") as f:
                        items.append({"saved": False} | json.load(f) | {"id": entry[:-5]})
                except (OSError, ValueError):
                    continue
    return sorted(items, key=lambda i: i.get("time", 0), reverse=True)


def forget(item_id):
    for ext in (".pdf", ".json"):
        try:
            os.remove(os.path.join(LIBRARY_DIR, item_id + ext))
        except OSError:
            pass


def library_item(item_id):
    if not re.fullmatch(r"[0-9a-f]{32}", item_id):
        raise EditError("That PDF could not be found.")
    try:
        with open(os.path.join(LIBRARY_DIR, item_id + ".json"), encoding="utf-8") as f:
            meta = {"saved": False} | json.load(f)
    except (OSError, ValueError) as exc:
        raise EditError("That PDF could not be found.") from exc
    path = os.path.join(LIBRARY_DIR, item_id + ".pdf")
    if not os.path.exists(path):
        raise EditError("That PDF could not be found.")
    return meta, path


def open_tab_for(item_id):
    return next((tab for tab, d in docs.items() if d.recent_id == item_id), None)


def download_name(name):
    stem = os.path.splitext(name)[0]
    return f"{stem}.pdf"  # exactly the name shown in the tab; rename the tab to change it


# ---------------------------------------------------------------- requests
@app.before_request
def only_local():
    # Refuse pages from other websites that try to reach this server via a fake hostname.
    host = request.host.rsplit(":", 1)[0].strip("[]").lower()
    if host not in ALLOWED_HOSTS:
        abort(403)


# ---- signing in (only when PDF_EDITOR_PASSWORD is set)
SIGN_IN_DAYS = 7
TRIES, TRIES_ALL, TRIES_WINDOW = 5, 30, 300  # wrong passwords per visitor, and in total, per 5 minutes
sessions: dict[str, float] = {}  # hash of each signed-in browser's cookie -> when it ends
failures: list[tuple[float, str]] = []
sign_in_lock = threading.Lock()


def token_key(token):
    return hashlib.sha256((token or "").encode()).hexdigest()


def signed_in():
    with sign_in_lock:
        return sessions.get(token_key(request.cookies.get("pdf_editor")), 0) > time.time()


def login_page(message="", status=200):
    with open(os.path.join(HERE, "static", "login.html"), encoding="utf-8") as f:
        page = f.read()
    if message:
        page = page.replace("<!--message-->", f'<p class="bad" role="alert">{message}</p>')
    return page, status, {"Content-Type": "text/html; charset=utf-8"}


@app.before_request
def need_sign_in():
    if RENDER_HOST and not PASSWORD or PASSWORD and len(PASSWORD) < MIN_PASSWORD:
        # Never show anyone's documents on a website that isn't protected yet.
        return ("<h1>PDF Editor is locked</h1><p>To open it, set <code>PDF_EDITOR_PASSWORD</code> to a password of at "
                f"least {MIN_PASSWORD} characters in your hosting settings (on Render: Environment), "
                "then deploy again.</p>"), 403
    if not PASSWORD or request.path == "/login" or signed_in():
        return None
    if request.path == "/":
        return redirect("/login")
    return jsonify(error="Please sign in again.", signIn=True), 401


@app.after_request
def protect(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    if PASSWORD and not request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "private, no-store"  # nothing in between may keep a copy
    return resp


@app.get("/login")
def login_form():
    return redirect("/") if not PASSWORD or signed_in() else login_page()


@app.post("/login")
def login():
    if not PASSWORD:
        return redirect("/")
    if (request.content_length or 0) > 4096:
        abort(413)
    now, visitor = time.time(), request.headers.get("X-Forwarded-For") or request.remote_addr or ""
    given = request.form.get("password", "")
    with sign_in_lock:
        failures[:] = [f for f in failures if f[0] > now - TRIES_WINDOW]
        if len(failures) >= TRIES_ALL or sum(v == visitor for _, v in failures) >= TRIES:
            return login_page("Too many wrong tries. Please wait 5 minutes.", 429)
        if not hmac.compare_digest(given.encode(), PASSWORD.encode()):
            failures.append((now, visitor))
            return login_page("That password isn't right.", 401)
        for key in [k for k, end in sessions.items() if end <= now]:
            del sessions[key]
        token = secrets.token_urlsafe(32)
        sessions[token_key(token)] = now + SIGN_IN_DAYS * 86400
    resp = redirect("/")
    https = request.is_secure or request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() == "https"
    resp.set_cookie("pdf_editor", token, max_age=SIGN_IN_DAYS * 86400, httponly=True, samesite="Lax",
                    secure=https or bool(RENDER_HOST))
    return resp


@app.post("/logout")
def logout():
    with sign_in_lock:
        sessions.pop(token_key(request.cookies.get("pdf_editor")), None)
    resp = redirect("/login")
    resp.delete_cookie("pdf_editor")
    return resp


@app.get("/api/session")
def session_info():
    return jsonify(signIn=bool(PASSWORD))


@app.errorhandler(EditError)
def on_edit_error(err):
    return jsonify(error=str(err)), 400


@app.errorhandler(Exception)
def on_error(err):
    if hasattr(err, "code") and isinstance(err.code, int):
        return jsonify(error=str(err)), err.code
    app.logger.exception(err)
    return jsonify(error=f"That edit could not be applied, so the PDF was left unchanged. ({err})"), 500


def need_doc() -> Document:
    doc = docs.get(request.args.get("doc", ""))
    if doc is None:
        raise EditError("That tab is no longer open.")
    return doc


def describe(tab_id, doc):
    return doc.info() | {"id": tab_id, "saved": doc.saved, "warnings": sorted(set(doc.warnings))}


def state():
    doc = need_doc()
    return jsonify(describe(request.args["doc"], doc))


def add_tab(doc):
    tab_id = uuid.uuid4().hex
    docs[tab_id] = doc
    return jsonify(describe(tab_id, doc))


@app.get("/")
def index():
    return send_from_directory(os.path.join(HERE, "static"), "index.html")


@app.get("/static/<path:name>")
def static_file(name):
    resp = send_from_directory(os.path.join(HERE, "static"), name)
    resp.headers["Cache-Control"] = "no-cache"  # always pick up a new version on refresh
    return resp


@app.get("/api/tabs")
def list_tabs():
    with lock:
        return jsonify(tabs=[describe(t, d) for t, d in docs.items()])


def library_bytes(item_id):
    """A saved or recent PDF as it is now (its open tab's edits included)."""
    with lock:
        meta, path = library_item(item_id)
        tab = open_tab_for(item_id)
        if tab:
            return meta, docs[tab].export()
        with fitz.open(path) as doc:
            return meta, doc.tobytes(garbage=3, deflate=True, deflate_fonts=True, deflate_images=False)


def is_picture(data):
    return (data[:2] == b"\xff\xd8" or data[:4] in (b"\x89PNG", b"GIF8", b"II*\0", b"MM\0*")
            or data[:2] == b"BM" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"))


def incoming_pdf():
    """The PDF sent with a request: an upload, or one from Saved PDFs by its id.
    Reading saved ones here keeps them away from browser download managers."""
    item_id = request.form.get("library")
    if item_id:
        meta, data = library_bytes(item_id)
        name = meta["name"] if meta["name"].lower().endswith(".pdf") else meta["name"] + ".pdf"
        return data, name
    upload = request.files.get("file")
    if not upload:
        raise EditError("No file received.")
    data = upload.read()
    if not data:
        raise EditError(f"{upload.filename or 'That file'} arrived empty. Please try again.")
    name = upload.filename or "document.pdf"
    if b"%PDF-" not in data[:1024] and is_picture(data):  # a photo becomes a page of its own
        return picture_to_pdf(data, request.form.get("fit", "a4")), os.path.splitext(name)[0] + ".pdf"
    return data, name


@app.post("/api/open")
def open_pdf():
    data, name = incoming_pdf()
    name = clean_name(request.form["name"]) if request.form.get("name") else name
    with lock:
        try:
            doc = Document(data, name, request.form.get("password"))
        except PasswordRequired:
            return jsonify(password=True, wrong=bool(request.form.get("password"))), 401
        except EditError:
            raise
        except Exception as exc:
            raise EditError(f"{name} could not be read as a PDF.") from exc
        return add_tab(doc)


@app.post("/api/close")
def close_tab():
    with lock:
        need_doc()
        docs.pop(request.args["doc"]).close()
        return jsonify(ok=True)


@app.post("/api/save")
def save_to_library():
    with lock:
        doc = need_doc()
        doc.saved = True
        remember(doc)
        return state()


# ---- saved and recent PDFs
@app.get("/api/library")
def list_library():
    with lock:
        return jsonify(items=[i | {"openTab": open_tab_for(i["id"])} for i in library_items()])


@app.post("/api/library/<item_id>/open")
def open_library_item(item_id):
    with lock:
        meta, path = library_item(item_id)
        tab = open_tab_for(item_id)
        if tab:
            return jsonify(describe(tab, docs[tab]))
        with open(path, "rb") as f:
            doc = Document(f.read(), meta["name"])
        doc.recent_id = item_id
        doc.saved = bool(meta.get("saved"))
        doc.unlocked = meta.get("unlocked")  # the stored copy is already unlocked; remember that it was locked
        return add_tab(doc)


def clean_name(raw):
    """A safe file name: no characters Windows forbids, and always ending in .pdf."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", str(raw or "")).strip().rstrip(".")[:200]
    if name.lower().endswith(".pdf"):
        name = name[:-4].rstrip()
    if not name:
        raise EditError("Please enter a name.")
    return name + ".pdf"


@app.post("/api/rename")
def rename_tab():
    name = clean_name(request.get_json(force=True).get("name"))
    with lock:
        doc = need_doc()
        doc.name = name
        if doc.recent_id:
            try:
                meta, _ = library_item(doc.recent_id)
                write_meta(doc.recent_id, meta | {"name": name})
            except EditError:
                pass  # not kept yet: the name is used when it is
        return state()


@app.post("/api/library/<item_id>/rename")
def rename_library_item(item_id):
    name = clean_name(request.get_json(force=True).get("name"))
    with lock:
        meta, _ = library_item(item_id)
        write_meta(item_id, meta | {"name": name})
        tab = open_tab_for(item_id)
        if tab:
            docs[tab].name = name
        return jsonify(name=name, openTab=tab)


# ---- stored signatures
def signature_items():
    items = []
    if os.path.isdir(SIGNATURE_DIR):
        for entry in os.listdir(SIGNATURE_DIR):
            sid = entry[:-5]
            if entry.endswith(".json") and os.path.exists(os.path.join(SIGNATURE_DIR, sid + ".png")):
                try:
                    with open(os.path.join(SIGNATURE_DIR, entry), encoding="utf-8") as f:
                        items.append(json.load(f) | {"id": sid})
                except (OSError, ValueError):
                    continue
    return sorted(items, key=lambda i: i.get("time", 0), reverse=True)


def signature_path(sid, ext):
    if not re.fullmatch(r"[0-9a-f]{32}", sid or ""):
        raise EditError("That signature could not be found.")
    path = os.path.join(SIGNATURE_DIR, sid + ext)
    if not os.path.exists(path):
        raise EditError("That signature could not be found.")
    return path


def clean_label(raw, default):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", str(raw or "")).strip()[:80]
    return name or default


def write_signature_meta(sid, meta):
    tmp = os.path.join(SIGNATURE_DIR, sid + ".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f)
    os.replace(tmp, os.path.join(SIGNATURE_DIR, sid + ".json"))


@app.get("/api/signatures")
def list_signatures():
    with lock:
        return jsonify(items=signature_items())


@app.get("/api/signatures/<sid>.png")
def signature_png(sid):
    with open(signature_path(sid, ".png"), "rb") as f:  # read fully, so the file can be deleted at any time
        data = f.read()
    resp = send_file(io.BytesIO(data), mimetype="image/png")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.post("/api/signatures")
def add_signature():
    upload = request.files.get("file")
    if not upload:
        raise EditError("No image received.")
    data = upload.read()
    if len(data) > 8 * 1024 * 1024:
        raise EditError("That image is too large. Please use one under 8 MB.")
    try:
        pix = fitz.Pixmap(data)  # also proves it really is an image
        if pix.width * pix.height > 12_000_000:
            raise EditError("That image is too large. Please use a smaller photo.")
        png = pix.tobytes("png")
    except EditError:
        raise
    except Exception as exc:
        raise EditError("That image can't be opened. Please use JPG, PNG or WebP.") from exc
    with lock:
        items = signature_items()
        if len(items) >= SIGNATURE_LIMIT:
            raise EditError(f"You can keep up to {SIGNATURE_LIMIT} signatures. Delete one first.")
        os.makedirs(SIGNATURE_DIR, exist_ok=True)
        sid = uuid.uuid4().hex
        meta = {"name": clean_label(request.form.get("name"), f"Signature {len(items) + 1}"),
                "time": time.time(), "w": pix.width, "h": pix.height}
        with open(os.path.join(SIGNATURE_DIR, sid + ".png"), "wb") as f:
            f.write(png)
        write_signature_meta(sid, meta)
        return jsonify(meta | {"id": sid})


@app.post("/api/signatures/<sid>/rename")
def rename_signature(sid):
    with lock:
        path = signature_path(sid, ".json")
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
        meta["name"] = clean_label(request.get_json(force=True).get("name"), meta.get("name", "Signature"))
        write_signature_meta(sid, meta)
        return jsonify(meta | {"id": sid})


@app.delete("/api/signatures/<sid>")
def delete_signature(sid):
    with lock:
        signature_path(sid, ".png")
        for ext in (".png", ".json"):
            try:
                os.remove(os.path.join(SIGNATURE_DIR, sid + ext))
            except OSError:
                pass
        return jsonify(ok=True)


@app.delete("/api/library/<item_id>")
def delete_library_item(item_id):
    with lock:
        library_item(item_id)
        tab = open_tab_for(item_id)
        if tab:
            docs.pop(tab).close()
        forget(item_id)
        return jsonify(closedTab=tab)


@app.get("/api/library/<item_id>/thumb.png")
def library_thumb(item_id):
    with lock:
        _, path = library_item(item_id)
        with fitz.open(path) as doc:
            page = doc[0]
            scale = 320 / max(page.rect.width, 1)
            png = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png")
    return send_file(io.BytesIO(png), mimetype="image/png")


@app.get("/api/library/<item_id>/download")
def library_download(item_id):
    meta, data = library_bytes(item_id)
    return send_file(io.BytesIO(data), mimetype="application/pdf",
                     as_attachment=True, download_name=download_name(meta["name"]))


# ---- editing one tab
@app.get("/api/page/<int:index>.png")
def page_png(index):
    zoom = float(request.args.get("z", 1.5))
    with lock:
        png = need_doc().render(index, zoom)
    resp = send_file(io.BytesIO(png), mimetype="image/png")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/api/page/<int:index>/layout")
def page_layout(index):
    with lock:
        return jsonify(need_doc().public_layout(index))


@app.post("/api/op")
def operation():
    b = request.get_json(force=True)
    kind, page = b.get("type"), b.get("page")
    with lock:
        d = need_doc()
        if kind == "replace_text":
            d.replace_text(page, b["id"], b["runs"], b.get("align"), b.get("dx", 0), b.get("dy", 0))
        elif kind == "add_text":
            d.add_text(page, b["x"], b["y"], b.get("width"), b["runs"], b.get("align", "left"))
        elif kind == "move_image":
            d.move_image(page, b["id"], b["rect"])
        elif kind == "rotate_image":
            d.rotate_image(page, b["id"], b.get("degrees", 90))
        elif kind == "flip_image":
            d.flip_image(page, b["id"], "v" if b.get("axis") == "v" else "h")
        elif kind == "duplicate_image":
            d.duplicate_image(page, b["id"], b["rect"])
        elif kind == "layer_image":
            d.layer_image(page, b["id"], "back" if b.get("where") == "back" else "front")
        elif kind == "merge_images":
            d.merge_images(page, b["ids"])
        elif kind == "delete_image":
            d.delete_image(page, b["id"])
        elif kind == "erase":
            d.erase(page, b["rect"])
        elif kind == "area":
            d.transfer_area(page, b["rect"], b["toPage"], b["x"], b["y"], bool(b.get("move")))
        elif kind == "set_form":
            d.set_form(page, b["xref"], b["value"])
        elif kind == "rotate_page":
            d.rotate_page(page, b.get("degrees", 90))
        elif kind == "delete_page":
            d.delete_page(page)
        elif kind == "insert_page":
            d.insert_page(page)
        elif kind == "replace":
            n = d.replace(str(b.get("query", "")), str(b.get("replacement", "")),
                          bool(b.get("matchCase")), b.get("target"))
            d.warnings.append(f"Replaced {n} match{'' if n == 1 else 'es'}.")
        elif kind == "arrange":
            d.arrange(b["order"])
        elif kind == "rotate_pages":
            d.rotate_pages(b["pages"], b.get("degrees", 90))
        elif kind == "ocr":
            found = d.ocr(page)
            if not found:
                d.warnings.append("No text was found on this page.")
        elif kind == "undo":
            d.undo()
        elif kind == "redo":
            d.redo()
        else:
            raise EditError("Unknown action.")
        remember(d)
        return state()


@app.get("/api/image")
def image_get():
    """One picture from a page: as a PNG to edit, or as a file to keep."""
    try:
        page, image_id = int(request.args["page"]), int(request.args["id"])
    except (KeyError, ValueError) as exc:
        raise EditError("That image could not be found.") from exc
    with lock:
        d = need_doc()
        if request.args.get("download") == "1":
            data, ext = d.image_file(page, image_id)
            name = f"{os.path.splitext(d.name)[0]}_picture_{page + 1}-{image_id + 1}.{ext}"
            return send_file(io.BytesIO(data), mimetype="image/jpeg" if ext == "jpg" else "image/png",
                             as_attachment=True, download_name=name)
        resp = send_file(io.BytesIO(d.image_png(page, image_id)), mimetype="image/png")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/api/image")
def image_op():
    upload = request.files.get("file")
    if not upload:
        raise EditError("No image received.")
    data = upload.read()
    page = int(request.form["page"])
    rect = [float(request.form[k]) for k in ("x0", "y0", "x1", "y1")] if "x0" in request.form else None
    with lock:
        d = need_doc()
        if "id" in request.form:
            d.replace_image(page, int(request.form["id"]), data, rect)
        else:
            d.add_image(page, rect, data)
        remember(d)
        return state()


@app.post("/api/find")
def find_text():
    b = request.get_json(force=True)
    with lock:
        return jsonify(hits=need_doc().find(str(b.get("q", ""))[:500], bool(b.get("case"))))


@app.post("/api/merge")
def merge_pdf():
    data, name = incoming_pdf()
    with lock:
        d = need_doc()
        try:
            n = d.merge(data, request.form.get("at", d.doc.page_count), request.form.get("password"), name)
        except PasswordRequired:
            return jsonify(password=True, wrong=bool(request.form.get("password"))), 401
        d.warnings.append(f"Added {n} page{'' if n == 1 else 's'} from {name}.")
        remember(d)
        return state()


def pages_label(pages):
    parts, start = [], None
    for i, n in enumerate(pages):
        start = n if start is None else start
        if i + 1 == len(pages) or pages[i + 1] != n + 1:
            parts.append(f"{start + 1}" if start == n else f"{start + 1}-{n + 1}")
            start = None
    label = "_".join(parts)
    return label if len(label) <= 40 else f"{len(pages)}_pages"


@app.get("/api/export")
def export():
    compress = request.args.get("compress") == "1"
    split = request.args.get("split") == "1"
    try:
        pages = [int(x) for x in request.args["pages"].split(",")] if request.args.get("pages") else None
    except ValueError as exc:
        raise EditError("Those pages no longer exist.") from exc
    with lock:
        doc = need_doc()
        stem = os.path.splitext(doc.name)[0]
        if split:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for i in pages if pages is not None else range(doc.doc.page_count):
                    z.writestr(f"{stem}_page_{i + 1}.pdf", doc.export(compress, [i]))
            buf.seek(0)
            return send_file(buf, mimetype="application/zip", as_attachment=True,
                             download_name=f"{stem}_pages.zip")
        data = doc.export(compress, pages)
        if pages is None:
            remember(doc)
            name = download_name(doc.name)
        else:
            name = f"{stem}_pages_{pages_label(pages)}.pdf"
    return send_file(io.BytesIO(data), mimetype="application/pdf", as_attachment=True, download_name=name)


@app.get("/api/export_images")
def export_images():
    """Pages as PNG or JPG pictures: one picture, or a zip when there are several."""
    fmt = "jpg" if request.args.get("format") in ("jpg", "jpeg") else "png"
    try:
        dpi = int(request.args.get("dpi", 300))
        pages = [int(x) for x in request.args["pages"].split(",")] if request.args.get("pages") else None
    except ValueError as exc:
        raise EditError("Those pages or that resolution aren't valid.") from exc
    with lock:
        doc = need_doc()
        stem = os.path.splitext(doc.name)[0]
        pages = pages if pages is not None else list(range(doc.doc.page_count))
        if not pages or any(not 0 <= i < doc.doc.page_count for i in pages):
            raise EditError("Those pages no longer exist.")
        if len(pages) == 1:
            data, used = doc.page_image(pages[0], fmt, dpi)
            name = f"{stem}.{fmt}" if doc.doc.page_count == 1 else f"{stem}_page_{pages[0] + 1}.{fmt}"
            resp = send_file(io.BytesIO(data), mimetype="image/png" if fmt == "png" else "image/jpeg",
                             as_attachment=True, download_name=name)
        else:
            buf = io.BytesIO()
            used = dpi
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:  # pictures are already compressed
                for i in pages:
                    data, got = doc.page_image(i, fmt, dpi)
                    used = min(used, got)
                    z.writestr(f"{stem}_page_{i + 1:0{len(str(max(pages) + 1))}d}.{fmt}", data)
            buf.seek(0)
            label = "all" if len(pages) == doc.doc.page_count else pages_label(sorted(pages))
            resp = send_file(buf, mimetype="application/zip", as_attachment=True,
                             download_name=f"{stem}_{fmt}_{label}.zip")
    resp.headers["X-Image-DPI"] = str(used)
    return resp


def already_running(port):
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


if __name__ == "__main__":
    url = f"http://127.0.0.1:{PORT}/"
    if already_running(PORT):
        # A second copy would clear the first one's undo files and share its port, so just show the first.
        print(f"PDF Editor is already running at {url}")
        if "--no-browser" not in sys.argv:
            webbrowser.open(url)
        sys.exit(0)
    # Undo snapshots from an earlier run stay behind when its window is simply closed.
    for leftover in glob.glob(os.path.join(tempfile.gettempdir(), "pdf_editor_*")):
        shutil.rmtree(leftover, ignore_errors=True)
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print(f"PDF Editor is running at {url}\nClose this window to stop it.")
    app.run(host=HOST, port=PORT, threaded=True, debug=False)
