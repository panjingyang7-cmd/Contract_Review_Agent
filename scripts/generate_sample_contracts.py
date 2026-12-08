"""Create fictional DOCX contracts for local review-agent acceptance testing."""
from pathlib import Path
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor
from docx.oxml.ns import qn


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "samples"
OUT.mkdir(exist_ok=True)

CONTRACTS = [
    {
        "filename": "采购设备合同_测试样本.docx",
        "title": "采购设备合同 测试样本",
        "intro": "甲方为虚构采购企业，乙方为虚构设备供应商。双方拟就办公设备采购、交付与验收作出约定。本文件仅供商务合同辅助审阅平台测试，不用于签署或实际交易。",
        "parties": ["甲方：星河示例科技有限公司（虚构）", "乙方：远山示例设备有限公司（虚构）"],
        "sections": [
            ("第一条 采购标的", "甲方向乙方采购办公终端一百台，单价人民币二千元，合同总价人民币二十万元。设备型号和配置以双方确认的附件清单为准；附件清单在本测试样本中未提供。"),
            ("第二条 付款安排", "甲方应在本合同签署后三个工作日内支付全部合同价款。乙方未能交付或交付不符合约定时，已支付款项一律不予退还。"),
            ("第三条 交付方式", "乙方应在适当时间将设备送至甲方指定地点。具体交付日期由乙方另行通知，甲方不得以交付时间变化为由拒收。运输费用由甲方承担。"),
            ("第四条 验收", "甲方应在设备到达后一个工作日内完成全部验收。甲方未在该期限内提出书面异议的，视为全部设备符合合同约定；此后不得主张数量、质量或配置问题。"),
            ("第五条 保密", "双方对履行合同中获悉的商业秘密承担保密义务，未经对方书面同意不得向第三方披露。依法需要披露的，应在允许范围内提前通知对方。"),
            ("第六条 违约责任", "乙方因迟延交付、质量不符或其他违约行为承担的全部赔偿责任，最高不超过合同总价的百分之一。甲方违约时应赔偿乙方因此发生的一切损失，金额不设上限。"),
            ("第七条 争议解决", "双方因履行本合同发生争议，应先友好协商；协商不成的，向乙方住所地有管辖权的人民法院提起诉讼。"),
        ],
    },
    {
        "filename": "产品销售合同_测试样本.docx",
        "title": "产品销售合同 测试样本",
        "intro": "甲方为虚构产品销售企业，乙方为虚构购买企业。双方拟就软件设备销售及后续支持作出约定。本文件仅供商务合同辅助审阅平台测试，不用于签署或实际交易。",
        "parties": ["甲方：青禾示例信息有限公司（虚构）", "乙方：海岚示例商贸有限公司（虚构）"],
        "sections": [
            ("第一条 产品与价格", "甲方向乙方销售数据采集终端五十台，单价人民币四千元，合同总价人民币二十万元。产品规格以甲方交付时提供的说明书为准。"),
            ("第二条 交付与风险", "甲方应于合同生效后十五个工作日内将产品送至乙方指定仓库。产品交付时，所有权与毁损灭失风险立即转移给乙方。"),
            ("第三条 验收与付款", "乙方收到产品后进行验收，但验收期限由乙方根据内部流程自行决定。乙方出具书面验收证明之日起九十日内付款；乙方未出具证明的，付款期限顺延且不承担迟延付款责任。"),
            ("第四条 订单取消", "乙方可在任何时间单方取消全部或部分订单，无须说明理由，也无须补偿甲方已采购的材料、生产成本或运输费用。甲方不得单方解除本合同。"),
            ("第五条 质量保证", "甲方保证产品交付时能够正常开机。乙方提出的其他质量问题，由双方另行协商。甲方应无条件承担乙方因产品使用产生的全部间接损失。"),
            ("第六条 保密", "甲方对乙方提供的价格、客户名单和技术资料承担永久保密义务。乙方对甲方提供的技术资料不承担保密义务。"),
            ("第七条 争议处理", "双方发生争议时先进行协商。协商未果后的具体处理方式由乙方单方决定。"),
        ],
    },
    {
        "filename": "技术服务合同_测试样本.docx",
        "title": "技术服务合同 测试样本",
        "intro": "甲方为虚构委托企业，乙方为虚构技术服务商。双方拟就系统维护与数据处理服务作出约定。本文件仅供商务合同辅助审阅平台测试，不用于签署或实际交易。",
        "parties": ["甲方：林川示例制造有限公司（虚构）", "乙方：云桥示例技术有限公司（虚构）"],
        "sections": [
            ("第一条 服务内容", "乙方为甲方提供信息系统维护及数据整理服务。具体工作范围、交付成果、服务级别和响应时间由乙方根据实际情况确定；双方未另附服务清单。"),
            ("第二条 服务期限与费用", "服务期限为十二个月，自双方签署之日起计算。甲方按月支付服务费人民币五万元。乙方可根据经营需要随时提高服务费，调整通知发出后即生效。"),
            ("第三条 转委托", "乙方可将全部或部分服务转交任何第三方实施，无须取得甲方同意。因第三方行为产生的问题由甲方自行与第三方协商解决。"),
            ("第四条 数据与保密", "乙方可复制、留存并用于其他项目的优化目的处理甲方业务数据。双方未约定数据保留期限、删除方式或发生泄露后的通知程序。双方对对方的商业秘密承担保密义务。"),
            ("第五条 知识产权", "服务过程中形成的程序、文档、模型和其他成果，其权利归属由双方在项目结束后另行协商。协商期间，乙方可以自行许可第三方使用相关成果。"),
            ("第六条 合同解除与续期", "乙方可提前一天通知甲方解除合同，甲方不得提前解除。服务期届满后自动续期十二个月；甲方如不同意，应在期满前九十日书面通知乙方。"),
            ("第七条 责任承担", "乙方对任何服务中断、数据损失或交付迟延均不承担赔偿责任。甲方因使用服务引起的任何索赔和费用，应全额赔偿乙方，金额不设上限。"),
            ("第八条 争议解决", "双方先通过协商解决争议；协商不成的，向合同签署地有管辖权的人民法院提起诉讼。合同签署地为虚构的甲方所在地。"),
        ],
    },
]


def build(item):
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.top_margin = section.bottom_margin = Inches(0.55)
    section.left_margin = section.right_margin = Inches(0.9)
    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = RGBColor(30, 37, 45)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    normal.paragraph_format.space_after = Pt(3)
    normal.paragraph_format.line_spacing = 1.1
    title_style = doc.styles["Title"]
    title_style.font.name = "Microsoft YaHei"
    title_style.font.size = Pt(18)
    title_style.font.bold = True
    title_style.font.color.rgb = RGBColor(0, 0, 0)
    title_style._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    title_style.paragraph_format.space_after = Pt(8)
    title_borders = title_style._element.get_or_add_pPr().find(qn("w:pBdr"))
    if title_borders is not None:
        title_style._element.get_or_add_pPr().remove(title_borders)
    title = doc.add_paragraph(style="Title")
    title.add_run(item["title"])
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    notice = doc.add_paragraph("虚构文本 仅用于平台功能测试 不用于实际签署")
    notice.alignment = WD_ALIGN_PARAGRAPH.CENTER
    notice.runs[0].font.size = Pt(9)
    notice.runs[0].font.color.rgb = RGBColor(100, 108, 118)
    doc.add_paragraph(item["intro"])
    for party in item["parties"]:
        paragraph = doc.add_paragraph(party)
        paragraph.runs[0].bold = True
    for heading, body in item["sections"]:
        h = doc.add_paragraph(heading, style="Heading 2")
        h.paragraph_format.keep_with_next = True
        h.paragraph_format.space_before = Pt(5)
        h.paragraph_format.space_after = Pt(2)
        for run in h.runs:
            run.font.name = "Microsoft YaHei"
            run.font.size = Pt(11.5)
            run.font.color.rgb = RGBColor(30, 37, 45)
        doc.add_paragraph(body)
    footer = section.footer.paragraphs[0]
    footer.text = "测试样本  请勿用于签署"
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for run in footer.runs:
        run.font.size = Pt(8)
        run.font.color.rgb = RGBColor(120, 128, 138)
    doc.save(OUT / item["filename"])


if __name__ == "__main__":
    for contract in CONTRACTS:
        build(contract)
