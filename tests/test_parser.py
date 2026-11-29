import importlib.util
import pathlib

_path = pathlib.Path(__file__).parents[1] / "custom_components/doordash_tracker/parser.py"
_spec = importlib.util.spec_from_file_location("parser", _path)
parser = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(parser)

CODE = "0c2a945a-edbe-4194-92ea-04b9bb76dfa1"


def test_extract_code_from_full_url():
    url = (
        "https://www.doordash.com/orders/drive?urlCode=" + CODE
        + "&origin=drive_sms_9&web_consumer_id=dx_abc"
    )
    assert parser.extract_code(url) == CODE


def test_extract_code_none():
    assert parser.extract_code("") is None
    assert parser.extract_code("no code here") is None


def test_step_two_with_clock_eta():
    html = (
        "<h1>Picking up your order<span>status update</span></h1>"
        "<div>: Step 2 out of 4</div><p>Your driver is heading to the store.</p>"
        "<p>Arrives 12:41 pm</p>"
    )
    r = parser.parse(html)
    assert r == {
        "state": "2",
        "label": "TO THE STORE",
        "detail": "Your driver is heading to the store.",
        "eta": "12:41 PM",
        "eta_utc": "",
        "destination": "",
    }


def test_arriving_with_minutes_eta():
    r = parser.parse("<div>Step 3 out of 4</div><p>Your Dasher is arriving soon.</p><span>8 min</span>")
    assert r["state"] == "3" and r["label"] == "ARRIVING NOW" and r["eta"] == "8 MIN"


def test_delivered():
    r = parser.parse("<div>Step 4 out of 4</div><p>Your order was delivered.</p>")
    assert r["state"] == "4" and r["label"] == "DELIVERED"


def test_no_step_returns_none():
    assert parser.parse("<p>Checking if the site connection is secured...</p>") is None


# Sample addresses only. Never put a real address in this repo.
def test_destination_from_label_and_next_node():
    r = parser.parse(
        "<div>Step 3 out of 4</div><p>Your Dasher is on the way.</p>"
        "<h3>Delivery address</h3><p>123 Main Street, Springfield, IL 62701</p>"
    )
    assert r["destination"] == "123 Main Street, Springfield, IL 62701"


def test_destination_from_label_with_colon():
    r = parser.parse("<div>Step 2 out of 4</div><span>Delivering to: 42 Elm Ave Apt 3</span>")
    assert r["destination"] == "42 Elm Ave Apt 3"


def test_destination_from_embedded_json():
    r = parser.parse(
        '<script>{"printableAddress":"9 Oak Rd, Shelbyville"}</script>'
        "<div>Step 1 out of 4</div>"
    )
    assert r["destination"] == "9 Oak Rd, Shelbyville"


def test_destination_missing():
    r = parser.parse("<div>Step 4 out of 4</div><p>Your order was delivered.</p>")
    assert r["destination"] == ""


# Sample short link only. Never put a real tracking link in this repo.
SHORT = "https://drd.sh/AbCdEfGh1234xyz"


def test_extract_short_link_from_sms_text():
    text = "Your Sample Store order has been confirmed. Track status: " + SHORT
    assert parser.extract_code(text) is None
    assert parser.extract_short_link(text) == SHORT


def test_extract_short_link_without_scheme():
    assert parser.extract_short_link("track: drd.sh/AbCd_12-x") == "https://drd.sh/AbCd_12-x"


def test_extract_short_link_none():
    assert parser.extract_short_link("") is None
    assert parser.extract_short_link("https://example.com/x") is None


def test_extract_code_from_page_link_and_json():
    assert parser.extract_code_from_page(
        '<link rel="canonical" href="https://www.doordash.com/orders/drive?urlCode=' + CODE + '">'
    ) == CODE
    assert parser.extract_code_from_page('{"urlCode":"' + CODE.upper() + '"}') == CODE
    assert parser.extract_code_from_page('{\\"urlCode\\":\\"' + CODE + '\\"}') == CODE
    assert parser.extract_code_from_page("<p>" + CODE + "</p>") is None


# Sample order ID only. Never put a real order link in this repo.
ORDER = "1b2c3d4e-0000-4000-8000-123456789abc"
ORDER_URL = (
    "https://order.online/orders/" + ORDER.upper()
    + "/track?utm_source=native_app_banner&web_consumer_id=dx_abc&dd_device_id=dx_abc"
)


def test_order_online_url_is_not_a_drive_code():
    assert parser.extract_order_online(ORDER_URL) == ORDER
    assert parser.extract_code(ORDER_URL) is None


def test_order_online_without_scheme_or_track():
    assert parser.extract_order_online("see order.online/orders/" + ORDER) == ORDER


def test_order_online_none_for_drive_and_short_links():
    assert parser.extract_order_online(parser.tracking_url(CODE)) is None
    assert parser.extract_order_online(SHORT) is None
    assert parser.extract_order_online("") is None


def test_order_online_url_strips_ids():
    assert parser.order_online_url(ORDER) == "https://order.online/orders/" + ORDER + "/track"


def test_page_summary():
    s = parser.page_summary(
        '<html><head><title>Track order</title>'
        '<script id="__NEXT_DATA__">{"x":1}</script></head>'
        "<body><h1>Order placed</h1></body></html>"
    )
    assert "title='Track order'" in s
    assert "__NEXT_DATA__" in s
    assert "Order placed" in s.split("visible text=")[1]


# Shaped like an order.online tracking page (sample values only).
ORDER_ONLINE_PAGE = (
    '<h1 data-testid="order-status"><span aria-hidden="true">Heading to you</span>'
    '<span>status update</span></h1>'
    '<span class="VisuallyHiddenText">Step 3 out of 4</span><div>:</div>'
    '<span>Step 3 out of 4</span><p>Your driver is on the way. We\'ll let you know.</p>'
    '<span>Address</span><span data-testid="address-text" aria-label="123 Main St Springfield, IL, 62701">'
    '<span>123 Main St</span><span>Springfield, IL, 62701</span></span>'
    '<script>self.__next_f.push([1,"56:{\\"type\\":\\"range\\",'
    '\\"estimatedDeliveryTime\\":\\"2026-01-01T16:36:54Z\\",'
    '\\"actualDeliveryTime\\":\\"$undefined\\",'
    '\\"maxEstimatedDeliveryTime\\":\\"2026-01-01T16:36:54Z\\",'
    '\\"minEstimatedDeliveryTime\\":\\"2026-01-01T16:33:54Z\\"}"])</script>'
)


def test_order_online_page():
    r = parser.parse(ORDER_ONLINE_PAGE)
    assert r["state"] == "3" and r["label"] == "ON THE WAY"
    assert r["detail"] == "Your driver is on the way."
    assert r["destination"] == "123 Main St Springfield, IL, 62701"
    assert r["eta_utc"] == "2026-01-01T16:36:54Z"


def test_order_online_eta_falls_back_to_max_then_min():
    page = ORDER_ONLINE_PAGE.replace("estimatedDeliveryTime\\\":\\\"2026", "estimatedDeliveryTime\\\":\\\"$undefined\\\",\\\"x\\\":\\\"2026", 1)
    assert parser.extract_eta_utc(page) == "2026-01-01T16:36:54Z"
    assert parser.extract_eta_utc('\\"minEstimatedDeliveryTime\\":\\"2026-01-01T16:33:54Z\\"') == "2026-01-01T16:33:54Z"
    assert parser.extract_eta_utc('{"estimatedDeliveryTime":"$undefined"}') == ""


def test_order_online_delivered_from_actual_time():
    page = ORDER_ONLINE_PAGE.replace(
        'actualDeliveryTime\\\":\\\"$undefined', 'actualDeliveryTime\\\":\\\"2026-01-01T16:35:10.123Z'
    )
    assert page != ORDER_ONLINE_PAGE
    r = parser.parse(page)
    assert r["state"] == "4" and r["label"] == "DELIVERED"
