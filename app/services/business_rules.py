"""Business-rule checks on a schema-valid invoice (ADR-0008).

Schema-valid is not the same as correct: a model can return perfectly shaped JSON with
plausible-but-wrong numbers. These are REPORTED as warnings, never repaired and never a failure.
"""

from app.schemas.extract import Invoice

TOLERANCE = 0.01  # currency rounding


def check_invoice(invoice: Invoice) -> list[str]:
    warnings: list[str] = []
    line_sum = sum(item.quantity * item.unit_price for item in invoice.line_items)
    if abs(line_sum - invoice.subtotal) > TOLERANCE:
        warnings.append(
            f"Subtotal {invoice.subtotal:.2f} does not equal the sum of line items {line_sum:.2f}"
        )
    expected_total = invoice.subtotal + invoice.tax
    if abs(expected_total - invoice.total) > TOLERANCE:
        warnings.append(
            f"Total {invoice.total:.2f} does not equal subtotal + tax {expected_total:.2f}"
        )
    return warnings
