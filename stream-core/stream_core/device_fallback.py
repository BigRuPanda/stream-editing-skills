"""One CUDA failure decision per run, at a completed-unit boundary."""
from pathlib import Path
import re
import sys
from .materials import inputs,update


def device_state(run):
    return inputs(Path(run)).get('materials',{}).get('device',{}) if run else {}


def cuda_failure(exc):
    cause=exc.__cause__ or exc
    if isinstance(cause,(ValueError,FileNotFoundError,KeyError,TypeError)):
        return False
    return bool(re.search(r'cudaexecutionprovider|cuda (?:provider|error|failure|out of memory)|'
                          r'could not (?:start on|verify) cuda|cudnn|cublas|cuda[._]|'
                          r'cuda.*(?:failed|unavailable|not available|initializ|allocat)',str(cause),re.I))


def run_speech_step(run,step,unit,device,invoke,*,notify=None):
    if device=='auto':
        device='cuda'
    if device_state(run).get('device')=='cpu':
        device='cpu'
    try:
        return invoke(device),device
    except Exception as exc:
        if device!='cuda' or not cuda_failure(exc):
            raise
        event=dict(stage=step,unit=unit,reason=str(exc)[:500],device='cpu')
        def remember(data,journal):
            if journal.get('device',{}).get('device')=='cpu':
                return False
            journal['device']=event
            return True
        if not run or update(run,remember):
            if notify:
                notify(event)
            else:
                print(f'{step} {unit}: сбой CUDA, продолжаю на CPU. Это может занять больше времени.',
                      file=sys.stderr,flush=True)
    return invoke('cpu'),'cpu'
