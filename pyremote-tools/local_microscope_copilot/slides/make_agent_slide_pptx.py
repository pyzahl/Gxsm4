#!/usr/bin/env python3
"""
Build an editable PowerPoint version of the Beamer slide "Building a new SPM-aware agent"
(slide 8 of local-microscope-copilot.tex): background, both picture crops, text boxes, the
Map/Plan/Act/Learn loop as native shapes, and the talk track as speaker notes.

Requires python-pptx (pip install python-pptx). Run from this folder:
    python3 make_agent_slide_pptx.py      ->  spm-agent-slide.pptx
"""
import math
import os

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt
from lxml import etree

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "spm-agent-slide.pptx")

WHITE = RGBColor(0xFF, 0xFF, 0xFF)
LIME = RGBColor(0xB2, 0xD3, 0x3B)
CYAN = RGBColor(0x00, 0x8C, 0xB4)        # gxsmcyan, slightly darkened for white text
HIGHLIGHT = RGBColor(0xF4, 0xD9, 0x85)
HIGHLIGHT_BODY = RGBColor(0xFF, 0xF8, 0xE5)
BLACK = RGBColor(0, 0, 0)
DARKLIME = RGBColor(0x2E, 0x36, 0x10)

NOTES = (
    "Talk track, about 1-2 min\n"
    "1. Pictures: this is what we want -- molecules resolved bond by bond with a CO tip, up to unknown "
    "molecules in meteorite samples.\n"
    "2. Numbers: we already have the experience -- 300 reviewed sessions since 2012, about 45,000 scans and "
    "12,000 tip-tuning actions, each with the tip state before and after, context tagged and analysed by Claude.\n"
    "3. Loop: the agent maps the sample, plans toward the science goal, acts, and learns from the result; the "
    "expert approves, corrects and teaches at the plan step.\n"
    "4. Runs 24/7: SPM work is slow and time-consuming, and tired operators make mistakes that cause setbacks.\n"
    "Image credits: CO-tip crop from the Energy & Fuels cover (March 2019, ExxonMobil); meteorite molecule crop "
    "from Project Stardust, National MagLab (FL), via Brookhaven National Laboratory."
)


def text(slide, x, y, w, h, runs, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    """Add a text box.

    Args:
        slide (pptx.slide.Slide): slide.
        x (float): left edge (inch).
        y (float): top edge (inch).
        w (float): width (inch).
        h (float): height (inch).
        runs (list[list[tuple[str, float, bool, RGBColor]]]): paragraphs, each a list of (text, size pt, bold, color).
        align (PP_ALIGN, optional): paragraph alignment. Defaults to left.
        anchor (MSO_ANCHOR, optional): vertical anchor. Defaults to top.

    Returns:
        pptx.shapes.autoshape.Shape: the text box.
    """
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = Inches(0.02)
    tf.margin_top = tf.margin_bottom = Inches(0.01)
    for i, para in enumerate(runs):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        for t, size, bold, color in para:
            r = p.add_run()
            r.text = t
            r.font.size = Pt(size)
            r.font.bold = bold
            r.font.color.rgb = color
    return tb


def arrow(slide, x1, y1, x2, y2, color, width=2.0):
    """Add a straight arrow.

    Args:
        slide (pptx.slide.Slide): slide.
        x1 (float): start x (inch).
        y1 (float): start y (inch).
        x2 (float): end x (inch), with the arrow head.
        y2 (float): end y (inch).
        color (RGBColor): line color.
        width (float, optional): line width (pt). Defaults to 2.0.

    Returns:
        pptx.shapes.connector.Connector: the arrow.
    """
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = color
    c.line.width = Pt(width)
    ln = c.line._get_or_add_ln()
    tail = etree.SubElement(ln, qn("a:tailEnd"))
    tail.set("type", "triangle")
    tail.set("w", "med")
    tail.set("len", "med")
    return c


def box(slide, x, y, w, h, fill, line, lines, size=10, color=WHITE, bold=False, shape=MSO_SHAPE.ROUNDED_RECTANGLE):
    """Add a filled shape with centered text.

    Args:
        slide (pptx.slide.Slide): slide.
        x (float): left edge (inch).
        y (float): top edge (inch).
        w (float): width (inch).
        h (float): height (inch).
        fill (RGBColor | None): fill color; None = transparent.
        line (RGBColor): outline color.
        lines (list[str]): text, one paragraph per entry.
        size (float, optional): font size (pt). Defaults to 10.
        color (RGBColor, optional): text color. Defaults to WHITE.
        bold (bool, optional): bold text. Defaults to False.
        shape (MSO_SHAPE, optional): shape. Defaults to a rounded rectangle.

    Returns:
        pptx.shapes.autoshape.Shape: the shape.
    """
    s = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    if fill is None:
        s.fill.background()
    else:
        s.fill.solid()
        s.fill.fore_color.rgb = fill
    s.line.color.rgb = line
    s.line.width = Pt(1.25)
    tf = s.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Inches(0.03)
    for i, t in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = PP_ALIGN.CENTER
        r = p.add_run()
        r.text = t
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.color.rgb = color
    return s


def main():
    """Build the slide and write OUT.

    Returns:
        None.
    """
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    slide = prs.slides.add_slide(prs.slide_layouts[6])        # blank

    slide.shapes.add_picture(os.path.join(HERE, "backgrounds/dark-background.jpeg"), 0, 0,
                             prs.slide_width, prs.slide_height)

    text(slide, 0.45, 0.3, 9.0, 0.7, [[("Building a new SPM-aware agent", 30, False, WHITE)]])

    # --- left: goal pictures --------------------------------------------------------------
    ih = 2.25
    co = slide.shapes.add_picture(os.path.join(HERE, "figures/co-tip-hrafm-crop.png"),
                                  Inches(0.45), Inches(1.45), height=Inches(ih))
    met_x = 0.45 + co.width / 914400 + 0.08
    met = slide.shapes.add_picture(os.path.join(HERE, "figures/meteorite-molecule-hrafm-crop.png"),
                                   Inches(met_x), Inches(1.45), height=Inches(ih))
    text(slide, 0.35, 3.75, co.width / 914400 + 0.2, 0.3, [[("ExxonMobil (Energy & Fuels)", 9, False, WHITE)]],
         align=PP_ALIGN.CENTER)
    text(slide, met_x - 0.25, 3.75, met.width / 914400 + 0.5, 0.45,
         [[('Project "Stardust"', 9, False, WHITE)], [("(Nat. MagLab, FL)", 9, False, WHITE)]], align=PP_ALIGN.CENTER)
    text(slide, 0.35, 4.35, 4.3, 0.8, [[("The goal: molecules resolved bond by bond", 17, True, WHITE)]],
         align=PP_ALIGN.CENTER)
    text(slide, 0.35, 5.05, 4.3, 0.5,
         [[("CO-tip HR-AFM — from reference molecules to unknown species in meteorite samples.", 10, False, WHITE)]],
         align=PP_ALIGN.CENTER)

    # --- middle: training data numbers -------------------------------------------------------
    mx, mw = 4.75, 3.0
    text(slide, mx, 1.2, mw, 0.35, [[("Training/reference data", 15, True, WHITE)]], align=PP_ALIGN.CENTER)
    text(slide, mx, 1.55, mw, 0.3, [[("context tagged and analysed by Claude", 10, False, WHITE)]],
         align=PP_ALIGN.CENTER)
    for k, (num, lab) in enumerate((("300", "sessions since 2012"), ("45 k", "scans"), ("12 k", "tip-tuning actions"))):
        y = 1.9 + k * 1.2
        text(slide, mx, y, mw, 0.75, [[(num, 44, True, LIME)]], align=PP_ALIGN.CENTER)
        text(slide, mx, y + 0.72, mw, 0.35, [[(lab, 15, False, WHITE)]], align=PP_ALIGN.CENTER)

    # --- right: agent loop ----------------------------------------------------------------------
    cx, cy, R, d = 9.25, 3.35, 1.1, 0.9
    pos = {"Map": 90, "Plan": 0, "Act": 270, "Learn": 180}
    ctr = {}
    for name, ang in pos.items():
        x = cx + R * math.cos(math.radians(ang))
        y = cy - R * math.sin(math.radians(ang))
        ctr[name] = (x, y)
        box(slide, x - d / 2, y - d / 2, d, d, CYAN, WHITE, [name], size=12, bold=True, shape=MSO_SHAPE.OVAL)
    order = ["Map", "Plan", "Act", "Learn", "Map"]
    for a, b in zip(order, order[1:]):            # arrows between circle rims, offset outward like the arc
        (x1, y1), (x2, y2) = ctr[a], ctr[b]
        ux, uy = x2 - x1, y2 - y1
        L = math.hypot(ux, uy)
        ux, uy = ux / L, uy / L
        r0 = d / 2 + 0.05
        mxo, myo = (x1 + x2) / 2 - cx, (y1 + y2) / 2 - cy      # push outward from the loop center
        mo = math.hypot(mxo, myo)
        ox, oy = 0.12 * mxo / mo, 0.12 * myo / mo
        arrow(slide, x1 + ux * r0 + ox, y1 + uy * r0 + oy, x2 - ux * r0 + ox, y2 - uy * r0 + oy, WHITE)
    text(slide, cx - 0.5, cy - 0.3, 1.0, 0.6, [[("tip state", 9, False, WHITE)], [("map", 9, False, WHITE)]],
         align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    px, py = ctr["Plan"]
    box(slide, 11.05, 2.75, 1.1, 0.55, DARKLIME, LIME, ["science", "goal"], size=10, bold=True)
    arrow(slide, 11.05, 3.02, px + d / 2 + 0.02, py - 0.12, LIME)
    box(slide, 11.05, 3.55, 1.25, 0.85, None, WHITE, ["expert:", "approve,", "correct, teach"], size=9)
    arrow(slide, 11.05, 3.9, px + d / 2 - 0.05, py + 0.2, WHITE)
    text(slide, 7.75, 5.0, 5.0, 0.35, [[("Runs 24/7", 15, True, LIME)]], align=PP_ALIGN.CENTER)
    text(slide, 7.75, 5.33, 5.0, 0.5,
         [[("SPM work is slow and time-consuming — tired operators make mistakes that cause setbacks.", 10, False,
            WHITE)]], align=PP_ALIGN.CENTER)

    # --- bottom block ---------------------------------------------------------------------------
    bx, bw = 0.45, 12.43
    t = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(bx), Inches(6.0), Inches(bw), Inches(0.48))
    t.fill.solid(); t.fill.fore_color.rgb = HIGHLIGHT; t.line.fill.background()
    b = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(bx), Inches(6.48), Inches(bw), Inches(0.45))
    b.fill.solid(); b.fill.fore_color.rgb = HIGHLIGHT_BODY; b.line.fill.background()
    text(slide, bx + 0.1, 6.02, bw - 0.2, 0.45,
         [[("From 14 years of expert sessions to an agent that plans, acts and learns", 18, False, BLACK)]],
         anchor=MSO_ANCHOR.MIDDLE)
    text(slide, bx + 0.1, 6.5, bw - 0.2, 0.42,
         [[("Every past decision is a training example — the agent weighs trade-offs like an expert, "
            "the expert stays in control.", 12, False, BLACK)]], anchor=MSO_ANCHOR.MIDDLE)

    slide.notes_slide.notes_text_frame.text = NOTES
    prs.save(OUT)
    print("written", OUT)


if __name__ == "__main__":
    main()
