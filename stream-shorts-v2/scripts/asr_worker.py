"""Private pipe worker for the selected Python environment during a Shorts run."""

import json
import os
from pathlib import Path
import subprocess
import sys
from threading import RLock
from types import SimpleNamespace


RESPONSE = 'asr-response '


class AsrWorker:
    def __init__(self, python, runtime_config):
        self._lock = RLock()
        self.command = [python, '-X', 'utf8', '-B', str(Path(__file__)), str(runtime_config)]
        self.process = None

    def call(self, operation, device, **arguments):
        with self._lock:
            return self._exchange(operation, device, **arguments)

    def _exchange(self, operation, device, **arguments):
        if self.process is None:
            self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            text=True, encoding='utf-8', errors='replace')
        request = {'operation': operation, 'device': device, 'arguments': arguments}
        try:
            self.process.stdin.write(json.dumps(request, default=os.fspath) + '\n')
            self.process.stdin.flush()
            for line in self.process.stdout:
                if line.startswith(RESPONSE):
                    response = json.loads(line[len(RESPONSE):])
                    if 'error' in response:
                        raise RuntimeError(response['error'])
                    return response['result']
                print(line, end='', flush=True)
        except (OSError, ValueError) as error:
            self.close()
            raise RuntimeError(f'GigaAM worker communication failed: {error}') from error
        code = self.process.poll()
        self.close()
        raise RuntimeError(f'GigaAM worker ended before responding (exit status {code})')

    def close(self):
        with self._lock:
            self._close()

    def _close(self):
        if self.process is None:
            return
        process, self.process = self.process, None
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        finally:
            process.stdout.close()


def serve(runtime_config):
    from media_export import MediaTools
    from onnx_speech import GigaAMSession
    from review_mutes import review_mutes
    from transcribe import save_transcript, validated_source

    sessions = {}
    for line in sys.stdin:
        try:
            request = json.loads(line)
            device = request['device']
            if device not in sessions:
                sessions[device] = GigaAMSession(runtime_config, device)
            session = sessions[device]
            args = SimpleNamespace(**request['arguments'])
            source = Path(args.source)
            if request['operation'] == 'transcribe':
                options = SimpleNamespace(source=source, output=Path(args.target), start=args.start,
                                          duration=args.duration, audio_track=args.track, episode='short' if args.keep else None,
                                          plan=Path(args.keep) if args.keep else None, shift_windows=False, ffmpeg=None)
                save_transcript(options, validated_source(options), session=session)
                result = None
            elif request['operation'] == 'review':
                tools = MediaTools(session.config['ffmpeg'], session.config['ffprobe'])
                result = review_mutes(tools, source, args.track, args.source_samples, args.words,
                                      [Path(args.transcript)], runtime_config, device, args.episode_id, session=session)
            else:
                raise ValueError(f'Unknown speech operation: {request["operation"]}')
            response = {'result': result}
        except Exception as error:
            response = {'error': str(error)}
        print(RESPONSE + json.dumps(response), flush=True)


if __name__ == '__main__':
    import _stream_core
    from stream_core.cli_text import configure_text_streams
    configure_text_streams(stdin=True)
    serve(Path(sys.argv[1]))
