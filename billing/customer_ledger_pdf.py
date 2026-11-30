import os
from io import BytesIO
from decimal import Decimal
from datetime import datetime
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    KeepTogether,
)
from reportlab.pdfgen import canvas
from .india_time import india_time
from .pdf_generator import NumberedCanvas, with_logo

FONTS_DIR = os.path.join(os.path.dirname(__file__), 'fonts')
FONT, FONT_BOLD = 'Helvetica', 'Helvetica-Bold'


def _register_fonts():
    """Noto Sans (same as the app, includes ₹). Falls back to Helvetica if the files are missing."""
    global FONT, FONT_BOLD
    if FONT == 'BasantSans':
        return
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        pdfmetrics.registerFont(TTFont('BasantSans', os.path.join(FONTS_DIR, 'NotoSans-Regular.ttf')))
        pdfmetrics.registerFont(TTFont('BasantSans-Bold', os.path.join(FONTS_DIR, 'NotoSans-Bold.ttf')))
        FONT, FONT_BOLD = 'BasantSans', 'BasantSans-Bold'
    except Exception:
        pass


def build_daywise(records, max_columns=6):
    """
    Pivot delivery records into the date-wise table for the statement:
        Date | Tea | Coffee | ... | Total ₹
    records: iterable of dicts with delivery_date, product_id, product_name, quantity, amount.
    Products are ordered by total quantity; beyond max_columns they are merged into "Other items".
    Returns {'products': [...], 'rows': [(date, [qty...], amount)], 'totals': ([qty...], amount)} or None.
    """
    records = list(records)
    if not records:
        return None
    qty_by_product, names = {}, {}
    for r in records:
        qty_by_product[r['product_id']] = qty_by_product.get(r['product_id'], 0) + r['quantity']
        names[r['product_id']] = r['product_name']
    ordered = sorted(qty_by_product, key=lambda pid: (-qty_by_product[pid], names[pid]))
    shown = ordered if len(ordered) <= max_columns else ordered[:max_columns - 1]
    has_other = len(shown) < len(ordered)
    columns = [names[pid] for pid in shown] + (['Other items'] if has_other else [])
    index = {pid: i for i, pid in enumerate(shown)}

    days = {}
    for r in records:
        qtys, amount = days.setdefault(r['delivery_date'], ([0] * len(columns), Decimal('0')))
        col = index.get(r['product_id'], len(columns) - 1)
        qtys[col] += r['quantity']
        days[r['delivery_date']] = (qtys, amount + Decimal(str(r['amount'])))

    rows = [(day, qtys, amount) for day, (qtys, amount) in sorted(days.items())]
    totals = ([sum(r[1][i] for r in rows) for i in range(len(columns))], sum((r[2] for r in rows), Decimal('0')))
    return {'products': columns, 'rows': rows, 'totals': totals}


def daywise_table(daywise, width, header_color='#0E6B2C', total_color='#E8F3E5'):
    """PDF table for build_daywise() output. Shared by the customer statement and the bill."""
    _register_fonts()
    base = getSampleStyleSheet()['Normal']

    def style(name, font=FONT, color='#1F2937', align=0):
        return ParagraphStyle(name, parent=base, fontName=font, fontSize=8.5, leading=11,
                              textColor=colors.HexColor(color), alignment=align)

    cell, bold = style('DayCell'), style('DayBold', FONT_BOLD)
    num, num_bold = style('DayNum', align=2), style('DayNumBold', FONT_BOLD, align=2)
    hdr, hdr_num = style('DayHdr', FONT_BOLD, '#FFFFFF'), style('DayHdrNum', FONT_BOLD, '#FFFFFF', 2)

    n = len(daywise['products'])
    date_w, total_w = 24 * mm, 26 * mm
    qty_w = (width - date_w - total_w) / max(n, 1)
    rows = [[Paragraph('Date', hdr)]
            + [Paragraph(escape(name), hdr_num) for name in daywise['products']]
            + [Paragraph('Total ₹', hdr_num)]]
    for day, qtys, amount in daywise['rows']:
        rows.append([Paragraph(f"{day.day}/{day.month}/{day.year}", cell)]
                    + [Paragraph(str(q) if q else '–', num) for q in qtys]
                    + [Paragraph(f"{amount:,.2f}", num_bold)])
    t_qtys, t_amount = daywise['totals']
    rows.append([Paragraph('Total', bold)]
                + [Paragraph(str(q), num_bold) for q in t_qtys]
                + [Paragraph(f"₹{t_amount:,.2f}", num_bold)])
    table = Table(rows, colWidths=[date_w] + [qty_w] * n + [total_w], repeatRows=1)
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(header_color)),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor('#F9FAFB')]),
        ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor(total_color)),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E5E7EB')),
        ('TOPPADDING', (0, 0), (-1, -1), 1.6 * mm),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 1.6 * mm),
    ]))
    return table


def generate_customer_ledger_pdf(customer, period_data: dict) -> bytes:
    """
    Renders professional, formatted A4 PDF for a Customer's Ledger Statement.
    Includes:
      - Customer details (name, phone, address)
      - Billing period date range
      - Invoices table with dates, items, amounts, paid, remaining balance, status
      - Payments table with received date, method, amount, reference number, reversals
      - Credit balance & refund due summary
      - Final ledger summary (Opening balance, Invoiced, Collections, Outstanding)
    """
    _register_fonts()
    buffer = BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=20 * mm,
    )

    styles = getSampleStyleSheet()

    brand_title_style = ParagraphStyle(
        'LedgerBrandTitle',
        parent=styles['Normal'],
        fontName=FONT_BOLD,
        fontSize=22,
        leading=26,
        textColor=colors.HexColor('#0E6B2C'),
    )

    brand_subtitle_style = ParagraphStyle(
        'LedgerBrandSubtitle',
        parent=styles['Normal'],
        fontName=FONT,
        fontSize=9,
        leading=12,
        textColor=colors.HexColor('#6B7280'),
    )

    sec_heading_style = ParagraphStyle(
        'LedgerSectionHeading',
        parent=styles['Normal'],
        fontName=FONT_BOLD,
        fontSize=12,
        leading=16,
        textColor=colors.HexColor('#0E6B2C'),
    )

    cell_style = ParagraphStyle(
        'LedgerCell',
        parent=styles['Normal'],
        fontName=FONT,
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor('#1F2937'),
    )

    cell_bold_style = ParagraphStyle(
        'LedgerCellBold',
        parent=styles['Normal'],
        fontName=FONT_BOLD,
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor('#1F2937'),
    )

    cell_hdr_style = ParagraphStyle(
        'LedgerCellHeader',
        parent=styles['Normal'],
        fontName=FONT_BOLD,
        fontSize=8.5,
        leading=11,
        textColor=colors.white,
    )

    story = []

    # 1. Header Row: Brand Info (Left) + Document Title & Period (Right)
    period_label = period_data.get('period_label', 'Billing Period')
    generated_date_str = datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%d %b %Y, %I:%M %p')  # India time, not server UTC

    header_left = [
        with_logo([
            Paragraph("Basant Foods", brand_title_style),
            Paragraph("Customer statement", brand_subtitle_style),
        ], 96 * mm),
        Spacer(1, 2 * mm),
        Paragraph(f"<b>Customer:</b> {customer.name}", cell_style),
        Paragraph(f"<b>Phone:</b> {customer.phone or 'N/A'}", cell_style),
        Paragraph(f"<b>Address:</b> {customer.address or 'Counter / Walk-in'}", cell_style),
    ]

    header_right = [
        Paragraph("<b>STATEMENT</b>", ParagraphStyle('DocTitle', parent=styles['Normal'], fontName=FONT_BOLD, fontSize=13, alignment=2, textColor=colors.HexColor('#0E6B2C'))),
        Paragraph(f"Period: <b>{period_label}</b>", ParagraphStyle('R1', parent=styles['Normal'], fontName=FONT, fontSize=9, alignment=2, textColor=colors.HexColor('#1F2937'))),
        Paragraph(f"Generated: {generated_date_str}", ParagraphStyle('R2', parent=styles['Normal'], fontName=FONT, fontSize=8, alignment=2, textColor=colors.HexColor('#6B7280'))),
    ]

    header_table = Table(
        [[header_left, header_right]],
        colWidths=[100 * mm, 80 * mm]
    )
    header_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4 * mm),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 4 * mm))

    # 2. Financial Summary Highlights Box
    opening_bal = period_data.get('opening_balance', '0.00')
    total_invoiced = period_data.get('total_invoiced', '0.00')
    total_collections = period_data.get('total_collections', '0.00')
    outstanding_bal = period_data.get('outstanding_balance', '0.00')
    credit_bal = period_data.get('available_credit', '0.00')
    refund_due = period_data.get('refund_due', '0.00')

    summary_cells = [
        [
            Paragraph("<b>Opening Balance</b>", cell_style),
            Paragraph("<b>Total Invoiced</b>", cell_style),
            Paragraph("<b>Total Received</b>", cell_style),
            Paragraph("<b>Outstanding Balance</b>", cell_style),
            Paragraph("<b>Credit Balance</b>", cell_style),
            Paragraph("<b>Refund Due</b>", cell_style),
        ],
        [
            Paragraph(f"₹{opening_bal}", cell_bold_style),
            Paragraph(f"₹{total_invoiced}", cell_bold_style),
            Paragraph(f"₹{total_collections}", cell_bold_style),
            Paragraph(f"<b>₹{outstanding_bal}</b>", ParagraphStyle('Out', parent=cell_bold_style, textColor=colors.HexColor('#DC2626') if Decimal(str(outstanding_bal)) > 0 else colors.HexColor('#059669'))),
            Paragraph(f"₹{credit_bal}", ParagraphStyle('Cred', parent=cell_bold_style, textColor=colors.HexColor('#059669'))),
            Paragraph(f"₹{refund_due}", ParagraphStyle('Ref', parent=cell_bold_style, textColor=colors.HexColor('#D97706') if Decimal(str(refund_due)) > 0 else colors.HexColor('#1F2937'))),
        ]
    ]

    col_w = 180 * mm / 6
    summary_table = Table(summary_cells, colWidths=[col_w] * 6)
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#F9FAFB')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#E5E7EB')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E5E7EB')),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 2.5 * mm),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2.5 * mm),
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 5 * mm))

    # 2b. What was delivered each day (Date | product quantities | Total ₹)
    daywise = period_data.get('daywise')
    if daywise:
        story.append(Paragraph("Deliveries by date", sec_heading_style))
        story.append(Spacer(1, 2 * mm))
        story.append(daywise_table(daywise, doc.width))
        story.append(Spacer(1, 5 * mm))

    # 3. Invoices Section
    story.append(Paragraph("Invoices & Billing History", sec_heading_style))
    story.append(Spacer(1, 2 * mm))

    invoices = period_data.get('invoices', [])
    if not invoices:
        story.append(Paragraph("<i>No invoices recorded for this billing period.</i>", cell_style))
    else:
        inv_headers = ["Date", "Invoice #", "Billing Type", "Grand Total", "Received", "Pending", "Status"]
        inv_col_widths = [26 * mm, 32 * mm, 28 * mm, 25 * mm, 25 * mm, 24 * mm, 20 * mm]

        inv_rows = [[Paragraph(h, cell_hdr_style) for h in inv_headers]]

        for inv in invoices:
            dt_str = india_time(inv['created_at']).strftime('%Y-%m-%d') if inv.get('created_at') else ''
            inv_no = inv.get('invoice_number', f"INV-{inv.get('invoice_id', '')}")
            b_type = (inv.get('billing_type') or 'daily').capitalize()
            tot = f"₹{inv.get('total_bill', '0.00')}"
            rec = f"₹{inv.get('amount_received', '0.00')}"
            pend = f"₹{inv.get('remaining_balance', '0.00')}"
            st = inv.get('status', 'PENDING')

            inv_rows.append([
                Paragraph(dt_str, cell_style),
                Paragraph(inv_no, cell_bold_style),
                Paragraph(b_type, cell_style),
                Paragraph(tot, cell_style),
                Paragraph(rec, cell_style),
                Paragraph(pend, cell_bold_style),
                Paragraph(st, cell_style),
            ])

        inv_table = Table(inv_rows, colWidths=inv_col_widths)
        inv_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0E6B2C')),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F9FAFB')]),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E5E7EB')),
            ('TOPPADDING', (0, 0), (-1, -1), 2 * mm),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2 * mm),
        ]))
        story.append(inv_table)

    story.append(Spacer(1, 5 * mm))

    # 4. Payments & Reversals Section
    story.append(Paragraph("Payment & Collection Records", sec_heading_style))
    story.append(Spacer(1, 2 * mm))

    payments = period_data.get('payments', [])
    if not payments:
        story.append(Paragraph("<i>No payments recorded for this billing period.</i>", cell_style))
    else:
        pm_headers = ["Date & Time", "Payment ID", "Method", "Amount", "Allocated", "Status / Notes"]
        pm_col_widths = [32 * mm, 26 * mm, 24 * mm, 28 * mm, 28 * mm, 42 * mm]

        pm_rows = [[Paragraph(h, cell_hdr_style) for h in pm_headers]]

        for p in payments:
            d_time = india_time(p['received_at']).strftime('%Y-%m-%d %H:%M') if p.get('received_at') else ''
            pid = f"PAY-{p.get('payment_id', '')}"
            mth = (p.get('method') or 'cash').upper()
            amt = f"₹{p.get('amount', '0.00')}"
            alloc = f"₹{p.get('total_allocated', '0.00')}"
            is_rev = p.get('is_reversed', False)

            notes_text = p.get('notes') or ''
            if is_rev:
                notes_text = f"<font color='#DC2626'><b>REVERSED:</b> {p.get('reversal_reason', 'Reversed by owner')}</font>"

            pm_rows.append([
                Paragraph(d_time, cell_style),
                Paragraph(pid, cell_bold_style),
                Paragraph(mth, cell_style),
                Paragraph(amt, cell_bold_style),
                Paragraph(alloc, cell_style),
                Paragraph(notes_text or '—', cell_style),
            ])

        pm_table = Table(pm_rows, colWidths=pm_col_widths)
        pm_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0E6B2C')),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F9FAFB')]),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E5E7EB')),
            ('TOPPADDING', (0, 0), (-1, -1), 2 * mm),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2 * mm),
        ]))
        story.append(pm_table)

    # Build document with 2-pass NumberedCanvas
    doc.build(story, canvasmaker=NumberedCanvas)
    return buffer.getvalue()
