"""Order state table, order numbers and read-back text."""

import uuid
from datetime import date

import pytest

from orderbol_core.api.models import TransitionIn
from orderbol_core.domain.orders import TRANSITIONS, can_transition, order_number
from orderbol_core.domain.pricing import ItemSpec, OptionSpec, PricedLine, Totals
from orderbol_core.domain.readback import format_inr, text_en, text_hi, text_hinglish
from orderbol_core.schema import ORDER_STATUSES


def test_transition_table_covers_every_status() -> None:
    assert set(TRANSITIONS) == set(ORDER_STATUSES)
    for targets in TRANSITIONS.values():
        assert targets <= set(ORDER_STATUSES)


def test_api_accepts_exactly_the_known_statuses() -> None:
    field = TransitionIn.model_fields["to"]
    assert set(field.annotation.__args__) == set(ORDER_STATUSES)  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("current", "target", "ok"),
    [
        ("placed", "accepted", True),
        ("placed", "cancelled", True),
        ("accepted", "preparing", True),
        ("accepted", "cancelled", True),
        ("preparing", "ready", True),
        ("ready", "completed", True),
        ("preparing", "cancelled", False),
        ("placed", "ready", False),
        ("completed", "placed", False),
        ("cancelled", "accepted", False),
        ("placed", "placed", False),
    ],
)
def test_transitions(current: str, target: str, ok: bool) -> None:
    assert can_transition(current, target) is ok


def test_order_number_format() -> None:
    assert order_number("CC", date(2026, 12, 6), 7) == "CC-261206-007"
    assert order_number("CC", date(2026, 12, 6), 1234) == "CC-261206-1234"
    with pytest.raises(ValueError, match="starts at 1"):
        order_number("CC", date(2026, 12, 6), 0)


@pytest.mark.parametrize(
    ("paise", "text"),
    [
        (0, "₹0"),
        (54000, "₹540"),
        (54050, "₹540.50"),
        (54005, "₹540.05"),
        (125000, "₹1,250"),
        (12345678, "₹1,23,456.78"),
        (1000000000, "₹1,00,00,000"),
    ],
)
def test_format_inr(paise: int, text: str) -> None:
    assert format_inr(paise) == text


def _line(name_en: str, name_hi: str, qty: int, unit: int, *opts: tuple[str, str]) -> PricedLine:
    item = ItemSpec(uuid.uuid4(), "x", name_en, name_hi, unit, True)
    options = tuple(OptionSpec(uuid.uuid4(), "g", "s", en, hi, 0, False) for en, hi in opts)
    return PricedLine(uuid.uuid4(), item, qty, options, unit)


LINES = (
    _line("Butter Chicken", "बटर चिकन", 2, 42000, ("Full", "फ़ुल"), ("Hot", "ज़्यादा तीखा")),
    _line("Butter Naan", "बटर नान", 4, 6000),
)
TOTALS = Totals(108000, 2000, 5500, 115500, 500)


def test_readback_en_lists_lines_options_and_total() -> None:
    text = text_en(LINES, TOTALS, "less oil")
    assert text.startswith("Your order: 2 Butter Chicken (Full, Hot); 4 Butter Naan.")
    assert "Note: “less oil”." in text
    assert "packaging ₹20" in text
    assert "GST ₹55" in text
    assert "Total ₹1,155." in text
    assert text.endswith("Shall I place the order?")


def test_readback_hi_is_devanagari_with_total() -> None:
    text = text_hi(LINES, TOTALS, None)
    assert "2 बटर चिकन (फ़ुल, ज़्यादा तीखा); 4 बटर नान" in text
    assert "कुल ₹1,155" in text
    assert "नोट" not in text


def test_readback_hinglish_says_the_same_as_the_english_one() -> None:
    text = text_hinglish(LINES, TOTALS, "less oil")
    assert text == (
        "Aapka order: 2 Butter Chicken (Full, Hot); 4 Butter Naan. Note: “less oil”. "
        "Subtotal ₹1,080, packaging ₹20, GST ₹55. Total ₹1,155. Kya main order place kar doon?"
    )
    between = slice(text.index(":"), text.index("Kya"))
    english = text_en(LINES, TOTALS, "less oil")
    assert text[between] == english[english.index(":") : english.index("Shall")]


def test_dine_in_readback_omits_packaging() -> None:
    totals = Totals(108000, 0, 5400, 113400, 500)
    assert "packaging" not in text_en(LINES, totals, None)
    assert "packaging" not in text_hinglish(LINES, totals, None)
    assert "पैकेजिंग" not in text_hi(LINES, totals, None)
