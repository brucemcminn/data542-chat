"""The two picture tools: show the site's own diagram, or draw a new one as SVG."""

from __future__ import annotations

from typing import Any
from xml.etree import ElementTree

from data import Result

SVG = "{http://www.w3.org/2000/svg}"
MAX_CHARS = 12_000
SHAPES = {"svg", "g", "defs", "marker", "title", "desc", "rect", "circle", "ellipse", "line", "polyline", "polygon",
          "path", "text", "tspan", "linearGradient", "radialGradient", "stop", "clipPath"}

TOOLS = [
    {
        "name": "show_platform_diagram",
        "description": "Show the visitor the site's own architecture diagram. It covers the whole platform as it runs "
                       "today: the weather, swing trading, and currency pipelines, from their sources through "
                       "scheduled AWS jobs and S3 to CloudFront, Power BI, and the site. Use it when someone wants to "
                       "see the whole platform.",
        "strict": True,
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "draw",
        "description": "Draw a flow chart, sketch, or simple chart and show it to the visitor above your answer. "
                       "An answer shows one drawing: if you draw again, the new one replaces it. "
                       "Write one SVG document that starts with <svg xmlns=\"http://www.w3.org/2000/svg\" "
                       "viewBox=\"0 0 760 H\">, with H as tall as the drawing needs. Keep it under 5,000 characters: "
                       "about 12 boxes at most, short labels, and no decoration.\n"
                       "Layout: leave 20 units of margin, and don't let shapes, arrows, or words overlap. Use text of "
                       "14 units or larger. SVG text doesn't wrap, so give each line its own <text> or <tspan>, and "
                       "allow 8 units of width per character at size 14, plus padding.\n"
                       "Colors, for the page's dark background (don't draw a background): boxes #1c1840 with "
                       "#5a4aaa borders, main text #e8e0f0, secondary text #9b92c0, arrows and highlights #FFB347, "
                       "and #FF6B35 or #FFD166 for another series. Use font-family Georgia, serif.\n"
                       "Only plain shapes, paths, text, gradients, and markers work. Scripts, style sheets, images, links, "
                       "and HTML don't.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "A short caption."},
                "description": {"type": "string", "description": "What the drawing shows, in a sentence or two, for "
                                                                 "visitors who can't see it."},
                "svg": {"type": "string"},
            },
            "required": ["title", "description", "svg"],
            "additionalProperties": False,
        },
    },
]
NAMES = {tool["name"] for tool in TOOLS}


def run(name: str, arguments: dict[str, Any]) -> tuple[Result, dict[str, Any] | None]:
    """What Claude reads, and the picture for the page if there is one."""
    if name == "show_platform_diagram":
        return Result("The platform diagram is now on the page, above your answer."), {"type": "platform_diagram"}
    problem = check(arguments["svg"])
    if problem:
        return Result(f"The drawing was not shown. {problem}", is_error=True), None
    picture = {"type": "drawing", **{key: arguments[key] for key in ("title", "description", "svg")}}
    return Result("The drawing is now on the page, above your answer."), picture


def check(svg: str) -> str | None:
    """Why a drawing can't be shown, or None. The page also shows it as an image, where nothing in it can run."""
    if len(svg) > MAX_CHARS:
        return f"It is over {MAX_CHARS:,} characters. Make it simpler."
    if "<!doctype" in svg.lower():
        return "Leave out the DOCTYPE."
    try:
        root = ElementTree.fromstring(svg)
    except ElementTree.ParseError as exc:
        return f"It is not valid XML: {exc}."
    if root.tag != f"{SVG}svg" or not root.get("viewBox"):
        return 'It must be one <svg> element with xmlns="http://www.w3.org/2000/svg" and a viewBox.'
    for element in root.iter():
        if element.tag.removeprefix(SVG) not in SHAPES:
            return f"<{element.tag.split('}')[-1]}> is not allowed."
        for name, value in element.attrib.items():
            if name.split("}")[-1].lower().startswith(("on", "href")) or "url(" in value.replace("url(#", ""):
                return f"The {name.split('}')[-1]} attribute can't be used like that."
    return None
