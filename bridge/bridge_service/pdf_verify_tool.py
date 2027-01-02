#!/usr/bin/env python3
"""Инструмент самопроверки агента по оригинальному PDF альбома РД.

Запускается напрямую интерпретатором сервиса моста (нужен только pymupdf):
  python pdf_verify_tool.py lines  --pdf input.pdf --page 2,3 [--bbox x0 y0 x1 y1]
  python pdf_verify_tool.py render --pdf input.pdf --page 2 [--bbox x0 y0 x1 y1] [--dpi 150] [--out file.png]

Координаты во всех командах — в системе координат страницы PDF (0..page.rect.width, 0..page.rect.height).
"""
import argparse
import json
from pathlib import Path
import sys


def _intersects(a, b) -> bool:
    if b is None:
        return True
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def _parse_pages(spec: str, page_count: int) -> list[int]:
    if not spec:
        return list(range(page_count))
    pages = []
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        idx = int(part)
        if idx < 0 or idx >= page_count:
            raise ValueError(f"Некорректный page_index={idx} (допустимо 0..{page_count - 1})")
        if idx not in pages:
            pages.append(idx)
    return sorted(pages)


def lines_command(pdf_path: str, page_spec: str, bbox=None) -> dict:
    import pymupdf

    out_pages = []
    with pymupdf.open(pdf_path) as doc:
        indices = _parse_pages(page_spec, doc.page_count)
        for idx in indices:
            page = doc[idx]
            w, h = page.rect.width, page.rect.height
            rows = []
            for block in page.get_text("dict").get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    spans = line.get("spans", [])
                    text = "".join(str(s.get("text", "")) for s in spans).strip()
                    if not text:
                        continue
                    x0 = min(float(s["bbox"][0]) for s in spans)
                    y0 = min(float(s["bbox"][1]) for s in spans)
                    x1 = max(float(s["bbox"][2]) for s in spans)
                    y1 = max(float(s["bbox"][3]) for s in spans)
                    box = [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)]
                    if not _intersects(box, bbox):
                        continue
                    rows.append({"bbox": box, "text": text})
            rows.sort(key=lambda r: (r["bbox"][1], r["bbox"][0]))
            out_pages.append({
                "page_index": idx,
                "width_pt": round(w, 1),
                "height_pt": round(h, 1),
                "line_count": len(rows),
                "lines": rows,
            })
    return {"pdf": str(pdf_path), "page_count": len(indices), "pages": out_pages}


def render_command(pdf_path: str, page_index: int, bbox=None, dpi: int = 150, out: str | None = None) -> dict:
    import pymupdf

    with pymupdf.open(pdf_path) as doc:
        if page_index < 0 or page_index >= doc.page_count:
            raise ValueError(f"Некорректный page_index={page_index} (допустимо 0..{doc.page_count - 1})")
        page = doc[page_index]
        clip = None
        if bbox is not None:
            clip = pymupdf.Rect(
                max(0.0, bbox[0]), max(0.0, bbox[1]),
                min(page.rect.width, bbox[2]), min(page.rect.height, bbox[3]),
            )
        pix = page.get_pixmap(clip=clip, dpi=dpi, alpha=False)
        if not out:
            tag = f"{int(bbox[0])}_{int(bbox[1])}" if bbox else "full"
            out = str(Path(pdf_path).resolve().parent / f"verify_p{page_index}_{tag}.png")
        Path(out).write_bytes(pix.tobytes("png"))
        return {"out": out, "page_index": page_index, "width": pix.width, "height": pix.height}


def main(argv=None) -> int:
    usage_hint = (
        f'{sys.executable} {Path(__file__).resolve()} lines --pdf "{Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else "input.pdf"}" --page 0,1 '
        '— аргументы ТОЛЬКО через именованные флаги --pdf и --page (0-based индексы через запятую).'
    )
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_lines = sub.add_parser("lines", help="Текстовые строки страниц с точными bbox")
    p_lines.add_argument("--pdf", required=True)
    p_lines.add_argument("--page", default="", help="0-based индексы страниц через запятую (пусто = все)")
    p_lines.add_argument("--bbox", type=float, nargs=4, default=None, metavar=("X0", "Y0", "X1", "Y1"))

    p_render = sub.add_parser("render", help="Рендер страницы или области в PNG для визуальной проверки")
    p_render.add_argument("--pdf", required=True)
    p_render.add_argument("--page", type=int, required=True)
    p_render.add_argument("--bbox", type=float, nargs=4, default=None, metavar=("X0", "Y0", "X1", "Y1"))
    p_render.add_argument("--dpi", type=int, default=150)
    p_render.add_argument("--out", default=None)

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code in (0, None):
            raise
        # Возвращаем ошибку JSON в stdout, чтобы вызывающий агент не упал на json.loads("")
        msg = {"ok": False, "error": "Неверные аргументы pdf_verify_tool.py (см. stderr)", "hint": usage_hint}
        print(json.dumps(msg, ensure_ascii=False))
        print(msg["error"] + ". " + usage_hint, file=sys.stderr)
        return 2

    try:
        if args.command == "lines":
            result = lines_command(args.pdf, args.page, args.bbox)
        else:
            result = render_command(args.pdf, args.page, args.bbox, args.dpi, args.out)
    except Exception as exc:
        msg = {"ok": False, "error": str(exc), "hint": "pymupdf есть только в venv сервиса моста — запускай командой из промпта (sys.executable), без обёрток python3 -c"}
        print(json.dumps(msg, ensure_ascii=False))
        print(json.dumps(msg, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
