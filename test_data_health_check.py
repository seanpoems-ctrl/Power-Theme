import data_health_check as dh


def data(*fills):
    return {"themes": [{"subthemes": [{"stocks": [{}] * n} for n in fills]}]}


def test_narrow_themes_with_full_sub_themes_are_healthy():
    assert dh.theme_stock_issue(data(*[10] * 9)) is None          # 90 stocks, 2026-12-24
    assert dh.theme_stock_issue(data(10, 10, 10, 10, 10)) is None


def test_thin_sub_themes_or_too_few_stocks_are_reported():
    assert "45 stocks in 9 sub-themes" in dh.theme_stock_issue(data(*[5] * 9))
    assert "30 stocks in 3 sub-themes" in dh.theme_stock_issue(data(10, 10, 10))


def test_no_themes_is_left_to_the_incomplete_check():
    assert dh.theme_stock_issue({"themes": []}) is None
