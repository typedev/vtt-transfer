"""End-to-end smoke test on a synthetic font, for CI (no real fonts in the repo).

Builds a small unhinted TrueType font, gives it VTT sources with `fresh.prepare` and a bit of Talk,
then runs vtt-transfer onto a new version (one glyph added, one outline moved) and vtt-ship on the
result, and cuts a static out of a variable version with `cvar` (the instanced CVT must survive the
transfer's compile), and gives VTT sources to an unhinted VF (heights per master into TSIC → cvar).
Run: `uv run python tests/smoke.py`. Exits non-zero on failure.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._g_l_y_f import Glyph, GlyphComponent

from vtt_transfer import cli, control, core, fresh, ship, static

UPM = 1000


def rect(pen, x0, y0, x1, y1):
    pen.moveTo((x0, y0))
    pen.lineTo((x0, y1))
    pen.lineTo((x1, y1))
    pen.lineTo((x1, y0))
    pen.closePath()


def oval(pen, x0, y0, x1, y1):
    xm, ym = (x0 + x1) // 2, (y0 + y1) // 2
    pen.moveTo((xm, y0))
    pen.qCurveTo((x0, y0), (x0, ym))
    pen.qCurveTo((x0, y1), (xm, y1))
    pen.qCurveTo((x1, y1), (x1, ym))
    pen.qCurveTo((x1, y0), (xm, y0))
    pen.closePath()


def glyph(*shapes):
    pen = TTGlyphPen(None)
    for draw, box in shapes:
        draw(pen, *box)
    return pen.glyph()


def build(new: bool) -> TTFont:
    glyphs = {
        ".notdef": glyph((rect, (50, 0, 450, 700))),
        "space": glyph(),
        "H": glyph((rect, (80, 0, 160, 700)), (rect, (440, 0, 520, 700)), (rect, (160, 320, 440, 390))),
        "O": glyph((oval, (50, -10, 650, 710)), (oval, (130, 60, 570, 640))),
        "o": glyph((oval, (40, -10, 500, 510)), (oval, (120, 60, 420, 440))),
        "x": glyph((rect, (40, 0, 120, 500 if not new else 510))),
        "grave": glyph((rect, (100, 560, 200, 700))),
    }
    cmap = {0x20: "space", 0x48: "H", 0x4F: "O", 0x6F: "o", 0x78: "x", 0x60: "grave"}
    if new:
        glyphs["n"] = glyph((rect, (60, 0, 140, 500)), (rect, (380, 0, 460, 500)))
        cmap[0x6E] = "n"
    order = list(glyphs) + ["ograve"]

    fb = FontBuilder(UPM, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap | {0xF2: "ograve"})
    fb.setupGlyf(glyphs | {"ograve": glyph()})
    glyf = fb.font["glyf"]
    comp = Glyph()
    comp.numberOfContours = -1
    comp.components = []
    for name, dx in (("o", 0), ("grave", 170)):
        c = GlyphComponent()
        c.glyphName, c.x, c.y, c.flags = name, dx, 0, 0x4
        comp.components.append(c)
    glyf["ograve"] = comp
    for n in order:
        glyf[n].recalcBounds(glyf)
    fb.setupHorizontalMetrics({n: (600, getattr(glyf[n], "xMin", 0)) for n in order})
    fb.setupHorizontalHeader(ascent=900, descent=-200)
    fb.setupNameTable({"familyName": "Smoke Test", "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=750, sTypoDescender=-250, usWinAscent=900, usWinDescent=200,
                sxHeight=500, sCapHeight=700)
    fb.setupPost()
    fb.setupMaxp()
    return fb.font


def make_variable(font: TTFont) -> dict[int, int]:
    """Make `font` a one-axis VF whose cvar moves an absolute and a relative (`~`) CVT at wght 700.
    No gvar deltas and no STAT (so the instancer cannot update the names). Returns {cvt: delta}."""
    from fontTools.ttLib import newTable
    from fontTools.ttLib.tables.TupleVariation import TupleVariation

    deltas = {2: 30, 7: 5}     # cap height; x height overshoot, relative to cvt 6
    fb = FontBuilder(font=font)
    fb.setupFvar([("wght", 400, 400, 700, "Weight")],
                 [{"location": {"wght": 400}, "stylename": "Regular"},
                  {"location": {"wght": 700}, "stylename": "Bold"}])
    fb.setupGvar({})
    cvar = font["cvar"] = newTable("cvar")
    cvar.version, cvar.variations = 0x00010000, [
        TupleVariation({"wght": (0, 1, 1)}, [deltas.get(i) for i in range(len(font["cvt "].values))])]
    return deltas


def build_vf() -> TTFont:
    """A one-axis VF (wght 400–700) from two masters of `build`: the bold one 10 % taller (cap height
    700 → 770, x-height 500 → 550, overshoots 10 → 11)."""
    from fontTools import varLib
    from fontTools.designspaceLib import DesignSpaceDocument

    bold = build(new=False)
    glyf = bold["glyf"]
    for name in bold.getGlyphOrder():
        g = glyf[name]
        if g.numberOfContours > 0:
            g.coordinates.transform(((1, 0), (0, 1.1)))
            g.coordinates.toInt()
            g.recalcBounds(glyf)
    ds = DesignSpaceDocument()
    ds.addAxisDescriptor(name="Weight", tag="wght", minimum=400, default=400, maximum=700)
    for w, font in ((400, build(new=False)), (700, bold)):
        ds.addSourceDescriptor(location={"Weight": w}, name=f"w{w}").font = font
    return varLib.build(ds)[0]


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        sys.exit(1)


def main() -> int:
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        old, report = fresh.prepare(build(new=False))
        cvts = control.parse(old["TSI1"].extraPrograms["cvt"]).cvts
        check((cvts[16]["value"], cvts[17]["value"], cvts[17]["op"], cvts[17]["parent"], cvts[17]["ppem"])
              == (700, 10, "~", 16, cvts[3]["ppem"]), "Other height and overshoot as the capitals")
        check(report["measured"]["16"]["source"] == "derived" and report["measured"]["16"]["like"] == 2
              and 16 not in report["not_measured"] and 80 in report["not_measured"], "placeholders listed apart")
        talk = old["TSI3"].glyphPrograms
        talk["H"] = "YAnchor(1)\rYAnchor(0)\rXLink(0,4)\r"
        talk["x"] = "YAnchor(1)\rYAnchor(0)\r"
        old.save(d / "smoke.VTT.ttf")

        new = build(new=True)
        new.save(d / "smoke-new.ttf")

        rc = cli.main([str(d / "smoke.VTT.ttf"), str(d / "smoke-new.ttf"), "--report-lang", "en", "-q"])
        check(rc == 0, f"vtt-transfer exit code {rc}")
        out = d / "smoke-new.VTT.ttf"
        check(out.exists(), "transferred font written")
        check((d / "smoke-new.vtt-transfer-report.html").exists(), "report written")
        result = TTFont(out)
        check(result["TSI3"].glyphPrograms["H"].strip() != "", "talk of H transferred")
        check("fpgm" in result and "prep" in result, "compiled tables present")

        rc = ship.main([str(out), "--reference", str(d / "smoke-new.ttf"), "-q"])
        check(rc == 0, f"vtt-ship exit code {rc}")
        shipped = TTFont(d / "hinted" / "smoke-new.ttf")
        check(not any(t.startswith("TSI") for t in shipped.keys()), "shipped font has no TSI tables")

        vf, _ = fresh.prepare(build(new=False))
        deltas = make_variable(vf)
        vf.save(d / "smoke-vf.VTT.ttf")
        want = list(vf["cvt "].values)
        for n, dv in deltas.items():
            want[n] += dv
        bold = next(i for i in static.named_instances(vf, "smoke-vf") if i.subfamily == "Bold")
        cut = static.cut(d / "smoke-vf.VTT.ttf", bold, d / "statics", vf=vf)
        check(list(TTFont(cut.source)["cvt "].values) == want, "cut static has the instanced cvt")
        out = d / "statics" / "smoke-vf-Bold.VTT.ttf"
        res = core.transfer(cut.source, cut.target, output=out)
        check(res.compiled, "cut static compiled")
        check(list(TTFont(out)["cvt "].values) == want, "instanced cvt survives the compile")

        vf, report = fresh.prepare(build_vf())
        check(report["tsic"]["masters"] == [{"loc": [1.0], "values": {"2": 770, "3": 11, "6": 550, "7": 11, "9": -11, "11": -11,
                                                                 "16": 770, "17": 11, "19": -11}}],
              f"heights per master in the report: {report['tsic']}")
        check("TSIC" in vf and "cvar" in vf, "TSIC written, cvar compiled")
        check(report["cvar_check"] == [], f"cvar reproduces every master: {report['cvar_check']}")
        cvt = list(vf["cvt "].values)
        for v in vf["cvar"].variations:
            for i, dv in enumerate(v.coordinates):
                cvt[i] += dv or 0
        check(cvt[2] == 770 and cvt[2] + cvt[3] == 781, f"cvar at the bold master: cap {cvt[2]}, round {cvt[2] + cvt[3]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
