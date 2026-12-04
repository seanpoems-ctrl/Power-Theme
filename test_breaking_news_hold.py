from datetime import datetime
from zoneinfo import ZoneInfo

import breaking_news as bn

ET = ZoneInfo("America/New_York")
FRI_8 = datetime(2026, 12, 4, 8, 5, tzinfo=ET)
FRI_10 = datetime(2026, 12, 4, 10, 0, tzinfo=ET)
SAT_8 = datetime(2026, 12, 5, 8, 5, tzinfo=ET)


def test_grade_9_is_held_before_the_digest_but_10_and_gov_are_not():
    assert bn.should_hold({"grade": 9}, FRI_8, digest_sent=False)
    assert not bn.should_hold({"grade": 10}, FRI_8, digest_sent=False)
    assert not bn.should_hold({"grade": "GOV"}, FRI_8, digest_sent=False)


def test_nothing_is_held_once_the_digest_is_out_after_the_window_or_on_weekends():
    assert not bn.should_hold({"grade": 9}, FRI_8, digest_sent=True)
    assert not bn.should_hold({"grade": 9}, FRI_10, digest_sent=False)
    assert not bn.should_hold({"grade": 9}, SAT_8, digest_sent=False)


def test_held_alerts_are_marked_delivered_when_the_digest_carried_them():
    a = [{"held": True, "delivered": False}]
    sent = []
    bn.release_held(a, FRI_10, digest_sent=True, send=lambda x: sent.append(x) or True)
    assert a[0]["delivered"] and a[0]["delivered_via"] == "digest" and not sent


def test_held_alerts_are_sent_alone_when_the_digest_never_came():
    a = [{"held": True, "delivered": False, "headline": "x"}]
    sent = []
    bn.release_held(a, FRI_10, digest_sent=False, send=lambda x: sent.append(x) or True)
    assert sent and a[0]["delivered_via"] == "alert"


def test_held_alerts_keep_waiting_inside_the_window_and_failed_sends_retry():
    a = [{"held": True, "delivered": False}]
    bn.release_held(a, FRI_8, digest_sent=False, send=lambda x: True)
    assert not a[0]["delivered"]
    bn.release_held(a, FRI_10, digest_sent=False, send=lambda x: False)
    assert not a[0]["delivered"]
