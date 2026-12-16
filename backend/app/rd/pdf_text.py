"""Recover missing Unicode entries from a known CAD font's vector glyphs."""
from hashlib import sha256
from io import BytesIO
import re
from struct import error as StructError

from fontTools.ttLib import TTFont, TTLibError


# Exact TrueType glyph fingerprints checked against the visible GOSTCommon glyphs.
# PDF subset character codes change from sheet to sheet; the contours do not.
GOST_GLYPHS = {
    "3b28f67093c018eb0e5dfc38": '"',
    "22b7a4a0df3bcf2d01436277": 'h',
    "53389f960149955153dc08dd": 't',
    "fd5edc348120a1149b5efa6d": '³',
    "2cb26d39adc48fefebe5d27b": 'α',
    "9e22b602ab5e78fa82e96562": '№',
    "9aa98b9020e344a9604d642a": '∅',
    "757610fca5f4f58c8d17930e": 'А',
    "6b4a2d22e8e06d910978d225": 'Б',
    "7f0414da9afa98aa3ea9f252": 'В',
    "787e44103d581926da1d8bcf": 'Г',
    "50089302cdbb8633e515d14b": 'Д',
    "42d96b4c87990112b86b9da4": 'Е',
    "206c5c6114ec43446c4dc69c": 'Ж',
    "dd75c5272cf05bc636491075": 'З',
    "78dd89c4ddc0152f6da7541b": 'И',
    "2ff976ea08c171f5220fac6d": 'К',
    "31459513b901d91b593076e2": 'Л',
    "9d52892ddd6ec9642499b8c8": 'М',
    "f19b554833532bac99324594": 'Н',
    "52cccd81ae2465f6f1a07511": 'О',
    "8dd68fbb132bc752bc4ef136": 'П',
    "927646106a53a460ce399445": 'Р',
    "6094999029663b2cfa1e7933": 'С',
    "b6d562e464c98e0cf3c18dcd": 'Т',
    "7b86fa6f8fb39b92f7811db9": 'У',
    "18b5c5c7165b434c559e719b": 'Ф',
    "bde77fd72b692c5879777ad0": 'Х',
    "399368157ecb4e7dfa19cb7c": 'Ц',
    "eeace523b394cbb5637dd8ac": 'Ш',
    "a3e4fd79dca1092db4ce7a21": 'Э',
    "32d318f42cf3e3a451ad32cc": 'а',
    "f1c5db4bfa5652b95b578be4": 'б',
    "feb0b15b27bf3e6f3ecac4f5": 'в',
    "ab9b2d3cad61900932c46346": 'г',
    "cbadaf0a7dcabb9104205d34": 'д',
    "ca3c36c491a97f9477110dd7": 'е',
    "19f748d279983c452c0a182e": 'ж',
    "35937e83502c9d9773e21ba6": 'з',
    "96600f2177e8e6c73a84ce0d": 'и',
    "9ab385e9558f4f5380a2d0df": 'й',
    "98f356a7c6762562637175ab": 'к',
    "4e469e278b8786262d795698": 'л',
    "368c4a7ed5189fb69a58ab6f": 'м',
    "a0471510e8b7836803ab6f3c": 'н',
    "d487229e096dbbc4f6d4cc50": 'о',
    "cf8f5595e9ba5919a45a2bb7": 'п',
    "f24c51a720e8ec17ed6c2de7": 'р',
    "567b4bbfaeb5839a585d3003": 'с',
    "d3479b0bb3a293c3c6adeeba": 'т',
    "fe4e40cca7b556390723c694": 'у',
    "404a76f6bfafb45d76d8a31e": 'ф',
    "9876bfc379acd3261550190e": 'х',
    "d2557c442f3a8f80eb47f4dc": 'ц',
    "9c55eaf11195ef988eb08009": 'ч',
    "151fad4041c04a401c1d5213": 'ш',
    "33adf0119e60ad19d31cf21a": 'щ',
    "bd0f57fd5dfee192e1e08d8d": 'ъ',
    "a9a7db116cdc6fd819f3f1ac": 'ы',
    "eb6474c284aa88ccf606df7c": 'ь',
    "bdb6cc22e41a973dd14fe66a": 'э',
    "8a07e2bf5b1a359bfd5d50da": 'ю',
    "031c878466b2a11cc87684ef": 'я',
}

# This CAD exporter uses a one-byte symbolic TrueType encoding and single-code ranges.
SIMPLE_CMAP = re.compile(
    rb"1 begincodespacerange\s*<00>\s*<ff>\s*endcodespacerange\s+"
    rb"\d+ beginbfrange\s+((?:<[0-9a-f]{2}>\s*<[0-9a-f]{2}>\s*<[0-9a-f]{4}>\s*)+)"
    rb"endbfrange\s+endcmap\b", re.I,
)
RANGE = re.compile(rb"<([0-9a-f]{2})>\s*<([0-9a-f]{2})>\s*<([0-9a-f]{4})>", re.I)


def _missing_entries(font_data: bytes, existing: set[int]) -> dict[int, str]:
    # A damaged or unrelated font should fall back to ordinary PDF extraction.
    try:
        with TTFont(BytesIO(font_data), lazy=True) as font:
            cmap = font["cmap"].getcmap(3, 0)
            if cmap is None:
                return {}
            glyphs = font["glyf"]
            missing = {
                code & 255: GOST_GLYPHS.get(sha256(glyphs[name].compile(glyphs)).hexdigest()[:24], "\ufffd")
                for code, name in cmap.cmap.items()
                if 0xF000 <= code <= 0xF0FF and (code & 255) not in existing
            }
            # Do not touch unrelated font variants; require multiple matching outlines.
            return missing if sum(char != "\ufffd" for char in missing.values()) >= 3 else {}
    except (TTLibError, StructError, KeyError, ValueError, IndexError, AssertionError):
        return {}


def repair_text_layer(pdf, pages=None) -> None:
    """Add missing Unicode entries in memory, before loading text from these pages."""
    visited = set()
    for page_index in range(pdf.page_count) if pages is None else pages:
        for xref, ext, subtype, name, *_ in pdf.get_page_fonts(page_index):
            if xref in visited or ext != "ttf" or subtype != "TrueType" or not re.fullmatch(
                r"(?:[A-Z]{6}\+)?GOSTCommon", name
            ):
                continue
            visited.add(xref)
            kind, reference = pdf.xref_get_key(xref, "ToUnicode")
            if kind != "xref":
                continue
            mapping = pdf.xref_stream(int(reference.split()[0]))
            if not mapping or not (match := SIMPLE_CMAP.search(mapping)):
                continue
            entries = RANGE.findall(match[1])
            if any(first != last for first, last, _ in entries):
                continue
            existing = {int(first, 16) for first, _, _ in entries}
            missing = _missing_entries(pdf.extract_font(xref)[3], existing)
            if not missing:
                continue
            extra = f"{len(missing)} beginbfchar\n" + "".join(
                f"<{code:02X}> <{ord(char):04X}>\n" for code, char in sorted(missing.items())
            ) + "endbfchar\n"
            # Allocate a private stream in case the original CMap is shared.
            insert_at = match.end() - len(b"endcmap")
            new_xref = pdf.get_new_xref()
            pdf.update_object(new_xref, "<<>>")
            pdf.update_stream(new_xref, mapping[:insert_at] + extra.encode("ascii") + mapping[insert_at:])
            pdf.xref_set_key(xref, "ToUnicode", f"{new_xref} 0 R")
