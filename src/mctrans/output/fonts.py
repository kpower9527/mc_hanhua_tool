"""为模组自定义的西文字体自动补充原版中文字体回退（minecraft:include/unifont）。

部分模组（如自定义任务书、界面美化、墓碑等）使用只含拉丁字母的 bitmap/ttf 字体渲染文本，
且未声明 Unifont 回退；游戏汉化后，使用这些字体的中文标题/正文会全部显示为方框（□）。
在 MC 1.20+ 中，于汉化资源包中保留原字体 providers 并在末尾追加
{"type": "reference", "id": "minecraft:include/unifont"}，即可在不破坏原英文字形的前提下正常显示中文。
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path

from ..handlers.lang_json import MAX_NESTING, NESTED_JAR_RE, loads_lenient
from ..mcversion import parse_version
from ..respacks import enabled_packs

FONT_FILE_RE = re.compile(r"^assets/([^/]+)/font/([^/]+)\.json$")
UNIFONT_FALLBACK = {"type": "reference", "id": "minecraft:include/unifont"}


def _has_cjk_fallback(providers: list) -> bool:
    for p in providers:
        if not isinstance(p, dict):
            continue
        ptype = str(p.get("type", "")).lower()
        if ptype in ("unihex", "legacy_unicode"):
            return True
        if ptype == "reference":
            ref_id = str(p.get("id", "")).lower()
            if "unifont" in ref_id or "default" in ref_id:
                return True
    return False


def _is_text_font(providers: list) -> bool:
    """区分文本字体与纯图标字体：TTF 字体或覆盖了完整拉丁字母表的 bitmap 字体视为文本字体。"""
    chars: set[str] = set()
    for p in providers:
        if not isinstance(p, dict):
            continue
        ptype = str(p.get("type", "")).lower()
        if ptype == "ttf":
            return True
        if ptype == "bitmap" and isinstance(p.get("chars"), list):
            for row in p["chars"]:
                if isinstance(row, str):
                    chars.update(row)
    lower = sum(1 for c in chars if "a" <= c <= "z")
    upper = sum(1 for c in chars if "A" <= c <= "Z")
    return lower >= 20 or upper == 26


def patch_font_json(data: bytes) -> bytes | None:
    """若该字体定义是缺少中文回退的文本字体，返回追加 minecraft:include/unifont 后的 JSON；否则返回 None。"""
    try:
        obj = loads_lenient(data)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    providers = obj.get("providers")
    if not isinstance(providers, list) or not providers:
        return None
    if _has_cjk_fallback(providers) or not _is_text_font(providers):
        return None
    patched = dict(obj)
    patched["providers"] = [*providers, dict(UNIFONT_FALLBACK)]
    return (json.dumps(patched, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _scan_zip_bytes(data: bytes, depth: int, found: dict[str, bytes]) -> None:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return
    with z:
        names = z.namelist()
        for name in names:
            m = FONT_FILE_RE.match(name)
            if not m or m.group(1) == "minecraft" or name in found:
                continue
            try:
                raw = z.read(name)
            except (OSError, KeyError, zipfile.BadZipFile):
                continue
            found[name] = raw
        if depth < MAX_NESTING:
            for name in names:
                if NESTED_JAR_RE.match(name):
                    try:
                        inner = z.read(name)
                    except (OSError, KeyError, zipfile.BadZipFile):
                        continue
                    _scan_zip_bytes(inner, depth + 1, found)


def _scan_pack(path: Path, found: dict[str, bytes]) -> None:
    if path.is_dir():
        for f in sorted(path.glob("assets/*/font/*.json")):
            if not f.is_file():
                continue
            rel = f.relative_to(path).as_posix()
            m = FONT_FILE_RE.match(rel)
            if m and m.group(1) != "minecraft" and rel not in found:
                try:
                    found[rel] = f.read_bytes()
                except OSError:
                    continue
        return
    try:
        data = path.read_bytes()
    except OSError:
        return
    _scan_zip_bytes(data, MAX_NESTING, found)


def font_fallback_files(root: Path, mc_version: str | None) -> dict[str, bytes]:
    """扫描实例中缺少中文回退的模组/资源包自定义文字字体，返回要写入汉化资源包的文件映射。"""
    if not mc_version:
        return {}
    try:
        if parse_version(mc_version) < (1, 20, 0):
            return {}
    except ValueError:
        return {}
    root = Path(root)
    raw_fonts: dict[str, bytes] = {}
    for pack in enabled_packs(root):
        _scan_pack(pack, raw_fonts)
    mods_dir = root / "mods"
    if mods_dir.is_dir():
        for jar in sorted(mods_dir.glob("*.jar"), key=lambda p: p.name.lower()):
            try:
                data = jar.read_bytes()
            except OSError:
                continue
            _scan_zip_bytes(data, 0, raw_fonts)
    out: dict[str, bytes] = {}
    for rel, raw in sorted(raw_fonts.items()):
        patched = patch_font_json(raw)
        if patched is not None:
            out[rel] = patched
    return out
