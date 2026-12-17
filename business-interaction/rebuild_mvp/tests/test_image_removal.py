import tempfile,unittest,zipfile
from pathlib import Path
from name_search_fixture import create
from rebuild_mvp.image_removal import without_images
from rebuild_mvp.xlsxio import read_book
from rebuild_mvp.service import digest
class Removal(unittest.TestCase):
 def setUp(self):
  t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name);self.req=create(self.root,with_image=True);self.src=Path(self.req['input_file']);self.out=self.root/'no-images.xlsx'
 def test_no_image_parts_or_relationships(self):
  r=without_images(self.src,self.out);self.assertEqual(r['removed_picture_objects'],1)
  with zipfile.ZipFile(self.out)as z:
   self.assertFalse(any(n.startswith('xl/media/')for n in z.namelist()));self.assertNotIn('xl/drawings/drawing1.xml',z.namelist())
   self.assertNotIn(b'<drawing',z.read('xl/worksheets/sheet1.xml'))
 def test_values_formulas_cache_styles_and_weight(self):
  before=digest(self.src);without_images(self.src,self.out);self.assertEqual(digest(self.src),before)
  self.assertEqual(read_book(self.src)['sheets'],read_book(self.out)['sheets'])
  with zipfile.ZipFile(self.src)as a,zipfile.ZipFile(self.out)as b:
   for n in ['xl/styles.xml','xl/worksheets/sheet2.xml']:self.assertEqual(a.read(n),b.read(n))
 def test_identical_repeat_reuses(self):
  a=without_images(self.src,self.out);stamp=self.out.stat().st_mtime_ns
  self.assertEqual(without_images(self.src,self.out),a);self.assertEqual(stamp,self.out.stat().st_mtime_ns)
 def test_existing_unknown_staging_not_overwritten(self):
  without_images(self.src,self.out)
  with zipfile.ZipFile(self.out,'a')as z:z.writestr('unexpected.xml','manual')
  before=self.out.read_bytes()
  with self.assertRaisesRegex(Exception,'no overwrite'):without_images(self.src,self.out)
  self.assertEqual(self.out.read_bytes(),before)
 def test_nonimage_drawing_part_kept(self):
  raw=b'<x:wsDr xmlns:x="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"><x:twoCellAnchor><x:sp/></x:twoCellAnchor></x:wsDr>'
  with zipfile.ZipFile(self.src,'a')as z:z.writestr('xl/drawings/non-image.xml',raw)
  without_images(self.src,self.out)
  with zipfile.ZipFile(self.out)as z:self.assertEqual(z.read('xl/drawings/non-image.xml'),raw)
 def test_in_place_rejected(self):
  before=self.src.read_bytes()
  with self.assertRaisesRegex(Exception,'new copy'):without_images(self.src,self.src)
  self.assertEqual(before,self.src.read_bytes())
