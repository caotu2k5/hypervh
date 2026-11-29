#!/usr/bin/env python3
"""Optimize and merge Xiaomi HyperOS / MIUI localization `.mtz` themes.

Solves two major issues in community HyperOS Vietnamese `.mtz` packs:
1. App-launch lag & Launcher ANR ("System init failed, auto restored"):
   Excludes global overlay modules (`framework-res`, `framework-miui-res`,
   `com.miui.core`, etc.) that `ThemeResourcesPackage` injects into every app
   process and cause `AssetManager` monitor lock contention; strips unsafe
   non-string tags (`<bool>`, `<array>`) and drawable overrides (`res/`); and
   optionally prunes `theme_values.xml` keys against the target ROM's real
   `resources.arsc` `keyStrings` pool (eliminating `getIdentifierWithFallback`
   JNI stalls).
2. Xiaomi Fold / Flip / Pad (`MIUIThemeManagerHD`) & HyperTheme compatibility:
   Ensures non-empty valid JPEG wallpapers (`wallpaper/default_wallpaper.jpg`,
   `wallpaper/default_lock_wallpaper.jpg`) and standard JPEG previews
   (`preview/preview_cover_0.jpg`, `preview_launcher_0.jpg`,
   `preview_lockscreen_0.jpg`) are always packaged in the `.mtz`.
"""

from __future__ import annotations

import argparse
import copy
import io
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

ALLOWED_STRING_TAGS = frozenset({"string", "string-array", "plurals"})

DEFAULT_EXCLUDED_GLOBAL_MODULES = frozenset(
    {
        "framework-res",
        "framework-miui-res",
        "com.miui.core",
        "com.miui.hybrid",
        "com.milink.service",
        "com.miui.personalassistant",
    }
)

MODULE_VERSION_CANDIDATES = (
    "com.android.contacts",
    "com.android.mms",
    "com.android.settings",
    "com.android.systemui",
    "com.miui.home",
    "com.miui.notification",
    "com.miui.securitycenter",
)

THEME_XML_PATHS = ("theme_values.xml", "nightmode/theme_values.xml")

# Minimal standard ITU-T T.81 Annex K tables for pure-stdlib fallback JPEG generation.
_STD_DC_LUM_NRCODES = (0, 0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0)
_STD_DC_LUM_VALUES = tuple(range(12))
_STD_AC_LUM_NRCODES = (0, 0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 125)
_STD_AC_LUM_VALUES = (
    0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12,
    0x21, 0x31, 0x41, 0x06, 0x13, 0x51, 0x61, 0x07,
    0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xA1, 0x08,
    0x23, 0x42, 0xB1, 0xC1, 0x15, 0x52, 0xD1, 0xF0,
    0x24, 0x33, 0x62, 0x72, 0x82, 0x09, 0x0A, 0x16,
    0x17, 0x18, 0x19, 0x1A, 0x25, 0x26, 0x27, 0x28,
    0x29, 0x2A, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39,
    0x3A, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49,
    0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59,
    0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69,
    0x6A, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79,
    0x7A, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
    0x8A, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98,
    0x99, 0x9A, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7,
    0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6,
    0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3, 0xC4, 0xC5,
    0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xD2, 0xD3, 0xD4,
    0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA, 0xE1, 0xE2,
    0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA,
    0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8,
    0xF9, 0xFA,
)
_STD_DC_CHR_NRCODES = (0, 0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0)
_STD_DC_CHR_VALUES = tuple(range(12))
_STD_AC_CHR_NRCODES = (0, 0, 2, 1, 2, 4, 4, 3, 4, 7, 5, 4, 4, 0, 1, 2, 119)
_STD_AC_CHR_VALUES = (
    0x00, 0x01, 0x02, 0x03, 0x11, 0x04, 0x05, 0x21,
    0x31, 0x06, 0x12, 0x41, 0x51, 0x07, 0x61, 0x71,
    0x13, 0x22, 0x32, 0x81, 0x08, 0x14, 0x42, 0x91,
    0xA1, 0xB1, 0xC1, 0x09, 0x23, 0x33, 0x52, 0xF0,
    0x15, 0x62, 0x72, 0xD1, 0x0A, 0x16, 0x24, 0x34,
    0xE1, 0x25, 0xF1, 0x17, 0x18, 0x19, 0x1A, 0x26,
    0x27, 0x28, 0x29, 0x2A, 0x35, 0x36, 0x37, 0x38,
    0x39, 0x3A, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48,
    0x49, 0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58,
    0x59, 0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68,
    0x69, 0x6A, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78,
    0x79, 0x7A, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87,
    0x88, 0x89, 0x8A, 0x92, 0x93, 0x94, 0x95, 0x96,
    0x97, 0x98, 0x99, 0x9A, 0xA2, 0xA3, 0xA4, 0xA5,
    0xA6, 0xA7, 0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4,
    0xB5, 0xB6, 0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3,
    0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xD2,
    0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA,
    0xE2, 0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9,
    0xEA, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8,
    0xF9, 0xFA,
)


def _build_huffman_table(
    nrcodes: tuple[int, ...], values: tuple[int, ...]
) -> dict[int, tuple[int, int]]:
    table: dict[int, tuple[int, int]] = {}
    code = 0
    val_idx = 0
    for bits in range(1, 17):
        for _ in range(nrcodes[bits]):
            table[values[val_idx]] = (code, bits)
            code += 1
            val_idx += 1
        code <<= 1
    return table


def encode_solid_jpeg_stdlib(
    width: int = 144, height: int = 288, rgb: tuple[int, int, int] = (20, 30, 56)
) -> bytes:
    """Generates a spec-compliant baseline RGB JPEG purely with Python stdlib."""
    if width % 8 != 0 or height % 8 != 0 or width <= 0 or height <= 0:
        raise ValueError("Width and height must be positive multiples of 8")

    r, g, b = rgb
    y_dc = round((0.299 * r + 0.587 * g + 0.114 * b - 128.0) * 8.0)
    cb_dc = round((-0.168736 * r - 0.331264 * g + 0.5 * b) * 8.0)
    cr_dc = round((0.5 * r - 0.418688 * g - 0.081312 * b) * 8.0)

    dc_lum = _build_huffman_table(_STD_DC_LUM_NRCODES, _STD_DC_LUM_VALUES)
    ac_lum = _build_huffman_table(_STD_AC_LUM_NRCODES, _STD_AC_LUM_VALUES)
    dc_chr = _build_huffman_table(_STD_DC_CHR_NRCODES, _STD_DC_CHR_VALUES)
    ac_chr = _build_huffman_table(_STD_AC_CHR_NRCODES, _STD_AC_CHR_VALUES)

    out = bytearray()
    out += b"\xFF\xD8"  # SOI
    # APP0 JFIF
    out += b"\xFF\xE0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    # DQT tables 0 and 1 (all 1s so DC = 8*sample and AC = 0 cleanly)
    out += b"\xFF\xDB" + struct.pack(">HB", 67, 0) + (b"\x01" * 64)
    out += b"\xFF\xDB" + struct.pack(">HB", 67, 1) + (b"\x01" * 64)
    # SOF0 4:4:4 baseline
    out += b"\xFF\xC0" + struct.pack(
        ">HBHHB BBB BBB BBB",
        17, 8, height, width, 3,
        1, 0x11, 0,
        2, 0x11, 1,
        3, 0x11, 1,
    )

    def write_dht(tc_th: int, nrcodes: tuple[int, ...], values: tuple[int, ...]) -> None:
        payload = bytes([tc_th]) + bytes(nrcodes[1:]) + bytes(values)
        out.extend(b"\xFF\xC4" + struct.pack(">H", len(payload) + 2) + payload)

    write_dht(0x00, _STD_DC_LUM_NRCODES, _STD_DC_LUM_VALUES)
    write_dht(0x10, _STD_AC_LUM_NRCODES, _STD_AC_LUM_VALUES)
    write_dht(0x01, _STD_DC_CHR_NRCODES, _STD_DC_CHR_VALUES)
    write_dht(0x11, _STD_AC_CHR_NRCODES, _STD_AC_CHR_VALUES)

    # SOS
    out += b"\xFF\xDA" + struct.pack(">HBBBBBBBB", 12, 3, 1, 0x00, 2, 0x11, 3, 0x11, 0) + b"\x3F\x00"

    bitbuf = 0
    bitcnt = 0

    def push_bits(val: int, length: int) -> None:
        nonlocal bitbuf, bitcnt
        bitbuf = (bitbuf << length) | (val & ((1 << length) - 1))
        bitcnt += length
        while bitcnt >= 8:
            byte = (bitbuf >> (bitcnt - 8)) & 0xFF
            bitcnt -= 8
            out.append(byte)
            if byte == 0xFF:
                out.append(0x00)

    def encode_block(dc_diff: int, dc_tbl: dict[int, tuple[int, int]], ac_tbl: dict[int, tuple[int, int]]) -> None:
        if dc_diff == 0:
            code, clen = dc_tbl[0]
            push_bits(code, clen)
        else:
            mag = abs(dc_diff)
            cat = mag.bit_length()
            code, clen = dc_tbl[cat]
            push_bits(code, clen)
            bits = dc_diff if dc_diff > 0 else (dc_diff - 1) & ((1 << cat) - 1)
            push_bits(bits, cat)
        eob_code, eob_len = ac_tbl[0x00]
        push_bits(eob_code, eob_len)

    blocks = (width // 8) * (height // 8)
    for idx in range(blocks):
        if idx == 0:
            encode_block(y_dc, dc_lum, ac_lum)
            encode_block(cb_dc, dc_chr, ac_chr)
            encode_block(cr_dc, dc_chr, ac_chr)
        else:
            encode_block(0, dc_lum, ac_lum)
            encode_block(0, dc_chr, ac_chr)
            encode_block(0, dc_chr, ac_chr)

    if bitcnt > 0:
        push_bits((1 << (8 - bitcnt)) - 1, 8 - bitcnt)

    out += b"\xFF\xD9"  # EOI
    return bytes(out)


def _decode_string_pool(arsc_bytes: bytes, sp: int, str_count: int, shdr: int, flags: int, str_start: int) -> set[str]:
    keys: set[str] = set()
    is_utf8 = (flags & 0x100) != 0
    base = sp + str_start
    for i in range(str_count):
        s_rel = struct.unpack_from("<I", arsc_bytes, sp + shdr + i * 4)[0]
        p = base + s_rel
        if p >= len(arsc_bytes):
            continue
        if is_utf8:
            u16 = arsc_bytes[p]
            p += 2 if (u16 & 0x80) else 1
            if p >= len(arsc_bytes):
                continue
            u8 = arsc_bytes[p]
            if u8 & 0x80:
                u8 = ((u8 & 0x7F) << 8) | arsc_bytes[p + 1]
                p += 2
            else:
                p += 1
            keys.add(arsc_bytes[p : p + u8].decode("utf-8", errors="replace"))
        else:
            u16 = struct.unpack_from("<H", arsc_bytes, p)[0]
            if u16 & 0x8000:
                u16 = ((u16 & 0x7FFF) << 16) | struct.unpack_from("<H", arsc_bytes, p + 2)[0]
                p += 4
            else:
                p += 2
            keys.add(arsc_bytes[p : p + u16 * 2].decode("utf-16-le", errors="replace"))
    return keys


def parse_arsc_keys(path: Path) -> set[str]:
    """Extracts the `keyStrings` pool from a `resources.arsc` file or `.apk` archive."""
    if not path.exists():
        raise FileNotFoundError(f"ARSC/APK file not found: {path}")

    if path.suffix.lower() == ".apk":
        with zipfile.ZipFile(path, "r") as zf:
            if "resources.arsc" not in zf.namelist():
                raise ValueError(f"APK has no resources.arsc: {path}")
            arsc_bytes = zf.read("resources.arsc")
    else:
        arsc_bytes = path.read_bytes()

    if len(arsc_bytes) < 12:
        raise ValueError(f"File too small to be a valid ARSC table: {path}")

    table_type, hdr_sz, _ = struct.unpack_from("<HHI", arsc_bytes, 0)
    if table_type != 0x0002:
        raise ValueError(f"Invalid ARSC header type {hex(table_type)} in {path}")

    keys: set[str] = set()
    found_pool = False
    off = hdr_sz
    while off + 8 <= len(arsc_bytes):
        ct, _, csz = struct.unpack_from("<HHI", arsc_bytes, off)
        if csz < 8 or off + csz > len(arsc_bytes):
            break
        if ct == 0x0200 and csz >= 288:  # RES_TABLE_PACKAGE_TYPE
            key_off = struct.unpack_from("<I", arsc_bytes, off + 276)[0]
            if key_off and off + key_off + 28 <= off + csz:
                sp = off + key_off
                st, shdr, _, scnt, _, flags, str_start, _ = struct.unpack_from("<HHIIIIII", arsc_bytes, sp)
                if st != 0x0001:
                    raise ValueError(f"Invalid string pool type {hex(st)} in {path}")
                found_pool = True
                keys.update(_decode_string_pool(arsc_bytes, sp, scnt, shdr, flags, str_start))
        off += csz

    if not found_pool:
        raise RuntimeError(f"No RES_TABLE_PACKAGE_TYPE keyStrings pool found in {path}")
    return keys


def pull_arsc_via_adb(packages: Iterable[str], dest_dir: Path) -> None:
    """Pulls base APKs via ADB for matching packages and saves extracted resources.arsc."""
    adb = shutil.which("adb")
    if not adb:
        raise RuntimeError("`adb` executable not found on PATH; cannot run --adb-pull-arsc")

    dest_dir.mkdir(parents=True, exist_ok=True)
    for pkg in sorted(set(packages)):
        res = subprocess.run(
            [adb, "shell", f"pm path {pkg}"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode != 0:
            continue
        apk_remote = None
        for line in res.stdout.splitlines():
            line = line.strip()
            if line.startswith("package:") and line.endswith("base.apk"):
                apk_remote = line[len("package:") :].strip()
                break
        if not apk_remote:
            for line in res.stdout.splitlines():
                line = line.strip()
                if line.startswith("package:"):
                    apk_remote = line[len("package:") :].strip()
                    break
        if not apk_remote:
            continue

        tmp_apk = dest_dir / f"{pkg}.apk.tmp"
        try:
            pull = subprocess.run(
                [adb, "pull", apk_remote, str(tmp_apk)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if pull.returncode != 0 or not tmp_apk.exists():
                continue
            with zipfile.ZipFile(tmp_apk, "r") as zf:
                if "resources.arsc" in zf.namelist():
                    (dest_dir / f"{pkg}.arsc").write_bytes(zf.read("resources.arsc"))
                    print(f"[adb] Extracted resources.arsc -> {dest_dir / f'{pkg}.arsc'}")
        finally:
            if tmp_apk.exists():
                tmp_apk.unlink()


def load_arsc_map(arsc_dir: Path) -> dict[str, set[str]]:
    """Loads keyStrings sets from `<pkg>.arsc` or `<pkg>.apk` in `arsc_dir`."""
    if not arsc_dir.is_dir():
        raise FileNotFoundError(f"ARSC directory does not exist: {arsc_dir}")

    arsc_map: dict[str, set[str]] = {}
    for entry in sorted(arsc_dir.iterdir()):
        if not entry.is_file():
            continue
        ext = entry.suffix.lower()
        if ext == ".arsc":
            arsc_map[entry.stem] = parse_arsc_keys(entry)
        elif ext == ".apk" and entry.stem not in arsc_map:
            arsc_map[entry.stem] = parse_arsc_keys(entry)
    return arsc_map


def normalize_jpeg_bytes(raw_bytes: bytes | None, jpeg_quality: int) -> bytes:
    """Converts input image bytes to an optimized <=1920px RGB JPEG, or uses stdlib fallback."""
    if raw_bytes:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw_bytes)) as img:
                if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                    rgba = img.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (18, 22, 34))
                    bg.paste(rgba, mask=rgba.split()[-1])
                    rgb_img = bg
                else:
                    rgb_img = img.convert("RGB")

                w, h = rgb_img.size
                if h > 1920 or w > 1920:
                    scale = min(1920.0 / h, 1920.0 / w)
                    new_size = (max(1, round(w * scale)), max(1, round(h * scale)))
                    rgb_img = rgb_img.resize(new_size, Image.Resampling.LANCZOS)

                buf = io.BytesIO()
                rgb_img.save(
                    buf,
                    format="JPEG",
                    quality=jpeg_quality,
                    optimize=True,
                    progressive=True,
                )
                return buf.getvalue()
        except ImportError:
            if raw_bytes.startswith(b"\xFF\xD8\xFF") and b"\xFF\xD9" in raw_bytes:
                return raw_bytes

    try:
        from PIL import Image

        img = Image.new("RGB", (540, 1170), (20, 30, 56))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
        return buf.getvalue()
    except ImportError:
        return encode_solid_jpeg_stdlib(width=144, height=288, rgb=(20, 30, 56))


def sanitize_theme_xml_elements(
    xml_bytes: bytes, valid_keys: set[str] | None
) -> tuple[str, dict[str, str], dict[tuple[str, str], ET.Element], dict[str, int]]:
    """Extracts sanitized `<string>`, `<string-array>`, `<plurals>` elements from XML."""
    root = ET.fromstring(xml_bytes)
    elements: dict[tuple[str, str], ET.Element] = {}
    stats = {"kept": 0, "dropped_tag": 0, "dropped_dead_key": 0}

    for child in root:
        name = (child.attrib.get("name") or "").strip()
        if child.tag not in ALLOWED_STRING_TAGS or not name:
            stats["dropped_tag"] += 1
            continue
        if valid_keys is not None and name not in valid_keys:
            stats["dropped_dead_key"] += 1
            continue
        key = (child.tag, name)
        if key not in elements:
            elements[key] = copy.deepcopy(child)
            stats["kept"] += 1

    return root.tag, dict(root.attrib), elements, stats


def serialize_theme_xml(
    root_tag: str, root_attrib: dict[str, str], elements: dict[tuple[str, str], ET.Element]
) -> bytes:
    root = ET.Element(root_tag or "MIUI_Theme_Values", root_attrib)
    for el in elements.values():
        root.append(el)
    ET.indent(root, space="    ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def merge_and_clean_module_zips(
    pkg_name: str,
    zip_blobs: list[bytes],
    valid_keys: set[str] | None,
    keep_drawables: bool,
) -> tuple[bytes | None, dict[str, int]]:
    """Merges one or more overlay ZIP payloads for `pkg_name` and strips dead/unsafe entries."""
    xml_stores: dict[str, tuple[str, dict[str, str], dict[tuple[str, str], ET.Element]]] = {}
    other_files: dict[str, bytes] = {}
    totals = {"kept": 0, "dropped_tag": 0, "dropped_dead_key": 0, "dropped_files": 0}

    for blob in zip_blobs:
        with zipfile.ZipFile(io.BytesIO(blob), "r") as mz:
            for info in mz.infolist():
                if info.is_dir():
                    continue
                fn = info.filename.replace("\\", "/").lstrip("/")
                if fn in THEME_XML_PATHS:
                    data = mz.read(info.filename)
                    root_tag, root_attrib, elems, st = sanitize_theme_xml_elements(data, valid_keys)
                    for k in ("kept", "dropped_tag", "dropped_dead_key"):
                        totals[k] += st[k]
                    if fn not in xml_stores:
                        xml_stores[fn] = (root_tag, root_attrib, {})
                    dest_map = xml_stores[fn][2]
                    for key, el in elems.items():
                        if key not in dest_map:
                            dest_map[key] = el
                else:
                    if not keep_drawables and (
                        fn.startswith("res/")
                        or fn.startswith("nightmode/res/")
                        or fn == "theme_fallback.xml"
                    ):
                        totals["dropped_files"] += 1
                        continue
                    if fn not in other_files:
                        other_files[fn] = mz.read(info.filename)

    # Mirror Light <-> Dark Mode XML if a module only defines one of them
    light_present = bool(xml_stores.get("theme_values.xml", (None, None, {}))[2])
    dark_present = bool(xml_stores.get("nightmode/theme_values.xml", (None, None, {}))[2])
    if light_present and not dark_present:
        rt, ra, elems = xml_stores["theme_values.xml"]
        xml_stores["nightmode/theme_values.xml"] = (rt, dict(ra), copy.deepcopy(elems))
    elif dark_present and not light_present:
        rt, ra, elems = xml_stores["nightmode/theme_values.xml"]
        xml_stores["theme_values.xml"] = (rt, dict(ra), copy.deepcopy(elems))

    non_empty_xmls = {
        fn: serialize_theme_xml(rt, ra, elems)
        for fn, (rt, ra, elems) in xml_stores.items()
        if elems
    }

    if not non_empty_xmls and not other_files:
        return None, totals

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for fn in sorted(other_files.keys()):
            zout.writestr(fn, other_files[fn])
        for fn in sorted(non_empty_xmls.keys()):
            zout.writestr(fn, non_empty_xmls[fn])
    return out_buf.getvalue(), totals


def build_description_xml(
    title: str, author: str, version: str, present_modules: Iterable[str]
) -> bytes:
    present_set = set(present_modules)
    mod_versions = "".join(
        f"{m}:0.0.2;" for m in MODULE_VERSION_CANDIDATES if m in present_set
    )
    if not mod_versions:
        mod_versions = "com.android.systemui:0.0.2;"

    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<MIUI-Theme>\n"
        f"\t<title>{escape(title)}</title>\n"
        f"\t<designer>{escape(author)}</designer>\n"
        f"\t<author>{escape(author)}</author>\n"
        f"\t<version>{escape(version)}</version>\n"
        "\t<uiVersion>17</uiVersion>\n"
        "\t<editorVersion>2.0.5</editorVersion>\n"
        "\t<resourceType>theme</resourceType>\n"
        f"\t<moduleVersion>{escape(mod_versions)}</moduleVersion>\n"
        "\t<miuiAdapterVersion>3.3</miuiAdapterVersion>\n"
        "</MIUI-Theme>\n"
    ).encode("utf-8")


def collect_inputs(input_paths: list[Path]) -> tuple[dict[str, list[bytes]], dict[str, bytes], dict[str, bytes]]:
    module_blobs: dict[str, list[bytes]] = {}
    wallpapers: dict[str, bytes] = {}
    previews: dict[str, bytes] = {}

    for path in input_paths:
        if not path.is_file():
            raise FileNotFoundError(f"Input .mtz not found: {path}")
        with zipfile.ZipFile(path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                fn = info.filename.replace("\\", "/").lstrip("/")
                data = zf.read(info.filename)
                if fn.startswith("wallpaper/") and data:
                    wallpapers.setdefault(fn, data)
                elif fn.startswith("preview/") and data:
                    previews.setdefault(fn, data)
                elif "/" not in fn and fn != "description.xml":
                    module_blobs.setdefault(fn, []).append(data)

    return module_blobs, wallpapers, previews


def package_visual_assets(
    wallpapers: dict[str, bytes],
    previews: dict[str, bytes],
    jpeg_quality: int,
    keep_mask_previews: bool,
) -> dict[str, bytes]:
    assets: dict[str, bytes] = {}

    launcher_src = (
        previews.get("preview/preview_launcher_0.jpg")
        or previews.get("preview/preview_launcher_mask_0.png")
        or previews.get("preview/preview_cover_0.jpg")
        or wallpapers.get("wallpaper/default_wallpaper.jpg")
    )
    lock_src = (
        previews.get("preview/preview_lockscreen_0.jpg")
        or previews.get("preview/preview_lockscreen_mask_0.png")
        or wallpapers.get("wallpaper/default_lock_wallpaper.jpg")
        or launcher_src
    )
    cover_src = previews.get("preview/preview_cover_0.jpg") or launcher_src

    wp_default_raw = wallpapers.get("wallpaper/default_wallpaper.jpg") or launcher_src
    wp_lock_raw = wallpapers.get("wallpaper/default_lock_wallpaper.jpg") or lock_src

    assets["wallpaper/default_wallpaper.jpg"] = normalize_jpeg_bytes(wp_default_raw, jpeg_quality)
    assets["wallpaper/default_lock_wallpaper.jpg"] = normalize_jpeg_bytes(wp_lock_raw, jpeg_quality)
    assets["preview/preview_cover_0.jpg"] = normalize_jpeg_bytes(cover_src, jpeg_quality)
    assets["preview/preview_launcher_0.jpg"] = normalize_jpeg_bytes(launcher_src, jpeg_quality)
    assets["preview/preview_lockscreen_0.jpg"] = normalize_jpeg_bytes(lock_src, jpeg_quality)

    for idx in range(3):
        sb_mask = f"preview/preview_statusbar_mask_{idx}.png"
        sb_jpg = f"preview/preview_statusbar_{idx}.jpg"
        if sb_jpg in previews:
            assets[sb_jpg] = normalize_jpeg_bytes(previews[sb_jpg], jpeg_quality)
        elif sb_mask in previews:
            assets[sb_jpg] = normalize_jpeg_bytes(previews[sb_mask], jpeg_quality)

    for fn, data in previews.items():
        if fn in assets:
            continue
        if "_mask_" in fn and not keep_mask_previews:
            continue
        if fn.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
            assets[fn] = data

    return assets


def optimize_mtz(
    inputs: list[Path],
    output: Path,
    title: str,
    author: str,
    version: str,
    arsc_dir: Path | None = None,
    adb_pull_dir: Path | None = None,
    keep_global: bool = False,
    keep_drawables: bool = False,
    keep_mask_previews: bool = False,
    jpeg_quality: int = 82,
) -> dict[str, object]:
    if not 1 <= jpeg_quality <= 100:
        raise ValueError(f"--jpeg-quality must be between 1 and 100, got {jpeg_quality}")

    module_blobs, wallpapers, previews = collect_inputs(inputs)

    candidate_modules = [
        pkg
        for pkg in module_blobs
        if keep_global or pkg not in DEFAULT_EXCLUDED_GLOBAL_MODULES
    ]

    effective_arsc_dir = adb_pull_dir or arsc_dir
    if adb_pull_dir is not None:
        pull_arsc_via_adb(candidate_modules, adb_pull_dir)

    arsc_map: dict[str, set[str]] = {}
    if effective_arsc_dir is not None:
        arsc_map = load_arsc_map(effective_arsc_dir)

    out_entries: dict[str, bytes] = {}
    included_modules: list[str] = []
    skipped_global: list[str] = []
    skipped_empty: list[str] = []
    summary_stats = {"kept_xml_tags": 0, "dropped_tags": 0, "dropped_dead_keys": 0, "dropped_files": 0}

    for pkg in sorted(module_blobs.keys()):
        if not keep_global and pkg in DEFAULT_EXCLUDED_GLOBAL_MODULES:
            skipped_global.append(pkg)
            continue

        valid_keys = arsc_map.get(pkg)
        merged_zip, st = merge_and_clean_module_zips(
            pkg, module_blobs[pkg], valid_keys, keep_drawables
        )
        summary_stats["kept_xml_tags"] += st["kept"]
        summary_stats["dropped_tags"] += st["dropped_tag"]
        summary_stats["dropped_dead_keys"] += st["dropped_dead_key"]
        summary_stats["dropped_files"] += st["dropped_files"]

        if merged_zip is None:
            skipped_empty.append(pkg)
            continue

        out_entries[pkg] = merged_zip
        included_modules.append(pkg)

    visual_assets = package_visual_assets(
        wallpapers, previews, jpeg_quality=jpeg_quality, keep_mask_previews=keep_mask_previews
    )
    out_entries.update(visual_assets)
    out_entries["description.xml"] = build_description_xml(
        title=title, author=author, version=version, present_modules=included_modules
    )

    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for fn in sorted(out_entries.keys()):
            zout.writestr(fn, out_entries[fn])

    return {
        "output": str(output),
        "output_bytes": output.stat().st_size,
        "included_modules": included_modules,
        "skipped_global": skipped_global,
        "skipped_empty": skipped_empty,
        "arsc_matched_modules": sorted(m for m in included_modules if m in arsc_map),
        "visual_assets": sorted(visual_assets.keys()),
        **summary_stats,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Merge & optimize HyperOS/MIUI Vietnamese .mtz themes to eliminate app-launch lag "
            "and fix MIUIThemeManagerHD (Xiaomi Fold / Flip / Pad) compatibility."
        )
    )
    parser.add_argument(
        "--inputs",
        nargs="+",
        required=True,
        type=Path,
        help="One or more input .mtz paths to merge and optimize.",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Output optimized .mtz file path.",
    )
    parser.add_argument(
        "--title",
        default="Tiếng Việt Gộp Nhanh (OS2/OS3)",
        help="Theme title written into description.xml.",
    )
    parser.add_argument(
        "--author",
        default="Hyper 14 / caotu2k5",
        help="Theme author/designer written into description.xml.",
    )
    parser.add_argument(
        "--version",
        default="3.2",
        help="Theme version string written into description.xml.",
    )
    parser.add_argument(
        "--arsc-dir",
        type=Path,
        default=None,
        help="Optional directory of <package>.arsc or <package>.apk files to prune missing keys.",
    )
    parser.add_argument(
        "--adb-pull-arsc",
        type=Path,
        default=None,
        help="Optional directory to pull target APKs via ADB and extract resources.arsc before pruning.",
    )
    parser.add_argument(
        "--keep-global",
        action="store_true",
        help="Keep global overlay modules (framework-res, framework-miui-res, com.miui.core, etc.).",
    )
    parser.add_argument(
        "--keep-drawables",
        action="store_true",
        help="Keep res/ drawable overrides and theme_fallback.xml inside per-app module ZIPs.",
    )
    parser.add_argument(
        "--keep-mask-previews",
        action="store_true",
        help="Keep original preview/*_mask_*.png files alongside generated JPEG previews.",
    )
    parser.add_argument(
        "--jpeg-quality",
        type=int,
        default=82,
        help="JPEG quality (1-100) for normalized wallpaper and preview assets (default: 82).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        report = optimize_mtz(
            inputs=args.inputs,
            output=args.output,
            title=args.title,
            author=args.author,
            version=args.version,
            arsc_dir=args.arsc_dir,
            adb_pull_dir=args.adb_pull_arsc,
            keep_global=args.keep_global,
            keep_drawables=args.keep_drawables,
            keep_mask_previews=args.keep_mask_previews,
            jpeg_quality=args.jpeg_quality,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"[optimize_mtz] Built: {report['output']} ({report['output_bytes']:,} bytes)")
    print(f"  Modules kept ({len(report['included_modules'])}): {', '.join(report['included_modules'])}")
    if report["skipped_global"]:
        print(f"  Excluded global contention modules: {', '.join(report['skipped_global'])}")
    if report["skipped_empty"]:
        print(f"  Skipped empty stub modules: {', '.join(report['skipped_empty'])}")
    if report["arsc_matched_modules"]:
        print(f"  ARSC-pruned modules: {', '.join(report['arsc_matched_modules'])}")
    print(
        f"  XML stats: kept={report['kept_xml_tags']}, dropped_unsafe_tags={report['dropped_tags']}, "
        f"dropped_dead_arsc_keys={report['dropped_dead_keys']}, dropped_drawable_files={report['dropped_files']}"
    )
    print(f"  Visual assets ({len(report['visual_assets'])}): {', '.join(report['visual_assets'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
