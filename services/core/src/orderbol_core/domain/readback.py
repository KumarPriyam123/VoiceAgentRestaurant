"""Read-back text: what the guest must hear before an order is placed (I3).

The read-back lists every line with quantity and options, then the total. The
guest's note is quoted as data; it never changes what the text says otherwise.
"""

from __future__ import annotations

from collections.abc import Sequence

from orderbol_core.domain.pricing import PricedLine, Totals


def format_inr(paise: int) -> str:
    """``₹1,23,456.50`` style (Indian digit grouping); whole rupees drop the paise."""
    if paise < 0:
        return "-" + format_inr(-paise)
    rupees, rest = divmod(paise, 100)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join([*groups, tail])
    return f"₹{digits}" if rest == 0 else f"₹{digits}.{rest:02d}"


def _line(line: PricedLine, hindi: bool) -> str:
    name = line.item.name_hi if hindi else line.item.name_en
    text = f"{line.qty} {name}"
    if line.options:
        names = ", ".join(o.name_hi if hindi else o.name_en for o in line.options)
        text += f" ({names})"
    return text


def text_en(lines: Sequence[PricedLine], totals: Totals, note: str | None) -> str:
    return _latin("Your order", "Shall I place the order?", lines, totals, note)


def text_hinglish(lines: Sequence[PricedLine], totals: Totals, note: str | None) -> str:
    """For a guest who mixes both: dish names and amounts are the same words in either."""
    return _latin("Aapka order", "Kya main order place kar doon?", lines, totals, note)


def _latin(
    opening: str, question: str, lines: Sequence[PricedLine], totals: Totals, note: str | None
) -> str:
    parts = [f"{opening}: " + "; ".join(_line(line, False) for line in lines) + "."]
    if note:
        parts.append(f"Note: “{note}”.")
    money = [f"Subtotal {format_inr(totals.subtotal_paise)}"]
    if totals.packaging_paise:
        money.append(f"packaging {format_inr(totals.packaging_paise)}")
    money.append(f"GST {format_inr(totals.tax_paise)}")
    parts.append(", ".join(money) + ".")
    parts.append(f"Total {format_inr(totals.total_paise)}.")
    parts.append(question)
    return " ".join(parts)


def text_hi(lines: Sequence[PricedLine], totals: Totals, note: str | None) -> str:
    parts = ["आपका ऑर्डर: " + "; ".join(_line(line, True) for line in lines) + "।"]
    if note:
        parts.append(f"नोट: “{note}”।")
    money = [f"सबटोटल {format_inr(totals.subtotal_paise)}"]
    if totals.packaging_paise:
        money.append(f"पैकेजिंग {format_inr(totals.packaging_paise)}")
    money.append(f"GST {format_inr(totals.tax_paise)}")
    parts.append(", ".join(money) + "।")
    parts.append(f"कुल {format_inr(totals.total_paise)}।")
    parts.append("क्या मैं ऑर्डर कर दूँ?")
    return " ".join(parts)
