"""Opt-in single decode of a chosen interval. No gain control."""
import math
from pathlib import Path
import re
import subprocess
from . import read_json


def measure_levels(tools,media,track,spans,*,finished=False):
    if track<0 or bool(spans)==finished:
        raise ValueError('Choose --span or --finished and a valid track')
    ffmpeg=tools.get('ffmpeg','ffmpeg') if isinstance(tools,dict) else tools.ffmpeg
    rows=[]
    for a,b in (spans or [(0,None)]):
        if not math.isfinite(a) or a<0 or b is not None and not a<b<math.inf:
            raise ValueError('Invalid interval')
        args=[ffmpeg,'-nostdin','-hide_banner','-nostats','-ss',str(a)]
        if b is not None:
            args.extend(['-t',str(b-a)])
        args.extend(['-i',media])
        graph=(f'[0:a:{track}]asetpts=PTS-STARTPTS,asplit=2[stats][meter];'
               '[stats]astats=reset=0:measure_perchannel=none:measure_overall=Peak_level+RMS_level+Number_of_samples[s];'
               '[meter]ebur128=peak=true[m]')
        log=subprocess.run([*args,'-filter_complex',graph,'-map','[s]','-map','[m]','-f','null','-'],
                           capture_output=True,text=True,encoding='utf8',errors='replace',check=True).stderr
        def number(label,part=log):
            hits=re.findall(r'\b'+label+r':\s*([-+\d.]+|[-+]?inf|nan)\b',part)
            if hits:
                v=float(hits[-1])
                return v if math.isfinite(v) else None
        summary=log.split('Summary:')[-1]
        peak=number('Peak',summary)
        stamps=[]
        for line in log.splitlines():
            if 'FTPK:' in line and peak is not None:
                vals=re.findall(r'-?\d+(?:\.\d+)?',line.split('FTPK:')[1].split('dBFS')[0])
                t=number('t',line)
                if vals and t is not None and max(map(float,vals))==peak:
                    stamps.append(round(a+t,6))
        rates=re.findall(r'(\d+) Hz',log.split('Output #')[-1])
        samples=number('Number of samples')
        if samples is not None and rates:
            b=a+samples/int(rates[0])
        row=dict(start=a,end=b,sample_dbfs=number('Peak level dB'),rms_dbfs=number('RMS level dB'),
                 true_dbtp=peak,integrated_lufs=number('I',summary),lra_lu=number('LRA',summary),
                 peak_times=stamps,peak_resolution_s=.1)
        if row['sample_dbfs'] is None:
            row.update(lra_lu=None,integrated_lufs=None,reason='silent or unavailable')
        elif row['integrated_lufs'] is None or row['integrated_lufs']<=-70:
            row.update(integrated_lufs=None,lra_lu=None,reason='below gate or too short')
        rows.append(row)
    return rows


def configure(commands):
    p=commands.add_parser('levels')
    p.add_argument('--media',required=True,type=Path)
    p.add_argument('--runtime-config',type=Path)
    p.add_argument('--audio-track',type=int,default=0)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--span',type=float,nargs=2,action='append')
    g.add_argument('--finished',action='store_true')
