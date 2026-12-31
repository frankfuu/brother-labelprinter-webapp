import base64
import io
import os
import socket
import threading

os.environ["PRINTER_IP"] = "127.0.0.1"  # tests must never reach the real printer

import pytest
from PIL import Image, ImageChops

from app import main, printer
from app.fonts import ICONS, clean, get_font, unsupported, uses_symbola
from app.labels import LABELS, is_red
from app.render import Area, Spec, colour_runs, parse_marks, render

STATUS = bytes.fromhex("8020423441300400" "00003e0a00002300" "0000000000000000" "0081000000000000")


def decode(job, red_pages=None):
    """Independent decoder: raster bytes -> list of black-plane images (720 dots wide).
    Red planes are appended to red_pages; without it they must be empty."""
    i, pages, rows, red_rows = 0, [], [], []
    skip = {b"\x1biS": 0, b"\x1bia": 1, b"\x1biz": 10, b"\x1biM": 1, b"\x1biA": 1, b"\x1biK": 1, b"\x1bid": 2}
    while i < len(job):
        if job[i] == 0:
            i += 1
        elif job[i : i + 2] == b"\x1b@":
            i += 2
        elif job[i : i + 3] in skip:
            i += 3 + skip[job[i : i + 3]]
        elif job[i : i + 1] == b"M":
            i += 2
        elif job[i : i + 1] in (b"g", b"w"):
            red_plane = job[i : i + 2] == b"w\x02"
            n = job[i + 2]
            row = job[i + 3 : i + 3 + n]
            if red_plane:
                assert red_pages is not None or not any(row), "black-only label must leave the red plane empty"
                red_rows.append(row)
            else:
                rows.append(row)
            i += 3 + n
        elif job[i] in (0x0C, 0x1A):
            im = Image.frombytes("1", (len(rows[0]) * 8, len(rows)), b"".join(rows))
            pages.append(ImageChops.invert(im.convert("L")).transpose(Image.FLIP_LEFT_RIGHT))
            if red_pages is not None:
                im = Image.frombytes("1", (len(red_rows[0]) * 8, len(red_rows)), b"".join(red_rows))
                red_pages.append(ImageChops.invert(im.convert("L")).transpose(Image.FLIP_LEFT_RIGHT))
            rows, red_rows, i = [], [], i + 1
        else:
            raise AssertionError(f"unknown byte {job[i]:#x} at {i}")
    return pages


@pytest.fixture
def client():
    return main.app.test_client()


def test_font_is_traditional_chinese():
    assert get_font(40, False).text.getname() == ("Noto Sans CJK TC", "Regular")
    assert get_font(40, True).text.getname() == ("Noto Sans CJK TC", "Bold")


@pytest.mark.parametrize("along", [False, True])
@pytest.mark.parametrize("name", LABELS)
def test_preview_matches_print(client, name, along):
    body = {"label": name, "along": along, "border": True, "divider": True,
            "first": {"text": "醬油 Soy", "bold": True}, "second": {"text": "開封 12/29", "align": "left"}}
    r = client.post("/api/preview", json=body).get_json()
    preview = Image.open(io.BytesIO(base64.b64decode(r["png"]))).convert("L")
    spec = main.parse_spec(body)
    result = render(spec)
    assert name in ("12", "d12") or not result.warnings  # those two are too small for all of this
    pages = decode(printer.build_job(spec.label, result.image, along, 2))
    assert len(pages) == 2
    if along:
        preview = preview.rotate(90, expand=True)
    for page in pages:
        assert page.size == (720, preview.height)
        x = 720 - preview.width - spec.label.offset_r
        # Narrow labels sit at an offset; crop() pads outside with black, so compare only the overlap.
        left = max(0, x)
        got = page.crop((left, 0, x + preview.width, page.height))
        want = preview.crop((left - x, 0, preview.width, page.height))
        assert ImageChops.difference(got, want).getbbox() is None


@pytest.mark.parametrize("along", [False, True])
@pytest.mark.parametrize("first,second", [(True, False), (False, True), (True, True), (False, False)])
def test_red_preview_matches_print(client, along, first, second):
    body = {"label": "62red", "along": along, "border": True, "divider": True,
            "first": {"text": "⛔注意 Hot🔥", "red": first}, "second": {"text": "小心 [[燙手]] care", "red": second}}
    r = client.post("/api/preview", json=body).get_json()
    preview = Image.open(io.BytesIO(base64.b64decode(r["png"]))).convert("RGB")
    assert {c for _, c in preview.getcolors()} == {(0, 0, 0), (255, 255, 255), (255, 0, 0)}
    spec = main.parse_spec(body)
    reds = []
    blacks = decode(printer.build_job(spec.label, render(spec).image, along, 2), reds)
    assert len(blacks) == len(reds) == 2
    if along:
        preview = preview.rotate(90, expand=True)
    x = 720 - preview.width - spec.label.offset_r
    for black, red in zip(blacks, reds):
        printed = Image.new("RGB", black.size, "white")
        printed.paste((0, 0, 0), mask=ImageChops.invert(black))
        printed.paste((255, 0, 0), mask=ImageChops.invert(red))
        got = printed.crop((x, 0, x + preview.width, printed.height))
        assert ImageChops.difference(got, preview).getbbox() is None


def test_marks_colour_the_right_characters():
    plain, flags = parse_marks("a [[b\nc]] d")
    assert plain == "a b\nc d" and flags == [False, True, True, False]
    assert parse_marks("x [[y")[0] == "x [[y"
    it = iter(flags)
    assert [colour_runs(line, it) for line in plain.split("\n")] == [[[0, 2, False], [2, 3, True]], [[0, 2, True], [2, 3, False]]]


@pytest.mark.parametrize("size", [None, 40])
def test_colour_does_not_move_text_or_leak_when_wrapped(size):
    text = "繁體中文，自動換行 wrapping text " * 4
    marked, flags = parse_marks(text + "[[紅色]] end")
    plain = render(Spec(LABELS["62red"], [Area(marked, size)])).image
    mixed = render(Spec(LABELS["62red"], [Area(marked, size, red_chars=flags)])).image
    assert mixed.size == plain.size and mixed.mode == "RGB"
    red = mixed.convert("HSV").getchannel("S").getbbox()
    assert red[1] > plain.height / 2  # only the end of the text is red
    assert render(Spec(LABELS["62"], [Area(marked, size, red_chars=flags)])).image.mode == "L"


def test_red_is_black_on_other_rolls():
    assert render(Spec(LABELS["62"], [Area("x", red=True)])).image.mode == "L"


def test_media_command_for_red_roll():
    label = LABELS["62red"]
    job = printer.build_job(label, render(Spec(label, [Area("x")])).image, False, 1)
    assert is_red(label) and b"w\x01" in job and b"w\x02" in job
    at = job.index(b"\x1biz")
    assert job[at + 4 : at + 7] == bytes([0x0A, 62, 0])
    at = job.index(b"\x1biK")
    assert job[at + 3] & 1  # two-colour flag


@pytest.mark.parametrize("name,along,length", [("62red", False, None), ("62red", True, 90), ("29x90", True, None), ("62x29", False, None), ("d24", False, None)])
@pytest.mark.parametrize("text", ["Hi", "王小明", "a much longer label that needs wrapping " * 4, "繁體中文標籤，測試自動換行。" * 6, "1\n2\n3\n4\n5"])
def test_auto_size_fits(name, along, length, text):
    result = render(Spec(LABELS[name], [Area(text)], along=along, length_mm=length))
    if name != "d24":  # long text really doesn't fit a 24mm circle
        assert not result.warnings
    assert set(result.image.getdata()) <= {0, 255}


def test_too_big_warns_and_blank_is_empty():
    assert render(Spec(LABELS["62x29"], [Area("Hello there", 150)])).warnings
    assert render(Spec(LABELS["62"], [Area("  ")])).empty


@pytest.mark.parametrize("change", [{"label": "nope"}, {"first": {"text": "a", "size": 9999}}, {"first": {"text": "a", "size": "nan"}},
                                    {"length": 5000}, {"copies": 51}, {"copies": 0}, {"copies": "x"}, {"first": {"text": " "}}, {"first": "x"}])
def test_bad_input_is_400_and_not_sent(client, monkeypatch, change):
    monkeypatch.setattr(printer, "send", lambda *a: pytest.fail("sent"))
    r = client.post("/api/print", json={"label": "62red", "first": {"text": "a"}, **change})
    assert r.status_code == 400 and r.get_json()["error"]


def test_cross_site_form_post_rejected(client):
    assert client.post("/api/print", data='{"label":"62red"}', content_type="text/plain").status_code == 415


def test_status_parsing():
    assert printer.parse_status(STATUS) == {"errors": [], "loaded": "62red"}
    b = bytearray(STATUS); b[25] = 0
    assert printer.parse_status(b)["loaded"] == "62"
    b = bytearray(STATUS); b[9] = 0x10
    assert len(printer.parse_status(b)["errors"]) == 1 and "over" in printer.parse_status(b)["errors"][0]
    b = bytearray(STATUS); b[10], b[11], b[17] = 29, 0x0B, 90
    assert printer.parse_status(b)["loaded"] == "29x90"


def do_print(client, monkeypatch, statuses, label="62red"):
    """Print to a fake printer on localhost. Returns (response, bytes received)."""
    server = socket.create_server(("127.0.0.1", 0))
    received = bytearray()

    def serve():
        try:
            conn, _ = server.accept()
        except OSError:
            return
        with conn:
            while chunk := conn.recv(65536):
                received.extend(chunk)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    queue = list(statuses)
    monkeypatch.setattr(printer, "PRINT_PORT", server.getsockname()[1])
    monkeypatch.setattr(printer, "get_status", lambda ip: queue.pop(0) if len(queue) > 1 else queue[0])
    monkeypatch.setattr(main.time, "sleep", lambda s: None)
    r = client.post("/api/print", json={"label": label, "first": {"text": "測試"}, "copies": 3})
    if r.status_code != 409:
        thread.join(5)
    server.close()
    return r, bytes(received)


OK = {"errors": [], "loaded": "62red"}


def test_sent_is_not_called_printed(client, monkeypatch):
    r, data = do_print(client, monkeypatch, [OK])
    assert r.status_code == 200 and len(decode(data)) == 3
    message = r.get_json()["message"]
    assert message.startswith("Sent") and "printed" not in message.lower()


def test_status_unknown_still_sends(client, monkeypatch):
    r, data = do_print(client, monkeypatch, [None])
    assert r.status_code == 200 and data and "couldn't be read" in r.get_json()["message"]


def test_error_after_sending_is_reported(client, monkeypatch):
    r, _ = do_print(client, monkeypatch, [OK, {"errors": ["Cover open"], "loaded": "62red"}])
    assert r.status_code == 502 and "Cover open" in r.get_json()["error"]


def test_wrong_roll_or_error_blocks_sending(client, monkeypatch):
    r, data = do_print(client, monkeypatch, [OK], label="38")
    assert r.status_code == 409 and not data
    r, data = do_print(client, monkeypatch, [{"errors": ["No media"], "loaded": None}])
    assert r.status_code == 409 and not data


def test_unreachable_printer(client, monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    monkeypatch.setattr(printer, "PRINT_PORT", port)
    monkeypatch.setattr(printer, "get_status", lambda ip: None)
    r = client.post("/api/print", json={"label": "62red", "first": {"text": "a"}})
    assert r.status_code == 502 and "Nothing was sent" in r.get_json()["error"]


def test_page_shows_printer_model_and_address(client):
    page = client.get("/").get_data(as_text=True)
    assert "Brother QL-820NWB · 127.0.0.1" in page


def test_icons_are_served(client):
    page = client.get("/").get_data(as_text=True)
    for path, kind in [("/static/icon.svg", "image/svg+xml"), ("/static/icon-180.png", "image/png")]:
        assert path in page
        r = client.get(path)
        assert r.status_code == 200 and r.mimetype == kind


def test_pwa_files(client):
    page = client.get("/").get_data(as_text=True)
    assert "/manifest.webmanifest" in page and "/sw.js" in page
    r = client.get("/manifest.webmanifest")
    assert r.mimetype == "application/manifest+json"
    data = r.get_json()
    assert data["display"] == "standalone" and data["start_url"] == "/"
    for icon in data["icons"]:
        image = Image.open(io.BytesIO(client.get(icon["src"]).data))
        assert icon["sizes"] == "{}x{}".format(*image.size)
    r = client.get("/sw.js")
    assert r.mimetype == "text/javascript" and "no-cache" in r.headers["Cache-Control"]
    assert "/static/offline.html" in r.get_data(as_text=True)
    assert client.get("/static/offline.html").status_code == 200


def test_every_picker_icon_can_print(client):
    page = client.get("/").get_data(as_text=True)
    assert not unsupported("".join(ICONS))
    for char in ICONS:
        assert f'data-char="{char}"' in page
        assert len(render(Spec(LABELS["62red"], [Area(char)])).image.getcolors()) == 2


def test_ordinary_text_stays_in_noto():
    assert not any(uses_symbola(c) for c in "Hello 123 繁體中文，。「」 ①℃")
    assert uses_symbola("⛔")


def test_phone_emoji_modifiers_are_removed():
    assert clean("⚠\ufe0f 👍\U0001f3fd") == "⚠ 👍"
    area = main.parse_area({"text": "⚠\ufe0f[[❤\ufe0f]]"})
    assert area.text == "⚠❤" and area.red_chars == [False, True]


def test_unsupported_characters_warn():
    result = render(Spec(LABELS["62red"], [Area("a🧊b")]))
    assert result.warnings == ["Can't print these characters: 🧊"]


def test_icons_wrap_and_fit():
    result = render(Spec(LABELS["62red"], [Area("⛔🔥❄" * 20, 40)]))
    assert not result.warnings
