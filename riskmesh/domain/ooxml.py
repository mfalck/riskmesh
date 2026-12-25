"""
Word (.docx) and PowerPoint (.pptx) files without a library: the few parts of Office Open XML
(ECMA-376) that a report needs - headings, paragraphs, bullet lines, tables and, on slides, text
boxes, tables and bars drawn as shapes. Every text is escaped; nothing is read from outside.

tests/test_management_report.py checks that every part is well-formed XML, that the content types
cover every part, and that every relationship points at a part in the file.
"""

import io
import zipfile
from datetime import datetime, timezone
from typing import List, Optional, Sequence, Tuple, Union
from xml.sax.saxutils import escape

NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
NS_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
NS_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
XML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
ACCENT = "1F4E79"
RED, AMBER, GREEN = "C0392B", "D68910", "1E8449"


def _x(text: object) -> str:
    """Text for XML: escaped, and without the control characters XML does not allow."""
    s = "".join(ch for ch in str(text) if ch in "\t\n\r" or ord(ch) >= 0x20)
    return escape(s, {'"': "&quot;"})


def _rels(items: Sequence[Tuple[str, str, str]]) -> str:
    body = "".join(f'<Relationship Id="{i}" Type="{REL}{t}" Target="{_x(target)}"/>' for i, t, target in items)
    return f'{XML_HEAD}<Relationships xmlns="{NS_PKG_REL}">{body}</Relationships>'


def _core(title: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (f'{XML_HEAD}<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
            'core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{_x(title)}</dc:title><dc:creator>RiskMesh</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified></cp:coreProperties>')


def _app() -> str:
    return (f'{XML_HEAD}<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
            '<Application>RiskMesh</Application></Properties>')


def _zip(parts: Sequence[Tuple[str, Union[str, bytes]]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts:
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, text if isinstance(text, bytes) else text.encode("utf-8"))
    return buf.getvalue()


# -- Word -------------------------------------------------------------------------------------------

class Document:
    """A Word document built from the top: headings, paragraphs, bullet lines and tables."""

    def __init__(self, title: str):
        self.title = title
        self.body: List[str] = []
        self.pictures: List[Tuple[str, bytes]] = []    # (png or jpeg, the file)

    @staticmethod
    def _run(text: str, bold: bool = False, italic: bool = False, size: Optional[int] = None,
             color: Optional[str] = None) -> str:
        props = ("<w:b/>" if bold else "") + ("<w:i/>" if italic else "") + \
            (f'<w:color w:val="{color}"/>' if color else "") + (f'<w:sz w:val="{size * 2}"/>' if size else "")
        lines = str(text).split("\n")
        inner = "<w:br/>".join(f'<w:t xml:space="preserve">{_x(line)}</w:t>' for line in lines)
        return f"<w:r>{f'<w:rPr>{props}</w:rPr>' if props else ''}{inner}</w:r>"

    def heading(self, text: str, level: int = 1) -> None:
        style = "Title" if level == 0 else f"Heading{level}"
        self.body.append(f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{self._run(text)}</w:p>')

    def paragraph(self, text: str = "", bold: bool = False, italic: bool = False, size: Optional[int] = None,
                  color: Optional[str] = None) -> None:
        self.body.append(f"<w:p>{self._run(text, bold, italic, size, color) if text else ''}</w:p>")

    def picture(self, data: bytes, kind: str, width: int, height: int, name: str = "Logo") -> None:
        """A picture (kind "png" or "jpeg") on a line of its own; the size is in pixels."""
        self.pictures.append((kind, data))
        n = len(self.pictures)
        size = f'cx="{width * 9525}" cy="{height * 9525}"'
        self.body.append(
            f'<w:p><w:r><w:drawing><wp:inline xmlns:wp="{NS_WP}" distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent {size}/><wp:docPr id="{n}" name="{_x(name)}" descr="{_x(name)}"/>'
            f'<a:graphic xmlns:a="{NS_A}"><a:graphicData uri="{NS_PIC}"><pic:pic xmlns:pic="{NS_PIC}">'
            f'<pic:nvPicPr><pic:cNvPr id="{n}" name="{_x(name)}"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="rIdP{n}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext {size}/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>'
            '</wp:inline></w:drawing></w:r></w:p>')

    def label_value(self, pairs: Sequence[Tuple[str, str]]) -> None:
        """Key figures: a two-column table without borders."""
        self.table([[k, v] for k, v in pairs], header=False, right=[1], borders=False)

    def bullets(self, items: Sequence[str]) -> None:
        for item in items:
            self.body.append('<w:p><w:pPr><w:pStyle w:val="ListBullet"/><w:ind w:left="360" w:hanging="360"/>'
                             f'</w:pPr>{self._run("•" + chr(9) + item)}</w:p>')

    def table(self, rows: Sequence[Sequence[object]], header: bool = True, right: Sequence[int] = (),
              borders: bool = True, colors: Optional[Sequence[Optional[str]]] = None) -> None:
        """rows[0] is the header when header=True; columns in `right` are right-aligned (figures)."""
        if not rows:
            return
        border = ('<w:tblBorders>' + "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
                                             for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
                  + '</w:tblBorders>') if borders else ""
        out = [f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/>{border}'
               '<w:tblCellMar><w:left w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tblCellMar>'
               '</w:tblPr><w:tblGrid>' + "".join('<w:gridCol/>' for _ in rows[0]) + '</w:tblGrid>']
        for r, row in enumerate(rows):
            is_head = header and r == 0
            cells = []
            for c, value in enumerate(row):
                shade = f'<w:shd w:val="clear" w:color="auto" w:fill="{ACCENT}"/>' if is_head else ""
                align = '<w:jc w:val="right"/>' if c in right else ""
                color = "FFFFFF" if is_head else (colors[r] if colors and c == 0 else None)
                cells.append(f'<w:tc><w:tcPr>{shade}</w:tcPr><w:p><w:pPr><w:spacing w:before="20" w:after="20"/>'
                             f'{align}</w:pPr>{self._run(str(value), bold=is_head, size=9, color=color)}</w:p></w:tc>')
            head = '<w:trPr><w:tblHeader/></w:trPr>' if is_head else ""
            out.append(f"<w:tr>{head}{''.join(cells)}</w:tr>")
        out.append("</w:tbl>")
        self.body.append("".join(out))
        self.paragraph()

    def page_break(self) -> None:
        self.body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')

    def save(self) -> bytes:
        document = (f'{XML_HEAD}<w:document xmlns:w="{NS_W}" xmlns:r="{NS_R}"><w:body>{"".join(self.body)}'
                    '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" '
                    'w:bottom="1134" w:left="1134" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr>'
                    '</w:body></w:document>')
        styles = (f'{XML_HEAD}<w:styles xmlns:w="{NS_W}">'
                  '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
                  '<w:sz w:val="21"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="100"/></w:pPr>'
                  '</w:pPrDefault></w:docDefaults>'
                  '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
                  + "".join(f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/>'
                            '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
                            f'<w:pPr><w:keepNext/><w:spacing w:before="{before}" w:after="80"/>'
                            f'<w:outlineLvl w:val="{lvl}"/></w:pPr>'
                            f'<w:rPr><w:b/><w:color w:val="{ACCENT}"/><w:sz w:val="{size}"/></w:rPr></w:style>'
                            for sid, name, lvl, size, before in (("Title", "Title", 0, 40, 0),
                                                                  ("Heading1", "heading 1", 0, 30, 280),
                                                                  ("Heading2", "heading 2", 1, 25, 200)))
                  + '<w:style w:type="paragraph" w:styleId="ListBullet"><w:name w:val="List Bullet"/>'
                  '<w:basedOn w:val="Normal"/></w:style></w:styles>')
        content_types = (
            f'{XML_HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            + "".join(f'<Default Extension="{k}" ContentType="image/{k}"/>' for k in sorted({k for k, _ in self.pictures}))
            + '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.styles+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.'
            'core-properties+xml"/>'
            '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.'
            'extended-properties+xml"/></Types>')
        return _zip([
            ("[Content_Types].xml", content_types),
            ("_rels/.rels", _rels([("rId1", "officeDocument", "word/document.xml"),
                                   ("rId2", "metadata/core-properties", "docProps/core.xml"),
                                   ("rId3", "extended-properties", "docProps/app.xml")]).replace(
                f'Type="{REL}metadata/core-properties"',
                'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"')),
            ("word/document.xml", document),
            ("word/_rels/document.xml.rels", _rels([("rId1", "styles", "styles.xml")] + [
                (f"rIdP{n}", "image", f"media/image{n}.{k}") for n, (k, _) in enumerate(self.pictures, start=1)])),
            *((f"word/media/image{n}.{k}", data) for n, (k, data) in enumerate(self.pictures, start=1)),
            ("word/styles.xml", styles),
            ("docProps/core.xml", _core(self.title)),
            ("docProps/app.xml", _app()),
        ])


# -- PowerPoint -------------------------------------------------------------------------------------

EMU = 12700            # per point
SLIDE_W, SLIDE_H = 12192000, 6858000     # 16:9


class Slide:
    def __init__(self, title: str):
        self.title = title
        self.shapes: List[str] = []

    @staticmethod
    def _next() -> str:
        return "__ID__"      # numbered when the slide is written, so ids are unique on it

    @staticmethod
    def _para(text: str, size: int, bold: bool = False, color: Optional[str] = None, align: str = "l") -> str:
        fill = f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>' if color else ""
        return (f'<a:p><a:pPr algn="{align}"/><a:r><a:rPr lang="en-GB" sz="{size * 100}" b="{1 if bold else 0}" '
                f'dirty="0">{fill}</a:rPr><a:t>{_x(text)}</a:t></a:r></a:p>')

    def text(self, x: float, y: float, w: float, h: float, lines: Sequence[str], size: int = 14,
             bold: bool = False, color: Optional[str] = None, align: str = "l") -> None:
        """A text box; positions and sizes in inches."""
        sid = self._next()
        paras = "".join(self._para(line, size, bold, color, align) for line in lines) or "<a:p/>"
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="Text {sid}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{int(x * 914400)}" y="{int(y * 914400)}"/>'
            f'<a:ext cx="{int(w * 914400)}" cy="{int(h * 914400)}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/>'
            '</a:prstGeom><a:noFill/></p:spPr><p:txBody><a:bodyPr wrap="square" lIns="0" rIns="0"><a:normAutofit/>'
            f'</a:bodyPr><a:lstStyle/>{paras}</p:txBody></p:sp>')

    def box(self, x: float, y: float, w: float, h: float, color: str, label: str = "", size: int = 11,
            text_color: str = "FFFFFF") -> None:
        """A filled rectangle (a bar, or a key-figure tile), optionally with a label in it."""
        sid = self._next()
        body = (f'<p:txBody><a:bodyPr anchor="ctr" lIns="45720" rIns="45720"/><a:lstStyle/>'
                f'{self._para(label, size, True, text_color, "ctr")}</p:txBody>') if label else ""
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="Shape {sid}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{int(x * 914400)}" y="{int(y * 914400)}"/>'
            f'<a:ext cx="{max(1, int(w * 914400))}" cy="{int(h * 914400)}"/></a:xfrm><a:prstGeom prst="rect">'
            f'<a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="{color}"/></a:solidFill><a:ln><a:noFill/></a:ln>'
            f'</p:spPr>{body}</p:sp>')

    def table(self, x: float, y: float, widths: Sequence[float], rows: Sequence[Sequence[object]],
              size: int = 11, right: Sequence[int] = (), row_h: float = 0.32) -> None:
        """A table; rows[0] is the header. Widths in inches."""
        sid = self._next()
        grid = "".join(f'<a:gridCol w="{int(wd * 914400)}"/>' for wd in widths)
        trs = []
        for r, row in enumerate(rows):
            tcs = []
            for c, value in enumerate(row):
                head = r == 0
                fill = ACCENT if head else ("F2F2F2" if r % 2 == 0 else "FFFFFF")
                tcs.append('<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>'
                           f'{self._para(str(value), size, head, "FFFFFF" if head else "262626", "r" if c in right else "l")}'
                           '</a:txBody><a:tcPr marL="64008" marR="64008" marT="27432" marB="27432">'
                           f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill></a:tcPr></a:tc>')
            trs.append(f'<a:tr h="{int(row_h * 914400)}">{"".join(tcs)}</a:tr>')
        self.shapes.append(
            f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{sid}" name="Table {sid}"/><p:cNvGraphicFramePr>'
            '<a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
            f'<p:xfrm><a:off x="{int(x * 914400)}" y="{int(y * 914400)}"/>'
            f'<a:ext cx="{int(sum(widths) * 914400)}" cy="{int(row_h * len(rows) * 914400)}"/></p:xfrm>'
            f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl>'
            f'<a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid}</a:tblGrid>{"".join(trs)}</a:tbl>'
            '</a:graphicData></a:graphic></p:graphicFrame>')

    def xml(self, footer: str) -> str:
        title = Slide(self.title)
        title.text(0.5, 0.3, 12.3, 0.8, [self.title], size=28, bold=True, color=ACCENT)
        title.box(0.5, 1.08, 12.3, 0.03, ACCENT)
        if footer:
            title.text(0.5, 7.05, 12.3, 0.3, [footer], size=9, color="7F7F7F")
        fixed = [shape.replace("__ID__", str(i)) for i, shape in enumerate(title.shapes + self.shapes, start=2)]
        return (f'{XML_HEAD}<p:sld xmlns:a="{NS_A}" xmlns:r="{NS_R}" xmlns:p="{NS_P}"><p:cSld><p:spTree>'
                '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm>'
                '<a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm>'
                f'</p:grpSpPr>{"".join(fixed)}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
                '</p:sld>')


class Presentation:
    def __init__(self, title: str, footer: str = ""):
        self.title = title
        self.footer = footer
        self.slides: List[Slide] = []

    def slide(self, title: str) -> Slide:
        s = Slide(title)
        self.slides.append(s)
        return s

    def save(self) -> bytes:
        n = len(self.slides)
        empty_tree = ('<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
                      '<p:grpSpPr/></p:spTree></p:cSld>')
        master = (f'{XML_HEAD}<p:sldMaster xmlns:a="{NS_A}" xmlns:r="{NS_R}" xmlns:p="{NS_P}">{empty_tree}'
                  '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
                  'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" '
                  'folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/>'
                  '</p:sldLayoutIdLst></p:sldMaster>')
        blank_tree = empty_tree.replace("<p:cSld>", '<p:cSld name="Blank">')
        layout = (f'{XML_HEAD}<p:sldLayout xmlns:a="{NS_A}" xmlns:r="{NS_R}" xmlns:p="{NS_P}" type="blank" '
                  f'preserve="1">{blank_tree}'
                  '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>')
        presentation = (
            f'{XML_HEAD}<p:presentation xmlns:a="{NS_A}" xmlns:r="{NS_R}" xmlns:p="{NS_P}" saveSubsetFonts="1">'
            '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst>'
            + "".join(f'<p:sldId id="{256 + i}" r:id="rId{i + 3}"/>' for i in range(n))
            + f'</p:sldIdLst><p:sldSz cx="{SLIDE_W}" cy="{SLIDE_H}"/><p:notesSz cx="6858000" cy="9144000"/>'
            '<p:defaultTextStyle><a:lvl1pPr><a:defRPr sz="1400"><a:latin typeface="Calibri"/></a:defRPr></a:lvl1pPr>'
            '</p:defaultTextStyle></p:presentation>')
        pres_rels = [("rId1", "slideMaster", "slideMasters/slideMaster1.xml"), ("rId2", "theme", "theme/theme1.xml")]
        pres_rels += [(f"rId{i + 3}", "slide", f"slides/slide{i + 1}.xml") for i in range(n)]
        pres_rels += [(f"rId{n + 3}", "presProps", "presProps.xml"), (f"rId{n + 4}", "viewProps", "viewProps.xml"),
                      (f"rId{n + 5}", "tableStyles", "tableStyles.xml")]
        ct = ("application/vnd.openxmlformats-officedocument.presentationml.")
        content_types = (
            f'{XML_HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/ppt/presentation.xml" ContentType="{ct}presentation.main+xml"/>'
            f'<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="{ct}slideMaster+xml"/>'
            f'<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="{ct}slideLayout+xml"/>'
            f'<Override PartName="/ppt/presProps.xml" ContentType="{ct}presProps+xml"/>'
            f'<Override PartName="/ppt/viewProps.xml" ContentType="{ct}viewProps+xml"/>'
            f'<Override PartName="/ppt/tableStyles.xml" ContentType="{ct}tableStyles+xml"/>'
            '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.'
            'theme+xml"/>'
            + "".join(f'<Override PartName="/ppt/slides/slide{i + 1}.xml" ContentType="{ct}slide+xml"/>'
                      for i in range(n))
            + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.'
            'core-properties+xml"/><Override PartName="/docProps/app.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.extended-properties+xml"/></Types>')
        parts = [
            ("[Content_Types].xml", content_types),
            ("_rels/.rels", _rels([("rId1", "officeDocument", "ppt/presentation.xml"),
                                   ("rId2", "metadata/core-properties", "docProps/core.xml"),
                                   ("rId3", "extended-properties", "docProps/app.xml")]).replace(
                f'Type="{REL}metadata/core-properties"',
                'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"')),
            ("docProps/core.xml", _core(self.title)),
            ("docProps/app.xml", _app()),
            ("ppt/presentation.xml", presentation),
            ("ppt/_rels/presentation.xml.rels", _rels(pres_rels)),
            ("ppt/presProps.xml", f'{XML_HEAD}<p:presentationPr xmlns:a="{NS_A}" xmlns:r="{NS_R}" xmlns:p="{NS_P}"/>'),
            ("ppt/viewProps.xml", f'{XML_HEAD}<p:viewPr xmlns:a="{NS_A}" xmlns:r="{NS_R}" xmlns:p="{NS_P}"/>'),
            ("ppt/tableStyles.xml", f'{XML_HEAD}<a:tblStyleLst xmlns:a="{NS_A}" '
                                    'def="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"/>'),
            ("ppt/slideMasters/slideMaster1.xml", master),
            ("ppt/slideMasters/_rels/slideMaster1.xml.rels",
             _rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml"),
                    ("rId2", "theme", "../theme/theme1.xml")])),
            ("ppt/slideLayouts/slideLayout1.xml", layout),
            ("ppt/slideLayouts/_rels/slideLayout1.xml.rels",
             _rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")])),
            ("ppt/theme/theme1.xml", _theme()),
        ]
        for i, s in enumerate(self.slides):
            footer = f"{self.footer}  ·  {i + 1}/{n}" if self.footer else f"{i + 1}/{n}"
            parts.append((f"ppt/slides/slide{i + 1}.xml", s.xml(footer)))
            parts.append((f"ppt/slides/_rels/slide{i + 1}.xml.rels",
                          _rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")])))
        return _zip(parts)


def _theme() -> str:
    colors = (("dk1", "000000"), ("lt1", "FFFFFF"), ("dk2", "1F4E79"), ("lt2", "E7E6E6"), ("accent1", "1F4E79"),
              ("accent2", "C0392B"), ("accent3", "D68910"), ("accent4", "1E8449"), ("accent5", "5B9BD5"),
              ("accent6", "7F7F7F"), ("hlink", "0563C1"), ("folHlink", "954F72"))
    scheme = "".join(f'<a:{k}><a:srgbClr val="{v}"/></a:{k}>' for k, v in colors)
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    line = '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
    return (f'{XML_HEAD}<a:theme xmlns:a="{NS_A}" name="RiskMesh"><a:themeElements>'
            f'<a:clrScheme name="RiskMesh">{scheme}</a:clrScheme>'
            '<a:fontScheme name="RiskMesh"><a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/>'
            '<a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/>'
            '<a:cs typeface=""/></a:minorFont></a:fontScheme>'
            f'<a:fmtScheme name="RiskMesh"><a:fillStyleLst>{fill * 3}</a:fillStyleLst>'
            f'<a:lnStyleLst>{line * 3}</a:lnStyleLst>'
            '<a:effectStyleLst>' + '<a:effectStyle><a:effectLst/></a:effectStyle>' * 3 + '</a:effectStyleLst>'
            f'<a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements>'
            '<a:objectDefaults/><a:extraClrSchemeLst/></a:theme>')
