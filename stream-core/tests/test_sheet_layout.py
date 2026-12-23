"""Small, in-memory checks for review page geometry."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stream_core.sheet_layout import capacity, defaults, layout, page_counts


class LayoutTests(unittest.TestCase):
    def test_balanced_whole_groups(self):
        self.assertEqual(page_counts(31, 15), [11, 10, 10])
        self.assertEqual(page_counts(33, 32), [17, 16])
        self.assertEqual(page_counts(34, 32), [17, 17])
        self.assertEqual(page_counts(0, 5), [])
        self.assertEqual(capacity({}, 1), 16)
        self.assertEqual(capacity({"columns": 3, "rows": 5}, 1), 15)
        self.assertEqual(capacity({"preset":"compare"}, 2), 3)

    def test_sizes(self):
        self.assertEqual(defaults({}), (480,270))
        for mode,size in dict(overview=(320,180), reaction=(320,240), detail=(960,540),
                              cuts=(480,270), compare=(640,360)).items():
            self.assertEqual(defaults({"preset":mode}), size)
        self.assertEqual(layout([[(1920,1080)]], {}).size, (1920,1106))
        self.assertEqual(layout([[(420,322)]], {}).size, (420,348))
        self.assertEqual(layout([[(1920,1080)]*2], {}).size, (1920,566))
        self.assertEqual(layout([[(1920,1080)]], {"cell":[320,180],"adaptive":False}).size, (320,206))
        self.assertEqual(layout([[(420,322)]], {"cell":[840,644],"upscale":True}).size, (840,670))

    def test_aspect_and_packing(self):
        for size in [(1080,1920),(2560,1080),(420,322)]:
            x,y = size
            page = layout([[size]]*4, {})
            for left,top,w,h in page.boxes:
                self.assertLessEqual(w,x)
                self.assertLessEqual(h,y)
                self.assertLessEqual(abs(w*y-h*x), max(x,y))
                self.assertLessEqual(left+w,page.size[0])
                self.assertLessEqual(top+h+26,page.size[1])
            self.assertEqual(len(set(page.boxes)),4)
        self.assertEqual(layout([[(1920,1080)]]*6, {}).size,(1920,772))

    def test_invalid_bounds(self):
        for plan in (dict(rows=0),dict(columns=-1),dict(cell=[0,5]),dict(columns=90000),
                     dict(cell=[9000,9000]),dict(adaptive=1),dict(preset="wrong")):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                capacity(plan,1)
        with self.assertRaises(ValueError):
            layout([[(10000,10000)]], {})
        with self.assertRaises(ValueError):
            page_counts(3,0)

    def test_views_balance_and_keep_pairs(self):
        from tempfile import TemporaryDirectory
        from itertools import groupby
        from PIL import Image
        from stream_core.frames import FrameResult
        from stream_core.sheet_views import save_pages
        image = Image.new("RGB",(640,360),"red")
        with TemporaryDirectory() as temp:
            path = Path(temp)
            frames = [FrameResult(str(i),i,i,image,actual_q=str(i)) for i in range(31)]
            rows = save_pages(path, frames, dict(columns=3, rows=5,cell=[320,180]))
            self.assertEqual([len(list(r)) for _,r in groupby(rows,lambda r:r["page"])],[11,10,10])
            self.assertEqual([r["actual"] for r in rows], list(range(31)))
            self.assertEqual([r["actual_q"] for r in rows], list(map(str,range(31))))
            self.assertNotIn("source_time", rows[0])
            rows = save_pages(path,[frames[0],FrameResult("0",0,None,None,"unmatched")],
                              dict(compare={"clock":"edit"}))
            self.assertEqual([r["page"] for r in rows],[1,1])
            self.assertEqual(rows[1]["status"],"unmatched")
            with Image.open(path/"page-0001.jpg") as pic:
                self.assertEqual(pic.size,(1280,386))
                self.assertGreater(pic.getpixel((330,180))[0],220)
                self.assertLess(pic.getpixel((930,180))[0],55)
            save_pages(path,[frames[0]],{})
            with Image.open(path/"page-0001.jpg") as pic:
                self.assertEqual(pic.size,(640,386))

    def test_source_single_at_native_resolution(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from PIL import Image
        from stream_core.frames import FrameRequest,FrameResult
        from stream_core.sheets import make_sheet
        with TemporaryDirectory() as temp:
            target=Path(temp)/"result.jpg"
            hit=FrameResult("a",0,0,Image.new("RGB",(854,480),"green"))
            with patch('stream_core.sheets.read_many',return_value=[hit]):
                make_sheet(None,None,0,[FrameRequest('a',0,(0,1),'exact')],target)
            with Image.open(target) as pic:
                self.assertEqual(pic.size,(854,506))

    def test_cover_overview(self):
        from tempfile import TemporaryDirectory
        from PIL import Image
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'stream-highlights-with-thumbnails-v2/scripts'))
        from thumbnails import cover_overview
        with TemporaryDirectory() as temp:
            path=Path(temp)
            frames=[path/'red.jpg',path/'blue.jpg']
            for f in frames:
                Image.new('RGB',(1280,720),f.stem).save(f)
            mobile=path/'mobile.jpg'
            Image.new('RGB',(320,180),'green').save(mobile)
            original=mobile.read_bytes()
            out=path/'overview.jpg'
            cover_overview(frames[:1],out)
            with Image.open(out) as im:
                self.assertEqual(im.size,(1280,720))
            cover_overview(frames,out)
            with Image.open(out) as im:
                self.assertEqual(im.size,(1920,540))
                self.assertGreater(im.getpixel((480,270))[0],220)
                self.assertGreater(im.getpixel((1440,270))[2],220)
            self.assertEqual(mobile.read_bytes(),original)

    def test_cover_batch_reads_media_once(self):
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        import hashlib
        from stream_core.package import digest
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'stream-highlights-with-thumbnails-v2/scripts'))
        import thumbnails
        with TemporaryDirectory() as temp:
            path=Path(temp)/'source.mp4'
            path.write_bytes(b'video')
            def inspect(*args,**kwargs):
                digest(path)
                digest(path)
                raise StopIteration
            with patch.object(thumbnails,'delivery',side_effect=inspect), patch('stream_core.package.hashlib.file_digest',wraps=hashlib.file_digest) as hashed:
                with self.assertRaises(StopIteration):
                    thumbnails.finish(SimpleNamespace(run=path.parent,source=path,bundle=[path.parent]))
                self.assertEqual(hashed.call_count,1)
