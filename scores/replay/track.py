"""Извлечение карты Inkscape. Исходный SVG не сохраняем и не отдаём браузеру."""

import base64
import json
import math
import re
from io import BytesIO
from xml.etree import ElementTree as ET

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile
from django.utils.translation import gettext as _
from PIL import Image

from seasons.track_download import MAX_IMAGE_BYTES

SVG = "{http://www.w3.org/2000/svg}"
LABEL = "{http://www.inkscape.org/namespaces/inkscape}label"
HREF = "{http://www.w3.org/1999/xlink}href"
PNG = "data:image/png;base64,"


def _numbers(value: str) -> list[float]:
    if len(value) > 2048:
        raise ValueError
    result = [float(v) for v in re.split(r"[,\s]+", value.strip())]
    if not all(abs(v) <= 1e9 for v in result):
        raise ValueError
    return result


def _transform(element: ET.Element, parents: dict[ET.Element, ET.Element]) -> tuple[float, ...]:
    # Читаем преобразования от объекта к корню, включая инверсию Y у клеток.
    a, b, c, d, e, f = 1, 0, 0, 1, 0, 0
    depth = 0
    while element in parents:
        depth += 1
        value = element.get("transform", "").strip()
        if depth > 64 or len(value) > 1024:
            raise ValueError
        while value:
            match = re.search(r"(matrix|translate|scale)\(([^()]*)\)$", value)
            if not match:
                raise ValueError
            values = _numbers(match[2])
            if match[1] != "matrix" and len(values) not in (1, 2):
                raise ValueError
            if match[1] == "translate":
                x, y = values if len(values) == 2 else (values[0], 0)
                values = [1, 0, 0, 1, x, y]
            elif match[1] == "scale":
                x, y = values if len(values) == 2 else (values[0], values[0])
                values = [x, 0, 0, y, 0, 0]
            m, n, p, q, r, s = values
            a, b, c, d, e, f = (
                m * a + p * b,
                n * a + q * b,
                m * c + p * d,
                n * c + q * d,
                m * e + p * f + r,
                n * e + q * f + s,
            )
            value = value[: match.start()].rstrip(" ,")
        element = parents[element]
    if not all(math.isfinite(v) and abs(v) <= 1e9 for v in (a, b, c, d, e, f)):
        raise ValueError
    return a, b, c, d, e, f


def _box(element: ET.Element) -> tuple[float, float, float, float]:
    x, y, w, h = (float(element.get(key, "0")) for key in ("x", "y", "width", "height"))
    if not (w > 0 and h > 0 and all(abs(v) <= 1e9 for v in (x, y, w, h))):
        raise ValueError
    return x, y, w, h


def _style(element: ET.Element) -> dict[str, str]:
    style = dict(element.items())
    for item in element.get("style", "").split(";"):
        key, _, value = item.partition(":")
        style[key.strip()] = value.strip()
    return style


def _background(image: ET.Element, root: ET.Element, output: ET.Element) -> tuple[int, int]:
    url = image.get(HREF) or image.get("href", "")
    if not url.startswith(PNG):
        raise ValueError
    raw = base64.b64decode("".join(url[len(PNG) :].split()), validate=True)
    with Image.open(BytesIO(raw), formats=("PNG",)) as bitmap:
        if bitmap.width * bitmap.height > 24_000_000:
            raise ValidationError(_("The image must be at most 24 MP."))
        pixels = bitmap.size
        cleaned = BytesIO()
        rgba = bitmap.convert("RGBA")
        rgba.info.clear()
        rgba.save(cleaned, "PNG")
    attrs = {
        "href": PNG + base64.b64encode(cleaned.getvalue()).decode(),
        "preserveAspectRatio": "none",
        "image-rendering": "pixelated",
    }
    effect = _style(image).get("filter", "none")
    if effect != "none":
        filters = [el for el in root.iter(SVG + "filter") if effect == f"url(#{el.get('id')})"]
        [effect_node] = filters
        [matrix] = effect_node.findall(SVG + "feColorMatrix")
        values = _numbers(matrix.get("values", ""))
        if len(values) != 20:
            raise ValueError
        node = ET.SubElement(
            output, "filter", id="mapFilter", attrib={"color-interpolation-filters": "sRGB"}
        )
        ET.SubElement(node, "feColorMatrix", values=" ".join(map(str, values)))
        attrs["filter"] = "url(#mapFilter)"
    ET.SubElement(output, "image", attrs)
    return pixels


def _geometry(node: ET.Element, source: ET.Element, matrix: tuple[float, ...]) -> None:
    node.set("transform", "matrix(" + " ".join(map(str, matrix)) + ")")
    for key, value in _style(source).items():
        if key in {"stroke", "fill"} and re.fullmatch(r"#[\da-fA-F]{3,8}|none", value):
            node.set(key, value)
        if key in {"stroke-width", "stroke-opacity", "fill-opacity", "opacity"}:
            [number] = _numbers(value)
            node.set(key, str(number))


def _extract(root: ET.Element) -> dict[str, object]:
    if root.tag != SVG + "svg" or root.get("transform"):
        raise ValueError
    parents = {child: parent for parent in root.iter() for child in parent}
    if any(n.tag == SVG + "svg" for n in parents):
        raise ValueError
    [image] = root.iter(SVG + "image")
    [anchor] = [g for g in root.iter(SVG + "g") if g.get("id") == "anchor"]
    x, z = _numbers(anchor.get(LABEL, ""))
    ix, iy, iw, ih = _box(image)
    a, b, c, d, e, f = _transform(image, parents)
    if a <= 0 or d <= 0 or b or c:
        raise ValueError
    left, top, width, height = ix * a + e, iy * d + f, iw * a, ih * d
    if not width or not height:
        raise ValueError
    output = ET.Element(
        "svg", xmlns=SVG[1:-1], viewBox=f"{left} {top} {width} {height}", preserveAspectRatio="none"
    )
    pw, ph = _background(image, root, output)
    background = output.find("image")
    background.set("x", str(left))
    background.set("y", str(top))
    background.set("width", str(width))
    background.set("height", str(height))
    output.set("width", str(pw))
    output.set("height", str(ph))
    for path in root.iter(SVG + "path"):
        commands = path.get("d", "")
        if not re.fullmatch(r"[MmLlHhVvCcSsQqTtAaZz0-9eE+.,\s-]+", commands):
            raise ValueError
        _geometry(ET.SubElement(output, "path", d=commands), path, _transform(path, parents))
    xs, ys = [], []
    for rect in anchor.iter(SVG + "rect"):
        rx, ry, rw, rh = _box(rect)
        matrix = _transform(rect, parents)
        a, b, c, d, e, f = matrix
        for u in (rx, rx + rw):
            for v in (ry, ry + rh):
                xs.append(a * u + c * v + e)
                ys.append(b * u + d * v + f)
        shape = ET.SubElement(output, "rect", x=str(rx), y=str(ry), width=str(rw), height=str(rh))
        _geometry(shape, rect, matrix)
    px = ((min(xs) + max(xs)) / 2 - left) * pw / width
    py = ((min(ys) + max(ys)) / 2 - top) * ph / height
    if not (0 <= px <= pw and 0 <= py <= ph):
        raise ValueError
    return {
        "width": pw,
        "height": ph,
        "left": x - px,
        "top": z - py,
        "image": "data:image/svg+xml;base64," + base64.b64encode(ET.tostring(output)).decode(),
    }


class _MapBuilder(ET.TreeBuilder):
    def __init__(self) -> None:
        super().__init__()
        self.remaining = 10000

    def start(self, tag: str, attrs: dict[str, str]) -> ET.Element:
        self.remaining -= 1
        if self.remaining < 0:
            raise ValueError
        return super().start(tag, attrs)

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ValueError


def prepare_track(upload: UploadedFile) -> ContentFile:
    if upload.size > MAX_IMAGE_BYTES:
        raise ValidationError(_("The image must be at most 10 MB."))
    try:
        text = upload.read().decode("utf-8-sig")
        if not upload.name.lower().endswith(".svg"):
            raise ValueError
        # Запрещаем DTD и объявления сущностей до разбора содержимого.
        parser = ET.XMLParser(target=_MapBuilder())  # noqa: S314
        parser.feed(text)
        track = _extract(parser.close())
    except (ValueError, SyntaxError, OSError, Image.DecompressionBombError) as exc:
        raise ValidationError(
            _(
                "Upload an Inkscape SVG with one embedded PNG and an anchor group "
                "of rectangles labelled X Z."
            )
        ) from exc
    return ContentFile(json.dumps(track, allow_nan=False).encode(), name="track")
