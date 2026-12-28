"""PDF-выгрузка утверждённой сметы в формате A4."""
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from dates import moscow_time
from finance import CATEGORIES, rub

FONT = 'DejaVuSans'
pdfmetrics.registerFont(TTFont(FONT, str(Path(__file__).parent / 'fonts' / 'DejaVuSans.ttf')))


def render_pdf(entry, version, items):
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=landscape(A4), leftMargin=30, rightMargin=30,
                            topMargin=36, bottomMargin=38, title='Утверждённая смета GrantDesk')
    normal = ParagraphStyle('Normal', fontName=FONT, fontSize=9, leading=13, splitLongWords=True)
    heading = ParagraphStyle('Heading', parent=normal, fontSize=21, leading=28, textColor=colors.HexColor('#16365d'))
    label = ParagraphStyle('Label', parent=normal, textColor=colors.white)
    story = [Paragraph('Утверждённая смета', heading), Spacer(1, 10)]
    for text in (f'Конкурс: {entry["contest"]}', f'Проект: {entry["title"]}', f'Участник: {entry["student"]}',
                 f'Заявка №{entry["id"]} · версия сметы №{version["id"]} · Утверждена {moscow_time(version["reviewed_at"])}'):
        story.append(Paragraph(escape(text), normal))
    story.append(Spacer(1, 13))
    rows = [[Paragraph(s, label) for s in ('Категория', 'Статья', 'Кол-во', 'Цена, ₽', 'План, ₽', 'Обоснование и источник')]]
    for item in items:
        columns = (
            CATEGORIES[item['category']], item['title'], str(item['quantity']),
            rub(item['unit_price']), rub(item['quantity'] * item['unit_price']),
            f'{item["justification"]} · {item["source_url"]}',
        )
        rows.append([Paragraph(escape(value), normal) for value in columns])
    table = Table(rows, colWidths=(114, 139, 43, 74, 91, 318), repeatRows=1, hAlign='LEFT')
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#16365d')),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f0f4f9')]),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LINEBELOW', (0, 1), (-1, -1), .25, colors.HexColor('#d2dbe5')),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
    ]))
    total = sum(item['unit_price'] * item['quantity'] for item in items)
    story.extend([table, Spacer(1, 14), Paragraph(f'Итого: {rub(total)}', normal), Spacer(1, 18),
                  Paragraph('Координатор ____________________     Участник ____________________', normal), Spacer(1, 8),
                  Paragraph('Выгрузка из GrantDesk для внутреннего согласования.', normal)])

    def footer(canvas, document):
        canvas.setFont(FONT, 8)
        canvas.setFillColor(colors.HexColor('#526981'))
        canvas.drawString(30, 20, 'GrantDesk · Смета проекта')
        canvas.drawRightString(document.pagesize[0] - 30, 20, str(document.page))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()
