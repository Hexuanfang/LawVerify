"""用仓库现有 python-docx 生成虚构原件；原型不读取真实客户材料。"""
from pathlib import Path
import argparse
import json
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description='生成青屿设备虚构案卷原件')
parser.add_argument('--output', type=Path, default=ROOT / 'public' / 'fixtures')
OUTPUT = parser.parse_args().output.resolve()
OUTPUT.mkdir(parents=True, exist_ok=True)
MAIN = json.loads((ROOT / 'src/data/demo.json').read_text(encoding='utf-8'))


def style_document():
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.27), Inches(11.69)
    section.top_margin = section.bottom_margin = Inches(.72)
    section.left_margin = section.right_margin = Inches(.62)
    normal = doc.styles['Normal']
    normal.font.name = 'SimSun'
    normal.font.size = Pt(15)
    normal.element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), '宋体')
    normal.paragraph_format.line_spacing = 1.6
    normal.paragraph_format.space_after = Pt(7)
    return doc


def title(doc, value):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(18)
    run = p.add_run(value)
    run.bold = True
    run.font.size = Pt(27)


def paragraph(doc, value, *, heading=False, indent=False):
    p = doc.add_paragraph(value)
    if indent:
        p.paragraph_format.first_line_indent = Pt(26)
    if heading:
        p.paragraph_format.space_before = Pt(8)
        p.runs[0].bold = True


def docx_material(material):
    doc = style_document()
    title(doc, material['title'])
    for i, lines in enumerate(material['pages']):
        if i:
            doc.add_page_break()
        if material['id'] == 'delivery' and i == 1:
            table = doc.add_table(rows=0, cols=2)
            table.style = 'Table Grid'
            for line in lines:
                cells = table.add_row().cells
                label, _, value = line.partition('：')
                cells[0].text, cells[1].text = label, value
        else:
            for line in lines:
                paragraph(doc, line)
    doc.save(OUTPUT / material['asset'])


def pdf_material(material):
    # 虚构的 PDF 以扫描件形式生成，避免跨平台依赖未嵌入的特定 CJK 字体。
    # 这是创建示例原件，不是对任何导入的真实 PDF 进行转换。
    candidates=[Path('C:/Windows/Fonts/msyh.ttc'),Path('/System/Library/Fonts/PingFang.ttc'),
                Path('/System/Library/Fonts/Supplemental/Songti.ttc')]
    family=next((path for path in candidates if path.exists()),None)
    if family is None:
        raise RuntimeError('生成示例扫描件需要本机中文字体。')
    image=Image.new('RGB',(1240,1754),'#ffffff')
    draw=ImageDraw.Draw(image)
    display=ImageFont.truetype(str(family),50)
    body=ImageFont.truetype(str(family),31)
    note=ImageFont.truetype(str(family),22)
    draw.text((620,154),material['title'],font=display,fill='#202227',anchor='mt')
    draw.text((110,235),'虚构示例 · 原始材料',font=note,fill='#596270')
    draw.line((110,284,1130,284),fill='#8b95a4',width=2)
    y=340
    for line in material['pages'][0]:
        draw.text((110,y),line,font=body,fill='#202227')
        y+=76
    draw.line((110,y+20,1130,y+20),fill='#c8cdd5',width=2)
    draw.text((620,1620),'第 1 页',font=note,fill='#667085',anchor='mm')
    image.save(OUTPUT / material['asset'],format='PDF',resolution=150)


def make_case(record):
    doc = style_document()
    title(doc, '民事起诉状')
    paragraph(doc, '原告：青屿设备有限公司')
    paragraph(doc, '被告：澄川工程有限公司')
    paragraph(doc, '事实与理由', heading=True)
    last = None
    for item in record['items']:
        if last != item['section']:
            paragraph(doc, item['section'], heading=True)
            last = item['section']
        paragraph(doc, item['text'], indent=True)
    doc.save(OUTPUT / record['documents'][0]['asset'])
    for material in record['materials']:
        (docx_material if material['kind'] == 'docx' else pdf_material)(material)


def make_opinion():
    doc = style_document()
    title(doc, '代理意见')
    paragraph(doc, '青屿设备有限公司诉澄川工程有限公司买卖合同纠纷')
    paragraph(doc, '一、合同订立及履行', heading=True)
    paragraph(doc, '双方于 2025 年 3 月 4 日签订《设备采购合同》，约定采购工业循环泵两台，合同总价为人民币 186,000 元。', indent=True)
    paragraph(doc, '供货验收单载明被告于 2025 年 3 月 18 日签收并验收合格。', indent=True)
    paragraph(doc, '二、付款条件与逾期损失', heading=True)
    paragraph(doc, '合同约定设备验收合格并收到等额发票后 30 日内付款；发票签收记录载明财务部于 2025 年 3 月 20 日签收。', indent=True)
    paragraph(doc, '关于逾期付款损失，应结合实际付款情况、付款条件及计算依据依法核对。', indent=True)
    doc.save(OUTPUT / 'agent-opinion.docx')


make_case(MAIN)
make_opinion()
print('Generated main demo originals:', len(MAIN['documents']) + len(MAIN['materials']) + 1)
