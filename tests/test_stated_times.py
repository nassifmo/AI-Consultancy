"""Dates and clock times in replies: read exactly, or kept open with the reason."""

from datetime import date, datetime

import pytest

from evaluator import stated_times as times
from evaluator.stated_times import stated_times

SENT = datetime.fromisoformat("2026-01-10T12:00:00+00:00")


def _one(text, **settings):
    found, = stated_times(text, SENT, **settings)
    return text[found.start:found.end], found


@pytest.mark.parametrize(("text", "instant"), [
    ("ETA 15 March at 10:00 UTC", "2026-03-15T10:00"),
    ("on February 07, 2026 at 03:00 UTC.", "2026-02-07T03:00"),
    ("2026-02-04 13:00 UTC", "2026-02-04T13:00"),
    ("2026-02-04T13:00+02:00", "2026-02-04T11:00"),
    ("Saturday 07 February, 06:00 UTC", "2026-02-07T06:00"),
    ("at 10:00 UTC on 5 March", "2026-03-05T10:00"),
    ("12 Mar. 2026, 3 pm UTC", "2026-03-12T15:00"),
    ("16.02.2026 10:00 GMT+1", "2026-02-16T09:00"),
    ("25/01/2026 04:00 UTC", "2026-01-25T04:00"),
    ("26 février 2026 à 09h00 UTC", "2026-02-26T09:00"),
    ("lundi 9 février 2026 à 10h UTC", "2026-02-09T10:00"),
    ("في 02 فبراير 2026 الساعة 03:20 بتوقيت UTC", "2026-02-02T03:20"),
    ("03 شباط 2026 الساعة 10:00 بتوقيت UTC", "2026-02-03T10:00"),
    ("١٥/٠٢/٢٠٢٦ ١٠:٠٠ UTC", "2026-02-15T10:00"),
    ("28 December, 06:00 UTC", "2025-12-28T06:00"),  # the nearest year
])
def test_common_wordings_give_one_exact_moment(text, instant):
    assert _one(text)[1].instant.isoformat() == f"{instant}:00+00:00"


@pytest.mark.parametrize(("text", "problem"), [
    ("due 12 March", times.NO_HOUR), ("call by 5pm", times.NO_DATE), ("2026-02-04 13:00", times.NO_ZONE), ("7 Feb 10:00 local time", times.NO_ZONE),
    ("07/01/2026 04:00 UTC", times.DAY_ORDER), ("on 03/04", times.DAY_ORDER), ("31 February 2026 10:00 UTC", times.NOT_A_DATE),
    ("29 February 10:00 UTC", times.NO_YEAR), ("around 5 March 2026 10:00 UTC", times.NOT_EXACT), ("5 March 2026 10:00 UTC or later", times.NOT_EXACT),
    ("between 5 and 7 March", times.NOT_EXACT), ("avant le 5 mars 2026 à 10h00 UTC", times.NOT_EXACT), ("قبل 5 مارس 2026 الساعة 10:00 بتوقيت UTC", times.NOT_EXACT),
    ("Sunday 7 February 2026 10:00 UTC", times.WRONG_WEEKDAY),
])
def test_an_open_time_keeps_its_reason(text, problem):
    found = _one(text)[1]
    assert found.instant is None and found.problem == problem and str(found) == problem


def test_the_company_settles_the_order_of_day_and_month():
    assert _one("07/01/2026 04:00 UTC", day_first=True)[1].instant.isoformat() == "2026-01-07T04:00:00+00:00"
    assert _one("07/01/2026 04:00 UTC", day_first=False)[1].instant.isoformat() == "2026-07-01T04:00:00+00:00"
    assert _one("25/01/2026 04:00 UTC", day_first=False)[1].instant.month == 1  # there is no month 25


def test_local_time_needs_the_zone_of_the_place():
    assert _one("5 Mar 2026 10:00 local time", zone_name="Europe/Paris")[1].instant.hour == 9
    assert _one("29 March 2026 02:30 local time", zone_name="Europe/Paris")[1].problem == times.NOT_ONE_MOMENT
    assert _one("25 October 2026 02:30 local time", zone_name="Europe/Paris")[1].problem == times.NOT_ONE_MOMENT


def test_the_words_of_a_time_are_found_and_nothing_more():
    assert _one("It is due on 12 March. Have a nice day.")[0] == "12 March"
    text, found = _one("It is due on Friday 6 March 2026 at 10:00 UTC, weather permitting.")
    assert text == "Friday 6 March 2026 at 10:00 UTC" and found.day == date(2026, 3, 6) and found.precision == 60


@pytest.mark.parametrize("text", ["", "call 01 234 5678", "BKG000101071", "case C-42 took 3.5 hours", "24/7 service", "in May 2026", "order 12-05-2026-7"])
def test_other_numbers_are_no_times(text):
    assert stated_times(text, SENT) == []


def test_every_time_of_a_text_is_listed_in_order():
    found = stated_times("It left on 3 January 2026 10:00 UTC, is due 20 January and we open at 08:00.", SENT)
    assert [one.instant is not None for one in found] == [True, False, False] and [one.problem for one in found[1:]] == [times.NO_HOUR, times.NO_DATE]
