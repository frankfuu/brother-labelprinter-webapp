import base64
import io
import logging
import os
import re
import time

from PIL import Image, ImageDraw
from flask import Flask, jsonify, render_template, request

from . import printer
from .fonts import ICONS, clean, get_font
from .labels import KINDS, LABELS, MODEL, display_name, is_continuous, is_red
from .render import DPI, MAX_LENGTH_MM, MAX_PT, MIN_LENGTH_MM, MIN_PT, Area, Spec, parse_marks, render

PRINTER_IP = os.environ.get("PRINTER_IP", "").strip()
DEFAULT_LABEL = os.environ.get("DEFAULT_LABEL", "62red").strip()
MAX_COPIES = 50
MAX_TEXT = 1000

if not PRINTER_IP:
    raise SystemExit("Set PRINTER_IP in docker-compose.yml")
if DEFAULT_LABEL not in LABELS:
    raise SystemExit(f"DEFAULT_LABEL {DEFAULT_LABEL!r} is not valid. Use one of: {', '.join(LABELS)}")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
app.logger.setLevel(logging.INFO)


def icon_image(char):
    """The icon as it will print, as a data URI for the picker."""
    size = 96
    font = get_font(size, False)
    image = Image.new("L", (size * 2, size * 2), 0)
    mask = Image.new("L", image.size, 255)
    font.draw(ImageDraw.Draw(mask), size / 2, size * 1.4, char)
    mask = mask.point(lambda v: 255 - v)
    image = Image.merge("LA", (image, mask)).crop(mask.getbbox())
    image.thumbnail((56, 56))
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


ICON_BUTTONS = [{"char": char, "name": name, "src": icon_image(char)} for char, name in ICONS.items()]


class BadRequest(Exception):
    pass


@app.errorhandler(BadRequest)
def bad_request(e):
    return jsonify(error=str(e)), 400


def number(value, name, low, high, kind=float):
    try:
        result = kind(value)
    except (TypeError, ValueError, OverflowError):
        raise BadRequest(f"{name} must be a number.")
    if not low <= result <= high:
        raise BadRequest(f"{name} must be between {low} and {high}.")
    return result


def parse_area(data):
    if not isinstance(data, dict):
        raise BadRequest("Invalid text area.")
    text = str(data.get("text") or "").replace("\r\n", "\n").replace("\t", "    ")
    text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", "", text).strip("\n")
    text, red_chars = parse_marks(clean(text))
    if len(text) > MAX_TEXT:
        raise BadRequest(f"Text is limited to {MAX_TEXT} characters.")
    align = data.get("align", "center")
    if align not in ("left", "center", "right"):
        raise BadRequest("Invalid alignment.")
    size = data.get("size")
    size = None if size in (None, "", "auto") else number(size, "Font size", MIN_PT, MAX_PT)
    return Area(text, size, align, bool(data.get("bold")), bool(data.get("red")), red_chars)


def parse_spec(data):
    if not isinstance(data, dict):
        raise BadRequest("Invalid request.")
    label = LABELS.get(str(data.get("label")))
    if not label:
        raise BadRequest("Unknown label size.")
    areas = [parse_area(data.get("first") or {})]
    if data.get("second"):
        areas.append(parse_area(data["second"]))
    length = data.get("length")
    length = None if length in (None, "") else number(length, "Length", MIN_LENGTH_MM, MAX_LENGTH_MM)
    return Spec(label, areas, bool(data.get("divider")), bool(data.get("border")), bool(data.get("along")), length)


@app.get("/")
def index():
    labels = [
        {
            "id": l.identifier,
            "name": display_name(l),
            "kind": KINDS[l.form_factor],
            "red": is_red(l),
            "along": not is_continuous(l) and l.dots_printable[1] > l.dots_printable[0],
        }
        for l in LABELS.values()
    ]
    return render_template(
        "index.html", icons=ICON_BUTTONS, model=MODEL, printer_ip=PRINTER_IP, labels=labels, default=DEFAULT_LABEL, max_copies=MAX_COPIES,
        min_pt=MIN_PT, max_pt=MAX_PT, min_len=MIN_LENGTH_MM, max_len=MAX_LENGTH_MM,
    )


@app.get("/manifest.webmanifest")
def manifest():
    return app.send_static_file("manifest.webmanifest"), {"Content-Type": "application/manifest+json"}


@app.get("/sw.js")
def service_worker():
    # Served from the root because a service worker only controls pages under its own path.
    return app.send_static_file("sw.js"), {"Content-Type": "text/javascript", "Cache-Control": "no-cache"}


@app.get("/healthz")
def healthz():
    return "ok"


@app.get("/api/status")
def status():
    state = printer.get_status(PRINTER_IP)
    if state is None:
        return jsonify(online=False)
    loaded = LABELS.get(state["loaded"])
    return jsonify(online=True, errors=state["errors"], loaded=state["loaded"],
                   loaded_name=display_name(loaded) if loaded else None)


@app.post("/api/preview")
def preview():
    spec = parse_spec(request.get_json())
    result = render(spec)
    buffer = io.BytesIO()
    image = result.image if result.image.mode == "RGB" else result.image.convert("1", dither=0)
    image.save(buffer, "PNG")
    label = spec.label
    # Unprinted margins, so the preview shows the whole piece of tape.
    cross = label.dots_total[0] - label.dots_printable[0]
    end = 2 * label.feed_margin if is_continuous(label) else label.dots_total[1] - label.dots_printable[1]
    margin_x, margin_y = (end, cross) if spec.along else (cross, end)
    w, h = result.image.size
    return jsonify(
        png=base64.b64encode(buffer.getvalue()).decode(),
        width=w, height=h, margin_x=margin_x, margin_y=margin_y,
        width_mm=round((w + margin_x) / DPI * 25.4), height_mm=round((h + margin_y) / DPI * 25.4),
        warnings=result.warnings, empty=result.empty,
    )


@app.post("/api/print")
def print_label():
    data = request.get_json()
    spec = parse_spec(data)
    copies = number(data.get("copies", 1), "Copies", 1, MAX_COPIES, int)
    result = render(spec)
    if result.empty:
        raise BadRequest("Type some text first.")
    job = printer.build_job(spec.label, result.image, spec.along, copies)

    if not printer.print_lock.acquire(timeout=5):
        return jsonify(error="Another label is being sent. Try again in a moment."), 409
    try:
        before = printer.get_status(PRINTER_IP)
        if before and before["errors"]:
            return jsonify(error=f"Not sent. The printer reports: {', '.join(before['errors'])}."), 409
        loaded = LABELS.get(before["loaded"]) if before else None
        if loaded and loaded.tape_size != spec.label.tape_size:
            return jsonify(error=f"Not sent. The printer has {display_name(loaded)} loaded, "
                                 f"but {display_name(spec.label)} is selected."), 409
        try:
            printer.send(PRINTER_IP, job)
        except printer.PrinterError as e:
            app.logger.warning("print failed: %s", e)
            return jsonify(error=str(e)), 502
        app.logger.info("sent %d x %s (%d bytes)", copies, spec.label.identifier, len(job))

        # Port 9100 gives no confirmation, but errors such as an open cover show up in the status.
        for _ in range(3):
            time.sleep(1)
            after = printer.get_status(PRINTER_IP)
            if after and after["errors"]:
                return jsonify(error=f"Sent, but the printer reports: {', '.join(after['errors'])}."), 502
    finally:
        printer.print_lock.release()

    if after:
        message = "Sent. The printer reports no errors, but it doesn't confirm prints, so check the label came out."
    else:
        message = "Sent, but the printer's status couldn't be read. Check the label came out."
    if loaded and is_red(loaded) != is_red(spec.label):
        message += f" The loaded roll looks like {display_name(loaded)}; pick that size if nothing printed."
    return jsonify(message=message)
