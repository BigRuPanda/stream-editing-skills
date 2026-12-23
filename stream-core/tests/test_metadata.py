"""Small publication fixtures. No decoding, external services or real journals."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
from stream_core import metadata as md


def clip():
    return dict(id="sample", title="РАЗ", title_variants=["ДВА", "ДВА"],
                description="РАЗ\n\nАнонс", hashtags=["#игра", "#игра", "#жанр", "#юмор", "#стрим"],
                tags=["ролик", "Тег", "тег"])


class Format(unittest.TestCase):
    def test_short(self):
        card = md.short_card(clip(), "Подпись", {"tags":["Канал"],"youtube_title_hashtag_count":3})
        self.assertEqual(card["tags"], ["Канал","ролик","Тег"])
        self.assertEqual(card["titles"][1], "ДВА #игра #игра #жанр")
        self.assertEqual(card["description"], "Анонс\n\nПодпись\n\n#юмор #стрим")
        self.assertIn("Описание\nРАЗ #игра #игра #жанр\n\nАнонс", md.to_text(card, "shorts"))
        self.assertEqual(md.full_description(card,card["titles"][1]).count("ДВА"),1)

    def test_default_and_limits(self):
        recipe=clip()
        recipe.update(description="Сцена",hashtags=["#a","#b","#c","#d","#e","#f"])
        card=md.short_card(recipe,"",{})
        self.assertFalse(card["prepend_title"])
        self.assertEqual(card["description"],"Сцена\n\n#a #b #c #d #e #f")
        self.assertEqual(md.title("a"*100),"a"*100)
        self.assertEqual(md.description("я"*5000),"я"*5000)
        for fun,txt in [(md.title,"a"*101),(md.title,"a\nb"),(md.description,"x"*5001)]:
            with self.assertRaises(ValueError):
                fun(txt)
        with redirect_stderr(StringIO()) as err:
            self.assertEqual(md.tags(["a b","c"],["x"*495]),["x"*495,"c"])
        self.assertIn("a b",err.getvalue())
        with self.assertRaises(ValueError):
            md.tags(["t"],["x"*501])

    def test_exact_tags_override_profile(self):
        fixed=["Первая Фраза","Мой тег"]
        raw=dict(clip(),tags=fixed,tags_exact=True)
        self.assertEqual(md.short_card(raw,"",{"tags":["Канал"]})["tags"],fixed)
        ep=dict(id="a",titles=["A","A","B"],description="Текст",tags=fixed,tags_exact=True)
        ready=md.prepare_plan(dict(episodes=[ep]),{"tags":["Канал"]})
        self.assertEqual(ready["episodes"][0]["tags"],fixed)
        with self.assertRaises(ValueError):
            md.short_card(dict(raw,tags=["x"*501]),"",{})

    def test_changed_title_does_not_duplicate_old_prefix(self):
        original={"episodes":[dict(id="a",titles=["OLD","B","C"],tags=["t"],music_credits=["Credit"])]}
        profile={"highlights":{"prepend_title":True}}
        first=md.prepare_plan(original,profile)
        first["episodes"][0]["titles"][0]="NEW"
        updated=md.prepare_plan(first,profile)["episodes"][0]
        self.assertEqual(md.full_description(md.long_card(updated,"",""),"B"),"B\n\nМузыка\nCredit")

    def test_long_plan(self):
        plan={"episodes":[dict(id="talk", titles=["A","A","B"], type="story", tags=["а"],
                               source_videos=["https://example.org/a"]*2, music_credits=["Трек"]*2)]}
        profile={"tags":["Канал"],"footer":"Подпись","highlights":{"prepend_title":True}}
        result=md.prepare_plan(plan, profile)
        self.assertNotIn("description",plan["episodes"][0])
        e=result["episodes"][0]
        self.assertEqual(e["tags"],["Канал","а"])
        self.assertEqual(md.prepare_plan(result, profile), result)
        card=md.long_card(e, result["description_footer"], "0:00 Глава")
        self.assertEqual(md.full_description(card, "B"),
            "B\n\nОригинал видео — https://example.org/a\n\nМузыка\nТрек\n\nПодпись\n\n0:00 Глава")
        self.assertEqual(md.prepare_plan(dict(plan,description_footer=""),profile)["description_footer"],"")

    def test_plan_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/"plan.json"
            target.write_text("old",encoding="utf-8")
            with self.assertRaises(FileExistsError):
                md.save_plan(target,{"id":"a"})
            self.assertEqual(target.read_text(encoding="utf-8"),"old")


class Packages(unittest.TestCase):
    def test_long_adapter(self):
        sys.path.insert(0,str(CORE.parent/"stream-highlights-v2/scripts"))
        self.addCleanup(sys.path.pop,0)
        import stream_edit as se
        raw=dict(id="demo",title="DEMO",tags=["tag"],titles=["A","A","B"],
                 description="A",prepend_title=True,chapters=[dict(source=0,title="Intro")])
        cuts=[{"in":0,"out":600,"at":0,"kind":"game"}]
        ep=se.normalize_episode(raw,cuts,600,60,dict(frames=600),None,{})
        direct=se.normalize_episode(dict(raw,source_videos=["https://example.org/v"],
                                  music_credits=["Track"],tags_exact=True,tags=["My Tag"]),
                                  cuts,600,60,dict(frames=600),None,{})
        self.assertIn("https://example.org/v",direct["description"])
        self.assertIn("Track",direct["description"])
        self.assertEqual(direct["tags"],["My Tag"])
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            timeline=dict(fps="60",episodes=[ep],watch=[],source={"path":"source.mp4"},description_footer="FOOT")
            se.write_public_text(folder,timeline)
            card=ep["publication"]
            self.assertEqual(md.full_description(card,"B"),"B\n\nFOOT\n\n00:00 Intro")
            self.assertEqual((folder/"demo.youtube.txt").read_text(encoding="utf-8"),md.to_text(card,"highlights"))

    def test_short_adapter(self):
        import subprocess
        code = """
import editorial,publication
from stream_core import metadata as md
from pathlib import Path
import tempfile,json
recipe=dict(id='test',title='A',title_variants=['A','B'],description='A'+chr(10)*2+'Body',
            tags=['t'],hashtags=['#a','#b','#c','#d','#e'])
settings={'youtube_title_hashtag_count':3,'tags':['brand']}
with tempfile.TemporaryDirectory() as d:
    path=Path(d)/'test'/'v001'
    path.mkdir(parents=True)
    files=editorial.handoff_files(path,'test')
    data=dict(id='test',description_footer='Sign',publication_settings=settings,package_schema=2)
    text=publication.prepare_publication(recipe,data)
    for k,file in files.items():
        file.write_text({'edit':json.dumps(recipe),'timeline':json.dumps(data),'metadata':text}.get(k,'x'),encoding='utf-8',newline='')
    hand=Path(d)/'handoff.json'
    row={'number':1,'package':str(path.resolve()),'id':'test','stamps':editorial.handoff_stamps(files)}
    hand.write_text(json.dumps(dict(version=1,rows=[row])))
    publication.check_publication(path,data)
    picked,=editorial.pick_handoff(hand,'all',cards=True)
    assert picked['files']['video']==files['mp4'].resolve().as_posix(), (picked,files)
    assert picked['titles'][1]=='A #a #b #c' and picked['tags']==['brand','t']
    assert md.to_text(picked,'shorts')==text
    prior=dict(id='test',description_footer='Sign')
    try: publication.check_publication(path,prior)
    except ValueError: pass
    else: raise AssertionError('accepted obsolete proposal')
    files['metadata'].write_text('stale')
    try: publication.check_publication(path,data)
    except ValueError: pass
    else: raise AssertionError('stale text')
"""
        result=subprocess.run([sys.executable,"-B","-c",code],cwd=CORE.parent/"stream-shorts-v2/scripts",
                              capture_output=True,text=True,encoding="utf-8")
        self.assertEqual(result.returncode,0,result.stderr)

    def test_package_needs_current_proposal(self):
        with self.assertRaises(ValueError):
            md.for_package({"description_footer":"SIGN"})
        data={"package_schema":2,"publication":{"titles":["A"]}}
        self.assertEqual(md.for_package(data),data["publication"])


class Journal(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0,str(CORE.parent/"youtube-publish/scripts"))
        self.addCleanup(sys.path.pop,0)
        import youtube_publish
        self.api=youtube_publish
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"mock.mp4").write_bytes(b"fixture")
        self.raw=dict(id="a",number=1,files={"video":"mock.mp4"},
                      titles=["A","A","B"],description="Текст",prepend_title=True)

    def test_exact_and_template(self):
        item=self.api.load_item(self.raw,self.root)
        self.assertEqual(self.api.approval(item,"B")["description"],"B\n\nТекст")
        done=self.api.load_item(dict(self.raw,titles=["Как есть"],description="Дословно",approved=True),self.root)
        self.assertEqual(done["decision"]["description"],"Дословно")
        self.assertEqual(self.api.approval(item,"A",copy="Правка")["description"],"Правка")

    def test_technical_limit_still_applies(self):
        with self.assertRaises(ValueError):
            self.api.load_item(dict(self.raw,tags=["z"*501]),self.root)
        with self.assertRaises(ValueError):
            self.api.load_item(dict(self.raw,titles=["a","b"]),self.root)

    def test_existing_format_and_profile(self):
        from types import SimpleNamespace
        write=lambda f,obj: f.write_text(json.dumps(obj),encoding="utf-8")
        args=SimpleNamespace(input=self.root/"input.json",journal=self.root/"test.json",profile=self.root/"profile.json")
        key="UC"+"a"*22
        write(args.profile,{"channel_id":key})
        write(args.input,dict(action="hold",items=[self.raw]))
        self.api.initialize(args)
        first=args.journal.read_bytes()
        self.assertEqual(json.loads(first)["channel_id"],key)
        self.assertEqual(self.api.read_journal(args.journal)["version"],1)
        self.api.initialize(args)
        self.assertEqual(first,args.journal.read_bytes())
