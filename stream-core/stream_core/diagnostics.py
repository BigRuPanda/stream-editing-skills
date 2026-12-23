"""Human readable CLI failures, without changing programmatic results."""
from pathlib import Path
import sys
import traceback

def describe_error(exc: Exception, *, operation: str, path: Path | None = None) -> str:
    location = path or getattr(exc,'filename2',None) or getattr(exc,'filename',None)
    label = f"{operation} {location}" if location else operation
    if getattr(exc,'winerror',None)==32:
        return f'{label} — WinError 32. Файл занят. Закройте использующую его программу и повторите операцию.'
    if isinstance(exc,KeyError):
        return f'{label} — отсутствует поле {exc}. Проверьте структуру входного файла.'
    return f'{label} — {str(exc) or type(exc).__name__}'

def failure(exc, operation):
    if '--verbose' in sys.argv:
        traceback.print_exception(type(exc),exc,exc.__traceback__)
    return describe_error(exc,operation=operation)


_ARGUMENTS = {
    'source':'Original media file', 'plan':'Edit or request JSON file', 'folder':'Directory for this command',
    'run':'Analysis run folder containing run.json', 'out':'New output path', 'output':'New output file',
    'media':'Video file to sample', 'requests':'JSON with items (id, t, span, mode, required)',
    'start':'Start in source seconds', 'end':'Exclusive end in source seconds', 'duration':'Length in seconds',
    'span':'Source seconds START END, exclusive end, repeatable', 'context':'Surrounding seconds per side',
    'time':'Source seconds','source_time':'Source seconds, repeatable', 'hz':'Samples per second',
    'audio_track':'Zero-based index among audio tracks', 'audio_library':'Directory of approved audio files',
    'audio_peak':'Check output peak level', 'asr':'GigaAM transcript JSON', 'transcript':'Local GigaAM JSON',
    'fields':'Field names for --only inputs', 'events':'Optional manual observations JSON. Local audio is automatic',
    'candidates':'Speech candidates JSON', 'scene':'Scene ID for context, or scene file for review',
    'episode':'Episode ID from the edit plan', 'role':'Editorial role','version':'Current scene version in roles.json',
    'owner':'Decision owner for the run', 'stage':'Review checkpoint', 'versions':'How to handle multiple versions',
    'proposal':'Versioned changes JSON','extend':'JSON of extra source intervals','mode':'Analysis mode',
    'layout':'Confirmed source layout JSON', 'game_log':'In-game messages JSON with source_id and offset',
    'gaps':'List of proposed gaps as JSON in/out pairs in seconds','spans':'Source intervals as JSON',
    'fps':'Sequence frame rate, integer or rational', 'format':'Stream workflow', 'runtime_config':'Local runtime JSON',
    'windows':'JSON file with review windows','cut':'Retained START END in source seconds, repeatable',
    'trial':'Build trial cut with sound', 'zoom':'One-based zoom number, repeatable',
    'all':'Select every zoom','side_by_side':'Include comparison MP4','id':'Item ID, repeatable',
    'no_wait':'Return immediately on shared writer contention','reuse_from':'Verified matching prior result in this run',
    'original':'Path to original recording','bundle':'Prepared package folder','package':'Package to verify',
    'ffmpeg':'FFmpeg executable','ffprobe':'FFprobe executable','inbox':'Premiere job directory',
    'job':'Premiere job identifier','project':'Premiere project','portable':'Include portable project media',
    'force_cuts':'Repeat cut evidence even when a verified result exists',
    'force_decode':'Repeat full decode','encoder':'Video encoder','engine':'Export route',
    'recheck_device':'GigaAM device for shifted windows','device':'Speech recognition device',
    'asr_device':'Speech recognition device','only':'Select cuts, speech pauses or captions (default all)',
    'sheet':'Contact sheet destination','frames':'Requested source times in seconds',
    'selection':'Approved selection JSON', 'report':'Review or release report','draft':'Draft selection JSON',
    'channel':'Channel name','clip':'Clip ID', 'reason':'Reason for revision','evidence':'Evidence for the revision',
    'handoff':'Handoff file', 'no_footer':'Explicitly omit footer','footer_file':'Channel footer text file',
    'spec':'Thumbnail specification JSON','grid':'Include reference grid','crop':'Pixel rectangle X Y WIDTH HEIGHT',
}
_EXAMPLES = {
    'context':'--run R --span 120 135 --detail words',
    'view':'plan.json --path /episodes --id one --fields keep',
    'diff':'old.json new.json --path /episodes',
    'events':'--run R --span 120 135 --out local.json',
    'review-audio':'--run R --asr speech.json --gaps gaps.json',
    'frames':'--run R --media source.mp4 --requests frames.json --out frames',
    'sheets':'--run R --media source.mp4 --plan windows.json --out pages',
    'preview-zoom':'source.mp4 plan.json comparison --episode one --zoom 1',
    'assemble-plan':'--base series.json --part one episode.json --out updated.json',
    'review-window':'--run R --draft-ref REF --window 12 16 --out clip',
    'review-draft':'source.mp4 plan.json draft --episode one --run R --asr speech.json',
    'audit-draft':'source.mp4 plan.json --episode one --run R --asr speech.json',
    'audit':'--source source.mp4 --plan clip.json --run R --asr speech.json --only cuts',
    'frame':'source.mp4 5.5 still.png',
}
_PURPOSE = {
    'context':'Select source transcript, speaker roles, decisions and observations.',
    'events':'Measure local audio only in selected intervals.',
    'review-audio':'Review proposed omissions and suspicious sound at their edges.',
    'frames':'Read individual frames from a source or preview.',
    'sheets':'Build contact sheets from a window plan.',
    'init':'Register a source and create a new analysis run.',
    'chat':'Check in-game messages from a supplied log.',
    'speakers':'Prepare the speaker review index.',
    'roles':'Apply the owner’s speaker decisions.',
    'review':'Record one editorial checkpoint.',
    'check-package':'Check published files against their verification receipts.',
}


def configure_help(parser, name=''):
    """Fill shared help only where a format has not supplied its own."""
    import argparse
    subcommands=[]
    for action in parser._actions:
        if isinstance(action,argparse._SubParsersAction):
            subcommands.extend(action.choices.items())
            continue
        if not action.help and action.dest in _ARGUMENTS:
            action.help=_ARGUMENTS[action.dest]
            if action.default is not None and not isinstance(action.default,(bool,list)):
                action.help+=' (default: %(default)s)'
    if not subcommands and '--verbose' not in parser._option_string_actions:
        parser.add_argument('--verbose',action='store_true',help='Include diagnostic details on stderr')
    if not parser.description and name in _PURPOSE:
        parser.description=_PURPOSE[name]
    if name in _EXAMPLES:
        parser.epilog=f'Example: {parser.prog} {_EXAMPLES[name]}'
    for key,child in subcommands:
        configure_help(child,key)
