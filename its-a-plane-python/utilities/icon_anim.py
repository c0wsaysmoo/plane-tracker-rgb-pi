"""
icon_anim.py — small code-driven animations for the 10x10 forecast icons.

No new art: each icon's pixels are sorted by colour into two layers.

  background   the sun or moon; stays put (sun glows, moon breathes). The
               moon is redrawn as a disc showing the real current phase:
               white lit side, purple dark side (same colours as the date).
  moving       the cloud (and fog lines); sways gently left and right, out
               into the spare space either side of the icon in its forecast
               slot, so it's never cut off. Clouds with precipitation
               (rain/snow/ice/thunder) stay put.

On top of the drift:
  rain / freezing rain / ice   drops light up top-to-bottom as they fall
  snow                         the same, slower and softer
  fog                          the fog lines shimmer
  thunder                      a double flash every few seconds

Where a cloud covered part of the sun/moon in the original icon, that part is
filled in (from neighbouring sun pixels) so the sun looks whole when the cloud
moves off it.

Pure Python (no rgbmatrix import) so it can be previewed off the Pi.
Kept Python 3.9 compatible.
"""
import colorsys
import math

FPS = 10              # animation updates per second
# Cloud sway. The icon is 10 px wide in a 21 px forecast slot, with 5 spare
# columns each side (scenes/daysforecast.py), so up to 4 px stays in the slot.
BOUNCE_AMPLITUDE = 3.0   # LED pixels either side of the icon's normal spot
BOUNCE_PERIOD = 10.0     # seconds for a full left-right-left swing

# Per-family precipitation settings: (seconds per fall cycle, dimmest factor)
_FALL = {
    4: (0.6, 0.30),   # rain
    5: (1.6, 0.45),   # snow
    6: (0.6, 0.30),   # freezing rain
    7: (0.9, 0.35),   # ice pellets
    8: (0.6, 0.30),   # thunderstorm
}

_FLASH_PERIOD = 4.0                            # seconds between lightning double-flashes
_FLASH_WINDOWS = ((0.00, 0.10), (0.22, 0.30))  # seconds into the period that are lit
_FLASH_AMOUNT = 0.55                           # how far toward white a flash goes

# pixel kinds
_SUN, _MOON, _DROP, _FOG, _CLOUD = range(5)


def family(code):
    """1 clear/cloudy, 2 fog, 4 rain, 5 snow, 6 freezing rain, 7 ice, 8 thunder."""
    try:
        code = int(code)
    except (TypeError, ValueError):
        return 0
    if code >= 10000:      # 5-digit day/night variant
        code //= 10
    return code // 1000


def _hsv(c):
    r, g, b = c
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    return h * 360.0, s, v * 255.0


def _is_blue(c):
    h, s, v = _hsv(c)
    return v >= 25 and s > 0.35 and 170 <= h < 260


def _is_yellow(c):
    h, s, v = _hsv(c)
    return v >= 12 and s > 0.4 and 20 <= h < 70


def _is_purple(c):
    h, s, v = _hsv(c)
    return v >= 12 and s > 0.2 and 260 <= h < 330


def _lit(c):
    return max(c) >= 12


def _components(points):
    """8-connected groups of (x, y) points."""
    left = set(points)
    groups = []
    while left:
        stack = [left.pop()]
        group = []
        while stack:
            x, y = stack.pop()
            group.append((x, y))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    n = (x + dx, y + dy)
                    if n in left:
                        left.remove(n)
                        stack.append(n)
        groups.append(group)
    return groups


SYNODIC_MONTH = 29.530588853          # days, new moon to new moon
_REF_NEW_MOON = 947182440.0           # 2000-01-06 18:14 UTC, a known new moon (unix time)
# Moon colours: same as the date's moon-phase gradient (scenes/date.py uses
# colours.WHITE for lit and colours.DARK_PURPLE for dark), so they match.
MOON_LIT = (255, 255, 255)
MOON_DARK = (143, 37, 170)


def moon_phase(ts=None):
    """Fraction through the lunar cycle: 0 new, 0.25 first quarter, 0.5 full, 0.75 last quarter.

    Mean-phase arithmetic; good to within about a day, which is plenty for a 10-pixel moon.
    """
    import time as _time
    if ts is None:
        ts = _time.time()
    days = (ts - _REF_NEW_MOON) / 86400.0
    return _frac(days / SYNODIC_MONTH)


def _moon_lit(dx, dy, phase, south):
    """Is the point (dx, dy) on the unit disc lit? x grows to the right."""
    half = math.sqrt(max(0.0, 1.0 - dy * dy))
    k = math.cos(2 * math.pi * phase) * half
    if south:           # southern hemisphere sees the moon flipped left-right
        dx = -dx
    if phase < 0.5:     # waxing: lit from the right
        return dx > k
    return dx < -k      # waning: lit from the left


def _draw_moon(bg, bg_kind, grid, moon, has_cloud, phase, south):
    """Replace the icon's fixed crescent with a disc showing the given phase."""
    h, w = len(grid), len(grid[0])
    xs = [p[0] for p in moon]
    ys = [p[1] for p in moon]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)

    if not has_cloud:
        # Clear night: the crescent's outer edge is the disc's left edge and
        # its full height is the diameter.
        r = (maxy - miny + 1) / 2.0
        cx, cy = minx + r, miny + r
    else:
        # Moon peeking out top-right from behind a cloud: anchor the disc to
        # the visible top and right edges.
        r = min(4.0, max(2.5, max(maxx - minx + 1, maxy - miny + 1) / 2.0))
        cx, cy = maxx + 1 - r, miny + r


    if phase is None:
        phase = moon_phase()

    ss = 4   # 4x4 supersampling for smooth edges
    for y in range(h):
        for x in range(w):
            lit = dark = 0
            for sy in range(ss):
                for sx in range(ss):
                    dx = (x + (sx + 0.5) / ss - cx) / r
                    dy = (y + (sy + 0.5) / ss - cy) / r
                    if dx * dx + dy * dy > 1.0:
                        continue
                    if _moon_lit(dx, dy, phase, south):
                        lit += 1
                    else:
                        dark += 1
            if not (lit or dark):
                continue
            # White where lit, purple where dark; edge pixels blend toward black.
            n = float(ss * ss)
            bg[y][x] = tuple((lit * MOON_LIT[i] + dark * MOON_DARK[i]) / n for i in range(3))
            bg_kind[y][x] = _MOON


def _fit_circle(points):
    """Least-squares circle through (x, y) points. Returns (cx, cy, r) or None."""
    n = float(len(points))
    if n < 4:
        return None
    sx = sum(p[0] for p in points); sy = sum(p[1] for p in points)
    sxx = sum(p[0] * p[0] for p in points); syy = sum(p[1] * p[1] for p in points)
    sxy = sum(p[0] * p[1] for p in points)
    sz = [p[0] * p[0] + p[1] * p[1] for p in points]
    szx = sum(z * p[0] for z, p in zip(sz, points))
    szy = sum(z * p[1] for z, p in zip(sz, points))
    sz1 = sum(sz)
    # Solve  [sxx sxy sx; sxy syy sy; sx sy n] [D E F]' = -[szx szy sz1]'
    m = [[sxx, sxy, sx], [sxy, syy, sy], [sx, sy, n]]
    rhs = [-szx, -szy, -sz1]

    def det(a):
        return (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
                - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))

    d0 = det(m)
    if abs(d0) < 1e-9:
        return None
    sol = []
    for col in range(3):
        mc = [row[:] for row in m]
        for r in range(3):
            mc[r][col] = rhs[r]
        sol.append(det(mc) / d0)
    dd, ee, ff = sol
    cx, cy = -dd / 2.0, -ee / 2.0
    rr = cx * cx + cy * cy - ff
    if rr <= 0:
        return None
    return cx, cy, math.sqrt(rr)


def _fill_sun_disc(bg, bg_kind, grid, kind, sun):
    """Rebuild the part of the sun the cloud hid, as a disc fitted to the
    sun's visible outline."""
    h, w = len(grid), len(grid[0])
    # Outline = sun pixels touching open sky or the icon edge (not the cloud,
    # whose border isn't the sun's real edge).
    edge = []
    for x, y in sun:
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if not (0 <= nx < w and 0 <= ny < h) or kind[ny][nx] is None:
                edge.append((x + 0.5, y + 0.5))
                break
    fit = _fit_circle(edge)
    if fit is not None:
        cx, cy, r = fit
        r += 0.5              # the fit runs through edge pixel centres
    if fit is None or not (2.8 <= r <= 5.5):
        # Too little sun showing to fit well: use a standard-size sun anchored
        # to the visible top and right edges (the cloud sits lower-left).
        r = 3.0
        cx = max(x for x, _y in sun) + 1 - r
        cy = min(y for _x, y in sun) + r

    # Colour from the sun's brightest pixels (edges are anti-aliased dimmer).
    top = max(max(grid[y][x]) for x, y in sun)
    bright = [grid[y][x] for x, y in sun if max(grid[y][x]) >= 0.7 * top]
    n = float(len(bright))
    avg = tuple(sum(c[i] for c in bright) / n for i in range(3))

    ss = 4
    for y in range(h):
        for x in range(w):
            # Only fill where the cloud was; open sky stays sky.
            if bg[y][x] is not None or kind[y][x] not in (_CLOUD, _DROP, _FOG):
                continue
            inside = 0
            for sy in range(ss):
                for sx in range(ss):
                    dx = x + (sx + 0.5) / ss - cx
                    dy = y + (sy + 0.5) / ss - cy
                    if dx * dx + dy * dy <= r * r:
                        inside += 1
            if not inside:
                continue
            # Match the sun's shading on this row where we can.
            row = [grid[y][xx] for xx in range(w)
                   if (xx, y) in sun and max(grid[y][xx]) >= 0.7 * top]
            if row:
                col = tuple(sum(c[i] for c in row) / float(len(row)) for i in range(3))
            else:
                col = avg
            f = inside / float(ss * ss)
            bg[y][x] = (col[0] * f, col[1] * f, col[2] * f)
            bg_kind[y][x] = _SUN


def prepare(code, rgb_image, moon_phase=None, south=False):
    """Work out how an icon animates. Returns a dict, or None if it stays still.

    moon_phase: 0..1 (see moon_phase()); None = now. south: southern hemisphere.
    """
    fam = family(code)
    px = rgb_image.load()
    w, h = rgb_image.size
    grid = [[px[x, y] for x in range(w)] for y in range(h)]

    def cloud_row(y):
        # A row with a run of 5+ lit, non-blue pixels is cloud body, not drops.
        run = best = 0
        for x in range(w):
            c = grid[y][x]
            run = run + 1 if (_lit(c) and not _is_blue(c)) else 0
            best = max(best, run)
        return best >= 5

    # Precipitation band: from the first row with blue in it to the bottom,
    # extended upward over rows of loose flakes (snow drawn in white).
    band_top = None
    if fam in _FALL or fam == 2:
        blue_rows = [y for y in range(h) for x in range(w) if _is_blue(grid[y][x])]
        if blue_rows:
            band_top = min(blue_rows)
            while band_top > 0 and not cloud_row(band_top - 1) and any(
                    _lit(c) and not _is_yellow(c) for c in grid[band_top - 1]):
                band_top -= 1

    # Sun = yellow groups sitting in the upper half; a lower yellow group
    # (the lightning bolt in thunder icons) moves with the cloud instead.
    yellow = [(x, y) for y in range(h) for x in range(w) if _is_yellow(grid[y][x])]
    sun = set()
    for group in _components(yellow):
        cy = sum(p[1] for p in group) / float(len(group))
        if cy < h / 2.0:
            sun.update(group)
    moon = set((x, y) for y in range(h) for x in range(w) if _is_purple(grid[y][x]))
    if len(moon) < 4:
        moon = set()          # a stray purplish pixel isn't a moon

    kind = [[None] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            c = grid[y][x]
            if not _lit(c):
                continue
            in_band = band_top is not None and y >= band_top
            if (x, y) in sun:
                kind[y][x] = _SUN
            elif (x, y) in moon:
                kind[y][x] = _MOON
            elif in_band and fam == 2 and _is_blue(c):
                kind[y][x] = _FOG
            elif in_band and fam != 2 and not _is_yellow(c):
                kind[y][x] = _DROP
            else:
                kind[y][x] = _CLOUD

    # Background layer: the sun, with the part the cloud hid filled in.
    # (The moon is redrawn below as a whole disc in tonight's phase.)
    bg = [[grid[y][x] if kind[y][x] == _SUN else None for x in range(w)]
          for y in range(h)]
    bg_kind = [[_SUN if kind[y][x] == _SUN else None for x in range(w)]
               for y in range(h)]
    if sun:
        _fill_sun_disc(bg, bg_kind, grid, kind, sun)

    # Moving layer: everything that isn't sun/moon.
    mv =[[grid[y][x] if kind[y][x] in (_DROP, _FOG, _CLOUD) else None for x in range(w)]
          for y in range(h)]
    mv_cols = [x for x in range(w) for y in range(h) if mv[y][x] is not None]
    # Only drift if there's a real cloud, not just a few stray dim pixels.
    has_cloud = sum(1 for y in range(h) for x in range(w)
                    if kind[y][x] == _CLOUD and max(grid[y][x]) >= 60) >= 4

    if moon:
        _draw_moon(bg, bg_kind, grid, moon, has_cloud, moon_phase, south)

    anim = {
        "fam": fam, "w": w, "h": h, "grid": grid, "kind": kind,
        "bg": bg, "bg_kind": bg_kind, "mv": mv, "band_top": band_top,
        # Precipitation clouds stay put (only their drops/flash animate).
        "drift": bool(mv_cols) and has_cloud and fam not in _FALL,
    }
    # Columns either side of the icon the sway can reach (painted too, so the
    # cloud never leaves a trail).
    anim["margin"] = int(math.ceil(BOUNCE_AMPLITUDE)) if anim["drift"] else 0
    if sun:
        anim["scx"] = sum(p[0] for p in sun) / float(len(sun))
        anim["scy"] = sum(p[1] for p in sun) / float(len(sun))

    if not anim["drift"] and not sun and not moon and band_top is None:
        return None
    return anim


def _frac(u):
    return u - math.floor(u)


def _col_offset(x):
    # Stagger columns so drops don't fall in lockstep.
    return ((x * 37) % 10) / 10.0


def _drop_factor(fam, x, y, top, height, t):
    period, lo = _FALL.get(fam, _FALL[4])
    length = max(height, 3) + 1
    u = _frac((y - top) / float(length) - t / period - _col_offset(x))
    d = min(u, 1.0 - u)                     # 0 at the crest
    crest = max(0.0, 1.0 - 3.0 * d)
    return lo + (1.0 - lo) * crest


def _flash_amount(t):
    p = t % _FLASH_PERIOD
    for a, b in _FLASH_WINDOWS:
        if a <= p < b:
            return _FLASH_AMOUNT
    return 0.0


def _scale(c, f):
    return (c[0] * f, c[1] * f, c[2] * f)


def _bg_colour(anim, x, y, t):
    if not (0 <= x < anim["w"]):
        return None
    c = anim["bg"][y][x]
    if c is None:
        return None
    if anim["bg_kind"][y][x] == _SUN:
        d = math.hypot(x - anim["scx"], y - anim["scy"])
        f = 0.78 + 0.22 * (0.5 + 0.5 * math.cos(2 * math.pi * (d / 4.0 - t / 2.5)))
    else:
        f = 0.75 + 0.25 * (0.5 + 0.5 * math.cos(2 * math.pi * t / 5.0))
    return _scale(c, f)


def _mv_colour(anim, x, y, t):
    """Moving-layer colour at source column x, or None."""
    if not (0 <= x < anim["w"]):
        return None
    c = anim["mv"][y][x]
    if c is None:
        return None
    k = anim["kind"][y][x]
    if k == _DROP:
        top = anim["band_top"]
        return _scale(c, _drop_factor(anim["fam"], x, y, top, anim["h"] - top, t))
    if k == _FOG:
        f = 0.55 + 0.45 * (0.5 + 0.5 * math.cos(2 * math.pi * (x / 10.0 - t / 3.0)))
        return _scale(c, f)
    return c


def frame(code, anim, t):
    """Yield (x, y, r, g, b) for every pixel of the icon at time t (seconds).

    x runs from -margin to w + margin - 1: a swaying cloud reaches past the
    icon's own 10 columns into the empty space beside it.
    """
    w, h = anim["w"], anim["h"]
    m = anim.get("margin", 0)
    if anim["drift"]:
        # Smooth sway: eases to a stop at each end, then heads back.
        s = BOUNCE_AMPLITUDE * math.sin(2 * math.pi * t / BOUNCE_PERIOD)
        s0 = int(math.floor(s))
        f = s - s0
    else:
        s0, f = 0, 0.0
    flash = _flash_amount(t) if anim["fam"] == 8 else 0.0

    for y in range(h):
        for x in range(-m, w + m):
            # Sub-pixel drift: blend the two source columns either side.
            a = _mv_colour(anim, x - s0, y, t)
            b = _mv_colour(anim, x - s0 - 1, y, t) if f else None
            alpha = (1.0 - f) * (a is not None) + f * (b is not None)
            mr = mg = mb = 0.0
            if a is not None:
                mr += (1.0 - f) * a[0]; mg += (1.0 - f) * a[1]; mb += (1.0 - f) * a[2]
            if b is not None:
                mr += f * b[0]; mg += f * b[1]; mb += f * b[2]

            bgc = _bg_colour(anim, x, y, t)
            if bgc is not None and alpha < 1.0:
                k = 1.0 - alpha
                mr += bgc[0] * k; mg += bgc[1] * k; mb += bgc[2] * k

            if flash and (alpha > 0 or bgc is not None):
                mr += (255 - mr) * flash; mg += (255 - mg) * flash; mb += (255 - mb) * flash
            yield x, y, int(mr), int(mg), int(mb)


def static(anim):
    """Yield the original colours, to put an icon back when animation is turned off.

    Also blanks the sway margins, in case the cloud was out there.
    """
    w, m = anim["w"], anim.get("margin", 0)
    for y in range(anim["h"]):
        for x in range(-m, w + m):
            if 0 <= x < w:
                c = anim["grid"][y][x]
                yield x, y, c[0], c[1], c[2]
            else:
                yield x, y, 0, 0, 0
