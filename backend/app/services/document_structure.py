"""Structure-preserving Markdown for Word and PDF documents attached in chat.

The plain extraction in document_extractor (used by knowledge-base ingestion and Knowledge Intelligence) keeps text
only: Word headings all become "###", list numbers and bullets are lost and tables move to the end; PDF pages become
raw lines. A document rebuilt from that text (an edited RFP) collapses into plain paragraphs. This module reads the
same files into Markdown that keeps headings and their levels, numbered and bulleted lists, tables in their place and
bold/italic text, in reading order, so document_generator can rebuild the document with its structure.
"""
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

# Private-use glyphs and replacement characters left by symbol fonts (PDF bullets are often one of these).
_PRIVATE_USE = re.compile(r"[\ue000-\uf8ff\ufffd]")
_SPACES = re.compile(r"[ \t\u00a0]+")
# A line that Markdown would read as a heading, list item, quote, rule or table delimiter.
_BLOCK_START = re.compile(r"^(#{1,6}(?=\s|$)|[-+*](?=\s|$)|>|={3,}\s*$|-{3,}\s*$|_{3,}\s*$|\*{3,}\s*$)")
_ORDERED_START = re.compile(r"^(\d{1,9})([.)])(?=\s|$)")


# ---- shared Markdown helpers --------------------------------------------------------------------------------------

def _clean(text: str) -> str:
    return _SPACES.sub(" ", _PRIVATE_USE.sub(" ", text or ""))


def _escape_inline(text: str) -> str:
    """Escape the characters that would turn ordinary text into emphasis or code."""
    return text.replace("\\", "\\\\").replace("*", "\\*").replace("`", "\\`")


def _escape_line_start(line: str) -> str:
    """Keep a line that merely starts like Markdown syntax ("1. ", "- ", "# ") as ordinary text."""
    ordered = _ORDERED_START.match(line)
    if ordered:
        return f"{ordered.group(1)}\\{ordered.group(2)}{line[ordered.end():]}"
    if _BLOCK_START.match(line):
        return "\\" + line
    return line


def _emphasis(pieces: List[Tuple[str, bool, bool, Optional[str]]]) -> str:
    """(text, bold, italic, link) pieces as Markdown; adjacent pieces with the same formatting are merged."""
    merged: List[List[Any]] = []
    for text, bold, italic, href in pieces:
        if not text:
            continue
        if merged and merged[-1][1:] == [bold, italic, href]:
            merged[-1][0] += text
        else:
            merged.append([text, bold, italic, href])
    out = []
    for text, bold, italic, href in merged:
        core = text.strip()
        if not core:
            out.append(text)
            continue
        lead, trail = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
        value = _escape_inline(core)
        if bold and italic:
            value = f"***{value}***"
        elif bold:
            value = f"**{value}**"
        elif italic:
            value = f"*{value}*"
        if href and re.match(r"^https?://[^\s<>()]+$", href):
            value = f"[{value}]({href})"
        out.append(lead + value + trail)
    return "".join(out)


def _escape_lines(text: str) -> str:
    """_escape_line_start for every line of a block whose lines are joined by hard breaks."""
    return "\\\n".join(_escape_line_start(line) for line in text.split("\\\n"))


def _hard_breaks(text: str) -> str:
    """Line breaks inside one paragraph stay line breaks (CommonMark hard break) instead of joining the lines."""
    lines = [line.strip() for line in text.split("\n")]
    return "\\\n".join(line for line in lines if line)


def table_markdown(rows: List[List[str]]) -> str:
    """A Markdown table; the first row is the header. Cell line breaks become <br>, pipes are escaped."""
    rows = [row for index, row in enumerate(rows) if index == 0 or any(cell.strip() for cell in row)]
    if not rows:
        return ""
    width = max(len(row) for row in rows)

    def cell(value: str) -> str:
        parts = [part.strip() for part in (value or "").replace("\r", "").split("\n")]
        return "<br>".join(part for part in parts if part).replace("|", "\\|")

    lines = []
    for index, row in enumerate(rows):
        values = [cell(value) for value in row] + [""] * (width - len(row))
        lines.append("| " + " | ".join(values) + " |")
        if index == 0:
            lines.append("|" + "|".join([" --- "] * width) + "|")
    return "\n".join(lines)


def _join_blocks(blocks: List[Tuple[str, str]]) -> str:
    """Blocks are (kind, markdown). Consecutive list items stay one list; everything else is separated by a blank
    line so Markdown keeps each block apart."""
    out: List[str] = []
    previous = ""
    for kind, text in blocks:
        if not text:
            continue
        if out:
            out.append("\n" if kind == previous == "item" else "\n\n")
        out.append(text)
        previous = kind
    return "".join(out).strip()


# ---- Word ---------------------------------------------------------------------------------------------------------

_ROMAN = [(1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
          (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]


def _format_number(value: int, fmt: str) -> str:
    if fmt in ("lowerLetter", "upperLetter"):
        letters = ""
        n = max(1, value)
        while n:
            n, rest = divmod(n - 1, 26)
            letters = chr(97 + rest) + letters
        return letters.upper() if fmt == "upperLetter" else letters
    if fmt in ("lowerRoman", "upperRoman"):
        n, roman = max(1, value), ""
        for amount, symbol in _ROMAN:
            while n >= amount:
                roman, n = roman + symbol, n - amount
        return roman.upper() if fmt == "upperRoman" else roman
    if fmt == "decimalZero":
        return f"{value:02d}"
    return str(value)


class _WordNumbering:
    """Word list numbering: which paragraphs are list items, bullet or numbered, and the number Word shows."""

    def __init__(self, document, styles: "_WordStyles"):
        from docx.oxml.ns import qn
        self._qn = qn
        self.styles = styles
        try:
            self._root = document.part.numbering_part.element
        except Exception:  # a document without lists has no numbering part
            self._root = None
        self._counters: Dict[str, Dict[int, int]] = {}
        self._levels: Dict[Tuple[str, int], Dict[str, Any]] = {}

    def _val(self, element, tag: str) -> Optional[str]:
        child = element.find(self._qn(tag)) if element is not None else None
        return child.get(self._qn("w:val")) if child is not None else None

    def _child(self, element, tag: str, attribute: str, value: Optional[str]):
        """The child `tag` of `element` whose `attribute` equals `value` (namespace-safe, no XPath)."""
        if element is None or value is None:
            return None
        for child in element.iterchildren(self._qn(tag)):
            if child.get(self._qn(attribute)) == value:
                return child
        return None

    def _level(self, num_id: str, ilvl: int) -> Dict[str, Any]:
        key = (num_id, ilvl)
        if key in self._levels:
            return self._levels[key]
        info = {"fmt": "decimal", "text": f"%{ilvl + 1}.", "start": 1}
        if self._root is not None:
            num = self._child(self._root, "w:num", "w:numId", num_id)
            if num is not None:
                abstract = self._child(self._root, "w:abstractNum", "w:abstractNumId",
                                       self._val(num, "w:abstractNumId"))
                level = self._child(abstract, "w:lvl", "w:ilvl", str(ilvl))
                if level is not None:
                    info["fmt"] = self._val(level, "w:numFmt") or "decimal"
                    info["text"] = self._val(level, "w:lvlText") or ""
                    info["start"] = int(self._val(level, "w:start") or 1)
                override = self._child(num, "w:lvlOverride", "w:ilvl", str(ilvl))
                start = self._val(override, "w:startOverride")
                if start and start.lstrip("-").isdigit():
                    info["start"] = int(start)
        self._levels[key] = info
        return info

    def _num_pr(self, paragraph):
        p_pr = paragraph._p.pPr
        num_pr = p_pr.numPr if p_pr is not None else None
        for style in (self.styles.chain(paragraph) if num_pr is None else ()):
            style_ppr = style.element.pPr
            num_pr = style_ppr.numPr if style_ppr is not None else None
            if num_pr is not None:
                break
        return num_pr

    def item(self, paragraph) -> Optional[Dict[str, Any]]:
        """None for an ordinary paragraph; otherwise its list level, kind (bullet/ordered/label) and number."""
        num_pr = self._num_pr(paragraph)
        if num_pr is None or num_pr.numId is None:
            return None
        num_id = str(num_pr.numId.val)
        if num_id == "0":  # numbering explicitly removed
            return None
        ilvl = int(num_pr.ilvl.val) if num_pr.ilvl is not None else 0
        info = self._level(num_id, ilvl)
        if info["fmt"] == "none":
            return None
        counters = self._counters.setdefault(num_id, {})
        for deeper in [level for level in counters if level > ilvl]:
            del counters[deeper]
        counters[ilvl] = counters[ilvl] + 1 if ilvl in counters else info["start"]
        if info["fmt"] == "bullet":
            return {"level": ilvl, "kind": "bullet", "num_id": num_id}

        def number(level: int) -> str:
            level_info = self._level(num_id, level)
            return _format_number(counters.get(level, level_info["start"]), level_info["fmt"])

        label = re.sub(r"%(\d)", lambda match: number(int(match.group(1)) - 1), info["text"]).strip()
        # Markdown can number "1." or "1)" lists itself; "1.1", "a)" or "(i)" stay as written in the text.
        simple = info["fmt"] in ("decimal", "decimalZero") and re.fullmatch(rf"%{ilvl + 1}[.)]", info["text"].strip())
        return {"level": ilvl, "kind": "ordered" if simple else "label", "label": label,
                "number": counters[ilvl], "delimiter": info["text"].strip()[-1:] if simple else ".",
                "num_id": num_id}


class _WordStyles:
    """Style lookups by style id, done once per style: python-docx resolves paragraph.style and run.style by
    scanning every style definition on each access, which is slow for long documents."""

    def __init__(self):
        self._paragraph: Dict[Optional[str], Any] = {}
        self._heading: Dict[Optional[str], Tuple[int, Optional[int], bool]] = {}
        self._character: Dict[Optional[str], Tuple[bool, bool]] = {}

    def paragraph(self, paragraph):
        key = paragraph._p.style
        if key not in self._paragraph:
            self._paragraph[key] = paragraph.style
        return self._paragraph[key]

    def chain(self, paragraph):
        style = self.paragraph(paragraph)
        while style is not None:
            yield style
            style = style.base_style

    def heading(self, paragraph) -> Tuple[int, Optional[int], bool]:
        """(Heading N level, outline level from the style, whether it is a Title style) for the paragraph."""
        key = paragraph._p.style
        if key not in self._heading:
            from docx.oxml.ns import qn
            level, outline, title = 0, None, False
            for style in self.chain(paragraph):
                name = (style.name or "").lower()
                match = re.fullmatch(r"heading (\d)", name)
                if name == "title" or match:
                    title = name == "title"
                    level = 1 if title else int(match.group(1))
                    break
            for style in self.chain(paragraph):
                element = style.element.pPr.find(qn("w:outlineLvl")) if style.element.pPr is not None else None
                if element is not None and (element.get(qn("w:val")) or "").isdigit():
                    outline = int(element.get(qn("w:val")))
                    break
            self._heading[key] = (level, outline, title)
        return self._heading[key]

    def run_flags(self, run) -> Tuple[bool, bool]:
        key = run._r.style
        if key not in self._character:
            font = run.style.font if key is not None and run.style is not None else None
            self._character[key] = (bool(font and font.bold), bool(font and font.italic))
        style_bold, style_italic = self._character[key]
        return (bool(run.bold) if run.bold is not None else style_bold,
                bool(run.italic) if run.italic is not None else style_italic)


def _heading_level(paragraph, styles: _WordStyles, offset: int) -> int:
    """0 for body text; 1-6 for Title, "Heading N" and any style or paragraph with an outline level."""
    from docx.oxml.ns import qn
    level, outline, title = styles.heading(paragraph)
    if level:
        return 1 if title else min(6, level + offset)
    own = paragraph._p.pPr.find(qn("w:outlineLvl")) if paragraph._p.pPr is not None else None
    if own is not None and (own.get(qn("w:val")) or "").isdigit():
        outline = int(own.get(qn("w:val")))
    return min(6, outline + 1 + offset) if outline is not None and outline < 9 else 0


# Inline containers whose runs are paragraph text: content controls, tracked insertions, smart tags, simple fields
# and custom XML. python-docx's iter_inner_content yields only direct runs and hyperlinks.
_INLINE_CONTAINERS = ("w:sdt", "w:sdtContent", "w:ins", "w:smartTag", "w:fldSimple", "w:customXml")


def _inner_content(paragraph):
    """Runs and hyperlinks of a paragraph in reading order, including those inside inline containers."""
    from docx.oxml.ns import qn
    from docx.text.hyperlink import Hyperlink
    from docx.text.run import Run
    containers = {qn(tag) for tag in _INLINE_CONTAINERS}

    def walk(element):
        for child in element.iterchildren():
            if child.tag == qn("w:r"):
                yield Run(child, paragraph)
            elif child.tag == qn("w:hyperlink"):
                yield Hyperlink(child, paragraph)
            elif child.tag in containers:
                yield from walk(child)
    yield from walk(paragraph._p)


def _word_inline(paragraph, styles: _WordStyles, emphasis: bool = True) -> str:
    from docx.text.hyperlink import Hyperlink
    pieces: List[Tuple[str, bool, bool, Optional[str]]] = []
    for item in _inner_content(paragraph):
        if isinstance(item, Hyperlink):
            runs = item.runs
            bold, italic = styles.run_flags(runs[0]) if runs else (False, False)
            href = item.address or None
            text = item.text
        else:
            bold, italic = styles.run_flags(item)
            href, text = None, item.text
        text = _clean(text.replace("\t", " "))
        pieces.append((text, bold and emphasis, italic and emphasis, href))
    if pieces and all(bold for text, bold, _i, _h in pieces if text.strip()) and len(pieces) > 1:
        # A paragraph that is bold throughout is one bold block, not many bold fragments.
        pieces = [(text, True, italic, href) for text, _b, italic, href in pieces]
    return _hard_breaks(_emphasis(pieces))


def _word_cell(cell, numbering: "_WordNumbering", emphasis: bool = True) -> str:
    lines = []
    for paragraph in cell.paragraphs:
        text = _word_inline(paragraph, numbering.styles, emphasis).replace("\\\n", "\n")
        if not text:
            continue
        listed = numbering.item(paragraph)
        if listed is not None:
            marker = {"bullet": "•", "label": listed.get("label", "")}.get(
                listed["kind"], f"{listed.get('number')}{listed.get('delimiter')}")
            text = f"{marker} {text}"
        lines.append(text)
    for nested in cell.tables:
        for row in nested.rows:
            values = [value for value in (_word_cell(c, numbering).replace("\n", " ") for c in row.cells) if value]
            if values:
                lines.append(" ; ".join(values))
    return "\n".join(lines)


def _word_table(table, numbering: "_WordNumbering") -> str:
    rows: List[List[str]] = []
    seen: List[Any] = []  # the cell elements themselves: holding them keeps lxml's proxies (and identity) stable
    for index, row in enumerate(table.rows):
        values = []
        for cell in row.cells:
            # A merged cell appears once, at its first position; the spanned positions stay empty. The header row
            # is bold when rendered anyway, so its own bold is not repeated as Markdown.
            merged = any(cell._tc is element for element in seen)
            values.append("" if merged else _word_cell(cell, numbering, emphasis=index > 0))
            if not merged:
                seen.append(cell._tc)
        rows.append(values)
    return table_markdown(rows)


_TYPED_BULLET = re.compile(r"^[•▪◦–-]\s+(?=\S)")
_TYPED_NUMBER = re.compile(r"^(\d{1,3})\.\s+(?=\S)")


def _typed_list_item(paragraph, text: str, levels: List[int]) -> Optional[Dict[str, Any]]:
    """A list item written as text: a typed "•" or "1." marker with a hanging indent. This is how
    document_generator.render_docx writes list items, and how people type lists without Word numbering. `levels`
    holds the left indents of the open levels (updated here); the deeper indent is the deeper level."""
    form = paragraph.paragraph_format
    if form.first_line_indent is None or form.first_line_indent >= 0 or not form.left_indent:
        return None
    bullet, number = _TYPED_BULLET.match(text), _TYPED_NUMBER.match(text)
    if not bullet and not number:
        return None
    indent = int(form.left_indent)
    while levels and indent < levels[-1] - 45720:  # 0.05 inch tolerance
        levels.pop()
    if not levels or indent > levels[-1] + 45720:
        levels.append(indent)
    item = {"level": len(levels) - 1, "num_id": "typed", "text": text[(bullet or number).end():]}
    if bullet:
        return {**item, "kind": "bullet"}
    return {**item, "kind": "ordered", "number": int(number.group(1)), "delimiter": "."}


# ---- completeness: no text of the original is left out ------------------------------------------------------------

RECOVERED_HEADING = "Additional content from the original document"
_LINK_TARGET = re.compile(r"\]\([^)\s]*\)")


def _words(text: str) -> str:
    """Text reduced to its words, for checking that a passage of the original occurs in the Markdown."""
    return " ".join(re.findall(r"[^\W_]+", _LINK_TARGET.sub("]", text or "").casefold()))


def _covered(words: str, covered: str) -> bool:
    return len(words) < 2 or words in covered


def _w_text(paragraph_element) -> str:
    """The text of one w:p element, without the text of paragraphs nested in it (text boxes)."""
    from docx.oxml.ns import qn
    pieces = []
    for node in paragraph_element.iter(qn("w:t"), qn("w:tab")):
        if next(node.iterancestors(qn("w:p")), None) is not paragraph_element:
            continue
        pieces.append(" " if node.tag == qn("w:tab") else (node.text or ""))
    return _clean("".join(pieces)).strip()


def _docx_body_items(document):
    """Body paragraphs and tables in reading order, including those inside block-level content controls (which
    python-docx's own iteration skips)."""
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    def walk(element):
        for child in element.iterchildren():
            if child.tag == qn("w:p"):
                yield Paragraph(child, document._body)
            elif child.tag == qn("w:tbl"):
                yield Table(child, document._body)
            elif child.tag == qn("w:sdt"):
                content = child.find(qn("w:sdtContent"))
                if content is not None:
                    yield from walk(content)
    yield from walk(document.element.body)


def _text_box_paragraphs(paragraph) -> List[str]:
    from docx.oxml.ns import qn
    texts: List[str] = []
    for box in paragraph._p.iter(qn("w:txbxContent")):
        for element in box.iter(qn("w:p")):
            text = _w_text(element)
            if text and text not in texts:  # a text box is stored twice (drawing and its fallback)
                texts.append(text)
    return texts


def _docx_missing(document, markdown: str, skip: Tuple[str, ...]) -> List[str]:
    """Paragraphs of the Word body (also in tables, content controls and text boxes) whose words do not occur in the
    Markdown, in document order."""
    from docx.oxml.ns import qn
    covered = _words(markdown)
    missing: List[str] = []
    for element in document.element.body.iter(qn("w:p")):
        text = _w_text(element)
        if not text or text in skip or text in missing or _covered(_words(text), covered):
            continue
        missing.append(text)
    return missing


def docx_markdown(document) -> str:
    """The body of a python-docx Document as Markdown, in reading order. Text that the structure could not place
    (inline content controls, fields) is kept at the end, so no text of the document is left out."""
    from docx.table import Table
    from backend.app.core.product_identity import PRODUCT
    styles = _WordStyles()
    numbering = _WordNumbering(document, styles)
    has_title = any(styles.heading(p)[2] for p in document.paragraphs)
    offset = 1 if has_title else 0
    blocks: List[Tuple[str, str]] = []
    indents: List[int] = []  # marker widths of the open list levels
    last_list: Optional[str] = None
    delimiter_flip = False
    typed_levels: List[int] = []
    first = True
    skipped: Tuple[str, ...] = ()

    for item in _docx_body_items(document):
        if not isinstance(item, Table):
            for boxed in _text_box_paragraphs(item):
                blocks.append(("paragraph", _escape_lines(_escape_inline(boxed))))
        if first and not isinstance(item, Table) and item.text.strip():
            first = False
            # The cover line document_generator.render_docx adds to every RFP; the export adds it again.
            if (styles.paragraph(item).name or "") == "Subtitle" and item.text.strip() == PRODUCT["name"]:
                skipped = (item.text.strip(),)
                continue
        if isinstance(item, Table):
            blocks.append(("table", _word_table(item, numbering)))
            indents, last_list, delimiter_flip = [], None, False
            continue
        level = _heading_level(item, styles, offset)
        listed = numbering.item(item)
        if level:
            text = _word_inline(item, styles, emphasis=False).replace("\\\n", " ")
            if text:
                if listed and listed["kind"] in ("ordered", "label"):
                    label = listed["label"] if listed["kind"] == "label" else f"{listed['number']}{listed['delimiter']}"
                    text = f"{label} {text}"
                blocks.append(("heading", "#" * level + " " + text))
            indents, last_list, delimiter_flip = [], None, False
            continue
        text = _word_inline(item, styles)
        if not text:
            continue
        if listed is None:
            listed = _typed_list_item(item, text, typed_levels)
            if listed is not None:
                text = listed["text"]
        if listed is None:
            typed_levels = []
            blocks.append(("paragraph", _escape_lines(text)))
            indents, last_list, delimiter_flip = [], None, False
            continue
        if listed["kind"] == "label":
            blocks.append(("paragraph", _escape_lines(f"{listed['label']} {text}")))
            indents, last_list, delimiter_flip = [], None, False
            continue
        depth = min(listed["level"], len(indents))
        if depth == 0 and last_list is not None and last_list != listed["num_id"] and listed["kind"] == "ordered":
            # Another Word list right after this one: a different delimiter keeps Markdown from merging them.
            delimiter_flip = not delimiter_flip
        if listed["kind"] == "bullet":
            marker = "- "
        else:
            delimiter = listed["delimiter"]
            if delimiter_flip and depth == 0:
                delimiter = ")" if delimiter == "." else "."
            marker = f"{listed['number']}{delimiter} "
        indent = " " * sum(indents[:depth])
        indents = indents[:depth] + [len(marker)]
        body = _escape_lines(text).replace("\\\n", "\\\n" + " " * (len(indent) + len(marker)))
        blocks.append(("item", indent + marker + body))
        if depth == 0:
            last_list = listed["num_id"]
    markdown = _join_blocks(blocks)
    missing = _docx_missing(document, markdown, skipped)
    if missing:
        blocks.append(("heading", f"## {RECOVERED_HEADING}"))
        blocks.extend(("paragraph", _escape_line_start(_escape_inline(text))) for text in missing)
        markdown = _join_blocks(blocks)
    return markdown


# ---- PDF ----------------------------------------------------------------------------------------------------------

_BULLET_GLYPHS = "•●▪■◦○◆◇‣⁃∙·➢➤►▶✓✔-–—*"
_BULLET_LINE = re.compile(rf"^\s*[{re.escape(_BULLET_GLYPHS)}]\s+(?=\S)")
_ORDERED_LINE = re.compile(r"^\s*(\d{1,3})([.)])\s+(?=\S)")
_PAGE_NUMBER = re.compile(r"^(page\s*)?\d{1,4}(\s*(of|/)\s*\d{1,4})?$", re.IGNORECASE)
_BOLD, _ITALIC = 16, 2


def _pdf_lines(page_dict: Dict[str, Any]) -> List[Dict[str, Any]]:
    lines = []
    for block_index, block in enumerate(page_dict.get("blocks", [])):
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            spans = [span for span in line.get("spans", []) if span.get("text")]
            raw = "".join(span["text"] for span in spans)
            if not raw.strip():
                continue
            visible = [span for span in spans if span["text"].strip()]
            first = raw.lstrip()[:1]
            lines.append({
                "block": block_index,
                "bbox": line["bbox"],
                "spans": spans,
                "raw": raw,
                "size": max(span.get("size", 0) for span in visible),
                "bold": all(span.get("flags", 0) & _BOLD for span in visible),
                # A symbol-font bullet is a private-use glyph; remember it before cleaning removes it.
                "glyph_bullet": bool(first) and bool(_PRIVATE_USE.match(first)),
            })
    return lines


_PAGE_NUMBERING = re.compile(r"\bpage\b|\d+\s*(?:/|of)\s*\d+", re.IGNORECASE)


def _furniture_key(line: Dict[str, Any]) -> Tuple[str, int]:
    """Running headers and footers repeat the same text at the same height on every page. Numbers are ignored only
    in page numbering ("Page 3 of 9"); otherwise "REQ-7" and "REQ-26" in the same place are different content."""
    text = _clean(line["raw"]).strip().lower()
    if _PAGE_NUMBERING.search(text):
        text = re.sub(r"\d+", "#", text)
    return text, round(line["bbox"][1] / 4)


def _in_band(line: Dict[str, Any], height: float) -> bool:
    return line["bbox"][1] < height * 0.08 or line["bbox"][3] > height * 0.92


def _furniture(pages: List[List[Dict[str, Any]]], heights: List[float]) -> set:
    """Running headers, footers and page numbers: lines in the top or bottom band that repeat, at the same
    position, on most pages."""
    counts: Counter = Counter()
    for lines, height in zip(pages, heights):
        counts.update({_furniture_key(line) for line in lines if _in_band(line, height)})
    threshold = max(3, len(pages) // 2)
    return {key for key, count in counts.items() if count >= threshold}


def _span_pieces(spans: List[Dict[str, Any]], all_bold: bool) -> List[Tuple[str, bool, bool, Optional[str]]]:
    pieces: List[Tuple[str, bool, bool, Optional[str]]] = []
    for span in spans:
        text = _clean(span["text"])
        bold = bool(span.get("flags", 0) & _BOLD) and not all_bold
        italic = bool(span.get("flags", 0) & _ITALIC)
        for linked, uri in span.get("links", []):  # split out the words a link annotation covers
            before, found, after = text.partition(linked)
            if found:
                if before:
                    pieces.append((before, bold, italic, None))
                pieces.append((found, bold, italic, uri))
                text = after
        if text:
            pieces.append((text, bold, italic, None))
    return pieces


def _attach_links(lines: List[Dict[str, Any]], page) -> None:
    """Note, on each span, the text and web address of link annotations over it (PDFs exported from Word keep
    them), so the link is kept on exactly the linked words."""
    import pymupdf as fitz
    links = []
    for link in page.get_links():
        uri = str(link.get("uri", ""))
        if uri.startswith(("http://", "https://")):
            linked = _clean(page.get_textbox(link["from"])).strip()
            if linked:
                links.append((fitz.Rect(link["from"]), linked, uri))
    for line in lines if links else []:
        for span in line["spans"]:
            area = fitz.Rect(span["bbox"])
            span["links"] = [(linked, uri) for rect, linked, uri in links
                             if rect.intersects(area) and linked in _clean(span["text"])]


def _join_line(previous: str, following: str) -> str:
    """Join a wrapped line to the text before it: a line that wrapped after a hyphen, dash or slash attached to a
    word ("end-to-", "(0–", "and/") continues without a space."""
    if not previous:
        return following
    if previous[-1:] in "-–—/" and previous[-2:-1] not in ("", " "):
        return previous + following
    return previous + " " + following


def _without_marker(pieces: List[Tuple[str, bool, bool, Optional[str]]], marker: "re.Match") -> \
        List[Tuple[str, bool, bool, Optional[str]]]:
    """The line's formatted pieces with the list marker (matched on the cleaned line text) removed."""
    joined = "".join(text for text, *_rest in pieces)
    remove = len(joined) - len(joined.lstrip()) + marker.end() - (len(marker.string) - len(marker.string.lstrip()))
    out = []
    for text, bold, italic, href in pieces:
        cut = min(remove, len(text))
        remove -= cut
        if text[cut:]:
            out.append((text[cut:], bold, italic, href))
    return out


def _pdf_cell(lines: List[Dict[str, Any]], bbox) -> str:
    """A table cell's text, from the page's lines inside the cell (PyMuPDF's own table text can reorder characters
    around hyphens). Wrapped lines are joined; a line that starts a bullet or number stays on its own line."""
    if bbox is None:
        return ""
    inside = [_clean(line["raw"]).strip() for line in lines
              if bbox[0] <= (line["bbox"][0] + line["bbox"][2]) / 2 <= bbox[2]
              and bbox[1] <= (line["bbox"][1] + line["bbox"][3]) / 2 <= bbox[3]]
    text = ""
    for line in (line for line in inside if line):
        if not text:
            text = line
        elif _BULLET_LINE.match(line) or _ORDERED_LINE.match(line):
            text += "\n" + line
        else:
            text = _join_line(text, line)
    return text


def _pdf_table(lines: List[Dict[str, Any]], table) -> List[List[str]]:
    return [[_pdf_cell(lines, cell) for cell in row.cells] for row in table.rows]


def _pdf_columns(table) -> List[Tuple[float, float]]:
    """The x-range of each column, from the table's widest row (merged cells are None)."""
    best: List[Tuple[float, float]] = []
    for row in table.rows:
        cells = [(cell[0], cell[2]) for cell in row.cells if cell is not None]
        if len(cells) > len(best):
            best = cells
    return best


def _continued_rows(lines: List[Dict[str, Any]], columns: List[Tuple[float, float]], body: float) -> \
        Tuple[List[List[str]], List[int]]:
    """Rows at the top of a page that continue the previous page's table without a border of their own: each line
    must sit inside one of the table's columns. Returns the rows and the indexes of the lines used."""
    rows: List[Tuple[float, float, List[str]]] = []  # (top, bottom, cells)
    used: List[int] = []
    for index, line in enumerate(lines):
        centre = (line["bbox"][0] + line["bbox"][2]) / 2
        column = next((n for n, (x0, x1) in enumerate(columns) if x0 <= centre <= x1 and line["bbox"][2] <= x1 + 2), None)
        if column is None or line["size"] > body * 1.15:
            break
        top, bottom = line["bbox"][1], line["bbox"][3]
        if rows and top < rows[-1][1] - 1:  # same row (vertically overlapping)
            row = rows[-1]
            rows[-1] = (row[0], max(row[1], bottom), row[2])
        else:
            rows.append((top, bottom, [""] * len(columns)))
        cells = rows[-1][2]
        cells[column] = _join_line(cells[column], _clean(line["raw"]).strip())
        used.append(index)
    return [row[2] for row in rows], used


def _text_block(lines: List[str]) -> str:
    return "\\\n".join(_escape_line_start(_escape_inline(line)) for line in lines)


def pdf_markdown(document, ocr=None) -> str:
    """A PyMuPDF document as Markdown: headings by font size (or bold standalone lines), bullet and numbered lists,
    tables in place, paragraphs from wrapped lines. Running headers, footers and page numbers are left out.

    Every page is read: a line the layout reading did not place is kept after its page's content, and a page that is
    only an image is read with `ocr(page)` (lines of text) when given, otherwise noted, never skipped silently."""
    pages = [document[index] for index in range(len(document))]
    page_lines = [_pdf_lines(page.get_text("dict")) for page in pages]
    for page, lines in zip(pages, page_lines):
        _attach_links(lines, page)
    furniture = _furniture(page_lines, [page.rect.height for page in pages])

    sizes: Counter = Counter()
    for lines in page_lines:
        for line in lines:
            sizes[round(line["size"] * 2) / 2] += len(line["raw"])
    body = sizes.most_common(1)[0][0] if sizes else 10.0
    heading_sizes = sorted({size for size in sizes if size >= body * 1.15}, reverse=True)[:3]
    bold_heading_level = min(len(heading_sizes) + 1, 4)

    blocks: List[Tuple[str, str]] = []
    last_table: Dict[str, Any] = {}  # rows of the last table, and where it is in `blocks`

    def add_table(rows: List[List[str]], first_on_page: bool, columns: List[Tuple[float, float]]):
        width = max((len(row) for row in rows), default=0)
        previous = last_table.get("rows")
        if first_on_page and previous and last_table.get("index") == len(blocks) - 1 \
                and max(len(row) for row in previous) == width:
            # The table continues from the previous page; a repeated header row is dropped.
            rows = rows[1:] if rows and rows[0] == previous[0] else rows
            previous.extend(rows)
            blocks[-1] = ("table", table_markdown(previous))
            return
        last_table.update(rows=[list(row) for row in rows], index=len(blocks), columns=columns)
        blocks.append(("table", table_markdown(rows)))

    for page_number, (page, lines) in enumerate(zip(pages, page_lines), 1):
        page_start = len(blocks)
        if not lines:
            try:
                has_image = bool(page.get_images())
            except Exception:
                has_image = False
            if has_image:
                recognised = [line.strip() for line in (ocr(page) if ocr else []) if line and line.strip()]
                blocks.append(("paragraph", _text_block(recognised) if recognised else
                               f"*Page {page_number} is a scanned image without readable text; review it in the original.*"))
            continue
        height = page.rect.height
        tables = []
        try:
            if page.get_cdrawings():  # ruled tables only; text-only pages have no table borders to find
                # Ruling lines only: the optional ML layout analyzer costs seconds per page, and the looser
                # "lines" strategy also turns shading and stray strokes into phantom tables.
                found = page.find_tables(use_layout=False, strategy="lines_strict").tables
                tables = [(table.bbox, _pdf_table(lines, table), _pdf_columns(table)) for table in found]
        except Exception:
            tables = []

        def in_table(bbox) -> bool:
            cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
            return any(t[0] <= cx <= t[2] and t[1] <= cy <= t[3] for t, _rows, _columns in tables)

        pending_tables = sorted(tables, key=lambda item: item[0][1])

        def furniture_line(line) -> bool:
            """A running header/footer or page number: repeated (or numbering) text in the top or bottom band
            with nothing else level with it on the page (a repeated table cell has its row beside it)."""
            if not _in_band(line, height):
                return False
            if _PAGE_NUMBER.match(_clean(line["raw"]).strip()):
                return True
            if _furniture_key(line) not in furniture:
                return False
            level = [other for other in lines if other["bbox"][1] < line["bbox"][3] and other["bbox"][3] > line["bbox"][1]]
            return all(_furniture_key(other) in furniture for other in level)

        lines = [line for line in lines if not furniture_line(line)]
        content_lines = list(lines)
        if last_table.get("columns") and last_table.get("index") == len(blocks) - 1:
            first_table_top = pending_tables[0][0][1] if pending_tables else float("inf")
            candidates = sorted((line for line in lines if line["bbox"][3] <= first_table_top
                                 and not in_table(line["bbox"])), key=lambda line: (round(line["bbox"][1]), line["bbox"][0]))
            rows, used = _continued_rows(candidates, last_table["columns"], body)
            if rows:
                last_table["rows"].extend(rows)
                blocks[-1] = ("table", table_markdown(last_table["rows"]))
                skip = {id(candidates[index]) for index in used}
                lines = [line for line in lines if id(line) not in skip]
        # The right edge of the text column: a wrapped line runs (nearly) to it, a line that ends well before it
        # was broken on purpose.
        text_right = max((line["bbox"][2] for line in lines if not in_table(line["bbox"])), default=0.0)
        bullet_x: List[float] = sorted({round(line["bbox"][0]) for line in lines
                                        if _BULLET_LINE.match(line["raw"]) or line["glyph_bullet"]})
        current: Optional[Dict[str, Any]] = None  # the paragraph or list item being built

        def flush():
            nonlocal current
            if current and current["text"].strip():
                if current["kind"] == "heading":
                    blocks.append(("heading", "#" * current["level"] + " " + current["text"].strip()))
                elif current["kind"] == "item":
                    level = 0
                    if bullet_x:
                        level = min(2, sum(1 for x in bullet_x if x < current["x"] - 6))
                    marker = current["marker"]
                    blocks.append(("item", "   " * level + marker + _escape_line_start(current["text"].strip())))
                else:
                    text = current["text"].strip()
                    if current.get("bold"):
                        text = f"**{text}**"
                    blocks.append(("paragraph", _escape_line_start(text)))
            current = None

        previous_block = None
        for line in lines:
            if in_table(line["bbox"]):
                continue
            while pending_tables and pending_tables[0][0][1] <= line["bbox"][1]:
                flush()
                _bbox, rows, columns = pending_tables.pop(0)
                add_table(rows, len(blocks) == page_start, columns)
            text = _clean(line["raw"]).strip()
            if not text:
                if line["glyph_bullet"]:
                    flush()
                    current = {"kind": "item", "marker": "- ", "text": "", "x": line["bbox"][0]}
                continue
            size = round(line["size"] * 2) / 2
            heading = 0
            if size in heading_sizes and len(text) <= 200:
                heading = heading_sizes.index(size) + 1
            elif line["bold"] and len(text) <= 120 and not text.endswith((".", ":", ";", ",")):
                same_block = [l for l in lines if l["block"] == line["block"]]
                if all(l["bold"] for l in same_block) and len(same_block) <= 2:
                    heading = bold_heading_level
            if heading:
                if current and current["kind"] == "heading" and current["level"] == heading \
                        and previous_block == line["block"]:
                    current["text"] = _join_line(current["text"], text)  # a heading wrapped over two lines
                else:
                    flush()
                    current = {"kind": "heading", "level": heading, "text": text}
                previous_block = line["block"]
                continue
            if current and current["kind"] == "heading":
                flush()
            pieces = _span_pieces(line["spans"], line["bold"])
            bullet = _BULLET_LINE.match(text)
            ordered = _ORDERED_LINE.match(text)
            if line["glyph_bullet"] or bullet or ordered:
                flush()
                item_pieces = _span_pieces(line["spans"], False)  # bold and italic inside an item are kept
                if bullet or ordered:
                    item_pieces = _without_marker(item_pieces, bullet or ordered)
                marker = f"{ordered.group(1)}{ordered.group(2)} " if ordered and not bullet else "- "
                current = {"kind": "item", "marker": marker, "text": _emphasis(item_pieces).strip(),
                           "x": line["bbox"][0]}
            elif current and current["kind"] == "item" and current["text"] and line["bbox"][0] > current["x"] + 2 \
                    and previous_block == line["block"]:
                current["text"] = _join_line(current["text"], _emphasis(pieces).strip())  # wrapped list item
            elif current and current["kind"] == "item" and not current["text"]:
                current["text"] = _emphasis(pieces).strip()  # the text after a bullet drawn on its own
            elif current and current["kind"] == "paragraph" and previous_block == line["block"]:
                if current.get("bold") and not line["bold"]:
                    current["text"], current["bold"] = f"**{current['text']}**", False
                following = _emphasis(pieces).strip()
                if current["last_x1"] < text_right - 60:  # the line ended early: a line break
                    current["text"] = current["text"].rstrip() + "\\\n" + _escape_line_start(following)
                else:
                    current["text"] = _join_line(current["text"], following)
            else:
                flush()
                current = {"kind": "paragraph", "text": _emphasis(pieces).strip(),
                           "bold": line["bold"] and not heading}
            if current and current["kind"] == "paragraph":
                current["last_x1"] = line["bbox"][2]
            previous_block = line["block"]
        flush()
        for _bbox, rows, columns in pending_tables:
            add_table(rows, len(blocks) == page_start, columns)
        # Completeness: the page's lines are in its blocks (or the table continued from the previous page).
        covered = _words(_join_blocks(blocks[max(0, page_start - 1):]))
        missing = []
        for line in content_lines:
            text = _clean(line["raw"]).strip()
            if text and not _covered(_words(text), covered) and text not in missing:
                missing.append(text)
        if missing:
            blocks.append(("paragraph", _text_block(missing)))
    return _join_blocks(blocks)


# ---- attachments extracted before structure was kept --------------------------------------------------------------

_LEGACY_PAGE = re.compile(r"^--- Page \d+ ---$")
_LEGACY_TABLE = re.compile(r"^\[Table \d+\]$")
_LEGACY_BULLET = re.compile(rf"^[{re.escape(_BULLET_GLYPHS)}]\s+")
_LEGACY_ORDERED = re.compile(r"^\d{1,3}[.)]\s+(?=\S)")
_LEGACY_PAGE_NUMBER = re.compile(r"^(page\s+\d{1,4}\s+of\s+\d{1,4}|\d{1,4}\s*/\s*\d{1,4})$", re.IGNORECASE)


def attachment_markdown(text: str) -> str:
    """Markdown for an attachment's extracted text. Text extracted with structure is already Markdown; text from
    the earlier plain extraction (page markers, "[Table N]" blocks, one line per PDF line) is converted so its
    pages, lines and tables are not merged into one paragraph."""
    text = (text or "").replace("\r\n", "\n").strip()
    lines = text.split("\n")
    if not any(_LEGACY_PAGE.match(line.strip()) or _LEGACY_TABLE.match(line.strip()) for line in lines):
        return text
    blocks: List[Tuple[str, str]] = []
    for chunk in re.split(r"\n\s*\n", text):
        rows = [line.strip() for line in chunk.split("\n") if line.strip()
                and not _LEGACY_PAGE.match(line.strip()) and not _LEGACY_PAGE_NUMBER.match(line.strip())]
        if not rows:
            continue
        if _LEGACY_TABLE.match(rows[0]):
            blocks.append(("table", table_markdown([row.split(" | ") for row in rows[1:]])))
            continue
        paragraph: List[str] = []
        for row in rows:
            if _LEGACY_BULLET.match(row) or _LEGACY_ORDERED.match(row):
                if paragraph:
                    blocks.append(("paragraph", "\\\n".join(paragraph)))
                    paragraph = []
                item = "- " + _LEGACY_BULLET.sub("", row) if _LEGACY_BULLET.match(row) else row
                blocks.append(("item", item))
            elif row.startswith("#"):
                if paragraph:
                    blocks.append(("paragraph", "\\\n".join(paragraph)))
                    paragraph = []
                blocks.append(("heading", row))
            else:
                paragraph.append(_escape_line_start(row))
        if paragraph:
            blocks.append(("paragraph", "\\\n".join(paragraph)))
    return _join_blocks(blocks)
