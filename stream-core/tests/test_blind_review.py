import csv
import json
from test_agent_context import ContextCase, CORE
from stream_core import agent_context, review
import sys


class FirstPass(ContextCase):
    def test_first_pass_no_leaks(self):
        src=self.store('asr.json',dict(run_id='current',source=str(self.src),audio_track=0,
            ranges=[{'in':0,'out':30}],segments=[
                dict(start=1,end=24,text='сообщение OMIT',words=[
                    dict(start=1,end=1.5,text='вижу',speaker='ROLE'),
                    dict(start=8,end=8.5,text='OMIT'),
                    dict(start=20.25,end=20.4,text='вижу'),dict(start=20.4,end=20.5,text='снова')]),
                dict(start=1.5,end=7,text='UNTIMED'),
                dict(start=2,end=2.1,text='CROSSED',words=[dict(start=2,end=2.1,text='CROSSED')])]))
        cuts=self.folder/'cuts.tsv'
        cuts.write_text('draft_in_frame\tdraft_out_frame\tsource_in_frame\tsource_out_frame\tfps\n'
                        '0\t61\t60\t121\t60\n61\t121\t1200\t1260\t60\n')
        path=agent_context.draft_speech(self.folder,[src],cuts,self.folder/'speech.tsv')
        scene=dict(id='a',version=2,roles='ROLE',decisions=['HINT'])
        payload=review.draft_payload(scene,self.root/'draft.mp4',cuts,speech=path)
        self.assertEqual(set(payload),{'id','version','draft','cuts','speech'})
        self.assertEqual(set(review.draft_payload(scene,'a','b')),{'id','version','draft','cuts'})
        text=path.read_text(encoding='utf-8')
        for label in ('ROLE','OMIT','HINT','UNTIMED','CROSSED'):
            self.assertNotIn(label,text+json.dumps(payload))
        rows=list(csv.DictReader(text.splitlines(),delimiter='\t'))
        self.assertTrue(any(x['status']=='check' for x in rows))
        row=next(x for x in rows if x['text']=='вижу снова')
        self.assertAlmostEqual(float(row['draft_in']),61/60+.25,places=5)
        self.assertEqual(float(row['source_in']),20.25)

    def test_speech_indexed_once_across_short_gap(self):
        from unittest.mock import patch
        src=self.store('asr.json',dict(run_id='current',source=str(self.src),audio_track=0,
            ranges=[{'in':0,'out':3}],segments=[dict(start=0,end=3,words=[
                dict(start=.8,end=1,text='left'),dict(start=1,end=1.1,text='OMIT'),
                dict(start=1.1,end=1.2,text='right')])]))
        cuts=self.folder/'cuts.tsv'
        cuts.write_text('draft_in_frame\tdraft_out_frame\tsource_in_frame\tsource_out_frame\tfps\n'
                        '0\t60\t0\t60\t60\n60\t120\t66\t126\t60\n')
        with patch.object(agent_context,'index_words',wraps=agent_context.index_words) as index:
            out=agent_context.draft_speech(self.folder,[src],cuts,self.folder/'speech.tsv')
        rows=list(csv.DictReader(out.read_text(encoding='utf-8').splitlines(),delimiter='\t'))
        self.assertEqual([r['text'] for r in rows],['left','right'])
        self.assertEqual(index.call_count,1)

    def test_stale_external_window(self):
        from stream_core import write_json
        src=self.root/'different-run.json'
        write_json(src,dict(source=str(self.src),audio_track=0,segments=[],ranges=[{'in':0,'out':20}]))
        cuts=self.folder/'cuts.tsv'
        cuts.write_text('draft_in_frame\tdraft_out_frame\tsource_in_frame\tsource_out_frame\tfps\n0\t60\t0\t60\t60\n')
        out=self.folder/'speech.tsv'
        with self.assertRaises(ValueError):
            agent_context.draft_speech(self.folder,[src],cuts,out)
        self.store('agent-inputs.json',dict(run_id='current',paths={'asr':[str(src)]}))
        self.assertEqual(agent_context.draft_speech(self.folder,[src],cuts,out),out)

    def test_staged_handoff(self):
        # Isolate the two skill adapters with same-named imports.
        import subprocess
        cfg=self.store('test.json',dict(run=str(self.folder),source=str(self.src)))
        subprocess.run([sys.executable,'-B','-c',PROBE,CORE.parent/'stream-highlights-v2'/'scripts',cfg],check=True)


PROBE="""
import sys,json,io,contextlib
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import stream_edit as edit
from stream_core import write_json
data=json.loads(Path(sys.argv[2]).read_text())
run,source=Path(data['run']),Path(data['source'])
asr=run/'input.json'
write_json(asr,dict(run_id='current',source=str(source),audio_track=0,segments=[],ranges=[{'in':0,'out':20}]))
from stream_core.media_identity import file_identity
from stream_core.roles import load_card
from stream_core.run import open_run
from stream_core.material_select import describe
from test_local_audio import muted
write_json(run/'speaker-summary.json',dict(run_id='current',asr=str(asr),asr_id=file_identity(asr)))
card=load_card(run,open_run(run))
card['scenes']['one']=dict(id='one',version=1,spans=[{'in':1,'out':3}])
write_json(run/'roles.json',card)
write_json(run/'draft.json',dict(episodes=[dict(id='one',keep=[{'in':1,'out':3,'kind':'talk'}])]))
args=SimpleNamespace(run=run,folder=run/'stage',audio_track=0,asr=[asr],episode='one',
                     source=source,plan=run/'draft.json',recheck_device='cpu',events=None)
tools=SimpleNamespace(source_info=lambda *_:dict(width=1920,height=1080,frames=3600,fps='60',video_index=1))
def render(tools,stage,*a,**kw):
    (stage/'draft.mp4').write_bytes(b'draft')
out=io.StringIO()
with patch.object(edit,'render',render),patch('stream_core.measure.run_tool',side_effect=muted),contextlib.redirect_stdout(out):
    edit.review_draft(args,tools)
payload=json.loads(out.getvalue().splitlines()[0])
assert Path(payload['speech']).is_file()
blind,=describe(run,['one'],view='blind',ref=payload['draft_ref'])
assert blind['draft']==payload['draft'] and 'source_' not in Path(blind['cuts']).read_text()
"""
