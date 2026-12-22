"""Logo primary extraction and the one accent-family derivation used for every tenant.

Sampling quantizes the image in OKLab and ignores transparent and near-neutral near-white or near-black
pixels for the accent family. Plate analysis includes neutrals and estimates contrast from visible
pixel colors. The accent family and logo plate leave semantic status colors untouched.
"""
import math
import re
import struct
import zlib
from collections import Counter

NEUTRAL_CHROMA = 0.04
MIN_RATIO = 4.5
MAX_BYTES = 2_000_000
MAX_PIXELS = 4_000_000
LOGO_MESSAGE = "This logo has no usable color, so nothing was saved."
GRAY_MESSAGE = "That color is too close to gray, so nothing was saved."


def theme_label(name):
    """The Settings name for a tenant's generated theme. The same rule for every tenant."""
    return f"{name} Logo"
TOKEN_ORDER = (
    "accent", "accent-hover", "sel-bg", "accent-fill", "accent-fill-hover", "on-accent",
    "tenant-tile", "tenant-initial",
)
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
PLATES = {"dark": "#000000", "light": "#ffffff"}
_PNG = b"\x89PNG\r\n\x1a\n"


class LogoImageError(ValueError):
    """The upload is not a PNG this sampler can read."""


class NoUsableColor(Exception):
    """The image or the chosen primary has no chromatic color that can meet contrast."""


def contrast(foreground, background):
    """WCAG contrast ratio for two sRGB triples."""
    lighter = max(_luminance(foreground), _luminance(background))
    darker = min(_luminance(foreground), _luminance(background))
    return (lighter + 0.05) / (darker + 0.05)


def _read_pixels(data):
    if not isinstance(data, (bytes, bytearray)):
        raise LogoImageError("That file is not a PNG logo.")
    if len(data) > MAX_BYTES:
        raise LogoImageError("That file is too large.")
    return _png_pixels(data)


def extract_primary(data):
    """Hex of the strongest non-neutral cluster, or NoUsableColor."""
    return _primary(_read_pixels(data))


def _primary(pixels):
    samples = []
    for red, green, blue, alpha in pixels:
        if alpha < 128:
            continue
        lab = _srgb_oklab(red, green, blue)
        chroma = math.hypot(lab[1], lab[2])
        if chroma < NEUTRAL_CHROMA and (lab[0] >= 0.92 or lab[0] <= 0.08):
            continue
        samples.append(lab)
    if len(samples) > 20000:
        step = max(1, len(samples) // 20000)
        samples = samples[::step][:20000]
    chosen = _strongest(_clusters(samples))
    if chosen is None:
        raise NoUsableColor(LOGO_MESSAGE)
    return _hex(_oklch_srgb(*chosen))


def analyze_logo(data):
    pixels = _read_pixels(data)
    return _primary(pixels), _plate_analysis(pixels)


def derive_logo(data, plate=None):
    """The accent family for one PNG. Plate choice stays independent of the sampled color."""
    primary, analysis = analyze_logo(data)
    if plate is None:
        plate = analysis["recommended"]
    if not isinstance(plate, str) or plate not in PLATES:
        raise LogoImageError("Choose a light or dark logo plate.")
    return {
        **derive(primary, empty_message=LOGO_MESSAGE, plate=plate),
        "plate": plate, "contrast": analysis,
    }


def derive_supplied_logo(light, dark=b"", plate=None):
    """The palette for the files a tenant supplied.

    The light file wins when it has a usable color. Otherwise the dark file is used.
    The same rule for every tenant.
    """
    for blob in (bytes(light or b""), bytes(dark or b"")):
        if not blob:
            continue
        try:
            return derive_logo(blob, plate)
        except NoUsableColor:
            continue
    raise NoUsableColor(LOGO_MESSAGE)


def analyze_plate(data):
    return _plate_analysis(_read_pixels(data))


def sidebar_contrast(data, surfaces):
    return _plate_analysis(_read_pixels(data), surfaces)["failures"]


def _plate_analysis(pixels, surfaces=PLATES):
    # Quantize visible pixels so antialiasing and small color variations do not split a lettering color.
    step = max(1, len(pixels) // 20000)
    colors = Counter(pixel for pixel in pixels[::step] if pixel[3] >= 128)
    if not colors:
        visible = next((pixel for pixel in pixels if pixel[3] >= 128), None)
        if visible is None:
            if surfaces is not PLATES:
                return {"failures": dict.fromkeys(surfaces, True)}
            raise LogoImageError("This logo has no visible lettering.")
        colors[visible] = 1
    buckets = Counter()
    for color, count in colors.items():
        buckets[tuple(channel // 16 for channel in color)] += count
    dominant_bucket, _ = buckets.most_common(1)[0]
    dominant = max(
        (color for color in colors if tuple(channel // 16 for channel in color) == dominant_bucket),
        key=colors.get,
    )
    total = colors.total()
    ratios = {}
    failures = {}
    for name, value in surfaces.items():
        background = _parse_hex(value)

        def ratio(color):
            alpha = color[3] / 255
            visible = tuple(alpha * channel + (1 - alpha) * base for channel, base in zip(color, background))
            return contrast(visible, background)

        ratios[name] = ratio(dominant)
        # Ignore isolated edge pixels, but check substantial secondary parts of the mark too.
        low_contrast = sum(count for color, count in colors.items() if ratio(color) < MIN_RATIO)
        failures[name] = ratios[name] < MIN_RATIO or low_contrast >= total * 0.10
    recommended = max(ratios, key=ratios.get)
    alternate = "light" if recommended == "dark" else "dark"
    return {"recommended": recommended, "alternate": alternate, "failures": failures}


def derive(primary, *, empty_message=GRAY_MESSAGE, plate="dark"):
    """Accent family for light and dark from one primary hex. The same function for every tenant."""
    red, green, blue = _parse_hex(primary)
    lightness, chroma, hue = _srgb_oklch(red, green, blue)
    if chroma < NEUTRAL_CHROMA:
        raise NoUsableColor(empty_message)
    light_sel = _paint(0.96, min(0.04, chroma * 0.35), hue)
    dark_sel = _paint(0.30, min(0.055, chroma * 0.45), hue)
    light_surfaces = [(255, 255, 255), (253, 255, 255), light_sel.rgb]
    dark_surfaces = [_paint(0.17, 0.013, 258).rgb, _paint(0.21, 0.015, 258).rgb, dark_sel.rgb]
    light_accent = _fit_text(lightness, chroma, hue, light_surfaces, -1)
    dark_accent = _fit_text(lightness, chroma, hue, dark_surfaces, 1)
    fill, on_fill, on_css = _fit_fill(lightness, chroma, hue)
    # The signed-in tenant badge reads --tenant-tile / --tenant-initial. Stock shells map the
    # tile to --accent (and a 46% dark derivative), which fails for a bright filled primary such
    # as jungleSTEM #8dc63f. The generated palette pins the badge to the filled-accent pair.
    light = {
        "logo-plate": PLATES[plate],
        "accent": light_accent.css,
        "accent-hover": _hover(light_accent, light_surfaces, -0.08).css,
        "sel-bg": light_sel.css,
        "accent-fill": fill.css,
        "accent-fill-hover": _hover(fill, [on_fill], -0.07, against_foreground=True).css,
        "on-accent": on_css,
        "tenant-tile": fill.css,
        "tenant-initial": on_css,
    }
    dark = {
        "logo-plate": PLATES[plate],
        "accent": dark_accent.css,
        "accent-hover": _hover(dark_accent, dark_surfaces, 0.06).css,
        "sel-bg": dark_sel.css,
        "accent-fill": fill.css,
        "accent-fill-hover": light["accent-fill-hover"],
        "on-accent": on_css,
        "tenant-tile": fill.css,
        "tenant-initial": on_css,
    }
    _require_pairs(light, light_surfaces, on_fill)
    _require_pairs(dark, dark_surfaces, on_fill)
    primary_hex = "#{:02x}{:02x}{:02x}".format(red, green, blue)
    return {"primary_hex": primary_hex, "light": light, "dark": dark, "css": theme_css(light, dark)}


def plate_choice(tokens):
    return next((name for name, value in PLATES.items() if value == tokens.get("logo-plate")), "dark")


def plate_css(light, dark):
    # The saved plate accompanies the tenant mark even when a stock accent pack is selected.
    return (
        f':root{{--logo-plate:{PLATES[plate_choice(light)]};}}'
        f':root[data-theme="dark"]{{--logo-plate:{PLATES[plate_choice(dark)]};}}'
    )


def theme_css(light, dark):
    """Accent overlay on the jungleSTEM theme. Surfaces stay the stock theme's; this only replaces the accent family."""
    light_block = _block(_with_tenant_badge(light))
    dark_block = _block(_with_tenant_badge(dark))
    mark = '[data-palette="junglestem"][data-logo-palette="1"]'
    css = (
        f":root{mark}{{{light_block}}}"
        f":root{mark} .app-signed-in{{{light_block}}}"
        f':root[data-theme="dark"]{mark}{{{dark_block}}}'
        f':root[data-theme="dark"]{mark} .app-signed-in{{{dark_block}}}'
    )
    if any(character in css for character in "<>&"):
        raise NoUsableColor(LOGO_MESSAGE)
    return css


def _with_tenant_badge(tokens):
    """Fill in the tenant badge pair from the filled accent when an older row omits them."""
    tokens = dict(tokens)
    if "tenant-tile" not in tokens or "tenant-initial" not in tokens:
        tokens["tenant-tile"] = tokens["accent-fill"]
        tokens["tenant-initial"] = tokens["on-accent"]
    return tokens


def _require_pairs(tokens, surfaces, on_fill):
    accent = _css_rgb(tokens["accent"])
    hover = _css_rgb(tokens["accent-hover"])
    fill = _css_rgb(tokens["accent-fill"])
    fill_hover = _css_rgb(tokens["accent-fill-hover"])
    tile = _css_rgb(tokens["tenant-tile"])
    initial = _css_rgb(tokens["tenant-initial"])
    if any(contrast(color, surface) < MIN_RATIO for color in (accent, hover) for surface in surfaces):
        raise NoUsableColor(LOGO_MESSAGE)
    if contrast(on_fill, fill) < MIN_RATIO or contrast(on_fill, fill_hover) < MIN_RATIO:
        raise NoUsableColor(LOGO_MESSAGE)
    if contrast(initial, tile) < MIN_RATIO:
        raise NoUsableColor(LOGO_MESSAGE)


def _fit_text(lightness, chroma, hue, surfaces, direction):
    painted = _paint(lightness, chroma, hue)
    if _clears(painted.rgb, surfaces):
        return painted
    return _step(lightness, chroma, hue, surfaces, direction)


def _step(lightness, chroma, hue, surfaces, direction):
    current = lightness
    for _ in range(48):
        nxt = current + direction * 0.02
        if nxt < 0.08 or nxt > 0.96:
            break
        current = nxt
        painted = _paint(current, chroma, hue)
        if _clears(painted.rgb, surfaces):
            return painted
    reduced = chroma
    while reduced > 0.02:
        reduced *= 0.8
        painted = _paint(current, reduced, hue)
        if _clears(painted.rgb, surfaces):
            return painted
    raise NoUsableColor(LOGO_MESSAGE)


def _fit_fill(lightness, chroma, hue):
    for direction in (-1, 1):
        current = lightness
        for _ in range(48):
            painted = _paint(current, chroma, hue)
            on_fill, on_css = _on_accent(painted.rgb)
            if on_fill is not None:
                return painted, on_fill, on_css
            nxt = current + direction * 0.02
            if nxt < 0.1 or nxt > 0.92:
                break
            current = nxt
    raise NoUsableColor(LOGO_MESSAGE)


def _on_accent(fill):
    white = (255, 255, 255)
    ink = (8, 19, 30)
    ratios = ((contrast(white, fill), white, "oklch(100% 0 0)"), (contrast(ink, fill), ink, _paint_rgb(ink).css))
    ratio, rgb, css = max(ratios, key=lambda item: item[0])
    if ratio < MIN_RATIO:
        return None, None
    return rgb, css


def _hover(painted, others, delta, *, against_foreground=False):
    stepped = _paint(min(0.96, max(0.08, painted.lightness + delta)), painted.chroma, painted.hue)
    if against_foreground:
        ok = all(contrast(other, stepped.rgb) >= MIN_RATIO for other in others)
    else:
        ok = _clears(stepped.rgb, others)
    return stepped if ok else painted


def _clears(rgb, surfaces):
    return all(contrast(rgb, surface) >= MIN_RATIO for surface in surfaces)


def _strongest(clusters):
    chromatic = []
    for count, lightness, a_axis, b_axis in clusters:
        chroma = math.hypot(a_axis, b_axis)
        if chroma < NEUTRAL_CHROMA:
            continue
        hue = math.degrees(math.atan2(b_axis, a_axis)) % 360
        chromatic.append((count, chroma, lightness, chroma, hue))
    if not chromatic:
        return None
    count, chroma, lightness, chroma, hue = max(chromatic, key=lambda item: (item[0], item[1]))
    return lightness, chroma, hue


def _clusters(samples, k=5, rounds=8):
    if not samples:
        return []
    centers = [samples[0]]
    while len(centers) < min(k, len(samples)):
        farthest, distance = samples[0], -1.0
        for sample in samples:
            nearest = min(_dist2(sample, center) for center in centers)
            if nearest > distance:
                farthest, distance = sample, nearest
        if distance < 1e-10:
            break
        centers.append(farthest)
    for _ in range(rounds):
        groups = [[] for _ in centers]
        for sample in samples:
            groups[min(range(len(centers)), key=lambda index: _dist2(sample, centers[index]))].append(sample)
        centers = [_mean(group) if group else center for group, center in zip(groups, centers)]
    counts = [0] * len(centers)
    for sample in samples:
        counts[min(range(len(centers)), key=lambda index: _dist2(sample, centers[index]))] += 1
    return [(count, *center) for count, center in zip(counts, centers)]


def _mean(group):
    size = len(group)
    return tuple(sum(sample[axis] for sample in group) / size for axis in range(3))


def _dist2(left, right):
    return sum((left[axis] - right[axis]) ** 2 for axis in range(3))


class _Painted:
    def __init__(self, lightness, chroma, hue, rgb, css):
        self.lightness = lightness
        self.chroma = chroma
        self.hue = hue
        self.rgb = rgb
        self.css = css


def _paint(lightness, chroma, hue):
    rgb = _oklch_srgb(lightness, chroma, hue)
    measured = _srgb_oklch(*rgb)
    return _Painted(*measured, rgb, _css_oklch(*measured))


def _paint_rgb(rgb):
    return _Painted(*_srgb_oklch(*rgb), rgb, _css_oklch(*_srgb_oklch(*rgb)))


def _css_oklch(lightness, chroma, hue):
    return f"oklch({lightness * 100:.2f}% {chroma:.4f} {hue % 360:.2f})"


def _css_rgb(css):
    # oklch(L% C H) as produced above. Re-painted so contrast uses the sRGB CSS will draw.
    parts = css.removeprefix("oklch(").removesuffix(")").split()
    return _oklch_srgb(float(parts[0][:-1]) / 100, float(parts[1]), float(parts[2]))


def _block(tokens):
    return "".join(f"--{key}:{tokens[key]};" for key in TOKEN_ORDER)


def _parse_hex(primary):
    if not isinstance(primary, str) or _HEX.fullmatch(primary) is None:
        raise LogoImageError("Choose a color.")
    return tuple(int(primary[index:index + 2], 16) for index in (1, 3, 5))


def _hex(rgb):
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _luminance(rgb):
    def channel(value):
        encoded = value / 255
        if encoded <= 0.04045:
            return encoded / 12.92
        return ((encoded + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(value) for value in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _cbrt(value):
    return math.copysign(abs(value) ** (1 / 3), value)


def _srgb_oklab(red, green, blue):
    def linear(value):
        encoded = value / 255
        if encoded <= 0.04045:
            return encoded / 12.92
        return ((encoded + 0.055) / 1.055) ** 2.4

    red, green, blue = linear(red), linear(green), linear(blue)
    long = _cbrt(0.4122214708 * red + 0.5363325363 * green + 0.0514459929 * blue)
    medium = _cbrt(0.2119034982 * red + 0.6806995451 * green + 0.1073969566 * blue)
    short = _cbrt(0.0883024619 * red + 0.2817188376 * green + 0.6299787005 * blue)
    return (
        0.2104542553 * long + 0.7936177850 * medium - 0.0040720468 * short,
        1.9779984951 * long - 2.4285922050 * medium + 0.4505937099 * short,
        0.0259040371 * long + 0.7827717662 * medium - 0.8086757660 * short,
    )


def _srgb_oklch(red, green, blue):
    lightness, a_axis, b_axis = _srgb_oklab(red, green, blue)
    hue = math.degrees(math.atan2(b_axis, a_axis)) % 360
    return lightness, math.hypot(a_axis, b_axis), hue


def _oklch_srgb(lightness, chroma, hue):
    radians = math.radians(hue)
    a_axis = chroma * math.cos(radians)
    b_axis = chroma * math.sin(radians)
    if _channels_in_gamut(_oklab_linear(lightness, a_axis, b_axis)):
        scale = 1.0
    else:
        low, scale = 0.0, 0.0
        high = 1.0
        for _ in range(20):
            mid = (low + high) / 2
            if _channels_in_gamut(_oklab_linear(lightness, a_axis * mid, b_axis * mid)):
                low = mid
            else:
                high = mid
        scale = low
    linear = _oklab_linear(lightness, a_axis * scale, b_axis * scale)
    return tuple(max(0, min(255, round(_gamma(channel) * 255))) for channel in linear)


def _channels_in_gamut(linear):
    return all(-0.002 <= _gamma(channel) <= 1.002 for channel in linear)


def _gamma(channel):
    if channel <= 0.0031308:
        return 12.92 * channel
    return 1.055 * math.copysign(abs(channel) ** (1 / 2.4), channel) - 0.055


def _oklab_linear(lightness, a_axis, b_axis):
    long = lightness + 0.3963377774 * a_axis + 0.2158037573 * b_axis
    medium = lightness - 0.1055613458 * a_axis - 0.0638541728 * b_axis
    short = lightness - 0.0894841775 * a_axis - 1.2914855480 * b_axis
    long, medium, short = long ** 3, medium ** 3, short ** 3
    return (
        4.0767416621 * long - 3.3077115913 * medium + 0.2309699292 * short,
        -1.2684380046 * long + 2.6097574011 * medium - 0.3413193965 * short,
        -0.0041960863 * long - 0.7034186147 * medium + 1.7076147010 * short,
    )


def _png_pixels(data):
    if not data.startswith(_PNG):
        raise LogoImageError("That file is not a PNG logo.")
    position = 8
    width = height = color_type = None
    compressed = bytearray()
    while position + 8 <= len(data):
        length = int.from_bytes(data[position:position + 4], "big")
        kind = data[position + 4:position + 8]
        chunk = data[position + 8:position + 8 + length]
        position += 12 + length
        if len(chunk) != length:
            raise LogoImageError("That file is not a PNG logo.")
        if kind == b"IHDR":
            if len(chunk) != 13:
                raise LogoImageError("That file is not a PNG logo.")
            width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunk)
            if bit_depth != 8 or color_type not in (2, 6) or compression or filtering or interlace:
                raise LogoImageError("That file is not a PNG logo.")
            if width < 1 or height < 1 or width * height > MAX_PIXELS:
                raise LogoImageError("That file is too large.")
        elif kind == b"IDAT":
            compressed.extend(chunk)
        elif kind == b"IEND":
            break
    if width is None or not compressed:
        raise LogoImageError("That file is not a PNG logo.")
    channels = 4 if color_type == 6 else 3
    stride = width * channels
    expected = height * (stride + 1)
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(bytes(compressed), expected + 1)
    except zlib.error as exc:
        raise LogoImageError("That file is not a PNG logo.") from exc
    if len(raw) != expected or not decoder.eof:
        raise LogoImageError("That file is not a PNG logo.")
    previous = bytearray(stride)
    cursor = 0
    pixels = []
    for _ in range(height):
        filter_type = raw[cursor]
        cursor += 1
        row = bytearray(raw[cursor:cursor + stride])
        cursor += stride
        if filter_type > 4:
            raise LogoImageError("That file is not a PNG logo.")
        restored = bytearray(stride)
        for index, value in enumerate(row):
            left = restored[index - channels] if index >= channels else 0
            up = previous[index]
            upper_left = previous[index - channels] if index >= channels else 0
            if filter_type == 1:
                value = (value + left) & 255
            elif filter_type == 2:
                value = (value + up) & 255
            elif filter_type == 3:
                value = (value + ((left + up) // 2)) & 255
            elif filter_type == 4:
                value = (value + _paeth(left, up, upper_left)) & 255
            restored[index] = value
        previous = restored
        for index in range(width):
            offset = index * channels
            alpha = restored[offset + 3] if channels == 4 else 255
            pixels.append((restored[offset], restored[offset + 1], restored[offset + 2], alpha))
    return pixels


def _paeth(left, up, upper_left):
    estimate = left + up - upper_left
    distances = (abs(estimate - left), abs(estimate - up), abs(estimate - upper_left))
    return (left, up, upper_left)[distances.index(min(distances))]
