"""Local audio measurements and editorial observations on the source clock."""
import math
from pathlib import Path
from fractions import Fraction
from . import read_json, write_json, measure
from .chat import viewer_bursts
from .media_identity import file_identity
from .run import open_run,check_input
from .time_bounds import preview_span


# Only recognized observations or explicit editorial confirmations are actionable.
OBSERVATIONS = frozenset({
    'speech', 'audio_spike', 'chat_burst', 'source_change', 'context_change',
    'voice_change', 'quote', 'reply', 'reaction', 'pause', 'music', 'laughter',
    'exclamation', 'waiting', 'idle', 'truncated', 'uncertain_voice',
    'unrecognized_speech', 'profanity',
})


def confirmed(row):
    evidence=row.get('evidence')
    return row.get('confirmed') is True or (isinstance(evidence,dict) and evidence.get('confirmed') is True)


def observations(rows):
    for row in rows:
        kind=row['kind']
        if not isinstance(kind,str) or not kind.strip():
            raise ValueError('Expected an observation kind')
        if kind in OBSERVATIONS or confirmed(row):
            if 'kinds' in row:
                extra=[k for k in row['kinds'] if k in OBSERVATIONS]
                row={k:v for k,v in row.items() if k!='kinds'}
                if extra:
                    row['kinds']=extra
            yield row


def _union(spans):
    result=[]
    for a,b in sorted(spans):
        if result and a<=result[-1][1]:
            result[-1]=(result[-1][0], max(result[-1][1],b))
        else:
            result.append((a,b))
    return result


def edge_windows(points: list[float], duration: float) -> list[tuple]:
    pad=.5+16*measure.AUDIO_STEP
    return _union(preview_span(t-pad,t+pad,duration) for t in points)


def _identity(m):
    return dict(run_id=m['run_id'],source=m['analysis_source'],source_id=m['source_id'],
                audio_track=m['analysis_track'],config_hash=m['config_hash'])


def _settings(m):
    return dict(algorithm='local-levels-1', channels=min(2,m.get('audio_channels',2)),
                grid=[measure.AUDIO_RATE, measure.AUDIO_STEP, measure.BLOCK_SECONDS],
                filters='aresample async=1 first_pts=0 signed16le')


def _additional(path, m):
    if path is None:
        return [],None
    path=Path(path).resolve(strict=True)
    identity=file_identity(path)
    doc=read_json(path)
    if doc.get('run_id',m['run_id'])!=m['run_id'] or doc.get('source_id',m['source_id'])!=m['source_id']:
        raise ValueError(f'Events belong to another run or recording: {path}')
    check_input(m,doc['source'],doc['audio_track'])
    rows=doc.get('timeline',doc.get('events'))
    if not isinstance(rows,list):
        raise ValueError(f'Expected an event list in {path}')
    kept=[]
    for row in observations(rows):
        a=row['start']
        b=row.get('end',a)
        if not (math.isfinite(a) and math.isfinite(b) and 0<=a<=b<=m['duration']):
            raise ValueError(f'Invalid observation {a}..{b} in {path}')
        # A previous automatic reading must be reproduced from the verified cache.
        if row['kind']!='audio_spike':
            kept.append(row)
    if identity!=file_identity(path):
        raise ValueError(f'Changed events: {path}')
    return kept, dict(path=str(path),identity=identity)


def _collect(run,m,spans,extra,viewer_log):
    rows,manual=_additional(extra,m)
    cfg=read_json(Path(m["config"]))
    settings=_settings(m)
    track=m['analysis_track']
    # A verified audio stream may end before the last video frame.
    duration=m.get('audio_duration')
    if duration not in (None,'N/A',''):
        origin=float(m.get('audio_offset',0))
        end=origin+float(Fraction(str(duration)))
        spans=[(max(a,origin),min(b,end)) for a,b in spans if max(a,origin)<min(b,end)]
        if not spans:
            raise ValueError(f'No source audio in the selected intervals on track {track}')
    for a,b in spans:
        def collect():
            levels=measure.audio_measurements(cfg['ffmpeg'],Path(m['analysis_source']),
                                              measure.Window(a,b),track,settings['channels'])
            if not levels:
                raise ValueError(f'No audio at {a:g}..{b:g} s on track {track}. Check the source mix.')
            return levels, True
        levels=measure.cached_measurement(run,m,(a,b),settings,collect)
        rows.extend(measure.audio_events(levels))
    rows.extend(viewer_bursts(viewer_log,spans))
    if file_identity(Path(m['analysis_source']))!=m['source_id']:
        raise ValueError('Recording changed during audio measurement')
    return dict(**_identity(m),ranges=[{'in':a,'out':b} for a,b in spans],manual=manual,
                measurement=settings,timeline=sorted(rows,key=lambda x:(x['start'],x['kind'])))


def local_events(run: Path, spans: list[tuple], *, extra: Path | None=None, viewer_log: Path | None=None) -> dict:
    m=open_run(run)
    duration=m['duration']
    requested=[tuple(pair) for pair in spans]
    applied=_union(preview_span(a,b,duration) for a,b in requested)
    if not applied or applied==[(0,duration)]:
        raise ValueError('Choose local --span A B intervals. A whole-recording scan is unavailable.')
    doc=_collect(run,m,applied,extra,viewer_log)
    if applied!=requested:
        doc['requested_spans']=requested
    return doc


def prepare_events(run: Path, points, extra=None, *, viewer_log=None) -> Path:
    m=open_run(run)
    spans=edge_windows(points,m['duration'])
    if not spans:
        raise ValueError('Supply edit boundaries')
    doc=_collect(run,m,spans,extra,viewer_log)
    digest=measure._measurement_digest(doc)
    path=run/'measurements'/'edges'/(digest+'.json')
    if not path.exists() or measure._measurement_digest(read_json(path))!=digest:
        write_json(path,doc)
    return path.resolve()


def validated_events(m, path):
    doc=read_json(path)
    if (measure._measurement_digest(doc)!=path.stem or
            any(doc.get(k)!=v for k,v in _identity(m).items()) or doc.get('measurement')!=_settings(m)):
        raise ValueError(f'Changed local checks: {path}')
    manual=doc.get('manual')
    if manual and file_identity(Path(manual['path']))!=manual['identity']:
        raise ValueError('Manual observations have changed. Repeat this cut check.')
    return doc['timeline']
