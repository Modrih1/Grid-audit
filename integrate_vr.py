#!/usr/bin/env python3
"""
Zero-Agent Vertical Rhythm Auto-Integrator (VRGP v1.0).

Deterministically integrates the 4px-atom / R-step Vertical Rhythm standard into
an existing HTML+CSS project without requiring an AI agent:
  - Copies vr-grid.css & vr-debug-snap.js into the target project
  - Refactors CSS (fractional/unitless line-heights, non-atom/macro px values,
    in-flow 1px borders -> inset box-shadow, removes text-box-trim on flow nodes,
    adds :root VR tokens and progressive calc-size() container snapping)
  - Updates HTML (<html data-vr-preset>, <meta name="text-scale">, links CSS/JS)
  - Supports --mode test (writes *-vr-test.html / *-vr-test.css safely)
    and --mode apply (creates .bak backups and updates files in-place)
  - Automatically runs audit_vr.py on the transformed stylesheets.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
RESOURCES_DIR = SKILL_ROOT / "resources"
AUDIT_SCRIPT = SCRIPT_DIR / "audit_vr.py"

SKIP_DIRS = {"node_modules", ".git", ".next", "dist", "build", "__pycache__"}

VERTICAL_SINGLE_PROPS = {
    "line-height",
    "height",
    "min-height",
    "max-height",
    "block-size",
    "min-block-size",
    "max-block-size",
    "padding-top",
    "padding-bottom",
    "padding-block-start",
    "padding-block-end",
    "margin-top",
    "margin-bottom",
    "margin-block-start",
    "margin-block-end",
    "row-gap",
}

MACRO_PROPS = {
    "padding-top",
    "padding-bottom",
    "padding-block",
    "padding-block-start",
    "padding-block-end",
    "padding",
    "min-height",
    "min-block-size",
    "row-gap",
    "gap",
}

BORDER_FLOW_PROPS = {
    "border",
    "border-top",
    "border-bottom",
    "border-block",
    "border-block-start",
    "border-block-end",
    "border-width",
    "border-top-width",
    "border-bottom-width",
    "border-block-width",
    "border-block-start-width",
    "border-block-end-width",
}

PX_RE = re.compile(r"^(-?\d+(?:\.\d+)?)px$", re.IGNORECASE)
NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")


def strip_comments_preserve_offsets(text: str) -> str:
    out: List[str] = []
    n = len(text)
    i = 0
    while i < n:
        if i + 1 < n and text[i] == "/" and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            end = n if end == -1 else end + 2
            for ch in text[i:end]:
                out.append("\n" if ch == "\n" else " ")
            i = end
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def split_top_level_tokens(value: str) -> List[str]:
    tokens: List[str] = []
    buf: List[str] = []
    depth = 0
    quote: Optional[str] = None
    for ch in value:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
            continue
        if ch == ")":
            if depth > 0:
                depth -= 1
            buf.append(ch)
            continue
        if ch.isspace() and depth == 0:
            if buf:
                tokens.append("".join(buf))
                buf = []
            continue
        buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def snap_px_value(val: float, unit: float) -> str:
    if abs(val) < 0.001:
        return "0"
    snapped = round(val / unit) * unit
    if val > 0 and snapped == 0:
        snapped = unit
    if val < 0 and snapped == 0:
        snapped = -unit
    if abs(snapped - round(snapped)) < 0.001:
        return f"{int(round(snapped))}px"
    return f"{snapped:.2f}px"


def parse_blocks_with_offsets(clean_css: str) -> List[Tuple[Tuple[str, ...], str, List[Tuple[str, str, int, int]]]]:
    """
    Parse CSS rules returning (ancestors, selector, [(prop, val, start_off, end_off)]).
    Offsets point to the exact declaration text inside clean_css/raw_css.
    """
    rules: List[Tuple[Tuple[str, ...], str, List[Tuple[str, str, int, int]]]] = []
    stack: List[Tuple[str, Tuple[str, ...], List[Tuple[str, int]]]] = []
    buf_start = 0
    quote: Optional[str] = None
    n = len(clean_css)
    i = 0

    while i < n:
        ch = clean_css[i]
        if quote:
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue

        if ch == "{":
            segment = clean_css[buf_start:i]
            last_semi = segment.rfind(";")
            if last_semi != -1 and stack:
                decl_part = segment[: last_semi + 1]
                header = segment[last_semi + 1 :].strip()
                if decl_part.strip():
                    stack[-1][2].append((decl_part, buf_start))
            else:
                header = segment.strip()
            parent_anc = stack[-1][1] + (stack[-1][0],) if stack else ()
            stack.append((header, parent_anc, []))
            buf_start = i + 1
        elif ch == "}":
            if stack:
                tail = clean_css[buf_start:i]
                header, ancestors, chunks = stack.pop()
                if tail.strip():
                    chunks.append((tail, buf_start))

                decls: List[Tuple[str, str, int, int]] = []
                for chunk_text, base_off in chunks:
                    start = 0
                    depth = 0
                    q2: Optional[str] = None
                    cn = len(chunk_text)
                    for idx, c2 in enumerate(chunk_text):
                        if q2:
                            if c2 == q2:
                                q2 = None
                            continue
                        if c2 in ("'", '"'):
                            q2 = c2
                            continue
                        if c2 == "(":
                            depth += 1
                            continue
                        if c2 == ")":
                            if depth > 0:
                                depth -= 1
                            continue
                        if (c2 == ";" or idx == cn - 1) and depth == 0:
                            end = idx + 1 if c2 == ";" else cn
                            raw_decl = chunk_text[start:end]
                            stripped = raw_decl.strip()
                            if stripped and ":" in stripped:
                                core = stripped[:-1].strip() if stripped.endswith(";") else stripped
                                colon_idx = core.find(":")
                                prop = core[:colon_idx].strip().lower()
                                val = core[colon_idx + 1 :].strip()
                                if prop and not prop.startswith("--"):
                                    lead_ws = len(raw_decl) - len(raw_decl.lstrip())
                                    trail_ws = len(raw_decl) - len(raw_decl.rstrip())
                                    d_start = base_off + start + lead_ws
                                    d_end = base_off + end - trail_ws
                                    decls.append((prop, val, d_start, d_end))
                            start = idx + 1

                if decls:
                    rules.append((ancestors, header, decls))
            buf_start = i + 1
        i += 1
    return rules


def parse_border_color_and_width(val: str) -> Tuple[Optional[float], str]:
    clean = re.sub(r"\s*!important\s*$", "", val, flags=re.IGNORECASE).strip()
    tokens = split_top_level_tokens(clean)
    if not tokens or "none" in tokens or "hidden" in tokens:
        return None, ""
    width_px: Optional[float] = None
    color_parts: List[str] = []
    for tok in tokens:
        m = PX_RE.match(tok)
        if m:
            width_px = float(m.group(1))
        elif tok in ("thin", "medium", "thick"):
            width_px = 1.0
        elif tok not in ("solid", "dashed", "dotted", "double", "groove", "ridge", "inset", "outset"):
            color_parts.append(tok)
    if width_px is None or abs(width_px) < 0.001:
        return None, ""
    color = " ".join(color_parts) if color_parts else "currentColor"
    return width_px, color


def transform_css_content(raw_css: str, step: float, atom: float, cols: int, gutter: int, unit: str) -> Tuple[str, Dict[str, int]]:
    clean = strip_comments_preserve_offsets(raw_css)
    rules = parse_blocks_with_offsets(clean)
    edits: List[Tuple[int, int, str]] = []
    stats = {"line_height": 0, "px_snapped": 0, "borders_fixed": 0, "text_box_removed": 0, "root_font_fixed": 0}

    for ancestors, selector, decls in rules:
        anc_lower = " ".join(a.lower() for a in ancestors)
        if "@font-face" in anc_lower or "keyframes" in anc_lower:
            continue

        sel_lower = selector.lower()
        prop_map = {p: v for p, v, _, _ in decls}
        is_hidden = any(k in sel_lower for k in ("visually-hidden", "sr-only", "screen-reader")) or (
            "clip-path" in prop_map and "inset(50%)" in prop_map["clip-path"]
        )
        is_out_of_flow = is_hidden or prop_map.get("position") in ("absolute", "fixed")

        # Check font-size in px for unitless line-height fix
        fs_px: Optional[float] = None
        if "font-size" in prop_map:
            fs_toks = split_top_level_tokens(prop_map["font-size"])
            if fs_toks:
                m_fs = PX_RE.match(fs_toks[0])
                if m_fs:
                    fs_px = float(m_fs.group(1))

        sel_parts = [s.strip().lower() for s in selector.split(",")]
        is_root_sel = any(s in ("html", ":root") for s in sel_parts)

        for prop, val, d_start, d_end in decls:
            has_semi = raw_css[d_start:d_end].rstrip().endswith(";")
            semi = ";" if has_semi else ""
            imp_match = re.search(r"\s*!important\s*$", val, flags=re.IGNORECASE)
            imp = " !important" if imp_match else ""
            core_val = re.sub(r"\s*!important\s*$", "", val, flags=re.IGNORECASE).strip()

            # 1. Remove root font-size lock in rem mode
            if is_root_sel and prop == "font-size" and unit.endswith("rem"):
                edits.append((d_start, d_end, f"/* vr-auto-removed (preserves rem zoom): {prop}: {val} */"))
                stats["root_font_fixed"] += 1
                continue

            # 2. Remove text-box / text-box-trim on flow rules
            if prop in ("text-box", "text-box-trim") and "none" not in core_val.lower():
                edits.append((d_start, d_end, f"/* vr-auto-removed: {prop}: {val} */"))
                stats["text_box_removed"] += 1
                continue

            # 3. Fix unitless line-height paired with px font-size
            if prop == "line-height" and fs_px is not None and not is_out_of_flow:
                lh_toks = split_top_level_tokens(core_val)
                if lh_toks and NUM_RE.match(lh_toks[0]):
                    computed = fs_px * float(lh_toks[0])
                    target_u = step if fs_px >= step else atom
                    if abs(computed % target_u) > 0.01:
                        snapped = snap_px_value(computed, target_u)
                        edits.append((d_start, d_end, f"line-height: {snapped}{imp}{semi}"))
                        stats["line_height"] += 1
                        continue

            # 4. Replace in-flow vertical layout borders with inset box-shadow
            if prop in BORDER_FLOW_PROPS and not is_out_of_flow:
                w_px, color = parse_border_color_and_width(core_val)
                if w_px is not None:
                    w_str = f"{int(w_px) if w_px == int(w_px) else w_px}px"
                    if prop in ("border-top", "border-block-start"):
                        edits.append((d_start, d_end, f"{prop}: 0{imp}; box-shadow: inset 0 {w_str} 0 0 {color}{imp}{semi}"))
                        stats["borders_fixed"] += 1
                        continue
                    if prop in ("border-bottom", "border-block-end"):
                        edits.append((d_start, d_end, f"{prop}: 0{imp}; box-shadow: inset 0 -{w_str} 0 0 {color}{imp}{semi}"))
                        stats["borders_fixed"] += 1
                        continue
                    if prop == "border":
                        edits.append((d_start, d_end, f"border: 0{imp}; box-shadow: inset 0 0 0 {w_str} {color}{imp}{semi}"))
                        stats["borders_fixed"] += 1
                        continue
                    if prop.endswith("-width"):
                        edits.append((d_start, d_end, f"{prop}: 0{imp}{semi}"))
                        stats["borders_fixed"] += 1
                        continue

            # 5. Snap vertical px literals to atom (4px) or step (16px for macro >= step)
            if not is_out_of_flow and (prop in VERTICAL_SINGLE_PROPS or prop in ("padding", "margin", "gap", "padding-block", "margin-block")):
                tokens = split_top_level_tokens(core_val)
                if not tokens:
                    continue

                if prop in VERTICAL_SINGLE_PROPS:
                    v_indices = [0]
                elif prop in ("padding-block", "margin-block"):
                    v_indices = list(range(min(2, len(tokens))))
                elif prop in ("padding", "margin"):
                    v_indices = [0] if len(tokens) in (1, 2) else [0, 2]
                elif prop == "gap":
                    v_indices = [0]
                else:
                    v_indices = []

                changed = False
                new_tokens = list(tokens)
                for vi in v_indices:
                    m = PX_RE.match(tokens[vi])
                    if not m:
                        continue
                    px_val = float(m.group(1))
                    if abs(px_val) < 0.001:
                        continue
                    target_u = step if (prop in MACRO_PROPS and abs(px_val) >= step) else atom
                    if abs(px_val) % target_u > 0.01 and (target_u - (abs(px_val) % target_u)) > 0.01:
                        new_tokens[vi] = snap_px_value(px_val, target_u)
                        changed = True

                if changed:
                    edits.append((d_start, d_end, f"{prop}: {' '.join(new_tokens)}{imp}{semi}"))
                    if prop == "line-height":
                        stats["line_height"] += 1
                    else:
                        stats["px_snapped"] += 1

    # Apply edits from back to front so offsets never shift
    result = raw_css
    for start, end, repl in sorted(edits, key=lambda x: x[0], reverse=True):
        result = result[:start] + repl + result[end:]

    mult = max(1, int(round(step / atom)))
    header_block = (
        "/* === VRGP v1.0 Auto-Integrated Tokens === */\n"
        ":root {\n"
        f"  --vr-u: {unit};\n"
        f"  --vr-mult: {mult};\n"
        f"  --vr-cols: {cols};\n"
        f"  --vr-gutter: {gutter}px;\n"
        f"  --vr-pad-x: {gutter}px;\n"
        "}\n\n"
    )
    footer_block = (
        "\n/* === VRGP v1.0 Progressive Container Snapping === */\n"
        ":is(p, h1, h2, h3, h4, li, article, section, [data-vr-snap]) {\n"
        "  box-sizing: border-box;\n"
        "  block-size: auto;\n"
        "  block-size: calc-size(auto, round(up, size, var(--vr-step)));\n"
        "}\n"
    )

    if "VRGP v1.0 Auto-Integrated Tokens" not in result:
        result = header_block + result
    if "VRGP v1.0 Progressive Container Snapping" not in result:
        result = result + footer_block

    return result, stats


def transform_html_content(
    raw_html: str,
    step: int,
    vr_grid_rel: str,
    vr_debug_rel: str,
    css_rename_map: Dict[str, str],
) -> str:
    html = raw_html

    # 1. Add data-vr-preset on <html>
    if re.search(r"<html\b[^>]*\bdata-vr-preset=", html, flags=re.IGNORECASE):
        html = re.sub(
            r'(<html\b[^>]*\bdata-vr-preset=")[^"]*(")',
            rf"\g<1>{step}\2",
            html,
            count=1,
            flags=re.IGNORECASE,
        )
    else:
        html = re.sub(
            r"(<html\b)([^>]*>)",
            rf'\1 data-vr-preset="{step}"\2',
            html,
            count=1,
            flags=re.IGNORECASE,
        )

    # 2. Inject <meta name="text-scale" content="scale">
    if 'name="text-scale"' not in html and "name='text-scale'" not in html:
        if re.search(r'<meta\b[^>]*name=["\']viewport["\'][^>]*>', html, flags=re.IGNORECASE):
            html = re.sub(
                r'(<meta\b[^>]*name=["\']viewport["\'][^>]*>)',
                r'\1\n  <meta name="text-scale" content="scale">',
                html,
                count=1,
                flags=re.IGNORECASE,
            )
        else:
            html = re.sub(
                r"(<head\b[^>]*>)",
                r'\1\n  <meta name="text-scale" content="scale">',
                html,
                count=1,
                flags=re.IGNORECASE,
            )

    # 3. Rewrite stylesheet links in test mode
    for old_name, new_name in css_rename_map.items():
        html = re.sub(
            rf'(href=["\'][^"\']*/)?{re.escape(old_name)}(["\'])',
            lambda m: f"{m.group(1) or ''}{new_name}{m.group(2)}",
            html,
        )

    # 4. Inject vr-grid.css before first stylesheet link (or </head>)
    if "vr-grid.css" not in html:
        link_tag = f'<link rel="stylesheet" href="{vr_grid_rel}">'
        if re.search(r'<link\b[^>]*rel=["\']stylesheet["\']', html, flags=re.IGNORECASE):
            html = re.sub(
                r'([ \t]*<link\b[^>]*rel=["\']stylesheet["\'])',
                f"  {link_tag}\n\\1",
                html,
                count=1,
                flags=re.IGNORECASE,
            )
        else:
            html = re.sub(
                r"(</head>)",
                f"  {link_tag}\n\\1",
                html,
                count=1,
                flags=re.IGNORECASE,
            )

    # 5. Inject vr-debug-snap.js before </body>
    if "vr-debug-snap.js" not in html:
        script_tag = f'<script src="{vr_debug_rel}" defer></script>'
        if re.search(r"</body>", html, flags=re.IGNORECASE):
            html = re.sub(
                r"(</body>)",
                f"  {script_tag}\n\\1",
                html,
                count=1,
                flags=re.IGNORECASE,
            )
        else:
            html += f"\n{script_tag}\n"

    return html


def main() -> int:
    parser = argparse.ArgumentParser(description="Zero-agent Vertical Rhythm auto-integrator for HTML/CSS projects.")
    parser.add_argument("target", help="Target project directory or .html file")
    parser.add_argument("--step", type=float, default=16.0, help="Macro rhythm cell in px (default: 16)")
    parser.add_argument("--atom", type=float, default=4.0, help="Base atom quantum in px (default: 4)")
    parser.add_argument("--cols", type=int, default=4, help="Grid columns count (default: 4)")
    parser.add_argument("--gutter", type=int, default=32, help="Grid gutter & pad-x in px (default: 32)")
    parser.add_argument("--unit", default="0.25rem", help="Base atom unit: 0.25rem or 4px (default: 0.25rem)")
    parser.add_argument("--mode", choices=("test", "apply"), default="test", help="test (safe *-vr-test copies) or apply (with .bak)")
    args = parser.parse_args()

    target = Path(args.target).resolve()
    if not target.exists():
        print(f"Error: target not found: {target}", file=sys.stderr)
        return 2

    root_dir = target.parent if target.is_file() else target

    # 1. Copy vr-grid.css & vr-debug-snap.js into root_dir if absent
    for fname in ("vr-grid.css", "vr-debug-snap.js"):
        src = RESOURCES_DIR / fname
        dst = root_dir / fname
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
            print(f"Copied core asset -> {dst}")

    # 2. Collect CSS & HTML files
    if target.is_file():
        html_files = [target] if target.suffix.lower() in (".html", ".htm") else []
        css_files = [
            p for p in sorted(root_dir.rglob("*.css"))
            if not any(s in SKIP_DIRS for s in p.parts)
            and p.name not in ("vr-grid.css",)
            and not p.name.endswith((".min.css", "-vr-test.css"))
        ]
    else:
        html_files = [
            p for p in sorted(root_dir.rglob("*.html"))
            if not any(s in SKIP_DIRS for s in p.parts)
            and not p.name.endswith("-vr-test.html")
        ]
        css_files = [
            p for p in sorted(root_dir.rglob("*.css"))
            if not any(s in SKIP_DIRS for s in p.parts)
            and p.name not in ("vr-grid.css",)
            and not p.name.endswith((".min.css", "-vr-test.css"))
        ]

    css_rename_map: Dict[str, str] = {}
    out_css_files: List[Path] = []

    for css_path in css_files:
        raw_css = css_path.read_text(encoding="utf-8", errors="replace")
        new_css, stats = transform_css_content(raw_css, args.step, args.atom, args.cols, args.gutter, args.unit)
        if args.mode == "test":
            out_path = css_path.with_name(f"{css_path.stem}-vr-test.css")
            css_rename_map[css_path.name] = out_path.name
        else:
            bak_path = css_path.with_suffix(css_path.suffix + ".bak")
            if not bak_path.exists():
                shutil.copy2(css_path, bak_path)
            out_path = css_path
        out_path.write_text(new_css, encoding="utf-8")
        out_css_files.append(out_path)
        print(f"CSS [{args.mode}] {out_path} | stats={stats}")

    out_html_files: List[Path] = []
    for html_path in html_files:
        raw_html = html_path.read_text(encoding="utf-8", errors="replace")
        rel_grid = os.path.relpath(root_dir / "vr-grid.css", html_path.parent).replace("\\", "/")
        rel_debug = os.path.relpath(root_dir / "vr-debug-snap.js", html_path.parent).replace("\\", "/")
        if not rel_grid.startswith((".", "/")):
            rel_grid = "./" + rel_grid
        if not rel_debug.startswith((".", "/")):
            rel_debug = "./" + rel_debug

        rename_for_html = css_rename_map if args.mode == "test" else {}
        new_html = transform_html_content(raw_html, int(round(args.step)), rel_grid, rel_debug, rename_for_html)
        if args.mode == "test":
            out_html = html_path.with_name(f"{html_path.stem}-vr-test.html")
        else:
            bak_html = html_path.with_suffix(html_path.suffix + ".bak")
            if not bak_html.exists():
                shutil.copy2(html_path, bak_html)
            out_html = html_path
        out_html.write_text(new_html, encoding="utf-8")
        out_html_files.append(out_html)
        print(f"HTML [{args.mode}] {out_html}")

    # 3. Run audit_vr.py on output CSS files
    if AUDIT_SCRIPT.exists() and out_css_files:
        print("\n--- Running audit_vr.py on transformed CSS ---")
        for cf in out_css_files:
            subprocess.run(
                [sys.executable, str(AUDIT_SCRIPT), str(cf), "--step", str(args.step), "--atom", str(args.atom)],
                check=False,
            )

    return 0


if __name__ == "__main__":
    sys.exit(main())
