"""Reject geometry, alpha, namespace and archive corruption in Lite bundles."""
from __future__ import annotations
import copy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
import numpy as np
from PIL import Image

SPEC = importlib.util.spec_from_file_location("lite_validation", Path(__file__).resolve().parents[1] / "tools/validate_outline_lite.py")
v = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(v)


def fixture():
    remaining, remaining_false, maps = v.EXPECTED_TRUE, v.EXPECTED_FALSE, []
    for index, mid in enumerate(sorted(v.EXPECTED_MAPS)):
        tiles = {}
        for number in range(600 if index < 2 else 596):
            available = remaining > 0
            remaining -= available
            remaining_false -= not available
            tiles[f"7/{number // 64}/{number % 64}"] = available
        maps.append({"id": mid, "name": mid, "left": 0, "top": 0, "right": 64, "bottom": 64,
                     "zoom": 7, "textureRoot": f"Interface\\AddOns\\DandyMap\\Media\\AutomapOutlines\\lite-v1\\{mid}\\",
                     "tiles": tiles, "extension": ".tga", "tile_size": 64, "source_tile_size": 512,
                     "asset_revision": "lite-v1"})
    assert remaining == remaining_false == 0
    output = {"maps": maps, "native_zoom": 7, "tile_size": 64, "source_tile_size": 512,
              "asset_revision": "lite-v1", "version": "1.0.0-test"}
    master = copy.deepcopy(output); master["tile_size"] = 512
    return master, output


def lua_fixture(manifest):
    rows = [f"-- Outline Lite {manifest['version']}.", "local _,ns=...", "ns.AutomapOutlines={"]
    for row in manifest["maps"]:
        keys = ",".join(f'[{json.dumps(key)}]={str(value).lower()}' for key, value in row["tiles"].items())
        rows.append(f'[{json.dumps(row["id"])}]={{zoom=7,tile_size=64,source_tile_size=512,asset_revision="lite-v1",textureRoot={json.dumps(row["textureRoot"])},tiles={{{keys}}}}},')
    return ("\n".join(rows) + "\n}").encode()


def tga(rgba):
    out = io.BytesIO(); Image.fromarray(rgba).save(out, format="TGA", compression=None)
    return out.getvalue()


class LiteValidatorChecks(unittest.TestCase):
    def test_complete_coordinate_contract_and_empty_distinction(self):
        master, output = fixture(); report = v.validate_coordinates(master, output)
        self.assertEqual((report["textures"], report["explicit_empty"], report["world_texel_roundtrips"]), (1181, 615, 44900))
        del output["maps"][-1]["tiles"]["7/9/19"]
        with self.assertRaisesRegex(ValueError, "coverage"):
            v.validate_coordinates(master, output)

    def test_native_bounds_cannot_change(self):
        master, output = fixture(); output["maps"][0]["top"] = .01
        with self.assertRaisesRegex(ValueError, "geometry"):
            v.validate_coordinates(master, output)

    def test_lua_namespace_and_data_contract(self):
        _, output = fixture(); raw = lua_fixture(output)
        self.assertTrue(v.validate_lua(raw, output)["namespace_only"])
        with self.assertRaisesRegex(ValueError, "globals"):
            v.validate_lua(raw + b"\nUNEXPECTED=1", output)
        with self.assertRaisesRegex(ValueError, "Runtime behavior"):
            v.validate_lua(raw + b"\nfunction ns.Run() end", output)

    def test_blank_true_tiles_remain_legal(self):
        report, _ = v.validate_texture(tga(np.zeros((64, 64, 4), np.uint8)), "clear.tga")
        self.assertTrue(report["fully_clear_retained_tile"])
        self.assertEqual(report["transparent_pixels"], 4096)

    def test_color_fill_and_hidden_rgb_remnants_rejected(self):
        rgba = np.zeros((64, 64, 4), np.uint8); rgba[4:6, :, :] = (255, 255, 255, 136)
        self.assertGreater(v.validate_texture(tga(rgba), "line.tga")[0]["graded_pixels"], 0)
        rgba[0, 0] = (12, 0, 0, 0)
        with self.assertRaisesRegex(ValueError, "remnants"):
            v.validate_texture(tga(rgba), "residue.tga")
        rgba[0, 0] = (160, 200, 130, 136)
        with self.assertRaisesRegex(ValueError, "Colored fills"):
            v.validate_texture(tga(rgba), "fill.tga")

    def test_dimension_mismatch_rejected(self):
        with self.assertRaisesRegex(ValueError, "dimension"):
            v.validate_texture(tga(np.zeros((128, 128, 4), np.uint8)), "wrong.tga")

    def test_zip_payload_byte_drift_and_extras_rejected(self):
        payload = {"AutomapOutlineData.lua": b"namespace manifest"}
        with tempfile.TemporaryDirectory(prefix="lite-validator-") as folder:
            archive = Path(folder) / "bundle.zip"
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
                package.writestr("AutomapOutlineData.lua", payload["AutomapOutlineData.lua"])
            self.assertTrue(v.validate_zip(archive, payload)["download_target_met"])
            with self.assertRaisesRegex(ValueError, "bytes differ|dimension mismatch"):
                v.validate_zip(archive, {"AutomapOutlineData.lua": b"changed manifest"})
            with zipfile.ZipFile(archive, "a") as package:
                package.writestr("preview.png", b"extraneous image")
            with self.assertRaisesRegex(ValueError, "payload differs"):
                v.validate_zip(archive, payload)

    def test_path_traversal_rejected(self):
        for value in ("../bad", "/bad", "C:/bad", "a\\bad", "a/../bad"):
            with self.assertRaises(ValueError): v.safe_path(value)

    def test_same_world_seams_bound_to_packaged_pixels(self):
        a = np.zeros((64, 64, 4), np.uint8); a[32, :] = (255, 255, 255, 136)
        b = a.copy(); decoded = {"map/7/0/0": a, "map/7/1/0": b}
        blank = v.sha(bytes(64 * 4)); guards = {}
        for address, rgba in decoded.items():
            item = {side + "_" + position: blank for side in ("left", "right", "top", "bottom") for position in ("inside", "outside")}
            item.update({"left_inside": v.sha(rgba[:, :1].tobytes()), "right_inside": v.sha(rgba[:, -1:].tobytes()),
                         "top_inside": v.sha(rgba[:1, :].tobytes()), "bottom_inside": v.sha(rgba[-1:, :].tobytes())})
            guards[address] = item
        guards["map/7/0/0"]["right_outside"] = guards["map/7/1/0"]["left_inside"]
        guards["map/7/1/0"]["left_outside"] = guards["map/7/0/0"]["right_inside"]
        rows = {"map": {"tiles": {"7/0/0": True, "7/1/0": True, "7/2/0": False}}}
        report = v.validate_guards(guards, rows, decoded)
        self.assertEqual((report["native_neighbor_pairs"], report["same_world_rgba_strip_comparisons"]), (2, 3))
        guards["map/7/0/0"]["right_outside"] = blank
        with self.assertRaisesRegex(ValueError, "same-world seam mismatch"): v.validate_guards(guards, rows, decoded)
        guards["map/7/0/0"]["right_outside"] = guards["map/7/1/0"]["left_inside"]
        b[32, 0] = (255, 255, 255, 170)
        with self.assertRaisesRegex(ValueError, "packaged texels"): v.validate_guards(guards, rows, decoded)


if __name__ == "__main__": unittest.main()
