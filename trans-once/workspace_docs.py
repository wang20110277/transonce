"""业务工作台文档层——Word / Excel / PPT 结构化读写 + PDF 页渲染。

纯函数，不含任何 HTTP / 租户语义；ValueError 是对「非法输入 / 不支持的格式」
的唯一出口，由路由层转 400。

模型约定（前端编辑器消费）：
- word(docx)：blocks = 段落（样式/对齐/列表/行内 run/内嵌图片 data URL）与表格
  交替出现的扁平列表；段落 index = 顶层段落序号，表格 index = 顶层表格序号。
  保存时校验顶层块顺序，已有段落/单元格原地改文字（保留首个 run 的
  字体格式），无 index 的段落为新增。
- excel(xlsx/csv)：sheets = 每表行列矩阵（文本显示值 + 公式）；保存按
  changes [{sheet,row,col,value}] 逐格写入（0 基坐标），保留其余格式。
- ppt(pptx)：slides = 幻灯片尺寸 + 形状列表（位置/大小 EMU、文本段落 run、
  图片 data URL、表格矩阵）；保存按 slide/shape 索引改文本与表格单元格。
- pdf：元信息 + 按页渲染 PNG（PyMuPDF），前端只拉当前页。
"""
from __future__ import annotations

import base64
import csv
import io
import re
import zipfile
from datetime import date, datetime, time
from pathlib import Path

# 单文件参与解析的大小上限（防内存爆；与 raw 端点 512 MiB 不同，Office 解析
# 会把整包载入内存，单独设更紧的闸）。
MAX_DOC_BYTES = 100 * 1024 * 1024
# 表格返回给前端的行列上限（超出标 truncated，仅展示/编辑可视范围）。
XLSX_MAX_ROWS = 200
XLSX_MAX_COLS = 50
# 单个内嵌图片转 data URL 的字节上限。
EMBED_MAX_BYTES = 8 * 1024 * 1024
# PDF 页渲染宽度范围（像素）。
PDF_MIN_WIDTH = 100
PDF_MAX_WIDTH = 2400

DOC_KINDS = {"docx": "word", "xlsx": "excel", "csv": "excel", "pptx": "ppt", "pdf": "pdf"}


def doc_kind(path: Path) -> str | None:
    """扩展名 → 文档类别（非在线可解析格式返回 None）。"""
    suffix = path.suffix.lower().lstrip(".")
    return DOC_KINDS.get(suffix)


def _check_size(path: Path) -> None:
    try:
        size = path.stat().st_size
        if size and path.suffix.lower() in ('.docx', '.xlsx', '.pptx'):
            with zipfile.ZipFile(path) as archive:
                if sum(i.file_size for i in archive.infolist()) > MAX_DOC_BYTES:
                    raise ValueError('文档解压后超过 100 MiB')
    except zipfile.BadZipFile as exc:
        raise ValueError('文档损坏或已加密') from exc
    except OSError as exc:
        raise ValueError(f"文件不存在或不可读：{exc}") from exc
    if size > MAX_DOC_BYTES:
        raise ValueError(f"文件超过在线查看上限 {MAX_DOC_BYTES // (1024 * 1024)} MiB")


def read_document(path: Path) -> dict:
    """按扩展名解析文档为结构化模型：{kind, doc}。"""
    _check_size(path)
    kind = doc_kind(path)
    if kind is None:
        raise ValueError(f"该格式暂不支持在线查看：{path.suffix or '（无扩展名）'}")
    try:
        if path.suffix.lower() == ".docx":
            return {"kind": "word", "doc": _read_docx(path)}
        if path.suffix.lower() == ".xlsx":
            return {"kind": "excel", "doc": _read_xlsx(path)}
        if path.suffix.lower() == ".csv":
            return {"kind": "excel", "doc": _read_csv(path)}
        if path.suffix.lower() == ".pptx":
            return {"kind": "ppt", "doc": _read_pptx(path)}
        if path.suffix.lower() == ".pdf":
            return {"kind": "pdf", "doc": pdf_info(path)}
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 — 第三方库解析异常统一转 400 文案
        raise ValueError(f"文档解析失败：{type(exc).__name__}: {exc}") from exc
    raise ValueError("该格式暂不支持在线查看")


def save_document(path: Path, payload: dict) -> bytes:
    """按模型修改原文档并返回新字节（不落盘；路由层负责原子写回）。"""
    _check_size(path)
    if not isinstance(payload, dict):
        raise ValueError("payload 必须是对象")
    suffix = path.suffix.lower()
    try:
        if suffix == ".docx":
            return _save_docx(path, payload)
        if suffix == ".xlsx":
            return _save_xlsx(path, payload)
        if suffix == ".csv":
            return _save_csv(path, payload)
        if suffix == ".pptx":
            return _save_pptx(path, payload)
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"文档保存失败：{type(exc).__name__}: {exc}") from exc
    raise ValueError(f"该格式暂不支持在线编辑：{path.suffix or '（无扩展名）'}")


# ---------------------------------------------------------------------------
# Word (.docx)
# ---------------------------------------------------------------------------


def _docx_style_info(p) -> tuple[str, int | None, str | None]:
    """段落样式名、标题级别（0=Title，1..9=Heading）、列表类型。"""
    try:
        name = p.style.name if p.style is not None else "Normal"
    except Exception:  # noqa: BLE001
        name = "Normal"
    level: int | None = None
    m = re.match(r"(?i)heading\s*(\d)", name)
    if m:
        level = int(m.group(1))
    elif name.strip().lower() == "title":
        level = 0
    list_type: str | None = None
    low = name.lower()
    if "bullet" in low:
        list_type = "bullet"
    elif "number" in low:
        list_type = "numbered"
    else:
        try:
            ppr = p._p.pPr
            if ppr is not None and ppr.numPr is not None:
                list_type = "numbered"
        except Exception:  # noqa: BLE001
            pass
    return name, level, list_type


def _docx_paragraph_images(p) -> list[str]:
    """段落内嵌图片 → data URL 列表（超限/损坏跳过，不阻断段落读取）。"""
    from docx.oxml.ns import qn

    out: list[str] = []
    try:
        for blip in p._p.iter(qn("a:blip")):
            rid = blip.get(qn("r:embed"))
            if not rid:
                continue
            part = p.part.related_parts.get(rid)
            blob = getattr(part, "blob", None)
            if not blob or len(blob) > EMBED_MAX_BYTES:
                continue
            ctype = getattr(part, "content_type", None) or "image/png"
            out.append(f"data:{ctype};base64,{base64.b64encode(blob).decode()}")
    except Exception:  # noqa: BLE001
        pass
    return out


def _read_docx(path: Path) -> dict:
    from docx import Document
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(str(path) if path.stat().st_size else None)
    blocks: list[dict] = []
    p_i = 0
    t_i = 0
    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            style, level, list_type = _docx_style_info(p)
            runs = []
            for r in p.runs:
                if not r.text:
                    continue
                run: dict = {"text": r.text}
                if r.bold:
                    run["bold"] = True
                if r.italic:
                    run["italic"] = True
                if r.underline:
                    run["underline"] = True
                runs.append(run)
            block: dict = {
                "type": "paragraph",
                "index": p_i,
                "style": style,
                "heading": level,
                "text": p.text,
                "runs": runs,
            }
            if list_type:
                block["list"] = list_type
            try:
                if p.alignment is not None:
                    block["align"] = getattr(p.alignment, "name", str(p.alignment)).lower()
            except Exception:  # noqa: BLE001
                pass
            images = _docx_paragraph_images(p)
            if images:
                block["images"] = images
            blocks.append(block)
            p_i += 1
        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            rows = []
            for row in table.rows:
                try:
                    rows.append([cell.text for cell in row.cells])
                except Exception as exc:
                    raise ValueError('无法完整读取 Word 表格，请下载原件') from exc
            blocks.append({"type": "table", "index": t_i, "rows": rows})
            t_i += 1
    return {"blocks": blocks, "paragraphCount": p_i, "tableCount": t_i}


def _set_paragraph_text(p, text: str) -> None:
    """改段落文字但保留首个 run 的字体格式；其余 run 删除。"""
    if text == p.text:
        return
    if any(child.tag.endswith(('}hyperlink', '}fldSimple', '}fldChar', '}drawing', '}pict')) for child in p._p.iter()):
        raise ValueError('包含图片、域或链接的段落请在 Office 中修改')
    runs = list(p.runs)
    if not runs:
        if text:
            p.add_run(text)
        return
    runs[0].text = text
    for r in runs[1:]:
        r._r.getparent().remove(r._r)


def _apply_style(doc, p, style: str | None) -> None:
    if not style:
        return
    try:
        p.style = doc.styles[style]
    except Exception:  # noqa: BLE001 — 文档里不存在的样式名：忽略
        pass


def _set_cell_text(cell, text: str) -> None:
    if cell.text == text:
        return
    paras = list(cell.paragraphs)
    if not paras:
        cell.text = text
        return
    _set_paragraph_text(paras[0], text)
    for p in paras[1:]:
        p._p.getparent().remove(p._p)


def _save_docx(path: Path, payload: dict) -> bytes:
    from docx import Document

    blocks = payload.get("blocks")
    if not isinstance(blocks, list):
        raise ValueError("payload.blocks 必须是数组")
    doc = Document(str(path) if path.stat().st_size else None)
    paragraphs = list(doc.paragraphs)
    tables = list(doc.tables)
    ordered: list = []
    for blk in blocks:
        if not isinstance(blk, dict):
            raise ValueError("blocks 的每一项必须是对象")
        btype = blk.get("type")
        if btype == "paragraph":
            idx = blk.get("index")
            if isinstance(idx, int) and 0 <= idx < len(paragraphs):
                p = paragraphs[idx]
            elif idx is None:
                p = doc.add_paragraph()
            else:
                raise ValueError(f"段落索引不存在：{idx}")
            text = blk.get("text")
            if isinstance(text, str):
                _set_paragraph_text(p, text)
            _apply_style(doc, p, blk.get("style") if isinstance(blk.get("style"), str) else None)
            ordered.append(p._p)
        elif btype == "table":
            idx = blk.get("index")
            if not isinstance(idx, int) or not (0 <= idx < len(tables)):
                raise ValueError(f"表格索引不存在：{idx}")
            table = tables[idx]
            rows = blk.get("rows")
            if rows is not None:
                if not isinstance(rows, list):
                    raise ValueError("表格 rows 必须是数组")
                if len(rows) != len(table.rows):
                    raise ValueError('表格行数不一致')
                pending = {}
                for source, row in zip(table.rows, rows):
                    cells = source.cells
                    if not isinstance(row, list) or len(cells) != len(row):
                        raise ValueError('表格列数不一致')
                    for cell, value in zip(cells, row):
                        if value == cell.text:
                            continue
                        if cell._tc in pending and pending[cell._tc][1] != value:
                            raise ValueError('同一个合并单元格不能填写多个值')
                        pending[cell._tc] = (cell, value)
                for cell, value in pending.values():
                    _set_cell_text(cell, str(value))
            ordered.append(table._tbl)
        else:
            raise ValueError(f"未知的块类型：{btype}")
    from docx.oxml.ns import qn
    existing = [child for child in doc.element.body if child.tag in (qn('w:p'), qn('w:tbl'))]
    if existing != ordered:
        raise ValueError('文档结构不一致，未保存')
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Excel (.xlsx / .csv)
# ---------------------------------------------------------------------------


def _cell_display(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        return value.replace(microsecond=0).isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.12g}"
    return str(value)


def _read_xlsx(path: Path) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(path) if path.stat().st_size else openpyxl.Workbook()
    try:
        wb_values = openpyxl.load_workbook(str(path), data_only=True)
    except Exception:  # noqa: BLE001 — 读缓存值失败不影响公式文本读取
        wb_values = None
    sheets: list[dict] = []
    for ws in wb.worksheets:
        vws = wb_values[ws.title] if wb_values is not None and ws.title in wb_values.sheetnames else None
        total_rows = int(ws.max_row or 0)
        total_cols = int(ws.max_column or 0)
        max_row = min(total_rows, XLSX_MAX_ROWS)
        max_col = min(total_cols, XLSX_MAX_COLS)
        rows: list[list[dict | None]] = []
        for r in range(1, max_row + 1):
            row: list[dict | None] = []
            for c in range(1, max_col + 1):
                raw = ws.cell(r, c).value
                if raw is None:
                    row.append(None)
                    continue
                formula = raw if isinstance(raw, str) and raw.startswith("=") else None
                if formula:
                    cached = vws.cell(r, c).value if vws is not None else None
                    disp = _cell_display(cached) or formula[:80]
                    row.append({"v": disp, "f": formula})
                else:
                    row.append({"v": _cell_display(raw)})
            rows.append(row)
        merges = []
        for mr in ws.merged_cells.ranges:
            merges.append({
                "r1": mr.min_row - 1, "c1": mr.min_col - 1,
                "r2": mr.max_row - 1, "c2": mr.max_col - 1,
            })
        sheets.append({
            "name": ws.title,
            "rows": rows,
            "rowCount": total_rows,
            "colCount": total_cols,
            "truncated": total_rows > XLSX_MAX_ROWS or total_cols > XLSX_MAX_COLS,
            "merges": merges,
        })
    return {"sheets": sheets, "maxRows": XLSX_MAX_ROWS, "maxCols": XLSX_MAX_COLS}


_NUM_RE = re.compile(r"^-?(0|[1-9]\d*)(\.\d+)?$")


def _parse_cell_input(value):
    """编辑输入 → 单元格值：= 开头为公式；纯数字转数值；TRUE/FALSE 转布尔；其余文本。"""
    if value is None or not isinstance(value, str):
        return value
    if value == "":
        return None
    if value.startswith("="):
        return value
    stripped = value.strip()
    if len(stripped) <= 15 and _NUM_RE.fullmatch(stripped):
        return float(stripped) if "." in stripped else int(stripped)
    upper = stripped.upper()
    if upper in ("TRUE", "FALSE"):
        return upper == "TRUE"
    return value


def _save_xlsx(path: Path, payload: dict) -> bytes:
    import openpyxl

    changes = payload.get("changes")
    if not isinstance(changes, list):
        raise ValueError("payload.changes 必须是数组")
    wb = openpyxl.load_workbook(path, rich_text=True) if path.stat().st_size else openpyxl.Workbook()
    for ch in changes:
        if not isinstance(ch, dict):
            raise ValueError("changes 的每一项必须是对象")
        sheet = ch.get("sheet")
        if sheet not in wb.sheetnames:
            raise ValueError(f"工作表不存在：{sheet}")
        row, col = ch.get("row"), ch.get("col")
        if not isinstance(row, int) or not isinstance(col, int) or isinstance(row, bool) or isinstance(col, bool) \
                or not 0 <= row < XLSX_MAX_ROWS or not 0 <= col < XLSX_MAX_COLS:
            raise ValueError("row/col 必须是非负整数")
        wb[sheet].cell(row + 1, col + 1).value = _parse_cell_input(ch.get("value"))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _read_csv(path: Path) -> dict:
    text = path.read_text(encoding="utf-8-sig")
    reader = csv.reader(io.StringIO(text))
    rows: list[list[dict | None]] = []
    total_cols = 0
    total_rows = 0
    for row in reader:
        total_rows += 1
        total_cols = max(total_cols, len(row))
        if len(rows) < XLSX_MAX_ROWS:
            rows.append([{"v": v} if v != "" else None for v in row[:XLSX_MAX_COLS]])
    # 补齐短行到列宽（前端表格网格对齐）
    width = min(total_cols, XLSX_MAX_COLS)
    for row in rows:
        while len(row) < width:
            row.append(None)
    return {
        "sheets": [{
            "name": path.stem,
            "rows": rows,
            "rowCount": total_rows,
            "colCount": total_cols,
            "truncated": total_rows > XLSX_MAX_ROWS or total_cols > XLSX_MAX_COLS,
            "merges": [],
        }],
        "maxRows": XLSX_MAX_ROWS,
        "maxCols": XLSX_MAX_COLS,
    }


def _save_csv(path: Path, payload: dict) -> bytes:
    changes = payload.get("changes")
    if not isinstance(changes, list):
        raise ValueError("payload.changes 必须是数组")
    text = path.read_text(encoding="utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    for ch in changes:
        if not isinstance(ch, dict):
            raise ValueError("changes 的每一项必须是对象")
        row, col = ch.get("row"), ch.get("col")
        if not isinstance(row, int) or not isinstance(col, int) or isinstance(row, bool) or isinstance(col, bool) \
                or not 0 <= row < XLSX_MAX_ROWS or not 0 <= col < XLSX_MAX_COLS:
            raise ValueError("row/col 必须是非负整数")
        while len(rows) <= row:
            rows.append([])
        while len(rows[row]) <= col:
            rows[row].append("")
        value = ch.get("value")
        rows[row][col] = "" if value is None else str(value)
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue().encode("utf-8")


# ---------------------------------------------------------------------------
# PowerPoint (.pptx)
# ---------------------------------------------------------------------------


def _pptx_paragraph_model(p) -> dict:
    runs = []
    size = None
    for r in p.runs:
        run: dict = {"text": r.text}
        try:
            if r.font.bold:
                run["bold"] = True
            if r.font.italic:
                run["italic"] = True
            if r.font.size is not None:
                run["size"] = round(r.font.size.pt, 1)
                if size is None:
                    size = run["size"]
            color = r.font.color
            if color is not None and color.type is not None:
                rgb = color.rgb
                if rgb is not None:
                    run["color"] = str(rgb)
        except Exception:  # noqa: BLE001 — 字体属性异常不阻断文本读取
            pass
        if r.text:
            runs.append(run)
    para: dict = {"text": p.text, "runs": runs}
    try:
        para["level"] = p.level
        align = getattr(p.alignment, "name", None)
        if isinstance(align, str):
            para["align"] = align.lower()
    except Exception:  # noqa: BLE001
        pass
    if size is not None:
        para["size"] = size
    return para


def _pptx_fill_hex(shape) -> str | None:
    try:
        fill = shape.fill
        from pptx.enum.dml import MSO_FILL_TYPE
        if fill.type != MSO_FILL_TYPE.SOLID:
            return None
        rgb = fill.fore_color.rgb
        return str(rgb) if rgb is not None else None
    except Exception:  # noqa: BLE001
        return None


def _read_pptx(path: Path) -> dict:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    prs = Presentation(str(path) if path.stat().st_size else None)
    if not path.stat().st_size:
        prs.slides.add_slide(prs.slide_layouts[0])
    slides = []
    for slide in prs.slides:
        shapes = []
        for sh_i, shape in enumerate(slide.shapes):
            item: dict = {
                "index": sh_i,
                "name": getattr(shape, "name", ""),
                "x": int(shape.left or 0),
                "y": int(shape.top or 0),
                "w": int(shape.width or 0),
                "h": int(shape.height or 0),
            }
            fill = _pptx_fill_hex(shape)
            if fill:
                item["fill"] = fill
            kind = "other"
            try:
                if getattr(shape, "has_table", False) and shape.has_table:
                    rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                    item.update({"kind": "table", "rows": rows})
                    shapes.append(item)
                    continue
            except Exception:  # noqa: BLE001
                pass
            try:
                if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    try:
                        img = shape.image
                        blob = img.blob
                        if len(blob) <= EMBED_MAX_BYTES:
                            ctype = img.content_type or "image/png"
                            item["src"] = f"data:{ctype};base64,{base64.b64encode(blob).decode()}"
                    except Exception:  # noqa: BLE001
                        pass
                    item["kind"] = "image"
                    shapes.append(item)
                    continue
            except Exception:  # noqa: BLE001
                pass
            try:
                if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                    item["kind"] = "text"
                    item["paragraphs"] = [_pptx_paragraph_model(p) for p in shape.text_frame.paragraphs]
                    shapes.append(item)
                    continue
            except Exception:  # noqa: BLE001
                pass
            item["kind"] = kind
            shapes.append(item)
        slides.append({"index": len(slides), "shapes": shapes})
    return {
        "width": int(prs.slide_width or 9144000),
        "height": int(prs.slide_height or 6858000),
        "slides": slides,
    }


def _set_pptx_paragraph_text(p, text: str) -> None:
    if p.text == text:
        return
    for br in list(p._p):
        if br.tag.endswith('}br'):
            p._p.remove(br)
    runs = list(p.runs)
    if not runs:
        p.add_run().text = text
        return
    runs[0].text = text
    for r in runs[1:]:
        r._r.getparent().remove(r._r)


def _set_text_frame(tf, paragraphs: list) -> None:
    if not isinstance(paragraphs, list):
        raise ValueError("paragraphs 必须是数组")
    while len(tf.paragraphs) > len(paragraphs):
        last = tf.paragraphs[-1]
        last._p.getparent().remove(last._p)
    for i, item in enumerate(paragraphs):
        p = tf.paragraphs[i] if i < len(tf.paragraphs) else tf.add_paragraph()
        if isinstance(item, dict):
            text = item.get("text", "")
            level = item.get("level")
        else:
            text, level = item, None
        _set_pptx_paragraph_text(p, "" if text is None else str(text))
        if isinstance(level, int) and 0 <= level <= 8:
            p.level = level


def _save_pptx(path: Path, payload: dict) -> bytes:
    from pptx import Presentation

    slides = payload.get("slides")
    if not isinstance(slides, list):
        raise ValueError("payload.slides 必须是数组")
    prs = Presentation(str(path) if path.stat().st_size else None)
    if not path.stat().st_size:
        prs.slides.add_slide(prs.slide_layouts[0])
    for s in slides:
        if not isinstance(s, dict):
            raise ValueError("slides 的每一项必须是对象")
        s_idx = s.get("index")
        if not isinstance(s_idx, int) or not (0 <= s_idx < len(prs.slides)):
            raise ValueError(f"幻灯片索引不存在：{s_idx}")
        slide = prs.slides[s_idx]
        shapes_payload = s.get("shapes")
        if not isinstance(shapes_payload, list):
            continue
        for sh in shapes_payload:
            if not isinstance(sh, dict):
                continue
            sh_idx = sh.get("index")
            if not isinstance(sh_idx, int) or not (0 <= sh_idx < len(slide.shapes)):
                raise ValueError(f"形状索引不存在：{sh_idx}")
            shape = slide.shapes[sh_idx]
            if "paragraphs" in sh:
                if not (getattr(shape, "has_text_frame", False) and shape.has_text_frame):
                    raise ValueError("该形状不含文本")
                _set_text_frame(shape.text_frame, sh["paragraphs"])
            cells = sh.get("cells")
            if isinstance(cells, list):
                if not (getattr(shape, "has_table", False) and shape.has_table):
                    raise ValueError("该形状不是表格")
                table = shape.table
                for ce in cells:
                    if not isinstance(ce, dict):
                        continue
                    r, c = ce.get("row"), ce.get("col")
                    if not isinstance(r, int) or not isinstance(c, int) or r < 0 or c < 0 \
                            or r >= len(table.rows) or c >= len(table.columns):
                        raise ValueError("表格单元格索引越界")
                    cell = table.cell(r, c)
                    paras = cell.text_frame.paragraphs
                    if paras:
                        _set_pptx_paragraph_text(paras[0], "" if ce.get("value") is None else str(ce.get("value")))
                        for extra in paras[1:]:
                            extra._p.getparent().remove(extra._p)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def pdf_info(path: Path) -> dict:
    import fitz  # PyMuPDF

    try:
        doc = fitz.open(str(path), filetype='pdf')
    except RuntimeError as exc:
        raise ValueError('无法打开 PDF') from exc
    try:
        if doc.needs_pass:
            raise ValueError("PDF 已加密，无法在线预览")
        meta = doc.metadata or {}
        return {
            "pages": int(doc.page_count),
            "title": meta.get("title") or "",
            "encrypted": False,
        }
    finally:
        doc.close()


def render_pdf_page(path: Path, page: int, width: int = 1200) -> bytes:
    """把第 page 页（1 基）按目标像素宽度渲染为 PNG。"""
    import fitz  # PyMuPDF

    _check_size(path)
    if doc_kind(path) != 'pdf':
        raise ValueError('请选择 PDF 文件')
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise ValueError("页码必须从 1 开始")
    try:
        width = int(width)
    except (TypeError, ValueError):
        width = 1200
    width = max(PDF_MIN_WIDTH, min(PDF_MAX_WIDTH, width))
    try:
        doc = fitz.open(str(path), filetype='pdf')
    except RuntimeError as exc:
        raise ValueError('无法打开 PDF') from exc
    try:
        if doc.needs_pass:
            raise ValueError("PDF 已加密，无法在线预览")
        if page > doc.page_count:
            raise ValueError(f"页码超出范围（共 {doc.page_count} 页）")
        pg = doc.load_page(page - 1)
        zoom = min(width / max(float(pg.rect.width), 1.0), 4800 / max(float(pg.rect.height), 1.0))
        pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()
