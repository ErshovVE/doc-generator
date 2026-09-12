from __future__ import annotations

from docgen.builder import build_docx
from docgen.content.base import ContentBlock
from docgen.style import ParagraphStyleConfig, RandomStyleConfig, StyleSampler


def _heading_paragraph(config: RandomStyleConfig, seed: int):
    sampler = StyleSampler(config, seed=seed)
    doc = build_docx([ContentBlock(type="heading", text="Sample Heading", level=1)], sampler)
    return next(p for p in doc.paragraphs if p.text == "Sample Heading")


def test_heading_gets_named_style_when_probability_is_one():
    config = RandomStyleConfig(paragraph=ParagraphStyleConfig(named_heading_style_probability=1.0))
    paragraph = _heading_paragraph(config, seed=1)
    assert paragraph.style.name == "Heading 1"


def test_heading_keeps_normal_style_when_probability_is_zero():
    config = RandomStyleConfig(paragraph=ParagraphStyleConfig(named_heading_style_probability=0.0))
    paragraph = _heading_paragraph(config, seed=1)
    assert paragraph.style.name != "Heading 1"


def test_named_heading_style_does_not_change_visual_formatting():
    # The direct run formatting (size/color/bold/etc, sampled the same way
    # either way) must still win over whatever the "Heading 1" style
    # itself defaults to -- assigning the style is purely semantic
    # metadata, not a visual change.
    styled = RandomStyleConfig(paragraph=ParagraphStyleConfig(named_heading_style_probability=1.0))
    unstyled = RandomStyleConfig(paragraph=ParagraphStyleConfig(named_heading_style_probability=0.0))

    styled_paragraph = _heading_paragraph(styled, seed=1)
    unstyled_paragraph = _heading_paragraph(unstyled, seed=1)

    styled_run = styled_paragraph.runs[0]
    unstyled_run = unstyled_paragraph.runs[0]
    assert styled_run.font.size == unstyled_run.font.size
    assert styled_run.font.name == unstyled_run.font.name
    assert styled_run.font.color.rgb == unstyled_run.font.color.rgb


def test_heading_level_beyond_9_clamps_to_a_valid_style():
    config = RandomStyleConfig(paragraph=ParagraphStyleConfig(named_heading_style_probability=1.0))
    sampler = StyleSampler(config, seed=1)
    doc = build_docx([ContentBlock(type="heading", text="Deep Heading", level=12)], sampler)
    paragraph = next(p for p in doc.paragraphs if p.text == "Deep Heading")
    assert paragraph.style.name == "Heading 9"
