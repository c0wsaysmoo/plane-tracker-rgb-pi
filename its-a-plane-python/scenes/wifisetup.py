"""
WiFi setup screen — takes over the whole matrix while setup/wifi_setup.py is
broadcasting its setup hotspot, so whoever plugged the tracker in knows which
network to join. Alternates a scannable "join this WiFi" QR code with the
hotspot name and portal address. The normal scenes keep drawing to self.canvas
underneath and are swapped back in as soon as the hotspot goes away.
"""
from rgbmatrix import graphics
from utilities.animator import Animator
from setup import colours, fonts, frames

FLAG = "/run/wifi-setup.active"   # written by setup/wifi_setup.py; holds the hotspot name
QR_FILE = "/run/wifi-setup.qr"    # rows of 0/1 (1 = dark module), also from wifi_setup.py
PORTAL_IP = "10.42.0.1"
WIDTH = 64
HEIGHT = 32
SCROLL_GAP = 20                   # px between repeats of a scrolling hotspot name

QR_SECONDS = 12                   # how long the QR shows before the text screen
TEXT_SECONDS = 6
QR_LIGHT = colours.GREY           # lit = QR "white"; not full white, which blooms on camera

TITLE_FONT = fonts.small          # 5x8
TEXT_FONT = fonts.extrasmall      # 4x6
SSID_FONT = fonts.small


def _text_width(font, text):
    return sum(font.CharacterWidth(ord(c)) for c in text)


def _draw_centred(canvas, font, y, colour, text, x0=0, width=WIDTH):
    x = x0 + max(0, (width - _text_width(font, text)) // 2)
    graphics.DrawText(canvas, font, x, y, colour, text)


def _load_qr():
    try:
        with open(QR_FILE, encoding="utf-8") as f:
            rows = [line.strip() for line in f if line.strip()]
    except OSError:
        return None
    # Needs a 1px quiet zone on every side to fit
    if not rows or len(rows) + 2 > HEIGHT or any(len(r) != len(rows) for r in rows):
        return None
    return rows


class WifiSetupScene(object):
    def __init__(self):
        # Set before super(): Animator.__init__ getattr()s every attribute while
        # registering keyframes, which reads the wifi_setup_active property.
        self._setup_ssid = None       # hotspot name while in setup mode, else None
        self._setup_qr = None
        self._setup_canvases = None
        self._setup_flip = 0
        self._setup_frame = 0
        self._setup_scroll = 0
        super().__init__()

    @property
    def wifi_setup_active(self):
        return self._setup_ssid is not None

    @Animator.KeyFrame.add(frames.PER_SECOND * 2)
    def check_wifi_setup(self, count):
        try:
            with open(FLAG, encoding="utf-8") as f:
                ssid = f.read().strip() or "PlaneTracker-Setup"
        except OSError:
            ssid = None

        if ssid == self._setup_ssid:
            return
        self._setup_ssid = ssid
        self._setup_frame = 0
        self._setup_scroll = 0

        if ssid is None:
            # Hotspot is gone — put the normal scenes' canvas back on screen
            _ = self.matrix.SwapOnVSync(self.canvas)
            return
        self._setup_qr = _load_qr()
        if self._setup_canvases is None:
            # Our own pair to double-buffer, so self.canvas is never drawn over
            self._setup_canvases = (self.matrix.CreateFrameCanvas(),
                                    self.matrix.CreateFrameCanvas())

    @Animator.KeyFrame.add(1)
    def wifi_setup_screen(self, count):
        if not self.wifi_setup_active:
            return

        canvas = self._setup_canvases[self._setup_flip]
        self._setup_flip ^= 1
        canvas.Clear()

        cycle = (QR_SECONDS + TEXT_SECONDS) * frames.PER_SECOND
        if self._setup_qr and self._setup_frame % cycle < QR_SECONDS * frames.PER_SECOND:
            self._draw_qr_screen(canvas)
        else:
            self._draw_text_screen(canvas)
        self._setup_frame += 1

        _ = self.matrix.SwapOnVSync(canvas)

    def _draw_qr_screen(self, canvas):
        # Lit square (quiet zone + light modules) with dark modules left off,
        # so it reads as a normal dark-on-light QR to phone cameras.
        size = len(self._setup_qr) + 2
        top = left = (HEIGHT - size) // 2
        light = QR_LIGHT
        for y in range(size):
            for x in range(size):
                if 0 < x < size - 1 and 0 < y < size - 1 and self._setup_qr[y - 1][x - 1] == "1":
                    continue
                canvas.SetPixel(left + x, top + y, light.red, light.green, light.blue)

        text_x = left + size + 1
        text_w = WIDTH - text_x
        _draw_centred(canvas, TITLE_FONT, 10, colours.LIGHT_ORANGE, "SCAN", text_x, text_w)
        _draw_centred(canvas, TEXT_FONT, 19, colours.GREY, "to set", text_x, text_w)
        _draw_centred(canvas, TEXT_FONT, 26, colours.GREY, "up WiFi", text_x, text_w)

    def _draw_text_screen(self, canvas):
        _draw_centred(canvas, TITLE_FONT, 7, colours.LIGHT_ORANGE, "WIFI SETUP")
        _draw_centred(canvas, TEXT_FONT, 14, colours.GREY, "Join this WiFi:")

        # Hotspot name: centred if it fits, otherwise a continuous scroll
        ssid_width = _text_width(SSID_FONT, self._setup_ssid)
        if ssid_width <= WIDTH:
            _draw_centred(canvas, SSID_FONT, 23, colours.WHITE, self._setup_ssid)
        else:
            offset = self._setup_scroll % (ssid_width + SCROLL_GAP)
            for x in (-offset, ssid_width + SCROLL_GAP - offset):
                graphics.DrawText(canvas, SSID_FONT, x, 23, colours.WHITE, self._setup_ssid)
            self._setup_scroll += 1

        _draw_centred(canvas, TEXT_FONT, 30, colours.GREY, f"go to {PORTAL_IP}")
