"""The font every PDF of LiteRev is written in: a Unicode TrueType face, registered once.

reportlab's built-in Helvetica only knows Latin-1 (WinAnsi): a brief printed "R0 b" for
"R0 β", "‡" for "≥" and "nódn" for "Łódź" in a reference, without a word. DejaVu Sans
carries Greek, the mathematical signs and every Latin script of a reference list. It is
looked for in the system fonts first (Debian and Ubuntu install it with fontconfig), then in
the copy matplotlib ships (a pinned dependency of the API, so present wherever the API
runs). Neither found, the PDFs fall back to Helvetica as before, and the log says so once.

`pdf_font()` and `pdf_bold_font()` name the faces to write `fontName=`; `unicode_styles()`
is reportlab's sample stylesheet with every style moved to them. Nothing here opens a
connection: imported by the three PDF writers (evidence, extraction_report, questions).
"""
from __future__ import annotations

import logging
import os
import threading

logger = logging.getLogger("literev-api")

#: The registered names, as `fontName=` reads them.
UNICODE_FONT = "LiteRevSans"
UNICODE_FONT_BOLD = "LiteRevSans-Bold"
UNICODE_FONT_ITALIC = "LiteRevSans-Oblique"
UNICODE_FONT_BOLD_ITALIC = "LiteRevSans-BoldOblique"
#: The faces of the fallback, reportlab's own.
FALLBACK_FONT = "Helvetica"
FALLBACK_FONT_BOLD = "Helvetica-Bold"

#: The file of each face, by name, in the directories looked in, in this order.
_FILES = {UNICODE_FONT: "DejaVuSans.ttf", UNICODE_FONT_BOLD: "DejaVuSans-Bold.ttf",
          UNICODE_FONT_ITALIC: "DejaVuSans-Oblique.ttf",
          UNICODE_FONT_BOLD_ITALIC: "DejaVuSans-BoldOblique.ttf"}
_SYSTEM_DIRS = ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu",
                "/usr/share/fonts/TTF", "/usr/local/share/fonts")

_lock = threading.Lock()
_registered: bool | None = None


def _font_dirs() -> list[str]:
    dirs = list(_SYSTEM_DIRS)
    try:
        import matplotlib
        dirs.append(os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "fonts", "ttf"))
    except Exception:                                        # noqa: BLE001 - a fallback, never an error
        pass
    return dirs


def _find(filename: str) -> str | None:
    for d in _font_dirs():
        path = os.path.join(d, filename)
        if os.path.isfile(path):
            return path
    return None


def register_unicode_font() -> bool:
    """Register DejaVu Sans under UNICODE_FONT (its bold, oblique and bold oblique too, as a
    family, so that `<b>` and `<i>` in a Paragraph keep to it), once per process. True when
    the Unicode face is in use; False when it was not found and the PDFs keep Helvetica."""
    global _registered
    if _registered is not None:
        return _registered
    with _lock:
        if _registered is not None:
            return _registered
        try:
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            regular = _find(_FILES[UNICODE_FONT])
            if not regular:
                logger.warning("PDF: no DejaVu Sans found, PDFs keep Helvetica (Latin-1 only)")
                _registered = False
                return False
            paths = {name: (_find(f) or regular) for name, f in _FILES.items()}
            for name, path in paths.items():
                pdfmetrics.registerFont(TTFont(name, path))
            pdfmetrics.registerFontFamily(UNICODE_FONT, normal=UNICODE_FONT, bold=UNICODE_FONT_BOLD,
                                          italic=UNICODE_FONT_ITALIC, boldItalic=UNICODE_FONT_BOLD_ITALIC)
            _registered = True
        except Exception as e:                               # noqa: BLE001 - Helvetica still writes
            logger.warning(f"PDF: the Unicode font could not be registered ({e}), PDFs keep Helvetica")
            _registered = False
        return _registered


def pdf_font() -> str:
    """The regular face of every PDF text."""
    return UNICODE_FONT if register_unicode_font() else FALLBACK_FONT


def pdf_bold_font() -> str:
    """The bold face of every PDF text."""
    return UNICODE_FONT_BOLD if register_unicode_font() else FALLBACK_FONT_BOLD


def unicode_styles():
    """reportlab's sample stylesheet, each style moved to the Unicode faces: a bold one (the
    titles and headings) to the bold face, the others to the regular one. A new stylesheet at
    each call, as `getSampleStyleSheet()` gives one."""
    from reportlab.lib.styles import getSampleStyleSheet
    styles = getSampleStyleSheet()
    regular, bold = pdf_font(), pdf_bold_font()
    for name in styles.byName:
        st = styles[name]
        font = str(getattr(st, "fontName", "") or "")
        st.fontName = bold if "Bold" in font else regular
        if hasattr(st, "bulletFontName"):
            st.bulletFontName = bold if "Bold" in str(st.bulletFontName or "") else regular
    return styles
