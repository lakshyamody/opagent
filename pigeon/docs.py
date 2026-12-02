"""Invoice + operations agreement PDFs for a won client."""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.lib import colors

TPL = Path(__file__).resolve().parent.parent / "templates"


def _doc(path: Path):
    return SimpleDocTemplate(str(path), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm)


def invoice(billing: dict, client: dict, plan: str, number: str, out_dir: Path) -> Path:
    """plan is a key of billing['plans'], e.g. 'starter' -> {'name':..., 'amount':50}"""
    p = billing["plans"][plan]
    cur = billing.get("currency", "USD")
    amt = float(p["amount"])
    tax_rate = float(billing.get("tax_rate", 0))
    tax = round(amt * tax_rate, 2)
    total = amt + tax
    today = date.today()
    due = today + timedelta(days=int(billing.get("due_days", 7)))
    ss = getSampleStyleSheet()
    out = out_dir / f"Pigeon Invoice {number}.pdf"
    story = [Paragraph(f"<b>{billing['entity']}</b>", ss["Title"]),
             Paragraph(billing.get("address", "").replace("\n", "<br/>"), ss["Normal"])]
    if billing.get("tax_id"):
        story.append(Paragraph(f"{billing.get('tax_label', 'GSTIN')}: {billing['tax_id']}", ss["Normal"]))
    story += [Spacer(1, 8 * mm), Paragraph(f"<b>Invoice {number}</b>", ss["Heading2"]),
              Paragraph(f"Date: {today:%d %b %Y}<br/>Due: {due:%d %b %Y}", ss["Normal"]), Spacer(1, 5 * mm),
              Paragraph(f"<b>Billed to</b><br/>{client['company'] or client['name']}<br/>{client['name']}<br/>{client.get('email', '')}", ss["Normal"]),
              Spacer(1, 6 * mm)]
    rows = [["Description", "Amount"], [f"{p['name']} ({billing.get('period', 'monthly')})", f"{cur} {amt:,.2f}"]]
    if tax:
        rows.append([f"{billing.get('tax_label_line', 'Tax')} ({tax_rate * 100:.0f}%)", f"{cur} {tax:,.2f}"])
    rows.append(["Total", f"{cur} {total:,.2f}"])
    t = Table(rows, colWidths=[120 * mm, 45 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F3F3F3")), ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D9D9D9")),
                           ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"), ("ALIGN", (1, 0), (1, -1), "RIGHT")]))
    story += [t, Spacer(1, 8 * mm), Paragraph("<b>How to pay</b><br/>" + billing.get("payment", "").replace("\n", "<br/>"), ss["Normal"])]
    _doc(out).build(story)
    return out


def agreement(billing: dict, client: dict, plan: str, out_dir: Path) -> Path:
    raw = (TPL / "agreement.md").read_text()
    p = billing["plans"][plan]
    vals = {"ENTITY": billing["entity"], "CLIENT_COMPANY": client["company"] or client["name"], "CLIENT_NAME": client["name"],
            "PLAN": p["name"], "PLAN_INCLUDES": p.get("includes", ""), "PRICE": f"{billing.get('currency', 'USD')} {float(p['amount']):,.2f}",
            "DATE": f"{date.today():%d %B %Y}", "NOTICE_DAYS": str(billing.get("notice_days", 7))}
    for k, v in vals.items():
        raw = raw.replace("{{" + k + "}}", v)
    ss = getSampleStyleSheet()
    story = []
    for block in raw.strip().split("\n\n"):
        b = block.strip()
        b = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", b).replace("\n", "<br/>")
        if b.startswith("# "):
            story.append(Paragraph(b[2:], ss["Title"]))
        elif b.startswith("## "):
            story.append(Paragraph(b[3:], ss["Heading3"]))
        else:
            story.append(Paragraph(b, ss["Normal"]))
        story.append(Spacer(1, 3 * mm))
    out = out_dir / f"Pigeon Agreement - {vals['CLIENT_COMPANY']}.pdf"
    _doc(out).build(story)
    return out
