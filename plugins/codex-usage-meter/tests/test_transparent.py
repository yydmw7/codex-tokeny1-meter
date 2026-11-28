from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from transparent import KEY,palette,contrast,background_color,sample_points,content_height

class TransparentThemeTests(unittest.TestCase):
    def test_approved_dark_and_light_foregrounds_are_exact_inversions(self):
        self.assertEqual(palette('#211f1f')['fg'],'#dee0e0')
        self.assertEqual(palette('#f5f4f0')['fg'],'#0a0b0f')

    def test_middle_gray_and_other_backgrounds_keep_primary_text_readable(self):
        for v in range(256):
            bg=f'#{v:02x}{v:02x}{v:02x}'
            self.assertGreaterEqual(contrast(palette(bg)['fg'],bg),4.5,bg)
        for bg in ('#446677','#b5a19c','#c3d4ca','#ffd700','#00ffff','#ff00ff'):
            self.assertGreaterEqual(contrast(palette(bg)['fg'],bg),4.5,bg)

    def test_sparse_samples_ignore_invalid_key_and_isolated_outliers(self):
        self.assertEqual(background_color([None,KEY,'#211f1f','#211f1f','#211f1f','#ffffff']),'#211f1f')
        self.assertIsNone(background_color([None,KEY,'#211f1f']))

    def test_sampling_keeps_clear_of_drawn_glyphs_and_hover_buttons(self):
        points=sample_points(-200,400,344,38,160)
        self.assertEqual(len(points),6)
        for x,y in points:
            self.assertTrue(x<-200+16 or x>-200+328)
            self.assertTrue(438<y<560)

    def test_missing_quota_compacts_body_without_compacting_throughput(self):
        self.assertEqual(content_height(False,[]),235)
        self.assertEqual(content_height(False,[{}]),235)
        self.assertEqual(content_height(False,[{},{}]),256)
        self.assertEqual(content_height(True,[{}]),114)

if __name__=='__main__':unittest.main()
