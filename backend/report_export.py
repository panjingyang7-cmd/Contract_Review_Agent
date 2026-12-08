"""Render saved, legally reviewed content as a Word report without model calls."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import re
from urllib.parse import quote

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

TEMPLATE_VERSION = "1"
MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
LEVELS = {"high": "高风险", "medium": "中风险", "low": "低风险"}
STATES = {"confirmed": "已确认", "modified": "已修改", "rejected": "已驳回"}
TYPES = {"general": "通用合同", "purchase": "采购合同", "sales": "销售合同"}
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def clean(value):
    return INVALID_XML.sub("", str(value if value is not None else ""))


def filename(title):
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", clean(title)).strip(" .")[:80]
    return (title or "合同") + "_最终审阅报告.docx"


def disposition(title):
    return 'attachment; filename="contract-review.docx"; filename*=UTF-8\'\'' + quote(filename(title), safe="")


def date_text(value):
    if not value:
        return "未记录"
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S") + " 北京时间"


def _field(paragraph, instruction):
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), instruction)
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "1"
    run.append(text)
    field.append(run)
    paragraph._p.append(field)


def _label(doc, label, value):
    p = doc.add_paragraph()
    p.add_run(label + "：").bold = True
    p.add_run(clean(value) or "未记录")
    return p


def _table(doc, headers, rows, widths):
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    for col, width in zip(table.columns, widths):
        col.width = Cm(width)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        item = OxmlElement("w:" + edge)
        for key, value in (("val", "single"), ("sz", "4"), ("color", "D9D9D9")):
            item.set(qn("w:" + key), value)
        borders.append(item)
    table._tbl.tblPr.append(borders)
    margin = OxmlElement("w:tblCellMar")
    for side in ("top", "bottom", "left", "right"):
        item = OxmlElement("w:" + side)
        item.set(qn("w:w"), "100"); item.set(qn("w:type"), "dxa")
        margin.append(item)
    table._tbl.tblPr.append(margin)
    for index, values in enumerate([headers, *rows]):
        row = table.rows[0] if index == 0 else table.add_row()
        if index == 0:
            repeat = OxmlElement("w:tblHeader"); row._tr.get_or_add_trPr().append(repeat)
        for cell, value, width in zip(row.cells, values, widths):
            cell.width = Cm(width)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.space_before = Pt(2)
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(clean(value)); run.bold = index == 0
            if index == 0:
                shade = OxmlElement("w:shd"); shade.set(qn("w:fill"), "E8EDF2")
                cell._tc.get_or_add_tcPr().append(shade)
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def _finding(doc, index, finding, rejected=False):
    category = clean(finding["category"])
    suffix = "已驳回" if rejected else LEVELS.get(finding["severity"], clean(finding["severity"]))
    doc.add_heading(f"{index} {category} {suffix}", level=2)
    _label(doc, "条目编号", finding["id"]).paragraph_format.keep_with_next = True
    if not rejected:
        _label(doc, "处理状态", STATES.get(finding["status"], finding["status"])).paragraph_format.keep_with_next = True
    _label(doc, "原文位置", finding.get("locator") or "未定位到条款").paragraph_format.keep_with_next = True
    _label(doc, "合同原文", finding.get("quote") or "未保存可核验的原文摘录")
    _label(doc, "原发现说明" if rejected else "风险说明", finding["reason"])
    _label(doc, "原修改建议" if rejected else "修改建议", finding["suggestion"])
    _label(doc, "法务备注", finding.get("reviewer_note") or "未填写")
    if finding.get("needs_verification"):
        doc.add_paragraph("核实提示：该条目保留待人工核实标记，请结合原合同及法务意见使用。")
    refs = finding.get("rule_refs") or []
    for ref in refs:
        _label(doc, "采用检查项", f"{ref.get('category', '')} 版本 {ref.get('version', '未记录')}　{ref.get('instruction', '')}")
    if not refs:
        doc.add_paragraph("检查项依据：未关联可核验的检查项。")
    for number, source in enumerate(finding.get("evidence") or [], 1):
        _label(doc, f"知识来源 {number}", f"{source.get('title', '未记录')}　版本 {source.get('version', '未记录')}　{source.get('locator', '未定位')}")
        _label(doc, "来源编号", f"文档 {source.get('document_id', '未记录')}　片段 {source.get('chunk_id', '未记录')}")
        _label(doc, "依据摘录", source.get("text") or "未保存摘录")
    if not finding.get("evidence"):
        doc.add_paragraph("知识材料依据：未关联可核验的知识来源。")


def build_report(report, *, reviewer_email, contract_sha256):
    """report follows review_json's published view, with rejected items separate."""
    if report["status"] != "published":
        raise ValueError("仅可导出已发布报告")
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin, section.bottom_margin = Cm(2), Cm(2)
    section.left_margin, section.right_margin = Cm(2.2), Cm(2.2)
    section.header_distance, section.footer_distance = Cm(.9), Cm(.9)
    for name, size in (("Normal", 11), ("Title", 22), ("Subtitle", 14), ("Heading 1", 15), ("Heading 2", 12)):
        style = doc.styles[name]
        style.font.name = "Calibri"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.font.italic = False
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn("w:" + key), None)
        fonts.set(qn("w:eastAsia"), "宋体")
        for tag in ("w:pBdr", "w:numPr"):
            for node in list(style.element.get_or_add_pPr().findall(qn(tag))):
                node.getparent().remove(node)
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.widow_control = True
        style.paragraph_format.line_spacing = 1.18
    doc.styles["Normal"].paragraph_format.keep_with_next = False
    # Preserve readable multi-page paragraphs rather than pinning long risks to one page.
    doc.styles["Normal"].paragraph_format.keep_together = False
    doc.core_properties.title = "合同审阅报告"
    doc.core_properties.subject = clean(report["title"])
    doc.core_properties.author = "商务合同辅助审阅平台"
    doc.core_properties.last_modified_by = "商务合同辅助审阅平台"
    header = section.header.paragraphs[0]
    header.add_run("商务合同辅助审阅平台").font.size = Pt(9)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run("第 "); _field(footer, "PAGE")
    footer.add_run(" 页　共 "); _field(footer, "NUMPAGES"); footer.add_run(" 页")
    doc.add_paragraph("合同审阅报告", "Title")
    doc.add_paragraph(clean(report["title"]), "Subtitle")
    doc.add_paragraph(f"本报告汇总法务已发布的合同审阅意见。{report['summary']}"
                      "请结合原合同和引用材料核对具体意见；报告用于辅助审阅，不自动决定合同是否签署。")
    doc.add_heading("报告基本信息", 1)
    for label, value in (("报告编号", report["id"]), ("合同编号", report["contract_id"]),
            ("合同类型", TYPES.get(report["contract_type"], report["contract_type"])),
            ("我方立场", report["party"]), ("发布法务账号", reviewer_email or "未记录"),
            ("发布时间", date_text(report.get("published_at"))), ("原合同文件 SHA256", contract_sha256),
            ("导出模板版本", TEMPLATE_VERSION)):
        _label(doc, label, value)
    doc.add_heading("风险概览", 1)
    counts = report["risk_counts"]
    _table(doc, ["高风险", "中风险", "低风险"], [[counts[k] for k in ("high", "medium", "low")]], [5.53, 5.53, 5.54])
    doc.add_paragraph("上述数量仅统计法务已确认或修改的条目。驳回记录在附录单独列出。")
    doc.add_heading("合同要素", 1)
    facts = report.get("facts") or {}
    for key, label in (("parties", "合同主体"), ("subject", "合同标的"), ("amount", "合同金额"), ("term", "履行期限")):
        _label(doc, label, facts.get(key) or "未提取")
    doc.add_heading("法务确认的风险意见", 1).paragraph_format.page_break_before = True
    if not report["findings"]:
        doc.add_paragraph("本次已发布报告没有法务确认的风险条目；这不等同于保证合同不存在风险。")
    for index, finding in enumerate(report["findings"], 1):
        _finding(doc, index, finding)
    doc.add_heading("附录 已驳回的发现", 1)
    doc.add_paragraph("本附录仅用于追溯复核过程，以下条目不作为最终风险意见，也不计入风险数量。")
    if not report["rejected_findings"]:
        doc.add_paragraph("本次报告没有已驳回的发现。")
    for index, finding in enumerate(report["rejected_findings"], 1):
        _finding(doc, index, finding, rejected=True)
    doc.add_heading("报告使用说明", 1)
    doc.add_paragraph("内容来自本次已发布的法务审阅记录与保存的来源版本，导出时未重新调用大模型。"
                      "Word 文件可被下载者编辑；如需核对，请以平台报告编号对应的记录为准。"
                      "本文件不包含原合同的 Word 修订痕迹。")
    output = BytesIO(); doc.save(output)
    return output.getvalue()
