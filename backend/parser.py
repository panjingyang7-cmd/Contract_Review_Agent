from io import BytesIO
import fitz
from docx import Document


class ParseError(ValueError):
    pass


def parse_document(data: bytes, filename: str) -> list[dict]:
    if not data:
        raise ParseError("文件为空")
    out: list[dict] = []
    try:
        if filename.lower().endswith(".pdf"):
            with fitz.open(stream=data, filetype="pdf") as pdf:
                for page_no, page in enumerate(pdf, 1):
                    # Blocks preserve page and a stable reading order for text PDFs.
                    for block in page.get_text("blocks", sort=True):
                        if block[6] != 0:
                            continue
                        value = block[4].strip()
                        if value:
                            out.append({"locator": f"第{page_no}页", "text": value})
        elif filename.lower().endswith(".docx"):
            doc = Document(BytesIO(data))
            for number, paragraph in enumerate(doc.paragraphs, 1):
                if paragraph.text.strip():
                    out.append({"locator": f"第{number}段", "text": paragraph.text.strip()})
            for table_no, table in enumerate(doc.tables, 1):
                for row_no, row in enumerate(table.rows, 1):
                    value = " | ".join(cell.text.strip() for cell in row.cells)
                    if value.strip(" |"):
                        out.append({"locator": f"表{table_no}第{row_no}行", "text": value})
        else:
            raise ParseError("仅支持 PDF 和 DOCX")
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError("文件损坏或无法解析") from exc
    if sum(len(item["text"]) for item in out) < 80:
        raise ParseError("文本不足，可能是扫描版 PDF；首版暂不支持 OCR")
    return out
