"""Raster conversion, sending to port 9100, and status over SNMP."""
import socket
import threading

from brother_ql.conversion import convert
from brother_ql.raster import BrotherQLRaster
from brother_ql.reader import RESP_ERROR_INFORMATION_1_DEF, RESP_ERROR_INFORMATION_2_DEF

from .labels import LABELS, MODEL, is_continuous, is_red, is_round

PRINT_PORT, SNMP_PORT = 9100, 161
CONNECT_TIMEOUT = 5
STALL_TIMEOUT = 60  # the printer stops accepting data while it prints earlier copies
print_lock = threading.Lock()


class PrinterError(Exception):
    pass


def build_job(label, image, along, copies):
    if along:
        image = image.rotate(90, expand=True)
    red = is_red(label)
    if red:
        image = image.convert("RGB")
    raster = BrotherQLRaster(MODEL)
    raster.exception_on_warning = True
    return convert(raster, [image] * copies, label.identifier, red=red, rotate=0, cut=True, dither=False)


def send(ip, data):
    """Send a job. Returning normally means only that the printer accepted the bytes."""
    try:
        conn = socket.create_connection((ip, PRINT_PORT), timeout=CONNECT_TIMEOUT)
    except OSError as e:
        raise PrinterError(f"Can't connect to the printer at {ip}. Is it on? Nothing was sent.") from e
    with conn:
        conn.settimeout(STALL_TIMEOUT)
        try:
            # sendall()'s timeout covers the whole buffer, so send in pieces.
            for i in range(0, len(data), 16384):
                conn.sendall(data[i : i + 16384])
            conn.shutdown(socket.SHUT_WR)
        except OSError as e:
            raise PrinterError(
                "The connection dropped while sending. Some labels may have printed, so check before retrying."
            ) from e


# --- status -----------------------------------------------------------------
# The printer returns the 32-byte status block from Brother's raster manual at this
# SNMP address. Reading it doesn't touch the print port.
STATUS_OID = bytes.fromhex("2b06010401930303030901060100")


def _tlv(tag, body):
    return bytes([tag, len(body)]) + body


def _snmp_request():
    varbind = _tlv(0x30, _tlv(0x30, _tlv(0x06, STATUS_OID) + b"\x05\x00"))
    pdu = _tlv(0xA0, b"\x02\x01\x01\x02\x01\x00\x02\x01\x00" + varbind)
    return _tlv(0x30, b"\x02\x01\x00" + _tlv(0x04, b"public") + pdu)


def parse_status(block):
    width, media_type, length = block[10], block[11], block[17]
    errors = [text for bit, text in RESP_ERROR_INFORMATION_1_DEF.items() if block[8] >> bit & 1]
    errors += [text for bit, text in RESP_ERROR_INFORMATION_2_DEF.items() if block[9] >> bit & 1]
    return {"errors": errors, "loaded": _match_label(width, length, media_type, block[25] == 0x81)}


def _match_label(width, length, media_type, two_colour):
    if not width:
        return None
    continuous = media_type & 0x0F == 0x0A
    for label in LABELS.values():
        if is_continuous(label) != continuous or label.tape_size[0] != width:
            continue
        if continuous:
            # 0x81 in byte 25 is what this printer reports with the black/red roll.
            if width != 62 or is_red(label) == two_colour:
                return label.identifier
        elif label.tape_size[1] == length or (is_round(label) and length == 0):
            return label.identifier
    return None


def get_status(ip, timeout=1.5):
    """Status dict, or None if the printer didn't answer."""
    for _ in range(2):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(timeout)
                s.connect((ip, SNMP_PORT))
                s.send(_snmp_request())
                reply = s.recv(2048)
        except OSError:
            continue
        start = reply.find(b"\x80\x20\x42")
        if start >= 0 and len(reply) >= start + 32:
            return parse_status(reply[start : start + 32])
    return None
