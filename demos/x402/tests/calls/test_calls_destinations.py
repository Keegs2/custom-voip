import pytest

from x402demo.calls.destinations import canonical_nanp
from x402demo.contracts import DestinationRejected, SimOptions

from calls_support import ALLOWED, Recorder, make_settings
from x402demo.calls import EslDriver, SimulatedDriver


@pytest.mark.parametrize(
    "given, canonical",
    [
        ("+16175550123", "+16175550123"),
        ("16175550123", "+16175550123"),
        ("6175550123", "+16175550123"),
        ("+1 (617) 555-0123", "+16175550123"),
        ("617.555.0123", "+16175550123"),
        ("  +14165550100 ", "+14165550100"),   # Canada
        ("+19075550100", "+19075550100"),      # Alaska
        ("+17875550100", "+17875550100"),      # Puerto Rico
    ],
)
def test_accepts_us_and_canada_numbers(given, canonical):
    assert canonical_nanp(given) == canonical


@pytest.mark.parametrize(
    "given, code",
    [
        # emergency, however it is written
        ("911", "emergency"), ("+1911", "emergency"), ("1911", "emergency"), ("+911", "emergency"),
        ("933", "emergency"), ("988", "emergency"), ("112", "emergency"), ("+112", "emergency"),
        ("+19115550123", "emergency"), ("9115550123", "emergency"),
        # other three-digit service codes
        ("411", "not_allowed"), ("611", "not_allowed"), ("+1211", "not_allowed"), ("811", "not_allowed"),
        # premium
        ("+19005550123", "premium"), ("+16179761234", "premium"), ("+16175551212", "premium"),
        # toll-free, live and reserved
        ("+18005550123", "not_allowed"), ("+18335550123", "not_allowed"), ("+18445550123", "not_allowed"),
        ("+18555550123", "not_allowed"), ("+18665550123", "not_allowed"), ("+18775550123", "not_allowed"),
        ("+18885550123", "not_allowed"), ("+18225550123", "not_allowed"), ("+18805550123", "not_allowed"),
        # non-geographic
        ("+15005550123", "not_allowed"), ("+15335550123", "not_allowed"), ("+17005550123", "not_allowed"),
        ("+17105550123", "not_allowed"), ("+16005550123", "not_allowed"),
        # service-code exchange
        ("+16174115550", "not_allowed"),
        # other countries inside +1
        ("+18765550123", "international"), ("+18095550123", "international"), ("+12845550123", "international"),
        ("+14735550123", "international"), ("+12425550123", "international"), ("+16495550123", "international"),
        # the rest of the world
        ("+442071838750", "international"), ("+33142278186", "international"), ("011442071838750", "international"),
        ("+8613800138000", "international"),
        # not numbers
        ("", "invalid_number"), ("+", "invalid_number"), ("+1", "invalid_number"), ("+1617555012", "invalid_number"),
        ("+161755501234", "invalid_number"), ("+10175550123", "invalid_number"), ("+16170550123", "invalid_number"),
        ("+12115550123", "invalid_number"), ("+4420", "invalid_number"), ("12345", "invalid_number"),
        ("+1617555O123", "invalid_number"), ("+16175550123x", "invalid_number"),
        ("+16175550123,sofia/external/x@evil", "invalid_number"), ("+16175550123\n", "invalid_number"),
        ("+16175550123\napi fsctl shutdown", "invalid_number"), ("${sbc_proxy_ip}", "invalid_number"),
        ("+1617555012３", "invalid_number"), ("sip:+16175550123@evil.example", "invalid_number"),
        ("+16175550123 &lua(x)", "invalid_number"), ("++16175550123", "invalid_number"),
        ("1" * 40, "invalid_number"),
    ],
)
def test_refuses_everything_else(given, code):
    with pytest.raises(DestinationRejected) as rejected:
        canonical_nanp(given)
    assert rejected.value.code == code
    assert rejected.value.message


@pytest.mark.parametrize("given", [None, 16175550123, b"+16175550123", ["+16175550123"]])
def test_refuses_values_that_are_not_text(given):
    with pytest.raises(DestinationRejected) as rejected:
        canonical_nanp(given)
    assert rejected.value.code == "invalid_number"


def test_simulated_driver_takes_any_valid_number_and_sim_options():
    recorder = Recorder()
    driver = SimulatedDriver(recorder)
    assert driver.validate_destination("617-555-0188", SimOptions(outcome="busy")) == "+16175550188"
    assert driver.validate_destination("+16175550188", None) == "+16175550188"
    with pytest.raises(DestinationRejected) as rejected:
        driver.validate_destination("+18005550123", None)
    assert rejected.value.code == "not_allowed"


def test_esl_driver_requires_the_allow_list():
    recorder = Recorder()
    driver = EslDriver(make_settings(), recorder)
    assert driver.validate_destination("(617) 555-0123", None) == ALLOWED
    with pytest.raises(DestinationRejected) as rejected:
        driver.validate_destination("+16175550124", None)
    assert rejected.value.code == "not_allowed"


def test_esl_driver_refuses_sim_options_even_for_an_allowed_number():
    recorder = Recorder()
    driver = EslDriver(make_settings(), recorder)
    with pytest.raises(DestinationRejected) as rejected:
        driver.validate_destination(ALLOWED, SimOptions())
    assert rejected.value.code == "sim_not_supported"


@pytest.mark.parametrize(
    "listed, code",
    [("+18005550123", "not_allowed"), ("+19005550123", "premium"), ("+442071838750", "international"),
     ("+18765550123", "international")],
)
def test_allow_listing_a_number_does_not_lift_the_other_rules(listed, code):
    recorder = Recorder()
    driver = EslDriver(make_settings(X402_ALLOWED_DESTINATIONS=listed), recorder)
    with pytest.raises(DestinationRejected) as rejected:
        driver.validate_destination(listed, None)
    assert rejected.value.code == code
