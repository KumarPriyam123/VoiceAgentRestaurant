"""Spoken/typed Indian mobile number extraction and digit read-back formatting (P09)."""

from orderbol_ordering.phone import extract_phone_digits, spoken_digits, wants_whatsapp


def test_extracts_digits_from_raw_english_and_hindi_words() -> None:
    assert extract_phone_digits("9876543210") == "919876543210"
    assert extract_phone_digits("mera number +91 98765-43210 hai") == "919876543210"
    assert extract_phone_digits("nine eight seven six five four three two one zero") == (
        "919876543210"
    )
    assert extract_phone_digits("nau aath saat chhe paanch chaar teen do ek shunya") == (
        "919876543210"
    )
    assert extract_phone_digits("नौ आठ सात छह पाँच चार तीन दो एक शून्य") == "919876543210"
    assert extract_phone_digits("double nine eight seven six five four three two one") == (
        "919987654321"
    )
    assert extract_phone_digits("ek butter naan aur do chai") is None
    assert extract_phone_digits("1234567890") is None  # not a valid Indian mobile prefix


def test_spoken_digits_formats_in_two_clear_groups() -> None:
    assert spoken_digits("919876543210") == "9 8 7 6 5, 4 3 2 1 0"


def test_wants_whatsapp_detection() -> None:
    assert wants_whatsapp("WhatsApp pe payment link bhej do") is True
    assert wants_whatsapp("व्हाट्सएप पर भेजो") is True
    assert wants_whatsapp("ek butter naan dena") is False
