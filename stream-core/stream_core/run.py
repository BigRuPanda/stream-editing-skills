"""One source and one decision owner per analysis directory."""
from fractions import Fraction
import hashlib
from pathlib import Path
from uuid import uuid4

from . import read_json, write_json
from .media_identity import file_identity
from .source import probe, prepare_source


def initialize(run: Path, source: Path, config: Path, format: str, mode: str, track: int,
               fps: Fraction | None = None, owner="lead") -> dict:
    if format not in ("shorts","highlights") or mode not in ("search","edit") or not owner:
        raise ValueError("Invalid format, mode or owner")
    run = run.resolve()
    run.mkdir(parents=True,exist_ok=False)
    m = probe(config, source, track)
    m.update(version=1, run_id=uuid4().hex, format=format, mode=mode, owner=owner,
             config_hash=hashlib.sha256(config.read_bytes()).hexdigest(),
             editing_source=None, analysis_track=track, analysis_source=m["source"],
             analysis_video_index=m["video_index"], analysis_audio_index=m["audio_index"], fps=m["rate"])
    if mode == "edit":
        rate = Fraction(60) if format == "shorts" else fps or Fraction(m["rate"])
        m.update(prepare_source(m,run,rate))
    write_json(run/"timebase.json", {**m, "units":"original_seconds", "audio_rate":48000, "offset_to_original":0})
    write_json(run/"run.json",m)
    return m


def open_run(run: Path) -> dict:
    m=read_json(run/"run.json")
    if m.get("version")!=1 or m.get("format") not in ("shorts","highlights"):
        raise ValueError("Unknown stream run")
    if hashlib.sha256(Path(m["config"]).read_bytes()).hexdigest()!=m["config_hash"]:
        raise ValueError("Configuration changed")
    for key,ident in [("source","source_id"),("editing_source","editing_id")]:
        if m.get(key) and file_identity(Path(m[key]))!=m[ident]:
            raise ValueError("Source changed during analysis")
    if (m["analysis_source"] != (m["editing_source"] or m["source"])
            or m["analysis_track"] != (m["audio_track"] if m["analysis_source"] == m["source"] else 0)):
        raise ValueError("Timebase source or track mismatch")
    clock=read_json(run/"timebase.json")
    if clock != {**m, "units":"original_seconds", "audio_rate":48000, "offset_to_original":0}:
        raise ValueError("Timebase mismatch")
    return m


def check_input(m, source, track):
    if Path(source).resolve()!=Path(m["analysis_source"]) or track!=m["analysis_track"]:
        raise ValueError("Wrong source or audio track for this run")

def event_list(m,path,*,with_metadata=False):
    data=read_json(path)
    if data.get('run_id',m['run_id'])!=m['run_id']:
        raise ValueError("Different event run")
    check_input(m,data['source'],data.get('audio_track',data.get('analysis',{}).get('audio',{}).get('track')))
    return data if with_metadata else data['timeline']
