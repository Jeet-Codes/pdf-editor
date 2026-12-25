"""End-to-end checks of the engine on real files. Usage: test_engine.py SAMPLE_DIR [extra.pdf ...]
Set TEST_PART=2/4 to run only the second of four parts; parts can run at the same time,
each with its own copy of the samples."""
import os
import sys
import traceback

import fitz

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from engine import Document, EditError, PasswordRequired  # noqa: E402

DIR = sys.argv[1]
EXTRA = sys.argv[2:]
results = []


def load(name, pw=None):
    path = name if os.path.isabs(name) else f"{DIR}/{name}"
    return Document(open(path, "rb").read(), os.path.basename(path), pw)


def reread(d):
    return fitz.open(stream=d.export(), filetype="pdf")


def para_with(d, page, needle):
    for p in d.layout(page)["paras"]:
        if needle in "".join(r["text"] for r in p["runs"]):
            return p
    raise AssertionError(f"no paragraph containing {needle!r}: "
                         f"{[''.join(r['text'] for r in p['runs'])[:40] for p in d.layout(page)['paras']]}")


def retext(p, old, new):
    runs = [dict(r) for r in p["runs"]]
    for r in runs:
        if old in r["text"]:
            r["text"] = r["text"].replace(old, new)
            return runs
    raise AssertionError(f"{old!r} not in a single run")


def diff_outside(before_png, after_png, rect, zoom=1.0):
    """Fraction of pixels changed outside rect (rect in page points)."""
    a, b = fitz.Pixmap(before_png), fitz.Pixmap(after_png)
    assert (a.width, a.height) == (b.width, b.height), "page size changed"
    r = fitz.Rect(rect) * zoom
    changed = 0
    sa, sb, n, w = a.samples, b.samples, a.n, a.width
    for y in range(a.height):
        for x in range(w):
            if r.x0 <= x <= r.x1 and r.y0 <= y <= r.y1:
                continue
            i = (y * w + x) * n
            if abs(sa[i] - sb[i]) + abs(sa[i + 1] - sb[i + 1]) + abs(sa[i + 2] - sb[i + 2]) > 40:
                changed += 1
    return changed / (a.width * a.height)


# Some checks build their samples from Windows font files or expect Windows font names.
WINDOWS_FONTS = os.path.isdir(r"C:\Windows\Fonts")
NEEDS_WINDOWS_FONTS = {
    "test_old_text_is_always_removed_at_any_size", "test_fixed_layout_report_lines_stay_separate",
    "test_edited_text_never_turns_bold", "test_number_columns_grow_to_the_left",
    "test_common_font_names_find_the_right_family", "test_area_moves_to_another_page_and_stays_real",
    "test_tight_lines_do_not_lose_letters", "test_complex_scripts",
    "test_same_font_on_later_pages_reads_back_correctly",
}


def test(fn):
    if not WINDOWS_FONTS and fn.__name__ in NEEDS_WINDOWS_FONTS:
        results.append(("SKIP", fn.__name__, "needs Windows fonts"))
        return
    try:
        note = fn()
        results.append(("PASS", fn.__name__, note or ""))
    except Exception as exc:
        traceback.print_exc()
        results.append(("FAIL", fn.__name__, repr(exc)[:200]))


def test_paragraph_edit_keeps_everything_else():
    d = load("reportlab.pdf")
    p = para_with(d, 0, "quick brown fox")
    assert p["lines"] >= 3 and p["align"] == "justify", (p["lines"], p["align"])
    before = d.render(0, 1)
    d.replace_text(0, p["id"], retext(p, "quick brown fox", "SLOW GREEN TURTLE"))
    text = reread(d)[0].get_text()
    assert "SLOW GREEN" in text and "quick brown" not in text.split("SLOW")[0]
    assert "Quarterly Report" in text and "Consulting" in text
    frac = diff_outside(before, d.render(0, 1), fitz.Rect(p["x0"], p["y0"], p["x1"], p["y1"] + 4))
    assert frac < 0.002, f"changed outside paragraph: {frac}"
    return f"outside diff {frac:.5f}"


def test_mixed_styles_survive():
    d = load("reportlab.pdf")
    p = para_with(d, 0, "bold words")
    styles = {(r["bold"], r["italic"], r["color"]) for r in p["runs"]}
    assert len(styles) >= 4, styles
    d.replace_text(0, p["id"], retext(p, "A sentence", "One changed sentence"))
    spans = [s for b in d.doc[0].get_text("dict")["blocks"] if b["type"] == 0
             for l in b["lines"] for s in l["spans"]]
    assert any("bold words" in s["text"] and s["flags"] & 16 for s in spans)
    assert any("red" in s["text"] and s["color"] == 0xC00000 for s in spans)
    again = para_with(d, 0, "One changed sentence")
    whole = "".join(r["text"] for r in again["runs"])
    assert "bold words" in whole and "second line" in whole and again["lines"] == p["lines"], (again["lines"], whole)
    d.replace_text(0, again["id"], retext(again, "One changed", "Twice changed"))
    assert "Twice changed sentence" in d.doc[0].get_text()


def test_table_cell_stays_a_cell():
    d = load("reportlab.pdf")
    p = para_with(d, 0, "1,200.00")
    assert "".join(r["text"] for r in p["runs"]) == "1,200.00"
    q = para_with(d, 0, "Consulting")
    assert "".join(r["text"] for r in q["runs"]) == "Consulting"
    d.replace_text(0, p["id"], retext(p, "1,200.00", "9,999.00"))
    assert "9,999.00" in d.doc[0].get_text() and "480.00" in d.doc[0].get_text()
    r = para_with(d, 0, "9,999.00")
    d.replace_text(0, r["id"], retext(r, "9,999.00", "1,239,999.00"))
    n = para_with(d, 0, "1,239,999.00")
    assert abs(n["x1"] - p["x1"]) < 1, ("right edge of the column moved", p["x1"], n["x1"])


def test_old_text_is_always_removed_at_any_size():
    for size in (4, 6, 8, 11, 16, 30):
        for name, kwargs in (("base", {"fontname": "cour"}),
                             ("embedded", {"fontname": "F0", "fontfile": r"C:\Windows\Fonts\cour.ttf"}),
                             ("proportional", {"fontname": "F0", "fontfile": r"C:\Windows\Fonts\georgia.ttf"})):
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text((60, 100), "Before TOKEN after", fontsize=size, **kwargs)
            # Touching the line above, but in another column so it isn't the same paragraph.
            page.insert_text((60 + size * 12, 100 + size), "Next line stays", fontsize=size, **kwargs)
            path = f"{DIR}/size.pdf"
            doc.save(path)
            for variant in ("plain", "subset"):
                if variant == "subset":
                    doc.subset_fonts()
                    doc.save(path, garbage=3)
                d = load("size.pdf")
                p = para_with(d, 0, "TOKEN")
                d.replace_text(0, p["id"], [dict(p["runs"][0], text="Changed words")])
                text = d.doc[0].get_text().replace("\xa0", " ")
                assert "TOKEN" not in text and "Before" not in text, (size, name, variant, text)
                assert "Changed words" in text and "Next line" in text, (size, name, variant, text)


def test_fixed_layout_report_lines_stay_separate():
    d = load("report.pdf")
    texts = ["".join(r["text"] for r in p["runs"]) for p in d.layout(0)["paras"]]
    assert all(p["lines"] == 1 for p in d.layout(0)["paras"]), texts
    for wanted in ("MRS.SAMPLE NAME", "OLDTOWN CITY", "Schedule Number :  01", "COUNTRY - 751002"):
        assert wanted in texts, (wanted, texts)
    assert sum(t.startswith("-----") and set(t) == {"-"} for t in texts) == 2, texts
    assert all(p["align"] == "left" for p in d.layout(0)["paras"]), [(p["align"], p["runs"][0]["text"]) for p in d.layout(0)["paras"]]
    before = d.render(0, 2)

    # Letters the subset font never contained must still look like the same typewriter font.
    p = para_with(d, 0, "OLDTOWN CITY")
    d.replace_text(0, p["id"], retext(p, "OLDTOWN CITY", "NEWQUAY ZONE"))
    fonts = {s["font"] for b in d.doc[0].get_text("dict")["blocks"] if b["type"] == 0
             for l in b["lines"] for s in l["spans"] if "NEWQUAY" in s["text"] or "Q" in s["text"]}
    assert all("cour" in f.lower() for f in fonts), fonts
    assert "OLDTOWN" not in d.doc[0].get_text(), "the old text must be gone, not printed underneath"
    q = para_with(d, 0, "NEWQUAY ZONE")
    assert abs(q["x1"] - p["x1"]) < 1, "same character count in a fixed-width font keeps its width"

    p = para_with(d, 0, "Schedule Number")
    d.replace_text(0, p["id"], retext(p, "Schedule Number :  01", "Schedule Number :  02"))
    # The sample's untouched lines carry the generator's no-break spaces and soft hyphens.
    text = reread(d)[0].get_text().replace("\xa0", " ").replace("\xad", "-")
    for kept in ("MRS.SAMPLE NAME", "Account No. : 12345678901234", "78255", "02-12-2025", "Schedule Number :  02", "-" * 130):
        assert kept in text, (kept, text)
    frac = diff_outside(before, d.render(0, 2), fitz.Rect(0, 0, 0, 0), 2)
    assert frac < 0.002, f"too much of the page changed: {frac}"
    return f"page change {frac:.5f}"


def test_edited_text_never_turns_bold():
    # A first fragment whose spacing misleads the font check must not change the rest of the page.
    doc = fitz.open()
    p = doc.new_page()
    for i in range(8):
        p.insert_text((60, 80 + i * 14), f"0{i + 1}-10-2025     16,668.00", fontsize=6, fontname="F0",
                      fontfile=r"C:\Windows\Fonts\cour.ttf")
    doc.save(f"{DIR}/dates.pdf", garbage=3)
    d = load("dates.pdf")
    q = para_with(d, 0, "03-10-2025")
    assert q["runs"][0]["xref"] > 0 and not q["runs"][0]["bold"], q["runs"][0]
    d.replace_text(0, q["id"], retext(q, "03-10-2025", "05-10-2026"))
    spans = [s for b in d.doc[0].get_text("dict")["blocks"] if b["type"] == 0
             for l in b["lines"] for s in l["spans"] if "05-10-2026" in s["text"].replace("\xad", "-")]
    assert spans and not any(s["flags"] & 16 or "bold" in s["font"].lower() for s in spans), spans
    pairs = [("0", 0.6), ("1", 0.6), ("2", 0.6), ("5", 0.6), ("9", 0.6), ("7", 0.6), ("3", 0.6)]
    chars = [{"c": c, "origin": (i * 3.6, 0)} for i, (c, _) in enumerate(pairs)]
    from engine import closest_by_metrics
    family = closest_by_metrics([(chars, 6)], "Arial", False, False)
    assert family, family
    return f"digits-only sample picks {family}, regular weight"


def test_saved_pdf_can_be_edited_again_with_same_font():
    d = load("embedded.pdf")
    p = para_with(d, 0, "quick")
    d.replace_text(0, p["id"], retext(p, "quick", "rapid"))
    d.add_text(0, 60, 600, None, [{"text": "First session note", "family": "Calibri", "font": "Calibri",
                                   "size": 12, "color": "#000000", "xref": 0}])
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    d.add_image(0, [50, 650, 100, 700], pix.tobytes("png"))
    images = len(d.layout(0)["images"])
    saved = d.export()

    later = Document(saved, "saved.pdf")
    q = para_with(later, 0, "rapid")
    assert q["runs"][0]["xref"] > 0, "the original font must still be reusable after saving"
    later.replace_text(0, q["id"], retext(q, "rapid", "ZQX"))  # letters not used before
    text = later.doc[0].get_text().replace("\xa0", " ")
    assert "ZQX" in text
    fonts = {f[3].lower() for f in later.doc[0].get_fonts()}
    assert any("georgia" in f for f in fonts) and not any("arial" in f for f in fonts), fonts
    note = para_with(later, 0, "First session note")
    assert note["runs"][0]["xref"] > 0, "text added earlier must keep its font too"
    later.replace_text(0, note["id"], retext(note, "First session", "Second session"))
    assert len(later.layout(0)["images"]) == images
    later.move_image(0, later.layout(0)["images"][-1]["id"], [200, 650, 250, 700])
    third = Document(later.export(), "again.pdf")
    assert "Second session note" in third.doc[0].get_text().replace("\xa0", " ")
    return f"{len(saved)} bytes"


def _server():
    import importlib
    import tempfile
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="pdf_library_test_")
    import app as server
    importlib.reload(server)
    return server, server.app.test_client()


def _open(c, name, filename=None):
    import io
    data = open(f"{DIR}/{name}", "rb").read()
    r = c.post("/api/open", data={"file": (io.BytesIO(data), filename or name)})
    assert r.status_code == 200, r.json
    return r.json["id"]


def _edit(c, tab, old, new):
    para = next(p for p in c.get(f"/api/page/0/layout?doc={tab}").json["paras"]
                if old in "".join(r["text"] for r in p["runs"]))
    runs = [dict(r, text=r["text"].replace(old, new)) for r in para["runs"]]
    r = c.post(f"/api/op?doc={tab}", json={"type": "replace_text", "page": 0, "id": para["id"], "runs": runs})
    assert r.status_code == 200, r.json
    return r.json


def _cleanup(server):
    import shutil
    for d in list(server.docs.values()):
        d.close()
    server.docs.clear()
    shutil.rmtree(os.environ["LOCALAPPDATA"], ignore_errors=True)


def test_tabs_edit_independently():
    server, c = _server()
    a, b = _open(c, "embedded.pdf", "a.pdf"), _open(c, "reportlab.pdf", "b.pdf")
    assert a != b and [t["name"] for t in c.get("/api/tabs").json["tabs"]] == ["a.pdf", "b.pdf"]
    _edit(c, a, "quick", "rapid")
    _edit(c, b, "Quarterly", "Yearly")
    assert "rapid" in server.docs[a].doc[0].get_text() and "Yearly" not in server.docs[a].doc[0].get_text()
    assert "Yearly" in server.docs[b].doc[0].get_text() and "rapid" not in server.docs[b].doc[0].get_text()
    # Undo in one tab must leave the other alone.
    assert c.post(f"/api/op?doc={a}", json={"type": "undo"}).json["canUndo"] is False
    assert "quick" in server.docs[a].doc[0].get_text() and "Yearly" in server.docs[b].doc[0].get_text()
    # Two copies of the same file are separate too.
    c1, c2 = _open(c, "embedded.pdf", "x.pdf"), _open(c, "embedded.pdf", "x.pdf")
    _edit(c, c1, "quick", "first")
    assert "first" not in server.docs[c2].doc[0].get_text()
    assert c.post(f"/api/close?doc={c1}").status_code == 200
    assert c.get(f"/api/page/0/layout?doc={c1}").status_code == 400
    assert "quick" in server.docs[c2].doc[0].get_text(), "closing a tab must not affect another"
    assert c.get("/api/page/0/layout").status_code == 400, "a request must name its tab"
    _cleanup(server)


def test_saved_pdfs_library():
    server, c = _server()
    tab = _open(c, "embedded.pdf", "mine.pdf")
    assert c.get("/api/library").json["items"] == [], "an unedited PDF is not stored"
    assert _edit(c, tab, "quick", "rapid")["saved"] is False
    items = c.get("/api/library").json["items"]
    assert len(items) == 1 and items[0]["name"] == "mine.pdf" and not items[0]["saved"] and items[0]["openTab"] == tab
    assert c.post(f"/api/save?doc={tab}").json["saved"] is True
    item = c.get("/api/library").json["items"][0]
    assert item["saved"] and item["id"] == items[0]["id"], "saving must not create a duplicate"
    # Opening what is already open goes to that tab.
    assert c.post(f"/api/library/{item['id']}/open").json["id"] == tab
    assert c.get(f"/api/library/{item['id']}/thumb.png").mimetype == "image/png"

    # Edits after saving survive closing and reopening, and it stays saved.
    _edit(c, tab, "rapid", "later")
    c.post(f"/api/close?doc={tab}")
    assert c.get("/api/library").json["items"][0]["openTab"] is None
    reopened = c.post(f"/api/library/{item['id']}/open").json
    assert reopened["saved"] is True and reopened["name"] == "mine.pdf"
    assert "later" in server.docs[reopened["id"]].doc[0].get_text()
    # ... and it can be edited again.
    _edit(c, reopened["id"], "later", "again")
    assert "again" in server.docs[reopened["id"]].doc[0].get_text()

    r = c.post(f"/api/library/{item['id']}/rename", json={"name": "bank/statement"})
    assert r.json["name"] == "bankstatement.pdf" and server.docs[reopened["id"]].name == "bankstatement.pdf"
    assert c.post(f"/api/library/{item['id']}/rename", json={"name": "  "}).status_code == 400
    dl = c.get(f"/api/library/{item['id']}/download")
    assert "bankstatement.pdf" in dl.headers["Content-Disposition"]
    assert "again" in fitz.open(stream=dl.data, filetype="pdf")[0].get_text()
    assert c.post("/api/library/..%2f..%2fevil/open").status_code in (400, 404)
    assert c.post("/api/library/" + "0" * 32 + "/open").status_code == 400

    # Automatic clean-up removes old unsaved work only.
    for n in range(server.RECENT_LIMIT + 3):
        t = _open(c, "form.pdf", f"f{n}.pdf")
        c.post(f"/api/op?doc={t}", json={"type": "insert_page", "page": 0})
        c.post(f"/api/close?doc={t}")
    left = c.get("/api/library").json["items"]
    # The one closed last is trimmed on the next edit, so it may still be listed.
    assert sum(not i["saved"] for i in left) <= server.RECENT_LIMIT + 1, len(left)
    assert any(i["id"] == item["id"] for i in left), "a saved PDF must never be removed automatically"

    # Deleting an open item closes its tab.
    assert c.delete(f"/api/library/{item['id']}").json["closedTab"] == reopened["id"]
    assert reopened["id"] not in server.docs
    assert not any(i["id"] == item["id"] for i in c.get("/api/library").json["items"])
    _cleanup(server)


def test_number_columns_grow_to_the_left():
    doc = fitz.open()
    page = doc.new_page()
    right_edge = 300
    font = fitz.Font("helv")
    values = ["8,160.00"] * 6 + ["989.39", "1,46,879.96"]
    for n, value in enumerate(values):
        x = right_edge - font.text_length(value, 8)
        page.insert_text((x, 100 + n * 16), value, fontsize=8, fontname="helv")
        page.insert_text((60, 100 + n * 16), f"01.0{n + 1}.2025", fontsize=8, fontname="helv")
    doc.save(f"{DIR}/column.pdf")
    d = load("column.pdf")
    paras = d.layout(0)["paras"]
    assert all(p["align"] == "right" for p in paras if "," in p["runs"][0]["text"] or p["runs"][0]["text"] == "989.39"), paras
    assert all(p["align"] == "left" for p in paras if p["runs"][0]["text"].startswith("01.0")), "dates are not right-aligned"
    cell = next(p for p in paras if p["baseline"] == min(q["baseline"] for q in paras if "," in q["runs"][0]["text"]) and "," in p["runs"][0]["text"])
    d.replace_text(0, cell["id"], [dict(cell["runs"][0], text="12,34,567.00")])
    grown = para_with(d, 0, "12,34,567.00")
    assert abs(grown["x1"] - cell["x1"]) < 1, (grown["x1"], cell["x1"])
    assert grown["x0"] < cell["x0"] - 5, "a longer amount must grow to the left"


AREA = [70, 200, 300, 330]


def _text(d, page):
    # The sample generator's fonts read back spaces as no-break spaces.
    return d.doc[page].get_text().replace("\xa0", " ").replace("\xad", "-")


def _spans(d, page):
    return [s for b in d.doc[page].get_text("dict")["blocks"] if b["type"] == 0 for l in b["lines"] for s in l["spans"]]


def _pic_of(d, page, rect):
    return d.doc[page].get_pixmap(matrix=fitz.Matrix(2, 2), clip=fitz.Rect(rect), alpha=False)


def test_common_font_names_find_the_right_family():
    from engine import EDITOR_FONTS, FONTS, _norm
    assert "timesnewroman" in FONTS.families, "Times New Roman must be recognised as installed"
    cases = {"Times-Roman": "Times New Roman", "Times-Bold": "Times New Roman", "Times-BoldItalic": "Times New Roman",
             "TimesNewRomanPSMT": "Times New Roman", "TimesNewRomanPS-BoldItalicMT": "Times New Roman",
             "ABCDEF+TimesNewRomanPS-BoldMT": "Times New Roman", "Helvetica-Oblique": "Arial", "ArialMT": "Arial",
             "Arial-BoldMT": "Arial", "Courier-Bold": "Courier New", "CourierNewPS-ItalicMT": "Courier New",
             "CIDFont+Calibri,Bold": "Calibri", "LiberationSerif-Bold": "Times New Roman"}
    for name, family in cases.items():
        found, exact = FONTS.find_family(name)
        assert (found, exact) == (family, True), (name, found, exact)
    bold = FONTS.load("Times New Roman", True, False)
    assert "bold" in bold.name.lower() and "times" in bold.name.lower(), bold.name
    assert all(_norm(f) in FONTS.families for f in EDITOR_FONTS), [f for f in EDITOR_FONTS if _norm(f) not in FONTS.families]


def test_area_moves_to_another_page_and_stays_real():
    d = load("area.pdf")
    before = _pic_of(d, 0, AREA).samples
    d.transfer_area(0, AREA, 1, 100, 300, move=True)
    first, second = _text(d, 0), _text(d, 1)
    assert "Row one" not in first and "Row two" not in first
    assert "Keep this heading" in first and "Stays behind" in first
    assert "Row one value 100" in second and "Second page footer" in second
    # Fonts and colours came along, and the text can be edited at its new place.
    spans = _spans(d, 1)
    assert any("Georgia" in s["font"] and "Row one" in s["text"].replace("\xa0", " ") for s in spans), spans
    two = [s for s in spans if "Row two" in s["text"].replace("\xa0", " ")]
    assert two and all((s["color"] >> 16) > 150 and "times" in s["font"].lower() and s["flags"] & 16 for s in two), two
    p = para_with(d, 1, "Row one")
    assert abs(p["originX"] - 110) < 1 and abs(p["originY"] - 325) < 1, (p["originX"], p["originY"])
    d.replace_text(1, p["id"], retext(p, "100", "999"))
    assert "999" in d.doc[1].get_text()
    # Shapes and the picture moved too, and left page one.
    assert len(d.doc[0].get_image_info()) == 0 and len(d.doc[1].get_image_info()) == 1
    box = fitz.Rect(d.doc[1].get_image_info()[0]["bbox"])
    assert abs(box.x0 - 112.75) < 1 and abs(box.y0 - 362) < 1.5, box  # the picture sat at x=82.75
    assert not d.doc[0].get_drawings(), d.doc[0].get_drawings()
    assert len(d.doc[1].get_drawings()) == 2
    assert all(sum(_pic_of(d, 0, AREA).pixel(x, y)[:3]) > 750 for x in range(0, 460, 9) for y in range(0, 260, 9))
    # It looks the same at the destination, apart from the edit made above.
    d.undo(); d.redo()
    assert len(before) == len(_pic_of(d, 1, [100, 300, 330, 430]).samples)


def test_area_copy_keeps_the_original_and_looks_the_same():
    d = load("area.pdf")
    d.transfer_area(0, AREA, 1, 70, 200, move=False)
    assert "Row one" in _text(d, 0) and "Row one" in _text(d, 1)
    a, b = _pic_of(d, 0, AREA), _pic_of(d, 1, AREA)
    same = sum(abs(x - y) <= 60 for x, y in zip(a.samples, b.samples)) / len(a.samples)
    assert same > 0.985, f"copy differs: {same}"
    assert len(d.doc[0].get_image_info()) == 1 and len(d.doc[1].get_image_info()) == 1


def test_area_same_page_and_undo():
    d = load("area.pdf")
    original = d.render(0, 1)
    d.transfer_area(0, AREA, 0, 300, 560, move=True)
    assert d.render(0, 1) != original
    p = para_with(d, 0, "Row one")
    assert p["y0"] > 500
    d.undo()
    assert d.render(0, 1) == original
    d.redo()
    assert para_with(d, 0, "Row two")["y0"] > 500


def test_area_takes_only_selected_part_of_text():
    d = load("reportlab.pdf")
    p = para_with(d, 0, "Consulting")
    q = para_with(d, 0, "1,200.00")
    rect = [p["x0"] - 2, p["y0"] - 1, p["x1"] + 2, p["y1"] + 1]
    d.transfer_area(0, rect, 0, 50, 700, move=True)
    text = _text(d, 0)
    assert "1,200.00" in text and "Licences" in text
    moved = para_with(d, 0, "Consulting")
    assert abs(moved["left"] - 50) < 3 and moved["y0"] >= 699
    # The grid and header colour extend beyond the box, so they stay where they are.
    assert para_with(d, 0, "1,200.00")["y0"] == q["y0"]
    grid = sum(len(x["items"]) for x in d.doc[0].get_drawings())
    assert grid > 3


def test_area_with_scan_moves_as_picture():
    d = load("scan.pdf")
    rect = [60, 70, 400, 120]
    ink = lambda: sum(sum(_pic_of(d, 0, rect).pixel(x, y)[:3]) < 300 for x in range(0, 680, 3) for y in range(0, 100, 3))
    assert ink() > 10
    d.transfer_area(0, rect, 0, 100, 500, move=True)
    assert ink() == 0, "the scanned words must be gone from the old place"
    pic = _pic_of(d, 0, [100, 500, 440, 550])
    assert any(sum(pic.pixel(x, y)[:3]) < 300 for x in range(0, 680, 3) for y in range(0, 100, 3))
    assert any("picture" in w for w in d.warnings)


def test_area_rules_and_uneven_crop():
    d = load("area.pdf")
    # An empty area, or one that wouldn't fit, changes nothing.
    original = d.render(0, 1)
    for bad in ([300, 600, 500, 700, 1, 50, 50], [70, 200, 300, 330, 1, 500, 700]):
        try:
            d.transfer_area(0, bad[:4], bad[4], bad[5], bad[6], move=True)
            raise AssertionError("should be refused")
        except EditError:
            pass
    assert d.render(0, 1) == original
    d.transfer_area(0, AREA, 2, 50, 80, move=False)
    p = para_with(d, 2, "Row one")
    assert abs(p["originX"] - 60) < 1 and abs(p["originY"] - 105) < 1, (p["originX"], p["originY"])
    info = d.doc[2].get_image_info()[0]["bbox"]
    assert abs(info[0] - 62.75) < 1 and abs(info[1] - 142) < 1.5, info
    box = next(x for x in d.doc[2].get_drawings() if x.get("fill"))
    assert abs(box["rect"].x0 - 50) < 1.5 and abs(box["rect"].y0 - 80) < 1.5, box["rect"]


def test_white_on_colour_keeps_background():
    d = load("reportlab.pdf")
    p = para_with(d, 0, "Item")
    d.replace_text(0, p["id"], retext(p, "Item", "Product"))
    clip = fitz.Rect(p["x0"] + 60, p["y0"], p["x0"] + 100, p["y1"])
    pix = d.doc[0].get_pixmap(clip=clip)
    assert pix.pixel(pix.width // 2, pix.height // 2)[2] > pix.pixel(pix.width // 2, pix.height // 2)[0]
    r = para_with(d, 0, "Product")
    assert r["runs"][0]["color"].lower() == "#ffffff"


def test_embedded_font_reused():
    d = load("embedded.pdf")
    p = para_with(d, 0, "quick")
    assert p["runs"][0]["xref"] > 0, "embedded Georgia not trusted"
    before = len(d.doc[0].get_fonts())
    d.replace_text(0, p["id"], retext(p, "quick", "rapid"))
    assert "rapid" in d.doc[0].get_text()
    fonts = {f[3] for f in d.doc[0].get_fonts()}
    assert any("georgia" in f.lower() for f in fonts), fonts
    # Coloured box behind the text must survive: no white patch.
    pix = d.doc[0].get_pixmap(clip=fitz.Rect(45, 45, 55, 55))
    assert pix.pixel(5, 5)[2] < 230, pix.pixel(5, 5)
    return f"fonts {before}->{len(fonts)}"


def test_image_move_resize_delete_add():
    d = load("embedded.pdf")
    imgs = d.layout(0)["images"]
    assert len(imgs) == 2
    target = fitz.Rect(320, 400, 520, 500)
    d.move_image(0, imgs[0]["id"], list(target))
    got = [fitz.Rect(i["x0"], i["y0"], i["x1"], i["y1"]) for i in d.layout(0)["images"]]
    assert any(abs(g.x0 - 320) < .6 and abs(g.y1 - 500) < .6 and abs(g.width - 200) < .6 for g in got), got
    d.delete_image(0, d.layout(0)["images"][1]["id"])
    assert len(d.layout(0)["images"]) == 1
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 50, 50), False)
    pix.set_rect(pix.irect, (10, 200, 10))
    d.add_image(0, [50, 600, 150, 700], pix.tobytes("png"))
    assert len(d.layout(0)["images"]) == 2
    assert len(reread(d)[0].get_image_info()) == 2


def test_add_text_is_real_and_editable():
    d = load("embedded.pdf")
    d.add_text(0, 60, 600, 300, [{"text": "Brand new note with accents éàü €", "family": "Arial",
                                  "font": "Arial", "size": 14, "color": "#0a7f3f", "xref": 0}])
    assert "Brand new note with accents éàü €" in reread(d)[0].get_text()
    p = para_with(d, 0, "Brand new")
    assert abs(p["y0"] - 600) < 6 and abs(p["left"] - 60) < 1, (p["y0"], p["left"])
    d.replace_text(0, p["id"], retext(p, "Brand new", "Edited"))
    assert "Edited note" in d.doc[0].get_text() and "Brand new" not in d.doc[0].get_text()


def test_rotated_page():
    d = load("quirks.pdf")
    p = para_with(d, 0, "stored rotated")
    assert d.doc[0].rotation == 0
    before = fitz.Rect(p["x0"], p["y0"], p["x1"], p["y1"])
    d.replace_text(0, p["id"], retext(p, "stored rotated", "kept rotated"))
    q = para_with(d, 0, "kept rotated")
    assert fitz.Rect(q["x0"], q["y0"], q["x1"], q["y1"]).intersects(before)
    return f"angle {q['angle']}"


def test_rotated_crop_looks_identical():
    raw = fitz.open(f"{DIR}/rotcrop.pdf")
    d = load("rotcrop.pdf")
    for i in range(3):
        a, b = raw[i].get_pixmap(alpha=False), d.doc[i].get_pixmap(alpha=False)
        assert (a.width, a.height) == (b.width, b.height), (i, a.width, a.height, b.width, b.height)
        assert diff_outside(a.tobytes("png"), b.tobytes("png"), fitz.Rect(0, 0, 0, 0)) < 0.002, f"page {i}"
        p = para_with(d, i, "uneven crop")
        d.replace_text(i, p["id"], retext(p, "uneven", "odd"))
        q = para_with(d, i, "odd crop")
        assert abs(q["originX"] - p["originX"]) < 1.5 and abs(q["originY"] - p["originY"]) < 1.5


def test_uneven_crop_everything_lands_where_asked():
    d = load("crop_uneven.pdf")
    p = para_with(d, 0, "level text")
    d.replace_text(0, p["id"], retext(p, "level", "flat"))
    q = para_with(d, 0, "flat text")
    assert abs(q["originX"] - p["originX"]) < 1 and abs(q["originY"] - p["originY"]) < 1, (p["originY"], q["originY"])
    d.add_text(0, 30, 200, None, [{"text": "AddedHere", "family": "Arial", "font": "Arial", "size": 12, "color": "#000000", "xref": 0}])
    r = para_with(d, 0, "AddedHere")
    assert abs(r["left"] - 30) < 1 and abs(r["y0"] - 200) < 5, (r["left"], r["y0"])
    img = d.layout(0)["images"][0]
    d.move_image(0, img["id"], [10, 250, 110, 310])
    i = d.layout(0)["images"][0]
    assert abs(i["x0"] - 10) < 1 and abs(i["y0"] - 250) < 1 and abs(i["y1"] - 310) < 1, i
    d.add_image(0, [200, 20, 260, 80], fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 9, 9), False).tobytes("png"))
    assert any(abs(i["x0"] - 200) < 1 and abs(i["y0"] - 20) < 1 for i in d.layout(0)["images"])
    d.erase(0, [r["x0"] - 1, r["y0"] - 1, r["x1"] + 1, r["y1"] + 1])
    assert "AddedHere" not in d.doc[0].get_text()


def test_copy_paste_text_is_faithful():
    d = load("embedded.pdf")
    line = "well-known; a b-c \u00b7 price 5\u20ac"
    for fam in ("Arial", "Calibri", "Times New Roman"):
        d.add_text(0, 60, 500, 450, [{"text": line, "family": fam, "font": fam, "size": 12, "color": "#000000", "xref": 0}])
        got = reread(d)[0].get_text()
        assert line in got, (fam, [l for l in got.splitlines() if "known" in l])
        d.undo()


def test_tight_lines_do_not_lose_letters():
    doc = fitz.open()
    p = doc.new_page()
    for i in range(6):
        p.insert_text((72, 100 + i * 9), f"Line number {i} gjpqy ABCDEFG", fontsize=11)
    path = f"{DIR}/tight.pdf"
    doc.save(path)
    d = load("tight.pdf")
    q = para_with(d, 0, "Line number 3")
    d.replace_text(0, q["id"], retext(q, "number 3", "THREE"))
    text = d.doc[0].get_text()
    for i in (0, 1, 2, 4, 5):
        assert f"Line number {i} gjpqy ABCDEFG" in text, text
    assert "Line THREE gjpqy" in text


def test_crop_box_page():
    d = load("quirks.pdf")
    p = para_with(d, 1, "Cropped page")
    d.replace_text(1, p["id"], retext(p, "Cropped page", "Moved crop"))
    q = para_with(d, 1, "Moved crop")
    assert abs(q["originY"] - p["originY"]) < 1 and abs(q["left"] - p["left"]) < 1, (p["left"], q["left"], p["originY"], q["originY"])
    d.add_text(1, 40, 40, None, [{"text": "CropAdd", "family": "Arial", "font": "Arial", "size": 12, "color": "#000000", "xref": 0}])
    r = para_with(d, 1, "CropAdd")
    assert abs(r["left"] - 40) < 1 and abs(r["y0"] - 40) < 5, (r["left"], r["y0"])
    img = d.layout(1)["images"][0]
    d.move_image(1, img["id"], [10, 300, 210, 433])
    i = d.layout(1)["images"][0]
    assert abs(i["x0"] - 10) < 1 and abs(i["y0"] - 300) < 1, i
    d.add_image(1, [300, 300, 400, 400], fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 9, 9), False).tobytes("png"))
    assert any(abs(i["x0"] - 300) < 1 and abs(i["y0"] - 300) < 1 for i in d.layout(1)["images"])


def test_rotated_text_keeps_direction():
    d = load("quirks.pdf")
    for needle in ("Slanted", "Second vertical"):
        p = para_with(d, 2, needle)
        d.replace_text(2, p["id"], retext(p, needle, needle + " X"))
        q = para_with(d, 2, needle + " X")
        assert abs(q["angle"] - p["angle"]) < 1, (p["angle"], q["angle"])
        assert abs(q["originX"] - p["originX"]) < 1.5 and abs(q["originY"] - p["originY"]) < 1.5, (p["originX"], q["originX"], p["originY"], q["originY"])


def test_ocr_scan_then_edit():
    d = load("scan.pdf")
    assert not d.layout(0)["paras"]
    size0 = len(d.export())
    n = d.ocr(0)
    assert n >= 3, n
    p = para_with(d, 0, "Invoice")
    assert p["raster"], "OCR text should be flagged as inside the image"
    d.replace_text(0, p["id"], retext(p, "Invoice", "Receipt"))
    q = para_with(d, 0, "Receipt")
    assert not q["raster"], "written text should now be visible text"
    rect = fitz.Rect(q["x0"], q["y0"], q["x1"], q["y1"])
    pix = d.doc[0].get_pixmap(clip=rect, dpi=100)
    assert any(sum(pix.pixel(x, y)[:3]) < 200 for x in range(pix.width) for y in range(pix.height))
    body = para_with(d, 0, "quick brown")
    assert body["lines"] > 1 and body["raster"], "a multi-line scanned paragraph must count as scanned"
    d.replace_text(0, body["id"], [dict(body["runs"][0], text="Short replacement.")])
    box = fitz.Rect(body["x0"], body["y0"] + body["lineHeight"] * 1.2, body["x1"], body["y1"])
    pix = d.doc[0].get_pixmap(clip=box, dpi=100)
    assert all(sum(pix.pixel(x, y)[:3]) > 600 for x in range(pix.width) for y in range(pix.height)), "old scan text is still visible"
    return f"{n} lines, {size0}->{len(d.export())} bytes"


def test_invisible_ocr_layer_detected():
    d = load("scan_ocr_layer.pdf")
    p = para_with(d, 0, "Scanned Invoice")
    assert p["raster"], p
    before = d.render(0, 1)
    d.replace_text(0, p["id"], retext(p, "Scanned", "Changed"))
    assert d.render(0, 1) != before


def test_erase_truly_removes():
    d = load("reportlab.pdf")
    p = para_with(d, 0, "Quarterly")
    d.erase(0, [p["x0"] - 2, p["y0"] - 2, p["x1"] + 2, p["y1"] + 2])
    assert "Quarterly" not in reread(d)[0].get_text()


def test_forms():
    d = load("form.pdf")
    w = d.layout(0)["widgets"]
    assert len(w) == 2 and w[0]["value"] == "Old value", w
    d.set_form(0, w[0]["xref"], "New value")
    d.set_form(0, w[1]["xref"], True)
    doc = reread(d)
    vals = {x.field_name: x.field_value for x in doc[0].widgets()}
    assert vals["name"] == "New value" and vals["agree"] not in (False, "Off"), vals


def test_password():
    try:
        load("locked.pdf")
        raise AssertionError("should need a password")
    except PasswordRequired:
        pass
    try:
        load("locked.pdf", "wrong")
        raise AssertionError("wrong password accepted")
    except PasswordRequired:
        pass
    d = load("locked.pdf", "abc123")
    p = para_with(d, 0, "Secret")
    d.replace_text(0, p["id"], retext(p, "Secret", "Open"))
    d.undo()
    d.redo()
    assert "Open document" in reread(d)[0].get_text()


def test_unlock_removes_password_and_restrictions():
    def unlocked_copy(d):
        out = reread(d)
        return not out.needs_pass and not (out.metadata or {}).get("encryption")
    d = load("locked.pdf", "abc123")
    assert d.unlocked == "password" and d.info()["unlocked"] == "password"
    assert unlocked_copy(d), "the download must open without a password"
    r = load("restricted.pdf")
    assert r.unlocked == "restrictions"
    p = para_with(r, 0, "Secret")
    r.replace_text(0, p["id"], retext(p, "Secret", "Open"))
    out = reread(r)
    assert unlocked_copy(r) and "Open document" in out[0].get_text()
    assert out.permissions & fitz.PDF_PERM_MODIFY and out.permissions & fitz.PDF_PERM_COPY
    assert load("embedded.pdf").unlocked is None


def test_unlock_through_the_server():
    import io
    server, c = _server()
    try:
        data = open(f"{DIR}/locked.pdf", "rb").read()
        def send(pw):
            return c.post("/api/open", data={"file": (io.BytesIO(data), "locked.pdf"), **({"password": pw} if pw else {})})
        r = send(None)
        assert r.status_code == 401 and r.json == {"password": True, "wrong": False}, r.json
        r = send("nope")
        assert r.status_code == 401 and r.json["wrong"] is True
        r = send("abc123")
        assert r.status_code == 200 and r.json["unlocked"] == "password", r.json
        tab = r.json["id"]
        _edit(c, tab, "Secret", "Open")
        out = fitz.open(stream=c.get(f"/api/export?doc={tab}").data, filetype="pdf")
        assert not out.needs_pass and "Open document" in out[0].get_text()
        item = c.get("/api/library").json["items"][0]
        assert item["unlocked"] == "password"
        c.post(f"/api/close?doc={tab}")
        again = c.post(f"/api/library/{item['id']}/open").json
        assert again["unlocked"] == "password" and "Open" in server.docs[again["id"]].doc[0].get_text()
    finally:
        _cleanup(server)


def test_editing_survives_a_cleared_temp_folder():
    import shutil
    d = load("embedded.pdf")
    p = para_with(d, 0, "quick")
    d.replace_text(0, p["id"], retext(p, "quick", "rapid"))
    shutil.rmtree(d.tmp)  # what a second copy of the editor, or Disk Clean-up, used to do
    p = para_with(d, 0, "lazy")
    d.replace_text(0, p["id"], retext(p, "lazy", "sleepy"))
    d.undo()  # the newest undo point was made after the clear-up
    assert "lazy" in d.doc[0].get_text() and "rapid" in d.doc[0].get_text()
    try:
        d.undo()
        raise AssertionError("a lost undo point must be reported")
    except EditError as e:
        assert "undo history" in str(e)
    assert not d.undo_stack and not d.redo_stack and "rapid" in d.doc[0].get_text()
    p = para_with(d, 0, "lazy")
    d.replace_text(0, p["id"], retext(p, "lazy", "calm"))
    assert "calm" in reread(d)[0].get_text()


def test_second_start_does_not_disturb_the_first():
    import socket, subprocess
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); s.listen()
        port = s.getsockname()[1]
        marker = os.path.join(os.environ.get("TEMP", "."), "pdf_editor_keepme_test")
        os.makedirs(marker, exist_ok=True)
        try:
            r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py"), "--no-browser"],
                               env=dict(os.environ, PDF_EDITOR_PORT=str(port)), capture_output=True, text=True, timeout=60)
            assert r.returncode == 0 and "already running" in r.stdout, (r.returncode, r.stdout, r.stderr)
            assert os.path.isdir(marker), "the first copy's undo files must be left alone"
        finally:
            os.rmdir(marker)


def test_find_and_replace():
    d = load("embedded.pdf")
    exact, loose = d.find("the", case=True), d.find("the")
    assert len(loose) > len(exact) >= 2, (len(loose), len(exact))
    h = exact[0]
    assert h["x1"] > h["x0"] and h["y1"] > h["y0"] and h["page"] == 0
    assert d.replace("the", "a", True, h) == 1
    assert len(d.find("the", case=True)) == len(exact) - 1
    assert d.replace("the", "THE", True) == len(exact) - 1
    assert not d.find("the", case=True) and "THE" in reread(d)[0].get_text()
    d.undo()
    assert len(d.find("the", case=True)) == len(exact) - 1
    for args in (("zzqq", "y"), ("", "y")):
        try:
            d.replace(*args)
            raise AssertionError("an empty or missing search must be reported")
        except EditError:
            pass
    # a match split across two differently styled pieces of text
    runs = [{"text": "Total due", "bold": True}, {"text": "date here", "bold": False}]
    new, n = d._replace_runs(runs, "duedate", "-", True)
    assert n == 1 and new == [{"text": "Total -", "bold": True}, {"text": " here", "bold": False}], new


def test_organise_pages():
    d = load("area.pdf")
    first = [p.get_text().split("\n")[0] for p in d.doc]
    w, h = d.doc[0].rect.width, d.doc[0].rect.height
    d.arrange([2, 0, 0, 1])
    assert [p.get_text().split("\n")[0] for p in d.doc] == [first[2], first[0], first[0], first[1]]
    d.rotate_pages([1, 3])
    assert (d.doc[1].rect.width, d.doc[1].rect.height, d.doc[1].rotation) == (h, w, 0)
    d.arrange([1, 2])
    assert d.doc.page_count == 2
    d.undo()
    assert d.doc.page_count == 4
    for bad in ([], [9]):
        try:
            d.arrange(bad)
            raise AssertionError("a bad page order must be refused")
        except EditError:
            pass
    part = fitz.open(stream=d.export(pages=[3, 1]), filetype="pdf")
    assert [p.get_text().split("\n")[0] for p in part] == [first[1], first[0]]
    data = open(f"{DIR}/locked.pdf", "rb").read()
    try:
        d.merge(data, 1)
        raise AssertionError("a locked PDF needs its password to be added")
    except PasswordRequired:
        pass
    assert d.merge(data, 1, "abc123") == 1 and d.doc.page_count == 5
    assert "Secret" in d.doc[1].get_text() and first[2] in d.doc[0].get_text()
    d.undo()
    assert d.doc.page_count == 4


def test_compressed_download_is_smaller_and_keeps_text_and_transparency():
    d = load("embedded.pdf")
    p = para_with(d, 0, "quick")
    d.replace_text(0, p["id"], retext(p, "quick", "rapid (Test) - 50%"))
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 80, 40), 1)
    pix.set_rect(fitz.IRect(0, 0, 80, 40), (0, 0, 0, 0))
    pix.set_rect(fitz.IRect(0, 0, 20, 40), (0, 0, 0, 255))
    d.add_image(0, [300, 600, 380, 640], pix.tobytes("png"))
    big, small = d.export(), d.export(compress=True)
    assert len(small) < len(big) * 0.6, (len(big), len(small))
    a, b = fitz.open(stream=big, filetype="pdf"), fitz.open(stream=small, filetype="pdf")
    assert a[0].get_text() == b[0].get_text() and "rapid (Test) - 50%" in b[0].get_text()
    shot = b[0].get_pixmap(clip=fitz.Rect(300, 600, 380, 640), alpha=False)
    assert shot.pixel(5, 20)[0] < 60 and min(shot.pixel(70, 20)) > 230, "transparency must survive"


def test_find_pages_and_downloads_through_the_server():
    import io
    server, c = _server()
    try:
        tab = _open(c, "area.pdf")
        hits = c.post(f"/api/find?doc={tab}", json={"q": "heading"}).json["hits"]
        assert hits, hits
        r = c.post(f"/api/op?doc={tab}", json={"type": "replace", "query": "heading", "replacement": "title"})
        assert r.status_code == 200 and any("Replaced" in w for w in r.json["warnings"]), r.json
        assert c.post(f"/api/op?doc={tab}", json={"type": "arrange", "order": [0, 0, 1, 2]}).json["pages"].__len__() == 4
        assert c.post(f"/api/op?doc={tab}", json={"type": "rotate_pages", "pages": [0]}).status_code == 200
        r = c.get(f"/api/export?doc={tab}&pages=0,2&split=1")
        import zipfile
        names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
        assert names == ["area_page_1.pdf", "area_page_3.pdf"], names
        r = c.get(f"/api/export?doc={tab}&pages=1,2,3")
        assert "area_pages_2-4.pdf" in r.headers["Content-Disposition"]
        assert fitz.open(stream=r.data, filetype="pdf").page_count == 3
        small = c.get(f"/api/export?doc={tab}&compress=1")
        assert small.status_code == 200 and fitz.open(stream=small.data, filetype="pdf").page_count == 4
        data = open(f"{DIR}/locked.pdf", "rb").read()
        send = lambda **extra: c.post(f"/api/merge?doc={tab}", data={"file": (io.BytesIO(data), "locked.pdf"), "at": "4", **extra})
        r = send()
        assert r.status_code == 401 and r.json["password"], r.json
        r = send(password="abc123")
        assert r.status_code == 200 and len(r.json["pages"]) == 5, r.json
    finally:
        _cleanup(server)


def test_scanned_pages_are_reported():
    d = load("scan.pdf")
    assert d.info()["pages"][0]["scan"] is True
    assert d.ocr(0) > 0
    assert d.info()["pages"][0]["scan"] is False, "a page with recognised text is no longer a plain scan"
    d.undo()
    assert d.info()["pages"][0]["scan"] is True
    assert load("embedded.pdf").info()["pages"][0]["scan"] is False


def test_scan_edit_clears_wide_print_but_keeps_borders():
    # A wide font: the recognised box ends before the printed digits do.
    src = fitz.open()
    sp = src.new_page(width=400, height=120)
    sp.draw_rect(fitz.Rect(20, 30, 380, 80), color=(0, 0, 0), width=1)
    sp.draw_line((150, 30), (150, 80), color=(0, 0, 0), width=1)
    sp.insert_text((30, 60), "Receipt", fontsize=11)
    sp.insert_text((160, 60), "7465091781727735808", fontsize=11, morph=(fitz.Point(160, 60), fitz.Matrix(1.45, 1)))
    scan = fitz.open()
    scan.new_page(width=400, height=120).insert_image(fitz.Rect(0, 0, 400, 120), pixmap=sp.get_pixmap(dpi=200))
    d = Document(scan.tobytes(), "wide.pdf")
    assert d.ocr(0) >= 2
    p = next(q for q in d.layout(0)["paras"] if "".join(r["text"] for r in q["runs"]).startswith("746"))
    d.replace_text(0, p["id"], [dict(p["runs"][0], text="12")])
    out = reread(d)[0]
    pix = out.get_pixmap(dpi=100, clip=fitz.Rect(200, 45, 375, 66), colorspace=fitz.csGRAY)
    assert min(pix.samples) > 150, "old digits must not show after the new text"
    edge = out.get_pixmap(dpi=100, clip=fitz.Rect(379, 50, 381, 60), colorspace=fitz.csGRAY)
    assert min(edge.samples) < 120, "the table border must stay"
    label = out.get_pixmap(dpi=100, clip=fitz.Rect(28, 48, 80, 62), colorspace=fitz.csGRAY)
    assert min(label.samples) < 100, "the neighbouring cell must stay"


def test_rename_open_pdf():
    server, c = _server()
    try:
        tab = _open(c, "embedded.pdf", "receipt.pdf")
        r = c.post(f"/api/rename?doc={tab}", json={"name": '  My: "new" name.pdf '})
        assert r.status_code == 200 and r.json["name"] == "My new name.pdf", r.json
        assert 'My new name.pdf' in c.get(f"/api/export?doc={tab}").headers["Content-Disposition"]
        item = c.get("/api/library").json["items"][0]
        assert item["name"] == "My new name.pdf", "the kept copy must use the new name"
        _edit(c, tab, "quick", "rapid")
        assert c.post(f"/api/rename?doc={tab}", json={"name": "Final"}).json["name"] == "Final.pdf"
        assert c.get("/api/library").json["items"][0]["name"] == "Final.pdf"
        assert c.post(f"/api/rename?doc={tab}", json={"name": " .pdf "}).status_code == 400
    finally:
        _cleanup(server)


def test_move_repeated_signature_on_scan():
    # A scanned page with the same signature placed twice: moving one must move
    # just that picture, not a snapshot of the scan around it.
    src = fitz.open()
    page = src.new_page(width=400, height=500)
    scan = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 400, 500), False)
    scan.set_rect(scan.irect, (240, 240, 235))
    scan.set_rect(fitz.IRect(40, 200, 360, 215), (30, 30, 30))      # a printed line
    page.insert_image(page.rect, pixmap=scan)
    d = Document(src.tobytes(), "scan_sig.pdf")
    sig = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 50), True)
    sig.set_rect(sig.irect, (0, 0, 0, 0))
    sig.set_rect(fitz.IRect(10, 20, 190, 28), (20, 30, 120, 255))
    png = sig.tobytes("png")
    d.add_image(0, [50, 100, 150, 125], png)
    d.add_image(0, [50, 190, 150, 215], png)                         # over the printed line
    second = [i for i in d.layout(0)["images"] if abs(i["y0"] - 190) < 1][0]
    d.move_image(0, second["id"], [200, 300, 300, 325])
    out = reread(d)[0]
    boxes = sorted((round(i["bbox"][0]), round(i["bbox"][1])) for i in out.get_image_info())
    assert boxes == [(0, 0), (50, 100), (200, 300)], boxes
    pix = out.get_pixmap(clip=fitz.Rect(40, 200, 360, 215))
    dark = sum(1 for y in range(pix.height) for x in range(pix.width) if pix.pixel(x, y)[0] < 80)
    assert dark > pix.width * pix.height * 0.9, "the printed line under the old spot was lost"


def test_combine_saved_and_uploaded():
    # Saved PDFs are sent by id (the server reads them), uploads as files; both
    # can start a new combined document or be merged into one.
    import io

    def pdf(n):
        doc = fitz.open()
        for k in range(n):
            doc.new_page().insert_text((72, 72), f"Page {k + 1} of {n}")
        return doc.tobytes()

    def opened(name, n):
        r = c.post("/api/open", data={"file": (io.BytesIO(pdf(n)), name)})
        assert r.status_code == 200, r.json
        return r.json["id"]

    server, c = _server()
    try:
        a = opened("three.pdf", 3)
        assert c.post(f"/api/save?doc={a}").status_code == 200
        b = opened("single.pdf", 1)
        assert c.post(f"/api/save?doc={b}").status_code == 200
        items = {i["name"]: i["id"] for i in c.get("/api/library").json["items"]}
        r = c.post("/api/open", data={"library": items["three.pdf"], "name": "Combined - three"})
        assert r.status_code == 200, r.json
        new, pages = r.json["id"], len(r.json["pages"])
        assert r.json["name"] == "Combined - three.pdf" and pages == 3, (r.json["name"], pages)
        r = c.post(f"/api/merge?doc={new}", data={"library": items["single.pdf"], "at": 1})
        assert r.status_code == 200 and len(r.json["pages"]) == 4, r.json
        r = c.post(f"/api/merge?doc={new}", data={"file": (io.BytesIO(pdf(1)), "extra.pdf"), "at": 4})
        assert r.status_code == 200 and len(r.json["pages"]) == 5, r.json
        r = c.post(f"/api/merge?doc={new}", data={"file": (io.BytesIO(b""), "empty.pdf")})
        assert r.status_code == 400 and "empty" in r.json["error"], r.json
    finally:
        _cleanup(server)


def test_image_cannot_leave_the_page():
    src = fitz.open()
    src.new_page(width=400, height=500)
    d = Document(src.tobytes(), "picture.pdf")
    pic = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 300, 200), False)
    pic.set_rect(pic.irect, (0, 0, 255))
    d.add_image(0, [40, 40, 340, 240], pic.tobytes("png"))
    box = lambda: [round(d.layout(0)["images"][0][k]) for k in ("x0", "y0", "x1", "y1")]
    try:
        d.move_image(0, 0, [380, -190, 680, 10])
        raise AssertionError("the picture was moved off the page")
    except EditError as e:
        assert "off the page" in str(e)
    assert box() == [40, 40, 340, 240], box()
    d.move_image(0, 0, [90, 280, 390, 480])
    assert box() == [90, 280, 390, 480], box()


def test_pages_as_pictures():
    import io
    import zipfile
    server, c = _server()
    try:
        doc = fitz.open()
        for k in range(3):
            doc.new_page(width=200, height=100).insert_text((20, 50), f"Page {k + 1}", fontsize=20)
        r = c.post("/api/open", data={"file": (io.BytesIO(doc.tobytes()), "notes.pdf")})
        tab = r.json["id"]
        r = c.get(f"/api/export_images?doc={tab}&format=png&dpi=300&pages=1")
        assert r.status_code == 200 and r.mimetype == "image/png", r.status_code
        assert "notes_page_2.png" in r.headers["Content-Disposition"], r.headers["Content-Disposition"]
        pix = fitz.Pixmap(r.data)
        assert (pix.width, pix.height) in ((833, 417), (834, 417)), (pix.width, pix.height)  # 200 x 100 pt at 300 DPI
        assert pix.xres == 300, pix.xres
        r = c.get(f"/api/export_images?doc={tab}&format=jpg&dpi=150")
        assert r.status_code == 200 and r.mimetype == "application/zip", r.status_code
        names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
        assert names == ["notes_page_1.jpg", "notes_page_2.jpg", "notes_page_3.jpg"], names
        assert zipfile.ZipFile(io.BytesIO(r.data)).read(names[0])[:3] == b"\xff\xd8\xff", "not a JPG"
        assert c.get(f"/api/export_images?doc={tab}&pages=7").status_code == 400
    finally:
        _cleanup(server)
    big = fitz.open()
    big.new_page(width=72 * 40, height=72 * 40)                                   # a 40-inch poster
    d = Document(big.tobytes(), "poster.pdf")
    _, used = d.page_image(0, "jpg", 1200)
    assert used < 1200 and (40 * used) ** 2 <= Document.MAX_IMAGE_PIXELS, used


def test_rotate_image():
    src = fitz.open()
    src.new_page(width=400, height=500)
    d = Document(src.tobytes(), "turn.pdf")
    pic = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 50), False)
    pic.set_rect(pic.irect, (0, 0, 255))
    pic.set_rect(fitz.IRect(0, 0, 20, 50), (255, 0, 0))             # red at the left end
    d.add_image(0, [100, 100, 200, 125], pic.tobytes("png"))
    d.rotate_image(0, 0, 90)
    img = d.layout(0)["images"][0]
    box = [round(img[k], 1) for k in ("x0", "y0", "x1", "y1")]
    assert box == [137.5, 62.5, 162.5, 162.5], box                  # same centre, turned upright
    pix = reread(d)[0].get_pixmap()
    assert pix.pixel(150, 66)[0] > 200 and pix.pixel(150, 158)[2] > 200, "turned the wrong way"
    d.rotate_image(0, 0, 270)
    img = d.layout(0)["images"][0]
    assert [round(img[k], 1) for k in ("x0", "y0", "x1", "y1")] == [100, 100, 200, 125]


def test_signature_storage():
    import io
    server, c = _server()
    try:
        assert c.get("/api/signatures").json["items"] == []
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 120, 40), 1)
        pix.set_rect(pix.irect, (0, 0, 0, 0))
        pix.set_rect(fitz.IRect(10, 10, 110, 30), (20, 20, 120, 255))
        r = c.post("/api/signatures", data={"file": (io.BytesIO(pix.tobytes("png")), "sign.png"), "name": "My sign: v1"})
        assert r.status_code == 200 and r.json["name"] == "My sign v1" and (r.json["w"], r.json["h"]) == (120, 40), r.json
        sid = r.json["id"]
        png = c.get(f"/api/signatures/{sid}.png")
        back = fitz.Pixmap(png.data)
        assert png.status_code == 200 and back.alpha and back.pixel(2, 2)[3] == 0, "transparency must be kept"
        assert c.post(f"/api/signatures/{sid}/rename", json={"name": "Full signature"}).json["name"] == "Full signature"
        assert [i["name"] for i in c.get("/api/signatures").json["items"]] == ["Full signature"]
        bad = c.post("/api/signatures", data={"file": (io.BytesIO(b"not an image"), "x.png")})
        assert bad.status_code == 400, bad.json
        assert c.get("/api/signatures/../../x.png").status_code in (400, 404)
        assert c.delete(f"/api/signatures/{sid}").status_code == 200
        assert c.get("/api/signatures").json["items"] == []
        assert c.get(f"/api/signatures/{sid}.png").status_code == 400
        assert os.path.dirname(server.SIGNATURE_DIR) == os.path.dirname(server.LIBRARY_DIR)
    finally:
        _cleanup(server)


def test_undo_redo_and_failure_rollback():
    d = load("embedded.pdf")
    original = d.render(0, 1)
    p = para_with(d, 0, "quick")
    d.replace_text(0, p["id"], retext(p, "quick", "rapid"))
    edited = d.render(0, 1)
    assert edited != original
    d.undo()
    assert d.render(0, 1) == original
    d.redo()
    assert d.render(0, 1) == edited
    try:
        d.replace_text(0, 99999, [])
    except Exception:
        pass
    assert d.render(0, 1) == edited, "failed edit must not change the file"
    assert "rapid" in d.doc[0].get_text()


def test_pages():
    d = load("quirks.pdf")
    d.insert_page(0)
    assert d.doc.page_count == 4
    d.delete_page(1)
    assert d.doc.page_count == 3
    w, h = d.doc[1].rect.width, d.doc[1].rect.height
    d.rotate_page(1)
    assert d.doc[1].rotation == 0 and d.doc[1].rect.width == h and d.doc[1].rect.height == w
    assert "Cropped page" in d.doc[1].get_text()


def test_complex_scripts():
    d = load("embedded.pdf")
    p = para_with(d, 0, "Stacked")
    runs = [dict(p["runs"][0], text="नमस्ते दुनिया")]
    d.replace_text(0, p["id"], runs)
    text = reread(d)[0].get_text()
    assert "न" in text, text[-80:]
    arabic = para_with(d, 0, "quick")
    d.replace_text(0, arabic["id"], [dict(arabic["runs"][0], text="مرحبا بالعالم", xref=0)])
    assert any("\u0600" <= c <= "\u06ff" or "\ufb50" <= c <= "\ufeff" for c in reread(d)[0].get_text())


def test_wrap_when_text_grows():
    d = load("reportlab.pdf")
    p = para_with(d, 0, "quick brown fox")
    r = p["runs"]
    long = [dict(r[0], text=r[0]["text"] + " " + r[0]["text"])]
    d.replace_text(0, p["id"], long)
    q = para_with(d, 0, "quick brown fox")
    assert q["lines"] > p["lines"], (p["lines"], q["lines"])
    assert q["x1"] <= p["x1"] + 1.5, (q["x1"], p["x1"])
    assert all(w.isascii() for w in d.doc[0].get_text().split()[:3])


def test_export_leaves_open_document_intact():
    d = load("embedded.pdf")
    q = para_with(d, 0, "quick")
    d.replace_text(0, q["id"], retext(q, "quick", "rapid"))
    before = d.render(0, 1)
    d.export()
    assert d.render(0, 1) == before
    r = para_with(d, 0, "rapid")
    d.replace_text(0, r["id"], retext(r, "rapid", "(swift)"))
    d.export()
    assert "(swift)" in d.doc[0].get_text().replace("\xa0", " ")


def test_same_font_on_later_pages_reads_back_correctly():
    doc = fitz.open()
    for _ in range(3):
        doc.new_page().insert_text((72, 100), "Plain line", fontsize=12, fontname="F0",
                                   fontfile=r"C:\Windows\Fonts\segoeui.ttf")
    doc.save(f"{DIR}/three.pdf")
    d = load("three.pdf")
    line = "well-known (see note); price 5\u20ac"
    for i in range(3):
        d.add_text(i, 72, 200, 400, [{"text": line, "family": "Segoe UI", "font": "Segoe UI", "size": 12,
                                      "color": "#000000", "xref": 0}])
        assert line in d.doc[i].get_text(), (i, d.doc[i].get_text())
    assert all(line in p.get_text() for p in reread(d))


# ---- picture editing and merging
def _colour(w, h, *quads):
    """A picture whose four quarters (top left, top right, bottom left, bottom right) have these colours."""
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, w, h), 0)
    for n, c in enumerate(quads if len(quads) == 4 else quads * 4):
        x, y = (n % 2) * (w // 2), (n // 2) * (h // 2)
        pix.set_rect(fitz.IRect(x, y, x + w // 2, y + h // 2), c)
    return pix


R, G, B, Y = (220, 30, 30), (30, 170, 60), (30, 60, 220), (240, 200, 20)


def _photo_page(rect=(100, 100, 200, 200), clip=None, cropbox=None, photos=1):
    """A page with text and photos, optionally each drawn through a crop box as Word and browsers do."""
    doc = fitz.open()
    page = doc.new_page(width=500, height=600)
    page.insert_text((60, 60), "Heading text")
    for n in range(photos):
        r = fitz.Rect(rect) + (150 * n, 0, 150 * n, 0)
        page.insert_image(r, stream=_colour(80 + 2 * n, 80 + 2 * n, R, G, B, Y).tobytes("png"), keep_proportion=False)
        if clip:
            xref = page.get_contents()[-1]
            c = fitz.Rect(clip) + (150 * n, 0, 150 * n, 0)
            doc.update_stream(xref, f"q {c.x0} {600 - c.y1} {c.width} {c.height} re W n ".encode()
                              + doc.xref_stream(xref) + b" Q")
    if cropbox:
        page.set_cropbox(fitz.Rect(cropbox))
    return Document(doc.tobytes(), "photo.pdf")


def _at(d, x, y, page=0):
    """The colour shown at a point of the page."""
    return d.doc[page].get_pixmap(alpha=False).pixel(int(x), int(y))


def _near(a, b, tol=12):
    return all(abs(p - q) <= tol for p, q in zip(a, b))


def _corners(d, r):
    r = fitz.Rect(r)
    w, h = r.width / 4, r.height / 4
    seen = [_at(d, x, y) for y in (r.y0 + h, r.y1 - h) for x in (r.x0 + w, r.x1 - w)]
    name = {R: "R", G: "G", B: "B", Y: "Y"}
    return "".join(next((n for c, n in name.items() if _near(p, c)), "-") for p in seen)


def test_picture_moves_with_its_crop_box():
    d = _photo_page(clip=(100, 100, 200, 200))
    d.move_image(0, 0, [250, 300, 350, 400])
    assert _corners(d, (250, 300, 350, 400)) == "RGBY", "the picture vanished when moved"
    assert _corners(d, (100, 100, 200, 200)) == "----"
    d.rotate_image(0, 0, 90)
    assert _corners(d, (250, 300, 350, 400)) == "BRYG"
    # A picture cropped to its left half stays cropped when it is moved.
    d = _photo_page(clip=(100, 100, 150, 200))
    d.move_image(0, 0, [250, 300, 350, 400])
    assert _corners(d, (250, 300, 350, 400)) == "R-B-", _corners(d, (250, 300, 350, 400))
    assert "Heading text" in reread(d)[0].get_text()


def test_flip_and_duplicate_image():
    for box in (None, (20, 30, 480, 590)):
        for clip in (None, (100, 100, 200, 200)):
            d = _photo_page(cropbox=box, clip=clip)
            i = d.layout(0)["images"][0]
            r = [i[k] for k in ("x0", "y0", "x1", "y1")]
            d.flip_image(0, 0, "h")
            assert _corners(d, r) == "GRYB", (box, clip, _corners(d, r))
            d.flip_image(0, 0, "v")
            assert _corners(d, r) == "YBGR", (box, clip)
            to = [r[0] + 120, r[1] + 200, r[0] + 220, r[1] + 300]
            d.duplicate_image(0, 0, to)
            assert _corners(d, to) == "YBGR" and _corners(d, r) == "YBGR", (box, clip)
            assert len(d.layout(0)["images"]) == 2
            d.undo()
            assert len(d.layout(0)["images"]) == 1


def test_edited_picture_keeps_its_place_and_layer():
    for clip in (None, (100, 100, 200, 200)):
        d = _photo_page(rect=(100, 100, 200, 200), clip=clip, photos=2)
        d.move_image(0, 1, [150, 100, 250, 200])          # the second overlaps the first
        d.replace_image(0, 0, _colour(40, 40, Y).tobytes("png"), [100, 100, 200, 200])
        assert _near(_at(d, 125, 150), Y) and _near(_at(d, 160, 110), R), "the edited picture jumped to the front"
        d.replace_image(0, 0, _colour(40, 20, B).tobytes("png"))   # other proportions: centred in the same place
        i = d.layout(0)["images"][0]
        assert [round(i[k]) for k in ("x0", "y0", "x1", "y1")] == [100, 125, 200, 175], i
        assert "Heading text" in reread(d)[0].get_text()


def test_layers():
    d = _photo_page(photos=2)
    d.move_image(0, 1, [150, 100, 250, 200])
    assert _near(_at(d, 160, 110), R)
    d.layer_image(0, 0, "front")
    assert _near(_at(d, 160, 110), G)
    d.layer_image(0, 1, "back")
    assert _near(_at(d, 160, 110), R)
    # Behind text, but never lost behind a scan or a painted page background.
    doc = fitz.open()
    p = doc.new_page(width=500, height=600)
    p.insert_image(p.rect, stream=_colour(100, 120, (250, 250, 240)).tobytes("png"), keep_proportion=False)
    p.insert_image(fitz.Rect(100, 100, 200, 200), stream=_colour(50, 50, R).tobytes("png"))
    d = Document(doc.tobytes(), "scan.pdf")
    d.layer_image(0, 1, "back")
    assert _near(_at(d, 150, 150), R), "hidden behind the scan"
    doc = fitz.open()
    p = doc.new_page(width=500, height=600)
    p.draw_rect(p.rect, fill=(1, 1, 1), color=(1, 1, 1))
    p.insert_image(fitz.Rect(100, 100, 200, 200), stream=_colour(50, 50, R).tobytes("png"))
    d = Document(doc.tobytes(), "white.pdf")
    try:
        d.layer_image(0, 0, "back")
        raise AssertionError("it was hidden without a word")
    except EditError as e:
        assert "background" in str(e)
    assert _near(_at(d, 150, 150), R)


def test_merge_pictures_on_a_page():
    for box in (None, (20, 30, 480, 590)):
        for clip in (None, (100, 100, 150, 200)):
            d = _photo_page(cropbox=box, clip=clip, photos=3)
            d.rotate_image(0, 1, 90)
            before = d.render(0, 1)
            d.merge_images(0, [0, 1, 2])
            images = d.layout(0)["images"]
            assert len(images) == 1, len(images)
            assert diff_outside(before, d.render(0, 1), (0, 0, 0, 0)) < 0.004, (box, clip)
            assert "Heading text" in reread(d)[0].get_text()
            assert len(reread(d)[0].get_images()) == 1, "the separate pictures are still in the file"
    try:
        d.merge_images(0, [0])
        raise AssertionError("one picture was merged")
    except EditError:
        pass


def test_see_through_pictures_have_no_dark_edges():
    # White shapes with clear surroundings, on white: any darker pixel is an outline.
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 403, 301), 1)
    pix.clear_with()
    pix.set_rect(fitz.IRect(53, 47, 351, 254), (255, 255, 255, 255))
    doc = fitz.open()
    doc.new_page(width=500, height=600)
    d = Document(doc.tobytes(), "white.pdf")
    d.add_image(0, [100, 100, 217, 187], pix.tobytes("png"))
    d.add_image(0, [250, 130, 367, 217], pix.tobytes("png"))
    for step in ("added", "merged"):
        for zoom in (0.7, 1, 2.3):
            assert min(fitz.Pixmap(d.render(0, zoom)).samples) > 248, (step, zoom)
        if step == "added":
            d.merge_images(0, [0, 1])
    seen = fitz.Pixmap(d.image_png(0, 0))
    assert seen.pixel(1, 1)[3] == 0 and seen.pixel(int(seen.width * .25), int(seen.height * .4))[3] == 255


def test_removed_pictures_leave_the_file():
    d = _photo_page(photos=2)
    d.delete_image(0, 0)
    assert len(reread(d)[0].get_images()) == 1
    d.replace_image(0, 0, _colour(40, 40, Y).tobytes("png"))
    out = reread(d)
    sizes = {fitz.Pixmap(out, x).width for x in range(1, out.xref_length()) if out.xref_is_image(x)}
    assert sizes == {40}, f"an old picture is still inside the file: {sizes}"


def test_picture_files():
    # A photo is handed back exactly as it was stored; an edited view is a PNG that looks the same.
    jpg = _colour(200, 100, R, G, B, Y).tobytes("jpg")
    doc = fitz.open()
    p = doc.new_page()
    p.insert_image(fitz.Rect(100, 100, 300, 200), stream=jpg)
    d = Document(doc.tobytes(), "j.pdf")
    data, ext = d.image_file(0, 0)
    assert ext == "jpg" and data == jpg
    d.rotate_image(0, 0, 90)
    data, ext = d.image_file(0, 0)
    pix = fitz.Pixmap(data)
    assert ext == "png" and (pix.width, pix.height) == (100, 200)
    assert _near(pix.pixel(20, 20), B) and _near(pix.pixel(80, 20), R), (pix.pixel(20, 20), pix.pixel(80, 20))
    # See-through parts survive.
    clear = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40), 1)
    clear.clear_with()
    clear.set_rect(fitz.IRect(0, 0, 20, 40), R + (255,))
    d.add_image(0, [300, 300, 340, 340], clear.tobytes("png"))
    pix = fitz.Pixmap(d.image_png(0, 1))
    assert pix.alpha and pix.pixel(30, 20)[3] == 0 and pix.pixel(5, 20)[3] == 255


def test_phone_photos_are_upright():
    import io
    from PIL import Image, ImageOps
    src = Image.new("RGB", (120, 80))
    for n, c in enumerate((R, G, B, Y)):
        src.paste(c, ((n % 2) * 60, (n // 2) * 40, (n % 2) * 60 + 60, (n // 2) * 40 + 40))
    for turn in range(1, 9):
        exif = src.getexif()
        exif[0x0112] = turn
        buf = io.BytesIO()
        src.save(buf, "JPEG", exif=exif, quality=95)
        want = ImageOps.exif_transpose(Image.open(io.BytesIO(buf.getvalue())))
        got = fitz.Pixmap(Document._picture(buf.getvalue())[0])
        assert (got.width, got.height) == want.size, (turn, got.width, got.height, want.size)
        for fx in (.25, .75):
            for fy in (.25, .75):
                x, y = int(want.width * fx), int(want.height * fy)
                assert _near(got.pixel(x, y), want.getpixel((x, y)), 25), (turn, fx, fy)


def test_combine_pictures_and_pdfs():
    import io
    server, c = _server()
    try:
        wide = _colour(300, 100, R).tobytes("jpg")
        r = c.post("/api/open", data={"file": (io.BytesIO(wide), "holiday.jpg"), "name": "Combined - holiday"})
        assert r.status_code == 200 and r.json["name"] == "Combined - holiday.pdf", r.json
        tab = r.json["id"]
        assert r.json["pages"][0]["w"] > r.json["pages"][0]["h"], "a wide photo gets a landscape page"
        tall = _colour(100, 300, B).tobytes("png")
        r = c.post(f"/api/merge?doc={tab}", data={"file": (io.BytesIO(tall), "id.png"), "at": 1, "fit": "picture"})
        assert r.status_code == 200 and len(r.json["pages"]) == 2, r.json
        size = r.json["pages"][1]
        assert abs(size["h"] / size["w"] - 3) < 0.02, size
        r = c.post(f"/api/merge?doc={tab}", data={"file": (io.BytesIO(b"hello"), "notes.txt")})
        assert r.status_code == 400
        # The picture endpoints.
        r = c.get(f"/api/image?doc={tab}&page=0&id=0")
        assert r.status_code == 200 and fitz.Pixmap(r.data).width == 300
        r = c.get(f"/api/image?doc={tab}&page=0&id=0&download=1")
        assert ".jpg" in r.headers["Content-Disposition"], r.headers
        for body in ({"type": "flip_image", "id": 0, "axis": "v"}, {"type": "layer_image", "id": 0, "where": "front"},
                     {"type": "duplicate_image", "id": 0, "rect": [50, 50, 200, 100]}, {"type": "merge_images", "ids": [0, 1]}):
            r = c.post(f"/api/op?doc={tab}", json=body | {"page": 0})
            assert r.status_code == 200, (body, r.json)
        r = c.post(f"/api/image?doc={tab}", data={"file": (io.BytesIO(tall), "x"), "page": 0, "id": 0,
                                                  "x0": 100, "y0": 100, "x1": 150, "y1": 250})
        assert r.status_code == 200, r.json
        i = c.get(f"/api/page/0/layout?doc={tab}").json["images"]
        assert len(i) == 1 and [round(i[0][k]) for k in ("x0", "y0", "x1", "y1")] == [100, 100, 150, 250], i
    finally:
        _cleanup(server)


def test_website_needs_a_password():
    import io
    names = ("PDF_EDITOR_PASSWORD", "RENDER_EXTERNAL_HOSTNAME", "PDF_EDITOR_ALLOWED_HOSTS")
    site = {"base_url": "https://demo.onrender.com"}
    word = "only for this test"

    def start(**env):
        for n in names:
            os.environ.pop(n, None)
        os.environ.update(env)
        return _server()

    try:
        # At home: no password, no sign-in, and other addresses are refused.
        server, c = start()
        assert c.get("/").status_code == 200 and c.get("/api/session").json == {"signIn": False}
        assert c.get("/", **site).status_code == 403
        _cleanup(server)
        # A website without a password, or with a weak one, stays locked even if its address is allowed.
        for env in ({}, {"PDF_EDITOR_PASSWORD": "short"}, {"PDF_EDITOR_ALLOWED_HOSTS": "demo.onrender.com"}):
            server, c = start(RENDER_EXTERNAL_HOSTNAME="demo.onrender.com", **env)
            for path in ("/", "/login", "/api/library", "/api/tabs", "/static/app.js"):
                assert c.get(path, **site).status_code == 403, (env, path)
            _cleanup(server)

        server, c = start(RENDER_EXTERNAL_HOSTNAME="demo.onrender.com", PDF_EDITOR_PASSWORD=word)
        assert c.get("/", base_url="https://evil.example").status_code == 403
        r = c.get("/", **site)
        assert r.status_code == 302 and r.headers["Location"].endswith("/login")
        assert b"password" in c.get("/login", **site).data
        # Every other address is closed without signing in, whatever its method.
        for rule in server.app.url_map.iter_rules():
            if rule.rule in ("/", "/login"):
                continue
            path = rule.rule
            for a in rule.arguments:
                path = re_sub(a, path)
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                r = c.open(path, method=method, **site)
                assert r.status_code == 401 and r.json["signIn"], (method, path, r.status_code)
        r = c.post("/login", data={"password": word}, **site)
        cookie = r.headers["Set-Cookie"]
        assert r.status_code == 302 and all(x in cookie for x in ("HttpOnly", "Secure", "SameSite=Lax")), cookie
        assert c.get("/", **site).status_code == 200
        pdf = open(f"{DIR}/reportlab.pdf", "rb").read()
        r = c.post("/api/open", data={"file": (io.BytesIO(pdf), "a.pdf")}, **site)
        assert r.status_code == 200, r.json
        r = c.get(f"/api/page/0.png?doc={r.json['id']}", **site)
        assert r.status_code == 200 and r.headers["Cache-Control"] == "private, no-store"
        stranger = server.app.test_client()
        stranger.set_cookie("pdf_editor", "made-up", domain="demo.onrender.com")
        assert stranger.get("/api/tabs", **site).status_code == 401
        # Signing out ends the session on the server too, not just in this browser.
        kept = c.get_cookie("pdf_editor", domain="demo.onrender.com").value
        assert c.post("/logout", **site).status_code == 302
        stranger.set_cookie("pdf_editor", kept, domain="demo.onrender.com")
        assert stranger.get("/api/tabs", **site).status_code == 401
        # Guessing is stopped, and then even the right password has to wait.
        codes = [stranger.post("/login", data={"password": f"guess {n}"}, **site).status_code for n in range(6)]
        assert codes == [401] * 5 + [429], codes
        assert stranger.post("/login", data={"password": word}, **site).status_code == 429
        server.failures[:] = [(t - 301, v) for t, v in server.failures]
        assert stranger.post("/login", data={"password": word}, **site).status_code == 302
        _cleanup(server)
    finally:
        for n in names:
            os.environ.pop(n, None)


def re_sub(name, path):
    import re
    return re.sub(rf"<(?:\w+:)?{name}>", "0", path)


def test_real_file_any_edit(path=None):
    notes = []
    for path in EXTRA:
        d = load(path)
        assert any(p["lines"] > 1 for i in range(3) for p in d.layout(i)["paras"]), "paragraphs not recognised"
        for i in range(min(d.doc.page_count, 3)):
            paras = d.layout(i)["paras"]
            if not paras:
                continue
            p = max(paras, key=lambda x: sum(len(r["text"]) for r in x["runs"]))
            words = p["runs"][0]["text"].split()
            if not words:
                continue
            before = d.render(i, 1)
            d.replace_text(i, p["id"], [dict(p["runs"][0], text=p["runs"][0]["text"] + " EDITZ")] + p["runs"][1:])
            assert "EDITZ" in reread(d)[i].get_text().replace("\n", " ")
            frac = diff_outside(before, d.render(i, 1), fitz.Rect(p["x0"], p["y0"], p["x1"], p["y1"] + 24))
            notes.append(f"{os.path.basename(path)[:22]} p{i + 1}: {frac:.4f} xref={p['runs'][0]['xref']}")
            assert frac < 0.01, notes[-1]
    return "; ".join(notes)


checks = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]
part, parts = map(int, os.environ.get("TEST_PART", "1/1").split("/"))
for fn in checks[part - 1::parts]:
    test(fn)
print()
for status, name, note in results:
    print(f"{status}  {name}  {note}")
skipped = sum(r[0] == "SKIP" for r in results)
print(f"\n{sum(r[0] == 'PASS' for r in results)}/{len(results) - skipped} passed"
      + (f", {skipped} skipped because they need Windows fonts" if skipped else ""))
