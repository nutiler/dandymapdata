"""Meaningful geometry, fill-removal and shared-context tests for Outline Lite."""
import sys
import unittest
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
from build_outline_lite import outline
from generate_biome_automap import SETTINGS


class OutlineLiteTests(unittest.TestCase):
    def frame(self, size=(512,512)):
        return Image.new('RGBA',size,(166,200,136,161)), Image.new('RGBA',size,(60,100,40,255)), np.ones((size[1],size[0]),dtype=bool)

    def render(self, frames):
        return np.asarray(outline(*frames, SETTINGS)[0])

    def test_biome_and_mountain_detail_are_removed(self):
        art,src,known=self.frame()
        d=ImageDraw.Draw(art)
        d.rectangle((40,40,400,400),fill=(0,0,0,0),outline=tuple(SETTINGS['ivory']),width=2)
        self.assertFalse(self.render((art,src,known))[...,3].any())

    def test_road_gap_is_not_invented_and_every_supported_segment_survives(self):
        art,src,known=self.frame()
        d=ImageDraw.Draw(art)
        d.rectangle((8,248,223,255),fill=tuple(SETTINGS['road']['center']))
        d.rectangle((240,248,503,255),fill=tuple(SETTINGS['road']['center']))
        a=self.render((art,src,known))[...,3]
        self.assertTrue((a[31,1:28]>0).all())
        self.assertFalse(a[31,28:30].any())
        self.assertTrue((a[31,30:63]>0).all())

    def test_building_footprint_is_kept_without_its_interior(self):
        art,src,known=self.frame()
        ImageDraw.Draw(art).rectangle((128,128,383,383),outline=tuple(SETTINGS['building']),width=2)
        a=self.render((art,src,known))[...,3]
        self.assertTrue(a[16,16:48].all())
        self.assertFalse(a[18:46,18:46].any())

    def test_water_fill_removed_and_banks_and_streams_retained(self):
        art,src,known=self.frame()
        d=ImageDraw.Draw(art); rgb=tuple(SETTINGS['water']['rgb'])
        d.rectangle((128,128,383,383),fill=rgb+(32,),outline=rgb+(145,),width=2)
        d.rectangle((8,8,15,119),fill=rgb+(80,))
        a=self.render((art,src,known))[...,3]
        self.assertTrue(a[16,16:48].all())
        self.assertFalse(a[18:46,18:46].any())
        self.assertTrue(a[1:15,1].all())

    def test_known_exterior_makes_coast_and_unknown_coverage_does_not(self):
        art,src,known=self.frame()
        ImageDraw.Draw(src).rectangle((0,0,255,511),fill=(1,29,41,255))
        a=self.render((art,src,known))[...,3]
        self.assertTrue(a[:,32].all())
        self.assertFalse(a[:,:32].any())
        known[:,:256]=False
        self.assertFalse(self.render((art,src,known))[...,3].any())

    def test_transparent_master_hole_does_not_become_coast(self):
        art,src,known=self.frame()
        ImageDraw.Draw(art).rectangle((100,100,400,400),fill=(0,0,0,0))
        self.assertFalse(self.render((art,src,known))[...,3].any())

    def test_separate_padded_cells_equal_one_continuous_world_frame(self):
        art,src,known=self.frame((1088,576))
        d=ImageDraw.Draw(art)
        d.line((0,200,1087,310),fill=tuple(SETTINGS['road']['center']),width=7)
        d.rectangle((480,100,600,400),outline=tuple(SETTINGS['building']),width=2)
        ImageDraw.Draw(src).ellipse((390,-100,700,650),fill=(1,29,41,255))
        whole=self.render((art,src,known))
        for x in (0,512):
            tile=self.render((art.crop((x,0,x+576,576)),src.crop((x,0,x+576,576)),known[:,x:x+576]))
            np.testing.assert_array_equal(tile[4:68,4:68],whole[4:68,x//8+4:x//8+68])

    def test_white_tintable_rgb_and_exact_clear_alpha(self):
        art,src,known=self.frame()
        ImageDraw.Draw(art).line((0,0,511,511),fill=tuple(SETTINGS['road']['center']),width=3)
        a=self.render((art,src,known)); visible=a[...,3]>0
        self.assertTrue(np.all(a[visible,:3]==255))
        self.assertTrue(np.all(a[~visible,:3]==0))
        self.assertTrue(np.all(a[...,3]%17==0))
        self.assertLessEqual(a[...,3].max(),238)


if __name__=='__main__':
    unittest.main()
