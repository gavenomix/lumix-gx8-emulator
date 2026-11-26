"""Stand-in: what the sensor "sees", for the viewers only.

With the live frames of exp_frames (live=True) the emulated firmware runs its live view: the
display's picture plane A is switched on and pointed at the two live buffers the body uses,
0x90000000 and 0x900E0000 (640 x 480 in rows of 896, window at x = 40) [HW = EMU,
notes/BODY_READ_liveview.md]. Nothing fills those buffers here - there is no sensor and the
image processor stand-in processes nothing - and on the body they are not in the CPU's memory
at all (the CPU reads RAM 0 at 0x90000000 [HW]).

So this is a VIEWER stand-in, like the played picture of Playback (picplane.py): one still
picture is kept on the PC, and the viewers lay it under the screen graphics wherever the
firmware has plane A on and pointed at a live buffer. The pointer, the window and the on-bit
are the firmware's; the pixels are ours. NOT modelled: exposure, white balance, focus, zoom.
The Photo Style's tone curve and colour strength are shown by a guess of ours (exp_look.py,
`Sensor.look`), from the numbers the firmware itself puts in its settings block.

The picture: the first picture file in the project's sensor/ folder (JPEG, PNG, ...; names in
order), else a test chart made here (colour bars, a grey ramp, a few shapes).

  attach(machine, image=None) -> Sensor (also machine.sensor)
  live(machine)               -> the picture (PIL RGB) when plane A shows a live buffer, else None

Offline.
"""
import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
FOLDER = os.path.join(ROOT, 'sensor')
PLANE_ADDR, PLANE_ON = 0x7C050E20, 0x7C050E60
LIVE_LO, LIVE_HI = 0x90000000, 0x90400000        # live buffers [HW: 0x90000000 and 0x900E0000 in 13 reads of
#   the body; EMU: also 0x901C0000 (a third, 0xE0000 further on) with the 15 mm and 0x900A0000 with no
#   lens - why the emulator's firmware goes round more buffers than the body was seen to: open]
SIZE = (640, 480)
KINDS = ('.jpg', '.jpeg', '.png', '.bmp', '.tif', '.tiff')


def chart(size=SIZE):
    """The built-in test chart."""
    from PIL import Image, ImageDraw
    w, h = size
    im = Image.new('RGB', size, (96, 96, 96))
    d = ImageDraw.Draw(im)
    bars = ((235, 235, 235), (235, 235, 16), (16, 235, 235), (16, 235, 16), (235, 16, 235), (235, 16, 16), (16, 16, 235), (16, 16, 16))
    bw = w / len(bars)
    for i, c in enumerate(bars):                     # colour bars, top 45 %
        d.rectangle((round(i * bw), 0, round((i + 1) * bw) - 1, round(h * 0.45)), fill=c)
    for x in range(w):                               # a smooth grey ramp
        v = round(255 * x / (w - 1))
        d.line((x, round(h * 0.45) + 1, x, round(h * 0.60)), fill=(v, v, v))
    steps = 11                                       # a stepped grey scale
    sw = w / steps
    for i in range(steps):
        v = round(255 * i / (steps - 1))
        d.rectangle((round(i * sw), round(h * 0.60) + 1, round((i + 1) * sw) - 1, round(h * 0.72)), fill=(v, v, v))
    y0 = round(h * 0.72) + 1                         # a plain scene: sky, ground, three things
    d.rectangle((0, y0, w - 1, h - 1), fill=(120, 160, 200))
    d.rectangle((0, round(h * 0.90), w - 1, h - 1), fill=(70, 110, 60))
    d.ellipse((round(w * 0.10), y0 + 8, round(w * 0.10) + 60, y0 + 68), fill=(250, 220, 90))
    d.polygon(((round(w * 0.45), h - 12), (round(w * 0.55), y0 + 10), (round(w * 0.65), h - 12)), fill=(170, 60, 50))
    d.rectangle((round(w * 0.78), y0 + 20, round(w * 0.90), h - 14), fill=(200, 170, 140))
    d.line((0, 0, 40, 0), fill=(255, 0, 0), width=3)  # which way is up: a red mark top left
    d.line((0, 0, 0, 40), fill=(255, 0, 0), width=3)
    d.text((round(w * 0.30), round(h * 0.47)), 'GX8 emulator: fake sensor (test chart)', fill=(255, 255, 255))
    return im


def folder_picture(folder=FOLDER):
    """(PIL RGB, path) of the first picture file in the folder, or (None, None)."""
    if not os.path.isdir(folder):
        return None, None
    from PIL import Image
    for name in sorted(os.listdir(folder)):
        if name.lower().endswith(KINDS):
            path = os.path.join(folder, name)
            try:
                return Image.open(path).convert('RGB'), path
            except OSError:
                continue
    return None, None


class Sensor:
    def __init__(self, image, source):
        self.image = image                           # PIL RGB
        self.source = source                         # a file path, or 'chart'
        self.look = True                             # viewers bend it by the style's numbers (exp_look.py)

    # A saved state (snapshot.py) keeps nothing of the picture: after loading, the sensor shows
    # what sensor/ holds NOW (else a state would bring an old picture back).
    def __getstate__(self):
        return {}

    def __setstate__(self, state):
        image, source = folder_picture()
        if image is None:
            image, source = chart(), 'chart'
        self.image, self.source, self.look = image, source, True


def attach(m, image=None, source=None):
    """Give the machine a sensor picture: `image` (PIL), else sensor/'s first picture, else the
    chart. Returns the Sensor (also m.sensor)."""
    if image is None:
        image, source = folder_picture()
    if image is None:
        image, source = chart(), 'chart'
    m.sensor = Sensor(image.convert('RGB'), source or 'given')
    return m.sensor


def _reg(m, addr):
    page = addr & ~0xFFF
    return int.from_bytes(bytes(m.hw_page(page)[addr - page:addr - page + 4]), 'little')


def live(m):
    """The sensor picture when the firmware has plane A on and pointed at a live buffer."""
    s = getattr(m, 'sensor', None)
    if s is None or not _reg(m, PLANE_ON) & 1 or not LIVE_LO <= _reg(m, PLANE_ADDR) < LIVE_HI:
        return None
    return s.image
