"""Tests for normalizer.py's redaction logic (US-01's redaction priority
order), specifically the 2026-08-18 false-positive fix.

Real bug, real data: Gal uploaded openstack_normal1.log (a real OpenStack
Nova log, previously fixed for severity parsing in v4.9.25) and asked
"Are you sure the parsing is correct?" after seeing a mangled message in
Log Explorer: "Unable to validate token=***REDACTED*** to fetch token
data from identity server". The real raw line (grep-confirmed at line
52311 of the uploaded file) reads:
  "... Unable to validate token: Failed to fetch token data from identity
  server"
-- ordinary English sentence punctuation ("token:" followed by the next
word of the sentence), not a real key=value secret. The old redaction
regex's unconditional `token\\s*[:=]\\s*(\\S+)` treated the very next word
after "token:" as a secret value no matter what it was, so it silently
replaced real message content ("Failed", and in a second real line from
the same file, the literal HTTP status code "503") with
"***REDACTED***" -- actively making the message harder to understand,
not protecting anything.

Severity parsing itself was NOT the bug: both real lines literally
contain the words ERROR and CRITICAL in the raw file (grep-confirmed),
and CRITICAL correctly maps to Severity.FATAL via the same
_SEVERITY_ALIASES entry every other format in this project already
relies on -- these are real severities faithfully extracted from real
file content, not a parsing artifact.

Run with: python -m pytest tests/ -v
"""

from logscan_desktop_app._vendored_ingestion.normalizer import _redact


def test_real_openstack_line_1_no_longer_mangled():
    # The exact real line from openstack_normal1.log (line 52311) that
    # triggered Gal's bug report -- "Failed" is real message content, not
    # a secret, and must survive untouched.
    text = "Unable to validate token: Failed to fetch token data from identity server"
    redacted, fields = _redact(text)
    assert redacted == text
    assert "token" not in fields


def test_real_openstack_line_2_no_longer_mangled():
    # The exact real line from openstack_normal1.log (line 52309) -- "503"
    # is a real HTTP status code, not a secret, and must survive untouched.
    text = "Bad response code while validating token: 503"
    redacted, fields = _redact(text)
    assert redacted == text
    assert "token" not in fields


def test_real_secret_with_equals_sign_still_redacted():
    # `=` is essentially never natural sentence punctuation -- a real
    # key=value secret written this way must keep redacting unconditionally,
    # exactly as before this fix, with no length guard at all.
    text = "token=abc123xyz789secretvalue"
    redacted, fields = _redact(text)
    assert redacted == "token=***REDACTED***"
    assert fields == ["token"]


def test_real_secret_with_colon_and_long_value_still_redacted():
    # A genuinely long, secret-shaped value after "token:" (e.g. a real
    # JWT/API key pasted into a log line) must still be caught -- the
    # length guard only screens out short, plausibly-ordinary words.
    text = "Authorization header token: eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abcdef"
    redacted, fields = _redact(text)
    assert "***REDACTED***" in redacted
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in redacted
    assert fields == ["token"]


def test_password_and_passkey_redaction_unaffected():
    # This fix is deliberately scoped to ONLY the "token" category (the one
    # with a real, demonstrated false positive) -- password/passkey keep
    # their original unconditional behavior, unguarded, since there's no
    # evidence they need it and this project's convention is to fix the
    # evidenced bug, not speculatively rewrite adjacent working code.
    pw_redacted, pw_fields = _redact("password: hunter2")
    assert pw_redacted == "password=***REDACTED***"
    assert pw_fields == ["password"]

    pk_redacted, pk_fields = _redact("passkey: mySecretKey123")
    assert pk_redacted == "passkey=***REDACTED***"
    assert pk_fields == ["passkey"]


def test_email_redaction_unaffected():
    # A second, unrelated category in the same message must still fire
    # independently of the token-category guard change.
    text = "contact me at test@example.com for the token: shortval"
    redacted, fields = _redact(text)
    assert "test@example.com" not in redacted
    assert "***REDACTED***" in redacted
    assert "email" in fields
    # "shortval" is 8 chars -- exactly at the documented minimum length --
    # so it's still treated as plausibly secret-shaped and redacted.
    assert "token" in fields


def test_short_colon_value_boundary_is_documented_and_deterministic():
    # 7-char value: below the 8-char minimum -> not redacted (real bug
    # case, same shape as "Failed"/"503").
    below, below_fields = _redact("token: shortv")
    assert below == "token: shortv"
    assert below_fields == []

    # 8-char value: at the minimum -> redacted.
    at_min, at_min_fields = _redact("token: shortval")
    assert at_min == "token=***REDACTED***"
    assert at_min_fields == ["token"]


# ==== "card" category (2026-08-23, US-19): closes the fast-follow this
# module's own docstring used to flag as not-yet-implemented. Uses a Luhn
# checksum (same false-positive-avoidance principle as the "token"
# category's own plausibility guard above, added after a real bug) so an
# ordinary long digit run -- an order ID, a thread ID, a byte offset --
# doesn't get mangled the same way "Failed"/"503" did before that fix. ====


def test_real_shaped_visa_card_number_is_redacted():
    # 4111111111111111 is the standard Luhn-valid Visa test number used
    # industry-wide (Stripe, PayPal, etc. all document it as their own
    # test card) -- a real card-number shape, not a fabricated example.
    text = "Charge failed for card 4111111111111111, declined"
    redacted, fields = _redact(text)
    assert redacted == "Charge failed for card ***REDACTED***, declined"
    assert fields == ["card"]


def test_space_and_dash_grouped_card_numbers_are_both_redacted():
    # The two common real display formats for a card number in a log line.
    spaced, spaced_fields = _redact("card: 4111 1111 1111 1111 expired")
    assert spaced == "card: ***REDACTED*** expired"
    assert spaced_fields == ["card"]

    dashed, dashed_fields = _redact("card: 4111-1111-1111-1111 expired")
    assert dashed == "card: ***REDACTED*** expired"
    assert dashed_fields == ["card"]


def test_amex_and_mastercard_shaped_numbers_are_also_redacted():
    # Confirms this isn't accidentally scoped to one card length/network --
    # Amex (15 digits) and Mastercard (16 digits) are both standard,
    # documented Luhn-valid test numbers.
    amex, amex_fields = _redact("card 340000000000009 declined")
    assert "340000000000009" not in amex
    assert amex_fields == ["card"]

    mc, mc_fields = _redact("card 5500000000000004 declined")
    assert "5500000000000004" not in mc
    assert mc_fields == ["card"]


def test_ordinary_long_digit_runs_that_are_not_card_shaped_survive_untouched():
    # Real, plausible non-card long digit runs this project's own log
    # formats actually produce (order/session/thread IDs, byte offsets) --
    # none of these are Luhn-valid, so the guard must leave them alone,
    # exactly the same principle as the "Failed"/"503" token false-positive
    # fix above. (If any of these ever DID happen to pass Luhn by pure
    # coincidence, that's the documented, accepted probabilistic tradeoff
    # in the "card" rule's own comment -- not a bug in this test.)
    for text in (
        "order id 1234567890123 processed",
        "thread-id=9876543210987654321",
        "session 1111111111111111 started",
        "byte offset 20260823135900123456",
    ):
        redacted, fields = _redact(text)
        assert redacted == text, f"unexpected redaction in: {text!r} -> {redacted!r}"
        assert fields == []


def test_real_yarn_epoch_millis_timestamps_are_not_mistaken_for_card_numbers():
    # Real regression, found while building this feature (not hypothesized):
    # tests/test_yarn_expired_token_and_system_time_note_format.py's own
    # real fixture line contains a 13-digit epoch-millis timestamp that
    # coincidentally passes the Luhn checksum. With no card-related keyword
    # anywhere nearby, this must survive completely untouched -- exactly
    # the "Failed"/"503" false-positive class the token fix above already
    # established this project won't tolerate.
    text = "This token is expired. current time is 1501163118927 found 1501162978221"
    redacted, fields = _redact(text)
    assert redacted == text
    assert "card" not in fields


def test_bare_luhn_valid_digit_run_needs_a_card_keyword_nearby_to_redact():
    # Same Luhn-valid card number as the first test above, but with no
    # card-related keyword anywhere nearby and no grouping separators --
    # must NOT be redacted, since a bare digit run this shape is
    # indistinguishable from an ordinary ID/timestamp without context.
    text = "processing item 4111111111111111 in queue"
    redacted, fields = _redact(text)
    assert redacted == text
    assert fields == []


def test_card_redaction_reports_the_category_alongside_other_categories():
    # A message with both a real email and a real card number must report
    # both categories firing, same multi-category behavior already proven
    # for token+email above.
    text = "contact test@example.com re: card 4111111111111111 declined"
    redacted, fields = _redact(text)
    assert "test@example.com" not in redacted
    assert "4111111111111111" not in redacted
    assert set(fields) == {"email", "card"}
