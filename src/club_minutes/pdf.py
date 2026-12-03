"""The minutes as a PDF, for the web app and the daily job alike. Importing web would start the whole app, so this has
its own small template environment: only the filters and globals minutes_doc.html uses."""
import datetime as dt
import os
import re
import threading
from pathlib import Path

import jinja2
from markupsafe import Markup, escape

from . import (
    atomic,
    branding,
    corrections,
    pictures,
    richtext,
    signatures,
    snapshot,
    theme,
)
from .club import DATA, DATES, show_date

HERE = Path(__file__).parent
URL_RE = re.compile(r"(https?://[^\s<]+[^\s<.,)])")


def linkify(text: str) -> Markup:
    return Markup(URL_RE.sub(r'<a href="\1">\1</a>', str(escape(text))))


PROJECT_URL = "https://github.com/KO4CGQ/minutes"  # the PDFs' credit (_pdf_credit.html)


def _env(club, rp_id: str | None) -> jinja2.Environment:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(HERE / "templates"), autoescape=True)
    env.filters.update(
        linkify=linkify, rich=richtext.rich_filter, plain=richtext.plain, longdate=lambda d: show_date(d, "document"),
        ts=lambda t: dt.datetime.fromtimestamp(t).strftime(DATES["list"]) if t else "never",
        abs_url=lambda u: f"https://{rp_id}{u}" if u.startswith("/") and rp_id else u,
        by_last_name=lambda ids: sorted(ids, key=lambda i: (club.members[i].last, club.members[i].first) if i in club.members else (i, "")))
    env.globals.update(
        club=club, pdf=True, module=club.has, minutes_view=snapshot.View, app_name=lambda: branding.name(club),
        theme_light=lambda: "; ".join(f"{k}: {v}" for k, v in theme.palette(**branding.colours())[0].items()),
        brand=lambda kind="logo", pdf=False: branding.path(kind).as_uri() if pdf else f"/brand/{branding.FILES[kind]}?v={branding.stamp()}",
        logo_class=lambda: f"logo bg-{branding.backing()}", picture_src=pictures.src, project_url=PROJECT_URL, project_qr=richtext.qr_svg(PROJECT_URL))
    return env


# "Page X of Y" in the bottom margin (so it can't change how many pages there are): only on a PDF of more than one page
PAGE_NUMBERS = '@page { @bottom-center { content: "Page " counter(page) " of " counter(pages); font: 9pt sans-serif; color: #666; } }'


def _layout(html: str, numbers: bool = True):
    from weasyprint import CSS, HTML
    doc = HTML(string=html, base_url=str(HERE)).render()
    if numbers and len(doc.pages) > 1:
        doc = HTML(string=html, base_url=str(HERE)).render(stylesheets=[CSS(string=PAGE_NUMBERS)])
    return doc


def _write(html: str, numbers: bool = True) -> bytes:
    return _layout(html, numbers).write_pdf()


def credit_from() -> str:
    """The first day this app put its credit on PDFs (pdf-credit-from, written the first time it's asked): minutes of
    meetings before it never get one, nor the page-break rules and page numbers that came with it (minutes.css,
    body.keep), so minutes from before the update look as they always did."""
    p = DATA / "pdf-credit-from"
    try:
        return p.read_text().strip()
    except FileNotFoundError:
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic.write(p, today := dt.date.today().isoformat())
        return today


def render_pdf(archive, m, rp_id: str | None) -> tuple[str, bytes]:
    """(file name, PDF bytes) for submitted minutes: 15-oct-26-minutes.pdf, or -v2.pdf for a corrected version.
    rp_id: the site's address (club.yaml auth: rp_id), for the app's own links in the minutes."""
    new = str(m.date) >= credit_from()
    html = _env(archive.club, rp_id).get_template("minutes_doc.html").render(m=m, current=archive.by_slug.get(m.slug, m), keep=new,
                                                                                credit=new and not archive.club.info.get("supports_app"))
    return corrections.pdf_name(m), _write(html, str(m.date) >= credit_from())


def application(club, rec: dict, rp_id: str | None = None, preview: bool = False) -> bytes:
    """A membership application as a PDF with its ink (the previews'; a real one is papers.read's, kept)."""
    data, slots = application_base(club, rec, rp_id, preview)
    return stamp(data, slots, rec.get("ink") or [], x=not rec.get("paper"))


INKED = "/ClubMinutesInk"  # in the PDF's own details: the places already written on


def inked(data: bytes) -> set[str]:
    import io

    from pypdf import PdfReader
    return {s for s in str((PdfReader(io.BytesIO(data)).metadata or {}).get(INKED) or "").split(",") if s}


def stamp(data: bytes, slots: dict, inks: list[dict], x: bool = True) -> bytes:
    """The PDF with each ink on top, in its place: {slot, text} for plain words, plus font (a signature, in that style)
    and who (the printed name at the line's end). Nothing already on the page is drawn again. x: the sponsor's line
    starts with an ✗ to write after (a paper application's has none)."""
    import io

    from pypdf import PdfReader, PdfWriter
    pages: dict[int, list[str]] = {}
    for i in inks:
        if not (at := slots.get(i["slot"])):  # a line this paper doesn't have
            continue
        n, x1, y1, x2, y2 = at
        sign, small = "font" in i, i["slot"].endswith("-when")
        # both on the line: smaller when the names are long (a letter is about .42 of its size wide, in points)
        size, print_size, who = signatures.FONTS.get(i.get("font"), signatures.FONTS[signatures.PLAIN])[2], 10 if i["slot"] == "sponsor" else 8, i.get("who") or ""
        k = min(1.0, ((x2 - x1) * .75 - 40) / max(1, (len(i["text"]) * size + len(who) * print_size * 1.2) * .42))
        words = (f'<span class="name sf-{escape(i["font"])}" style="font-size:{size * k:.1f}pt">{escape(i["text"])}</span>'
                 f'<span class="who" style="font-size:{print_size * k:.1f}pt">{escape(who)}</span>'
                 if sign else f"<span>{escape(i['text'])}</span>")
        pages.setdefault(n, []).append(f'<div class="ink {"sign" if sign else "when" if small else "text"}{" x" if x and i["slot"] == "sponsor" else ""}{" status" if i["slot"] == "status" else ""}" '
                                       f'style="left:{x1:.2f}px;top:{y1:.2f}px;width:{x2 - x1:.2f}px;height:{y2 - y1:.2f}px">{words}</div>')
    if not pages:
        return data
    writer = PdfWriter(clone_from=io.BytesIO(data))
    fonts = signatures.pdf_css({i.get("font") for i in inks} | {signatures.PLAIN})
    for n, divs in pages.items():
        box = writer.pages[n].mediabox
        html = (f"<style>@page {{ size: {float(box.width)}pt {float(box.height)}pt; margin: 0 }} body {{ margin: 0; font: 10pt sans-serif; color: #111; }}\n"
                ".ink { position: absolute; box-sizing: border-box; display: flex; align-items: flex-end; padding: 0 4pt 1pt; overflow: visible; white-space: nowrap; }\n"
                ".ink.x { padding-left: 24pt; } .ink .name { color: #1f3a93; } .ink .who { margin-left: auto; padding-left: 8pt; }\n"
                ".ink.when { padding: 0; font-size: 8pt; line-height: 1.35; font-weight: 600; color: #333; }\n"
                ".ink.status { justify-content: flex-end; padding: 0; font-weight: 700; color: #a11; }\n"
                f"{fonts}</style>{''.join(divs)}")
        writer.pages[n].merge_page(PdfReader(io.BytesIO(_layout(html, False).write_pdf())).pages[0])
    writer.add_metadata({INKED: ",".join(sorted(inked(data) | {i["slot"] for i in inks}))})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def application_blank(club, rp_id: str | None = None) -> bytes:
    """The membership application to print and fill in by hand."""
    from . import applications
    b = applications.blank(club)
    doc = b["doc"]
    return _layout(_env(club, rp_id).get_template("application_doc.html").render(
        blank=b, a={"statement": b["statement"], "sponsor": {}}, doc=doc, logo=_kept_logo(None), second=_kept_second(None), requirements=richtext.render(doc["requirements"], True),
        rows=_rows(b["questions"]), sig_css="", statement=richtext.render(b["statement"], True), confirms=richtext.render(doc["confirms"], True),
        credit=doc["credit"], sheet=doc["sheet"], preview=False)).write_pdf()


def application_base(club, rec: dict, rp_id: str | None = None, preview: bool = False) -> tuple[bytes, dict]:
    """The application's paper as it's signed: the club's name and logo, the answers and the applicant's signature, with
    empty places for what comes later; and where each is ({slot: [page, x1, y1, x2, y2]}, in CSS pixels).
    preview: Site → Membership's, watermarked."""
    from . import applications
    # the club as it was when it was signed (doc); one from before doc was kept follows today's settings
    doc = rec.get("doc") or applications._doc(club, (rec.get("signed") or {}).get("at") or 0, keep=False)

    def when(t):
        return dt.datetime.fromtimestamp(t).strftime(doc["dates"] + ", %-I:%M %p") if t else ""
    html = _env(club, rp_id).get_template("application_doc.html").render(
        a=rec, doc=doc, logo=_kept_logo(doc["logo"]), second=_kept_second(doc["second"]), requirements=richtext.render(doc["requirements"], True),
        rows=_rows(rec.get("answers") or []), sig_css=Markup(signatures.pdf_css({(rec.get("signed") or {}).get("font"), signatures.PLAIN})), statement=richtext.render(rec.get("statement") or "", True),
        recorder=rec.get("paper_by_name") or club.name(rec.get("paper_by")),
        received=dt.date.fromisoformat(rec["received"]).strftime(doc["dates"]) if rec.get("received") else "",
        when=when, confirms=richtext.render(doc["confirms"], True), credit=doc["credit"],
        sheet=doc.get("sheet") or applications.sheet_colour(), preview=preview)  # sheet: one signed before the colour was kept: today's
    laid = _layout(html)
    slots = {name[4:]: [n, *rect] for n, page in enumerate(laid.pages) for name, rect in page.anchors.items() if name.startswith("ink-")}
    return laid.write_pdf(), slots


def _kept_logo(kid: str | None) -> str:
    """The logo kept with an application (branding.keep_logo: "" the plain one), or today's (None, or its file is gone)."""
    if kid == "":
        return (branding.HERE / "static" / branding.FILES["logo"]).as_uri()
    if kid and (p := branding.kept_logo(kid)).exists():
        return p.as_uri()
    return branding.path("logo").as_uri()


def _kept_second(kid: str | None) -> str | None:
    """The second picture kept with an application ("": it had none), or today's (None, or its file is gone), if any."""
    if kid == "":
        return None
    if kid and (p := branding.kept_logo(kid)).exists():
        return p.as_uri()
    return p.as_uri() if (p := branding.path("second")).exists() else None


def _rows(answers: list[dict]) -> list[list[list[dict]]]:
    """The answers as the PDF's lines, each its columns of answers: two half-width ones in a row share a line (up to three
    stack beside a grid, which is tall; as the form does), any other has its own."""
    rows = []
    for q in answers:
        last = rows[-1] if q.get("half") and rows and rows[-1][0][0].get("half") else None
        if last and len(last) == 1:
            last.append([q])
        elif last and last[0][0]["type"] == "grid" and len(last[1]) < 3:
            last[1].append(q)
        else:
            rows.append([[q]])
    return rows


def kept(archive, m, rp_id: str | None) -> tuple[str, bytes]:
    """render_pdf, kept: the first time a published version's PDF is made it is saved beside its minutes
    (minutes.v2.pdf for version 2), and that file is what's served from then on, so the PDF stays as it was that night.
    Each writer uses its own temporary file, so two processes making it at once is fine: one rename wins. Never
    served by path: callers have already checked who may see this version. Minutes without a snapshot aren't kept."""
    p = archive.root / m.slug / f"minutes.v{m.version}.pdf"
    if m.status != "draft" and m.shown:
        try:
            return corrections.pdf_name(m), p.read_bytes()
        except FileNotFoundError:
            pass
    name, data = render_pdf(archive, m, rp_id)
    if m.status != "draft" and m.shown:
        tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(p)
    return name, data
