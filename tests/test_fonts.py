import json
import zipfile

from helpers import lang, make_jar
from mctrans.models import Entry
from mctrans.output.apply import MODE_STANDALONE, PACK_FILE, apply
from mctrans.output.fonts import UNIFONT_FALLBACK, font_fallback_files, patch_font_json
from mctrans.store import TranslationUpdate, Workspace


def dumps(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def test_patch_font_bitmap_and_ttf():
    swash = {
        "providers": [
            {"type": "space", "advances": {" ": 3}},
            {
                "type": "bitmap",
                "file": "ao_questbook:font/swash_11.png",
                "ascent": 12,
                "height": 16,
                "chars": ["ABCDEFGHIJKLMNOP", "QRSTUVWXYZ", "abcdefghijklmnop", "qrstuvwxyz"],
            },
        ]
    }
    patched = json.loads(patch_font_json(dumps(swash)).decode("utf-8"))
    assert patched["providers"][:-1] == swash["providers"]
    assert patched["providers"][-1] == UNIFONT_FALLBACK

    initials = {
        "providers": [
            {"type": "bitmap", "file": "ao_questbook:font/initials.png", "chars": ["ABCDEFGHIJKLM", "NOPQRSTUVWXYZ"]}
        ]
    }
    patched_init = json.loads(patch_font_json(dumps(initials)).decode("utf-8"))
    assert patched_init["providers"][-1] == UNIFONT_FALLBACK

    ttf = {
        "providers": [
            {"type": "ttf", "file": "tombstone:noto-serif-extrabold-latin.ttf", "size": 14.0, "oversample": 8.0}
        ]
    }
    patched_ttf = json.loads(patch_font_json(dumps(ttf)).decode("utf-8"))
    assert patched_ttf["providers"][-1] == UNIFONT_FALLBACK


def test_patch_font_skips_icons_and_existing_fallback():
    icons = {
        "providers": [
            {"type": "bitmap", "file": "kubejs:font/icons/crafting.png", "chars": ["A"]},
            {"type": "bitmap", "file": "kubejs:font/icons/kube.png", "chars": ["K"]},
            {"type": "bitmap", "file": "kubejs:font/icons/vscode.png", "chars": ["V"]},
        ]
    }
    assert patch_font_json(dumps(icons)) is None

    already_ref = {
        "providers": [
            {"type": "ttf", "file": "x:a.ttf"},
            {"type": "reference", "id": "minecraft:include/unifont"},
        ]
    }
    assert patch_font_json(dumps(already_ref)) is None

    already_unihex = {
        "providers": [
            {"type": "ttf", "file": "x:a.ttf"},
            {"type": "unihex", "hex_file": "x:u.hex"},
        ]
    }
    assert patch_font_json(dumps(already_unihex)) is None


def test_font_fallback_files_filters_and_version_gate(instance_dir):
    make_jar(instance_dir / "mods" / "ao.jar", {
        "assets/ao_questbook/font/swash_11.json": dumps({
            "providers": [{"type": "bitmap", "file": "ao:s.png", "chars": ["abcdefghijklmnopqrstuvwxyz"]}]
        }),
        "assets/ao_questbook/font/include/sub.json": dumps({
            "providers": [{"type": "bitmap", "file": "ao:s.png", "chars": ["abcdefghijklmnopqrstuvwxyz"]}]
        }),
        "assets/minecraft/font/default.json": dumps({
            "providers": [{"type": "ttf", "file": "x:a.ttf"}]
        }),
        "assets/kubejs/font/icons.json": dumps({
            "providers": [{"type": "bitmap", "file": "k:i.png", "chars": ["A"]}]
        }),
    })
    assert font_fallback_files(instance_dir, "1.19.2") == {}
    got = font_fallback_files(instance_dir, "1.21.1")
    assert list(got) == ["assets/ao_questbook/font/swash_11.json"]
    obj = json.loads(got["assets/ao_questbook/font/swash_11.json"].decode("utf-8"))
    assert obj["providers"][-1] == UNIFONT_FALLBACK


def test_apply_includes_font_fallback_in_resourcepack(instance_dir):
    make_jar(instance_dir / "mods" / "ao.jar", {
        "assets/ao_questbook/lang/en_us.json": lang({"key.ao": "Open"}),
        "assets/ao_questbook/font/swash_11.json": dumps({
            "providers": [{"type": "bitmap", "file": "ao:s.png", "chars": ["abcdefghijklmnopqrstuvwxyz"]}]
        }),
    })
    with Workspace.for_instance(instance_dir) as ws:
        ws.sync_entries("lang_json", [
            Entry("lang_json", "jar:assets/ao_questbook/lang/en_us.json", "key.ao", "ao_questbook", "Open")
        ])
        e = ws.pending_entries()[0]
        ws.save_translations([TranslationUpdate(e.id, "打开", "llm", "done")])
        apply(instance_dir, ws, "1.21.1", mode=MODE_STANDALONE)

    pack = instance_dir / "resourcepacks" / PACK_FILE
    with zipfile.ZipFile(pack) as z:
        assert "assets/ao_questbook/font/swash_11.json" in z.namelist()
        font_obj = json.loads(z.read("assets/ao_questbook/font/swash_11.json").decode("utf-8"))
        assert font_obj["providers"][-1] == UNIFONT_FALLBACK
