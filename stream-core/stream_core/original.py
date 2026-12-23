"""One playback duration and sequence grid for original media in all formats."""
from fractions import Fraction

from .media import stream_duration
from .time_map import TICKS

RATES = tuple(map(Fraction, ('24', '24000/1001', '25', '30', '30000/1001', '50', '60', '60000/1001', '120')))


def number(value, default=Fraction(0)):
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError, TypeError):
        return default


def tracks(data, audio_index):
    video = next((v for v in data['streams'] if v['codec_type'] == 'video'
                  and not v.get('disposition', {}).get('attached_pic')), None)
    audio = [v for v in data['streams'] if v['codec_type'] == 'audio']
    if not video or not 0 <= audio_index < len(audio):
        raise ValueError("Choose a video with an existing audio track")
    return video, audio[audio_index]


def start(stream, origin):
    base = number(stream.get('time_base'))
    pts = number(stream.get('start_pts'), None)
    if base > 0 and pts is not None:
        return pts * base
    return number(stream.get('start_time'), origin)


def duration_of(stream):
    try:
        return stream_duration(stream) or Fraction(0)
    except (KeyError, ValueError, TypeError, ZeroDivisionError):
        return number(stream.get('duration'))


def rate_for(value):
    """Select a representable timeline rate independently of the recorded PTS."""
    if value <= 0:
        return Fraction(60)
    if 1 <= value <= 120 and (value.denominator in (1, 1001)) and TICKS % value == 0:
        return value
    return min(RATES, key=lambda x: abs(x - value))


def describe(data, audio_index=0, fps=None):
    """Use elapsed video time including its initial offset, never packet count as a cut limit."""
    video, audio = tracks(data, audio_index)
    fmt = data.get('format', {})
    origin = number(fmt.get('start_time'))
    offset = start(video, origin) - origin
    aoffset = start(audio, origin) - origin
    nominal = number(video.get('r_frame_rate'))
    average = number(video.get('avg_frame_rate'))
    if nominal <= 0 or nominal > 120:
        nominal = average if average > 0 else nominal
    native = rate_for(nominal)
    rate = rate_for(number(fps, native)) if fps is not None else native
    length = duration_of(video)
    duration = length + offset if length > 0 else number(fmt.get('duration'))
    if duration <= 0:
        duration = number(fmt.get('duration')) or number(video.get('nb_frames')) / native
    if duration <= 0:
        raise ValueError("Cannot determine a usable video duration")
    frames = max(1, round(duration * rate))
    raw_w, raw_h = int(video['width']), int(video['height'])
    if min(raw_w, raw_h) <= 0:
        raise ValueError("Invalid source dimensions")
    sar = number(str(video.get('sample_aspect_ratio', '1')).replace(':', '/'), Fraction(1))
    if sar <= 0:
        sar = Fraction(1)
    angle = next((x['rotation'] for x in video.get('side_data_list', []) if 'rotation' in x),
                 video.get('tags', {}).get('rotate', 0))
    rotation = int(number(angle)) % 360
    w, h = max(2, 2 * round(raw_w * sar / 2)), raw_h + (raw_h % 2)
    if rotation in (90, 270):
        w, h = h, w
    channels = int(number(audio.get('channels')))
    sample_rate = int(number(audio.get('sample_rate')))
    audio_length = duration_of(audio)
    separate = (audio_index != 0 or channels not in (1, 2) or sample_rate != 48000
                or audio.get('codec_name') != 'aac')
    return dict(width=w, height=h, raw_width=raw_w, raw_height=raw_h,
                rotation=rotation, sar=str(sar), duration=float(duration), duration_exact=str(duration),
                frames=frames, fps=str(rate), native_fps=str(native), video_index=video['index'],
                audio_duration=float(audio_length), audio_offset=float(aoffset),
                audio_duration_exact=str(audio_length), audio_offset_exact=str(aoffset),
                audio_channels=channels, audio_sample_rate=sample_rate, needs_audio_extract=separate)


def audio_route(info: dict, spans: list[tuple[int,int]], *, sample_rate: int = 48000) -> dict:
    """Source intervals are on the playback clock, including any MP4 edit-list delay."""
    offset = number(info.get('audio_offset_exact',info.get('audio_offset')))
    length = number(info.get('audio_duration_exact',info.get('audio_duration')))
    first = round(offset*sample_rate)
    end = round((length+offset)*sample_rate) if length>0 else None
    if any(not (0<=a<b) for a,b in spans):
        raise ValueError('Invalid source audio interval')
    if info.get('needs_audio_extract'):
        reason='track_or_profile'
    elif end is None:
        reason='unknown_bounds'
    elif any(a<first or b>end for a,b in spans):
        reason='outside_track'
    else:
        reason='covered'
    return dict(mode='embedded' if reason=='covered' else 'wav',offset_samples=first,
                available_end=end,reason=reason)


def fit_audio(info,spans):
    """Leave a known empty edge of the recording silent. Never shorten transition handles."""
    route=audio_route(info,[])
    if route['mode']!='embedded':
        return spans
    return trim_empty_edges(spans,route,round(info['frames']*48000/Fraction(info['fps'])))


def trim_empty_edges(spans,route,limit):
    result=[]
    for row in spans:
        left,right=row['in'],row['out']
        if left==0 and not row.get('fade_in'):
            left=max(0,route['offset_samples'])
        if right>=limit-1 and not row.get('fade_out'):
            right=min(right,route['available_end'])
        if left>=right or right-left<row.get('fade_in',0)+row.get('fade_out',0):
            return spans
        clipped={**row,'in':left,'out':right,'at':row['at']+left-row['in']}
        if row.get('gain_keys') and (left!=row['in'] or right!=row['out']):
            from .gain import gain_at
            a,b=left-row['in'],right-row['in']
            points={a,b}|{t for t,v in row['gain_keys'] if a<t<b}
            clipped['gain_keys']=[[t-a,gain_at(row,t)] for t in sorted(points)]
        result.append(clipped)
    return result


def episode_spans(episode,fps):
    from .audio import source_audio_spans
    if 'source_audio' in episode:
        return episode['source_audio']
    return source_audio_spans(episode['clips'],fps)


def premiere_episode(timeline,episode):
    """Clip the timeline sound only at a physical media boundary, never the source file."""
    route=timeline['audio'].get('route')
    if not route or route['mode']!='embedded':
        return episode
    fps=Fraction(timeline['fps'])
    limit=round(timeline['source_frames']*48000/fps)
    spans=episode_spans(episode,fps)
    fitted=trim_empty_edges(spans,route,limit)
    check_coverage(route,[*fitted,*episode.get('source_audio_alt',[])])
    return dict(episode,source_audio=fitted) if fitted!=spans else episode


def check_coverage(route,spans):
    if route['mode']=='embedded' and any(
            x['in']<max(0,route['offset_samples']) or x['out']>route['available_end'] for x in spans):
        raise ValueError('Edit exceeds available embedded audio')
