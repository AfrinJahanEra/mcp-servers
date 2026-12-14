from safe_sql_mcp.redact import redact_rows, redact_text


def test_emails_and_phone_numbers_in_text_are_hidden():
    text, n = redact_text("Call +880 1712-345678 or 01712345678, mail rahima@example.org")
    assert text == "Call [phone hidden] or [phone hidden], mail [email hidden]" and n == 3


def test_years_ids_amounts_and_decimals_are_left_alone():
    for value in ("In 2026", "Task TL-001", "BDT 1,200,000", "Area 40.123 ha", "23.7901, 90.4102"):
        assert redact_text(value) == (value, 0)


def test_only_text_values_are_touched_and_switches_are_honoured():
    rows, n = redact_rows([[1, "a@b.org", 1712345678, None]])  # a number stays a number
    assert rows == [[1, "[email hidden]", 1712345678, None]] and n == 1
    assert redact_rows([["a@b.org"]], emails=False, phones=False) == ([["a@b.org"]], 0)
