"""Reference invoice (PRD AC11, architecture §4.5) shared by the console's Extract panel and the
tests, so the demo text and the expected result can never drift apart."""

SAMPLE_INVOICE_TEXT = """Invoice number: INV-2026-1101
Vendor: Bluebird Office Supplies Pvt Ltd
Date: 3 November 2026
Currency: INR

Items:
- Printer paper A4 (500 sheets): 20 x 280
- Whiteboard markers (box of 10): 5 x 450

Subtotal: 7850
GST 18%: 1413
Total: 9263
"""

SAMPLE_INVOICE_DATA = {
    "invoiceNumber": "INV-2026-1101",
    "vendorName": "Bluebird Office Supplies Pvt Ltd",
    "invoiceDate": "2026-11-03",
    "currency": "INR",
    "lineItems": [
        {"description": "Printer paper A4 (500 sheets)", "quantity": 20, "unitPrice": 280},
        {"description": "Whiteboard markers (box of 10)", "quantity": 5, "unitPrice": 450},
    ],
    "subtotal": 7850,
    "tax": 1413,
    "total": 9263,
}
