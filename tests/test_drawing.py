"""Pictures: what reaches the page, what is refused, and what a follow-up can see."""

import pytest

from fakes import text, tool

XMLNS = 'xmlns="http://www.w3.org/2000/svg"'
GOOD = (f'<svg {XMLNS} viewBox="0 0 760 100"><!-- arrows --><defs><marker id="a"><path d="M0 0L9 5"/></marker></defs>'
        '<line x1="0" x2="9" marker-end="url(#a)"/><text x="1">Station &amp; S3 → Power BI</text></svg>')


def draw(svg):
    return tool("draw", title="How it flows", description="A flow chart.", svg=svg)


def test_a_drawing_reaches_the_page_and_is_saved(site):
    s = site(draw(GOOD), text("There it is."))
    events = s.ask()
    picture = {"type": "drawing", "title": "How it flows", "description": "A flow chart.", "svg": GOOD}
    assert [e for e in events if e["type"] == "drawing"] == [picture]
    assert events[-1]["type"] == "done"
    assert {"type": "status", "text": "Drawing"} in events
    assert s.items("conversation#")[0]["pictures"] == [picture]
    assert s.data.calls == []


def test_a_corrected_drawing_replaces_the_first(site):
    fixed = GOOD.replace("S3", "Lambda")
    s = site(tool("show_platform_diagram"), draw(GOOD), draw(fixed), text("Fixed."))
    s.ask()
    saved = s.items("conversation#")[0]["pictures"]
    assert [p["type"] for p in saved] == ["platform_diagram", "drawing"] and saved[1]["svg"] == fixed


def test_the_platform_diagram(site):
    events = site(tool("show_platform_diagram"), text("That's all of it.")).ask()
    assert {"type": "platform_diagram"} in events


@pytest.mark.parametrize("svg, reason", [
    (f'<svg {XMLNS} viewBox="0 0 9 9"><script>alert(1)</script></svg>', "<script>"),
    (f'<svg {XMLNS} viewBox="0 0 9 9"><foreignObject/></svg>', "<foreignObject>"),
    (f'<svg {XMLNS} viewBox="0 0 9 9"><image href="https://example.com/a.png"/></svg>', "<image>"),
    (f'<svg {XMLNS} viewBox="0 0 9 9"><rect onclick="alert(1)"/></svg>', "onclick"),
    (f'<svg {XMLNS} viewBox="0 0 9 9"><rect fill="url(https://example.com/a)"/></svg>', "fill"),
    (f'<!DOCTYPE svg [<!ENTITY a "b">]><svg {XMLNS} viewBox="0 0 9 9"/>', "DOCTYPE"),
    (f'<svg {XMLNS} viewBox="0 0 9 9"><rect></svg>', "valid XML"),
    ('<svg viewBox="0 0 9 9"/>', "xmlns"),
    (f'<svg {XMLNS}/>', "viewBox"),
    ("<p>hello</p>", "one <svg>"),
    (f'<svg {XMLNS} viewBox="0 0 9 9"><desc>{"x" * 12_000}</desc></svg>', "simpler"),
])
def test_a_bad_drawing_goes_back_to_claude_and_stays_off_the_page(site, svg, reason):
    s = site(draw(svg), text("I couldn't draw that."))
    assert "drawing" not in [e["type"] for e in s.ask()]
    result = s.claude.requests[1]["messages"][-1]["content"][0]
    assert result["is_error"] and reason in result["content"]


def test_a_follow_up_sees_only_the_latest_drawing(site):
    s = site(draw(GOOD), text("One."), draw(GOOD.replace("S3", "Lambda")), text("Two."), text("Three."))
    conversation = s.ask()[-1]["conversation_id"]
    s.ask(conversation=conversation)
    s.ask(conversation=conversation)
    first, _, second, *_ = s.claude.requests[-1]["messages"]
    assert "How it flows" in first["content"] and "<svg" not in first["content"]
    assert "Station &amp; Lambda" in second["content"]


