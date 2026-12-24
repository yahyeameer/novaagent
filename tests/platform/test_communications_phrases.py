"""What people say that the gateway must act on: opt-outs, recording consent, card details."""

from __future__ import annotations

import pytest

from nova.communications import phrases
from nova.communications.recording import GRANTED, REFUSED, UNCLEAR, classify_consent


@pytest.mark.parametrize("said", [
    "Please stop calling me.", "Don\u2019t call me again", "don't call",
    "لا تتصلوا بي مرة أخرى", "لَا تَتَّصِلْ بِي", "من فضلك توقفوا عن الاتصال", "أوقفوا المكالمات",
    "احذف رقمي", "لا أريد أي مكالمات", "ما تتصلوا علي",
])
def test_asking_not_to_be_called_is_understood_in_both_languages(said):
    assert phrases.asks_not_to_be_called(said)


@pytest.mark.parametrize("said", [
    "Call me tomorrow", "When will you call?", "متى تتصلون؟", "يمكنكم الاتصال بي غدا", "ما هو رقم الطلب",
])
def test_ordinary_talk_about_calling_is_not_an_opt_out(said):
    assert not phrases.asks_not_to_be_called(said)


@pytest.mark.parametrize("said, outcome", [
    # A yes-word inside a refusal used to count as a yes.
    ("not okay", REFUSED), ("That is not OK", REFUSED), ("not fine", REFUSED),
    ("I am not sure", UNCLEAR), ("I don\u2019t agree, sure", UNCLEAR),
    ("no problem", GRANTED), ("yes, go ahead", GRANTED),
    ("نعم، أوافق", GRANTED), ("لا مانع", GRANTED),
    ("لا", REFUSED), ("غير موافق", REFUSED), ("لا أوافق", REFUSED),
])
def test_consent_is_granted_only_by_a_plain_yes(said, outcome):
    assert classify_consent("", said)[0] == outcome


@pytest.mark.parametrize("said, sensitive", [
    ("my card number is", True), ("رقم البطاقة هو", True), ("ورقم بطاقتي", True), ("الرقم السري", True),
    ("١٢٣٤ ٥٦٧٨ ٩٠١٢", True), ("my order number", False), ("رقم الطلب", False),
])
def test_card_details_are_recognised_in_both_languages(said, sensitive):
    assert phrases.is_sensitive(said) is sensitive


def test_the_gateways_own_lines_follow_the_calls_language():
    assert phrases.goodbye("ar-EG") != phrases.goodbye("en-US") == phrases.goodbye("fr-FR")
