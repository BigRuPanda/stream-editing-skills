"""Keep independent outputs moving while retaining each failure for the CLI."""
import argparse
import json
import wave
import zlib
from xml.etree.ElementTree import ParseError
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import ContextVar, copy_context
import subprocess
import sys
from collections.abc import Callable


# Map adapters also encounter missing fields and invalid types in user JSON.
ITEM_ERRORS = (EOFError, ParseError, wave.Error, zlib.error, OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError,
               AttributeError, OverflowError, subprocess.SubprocessError)


_budget = ContextVar('batch_budget', default=None)


def positive_jobs(value):
    jobs = int(value)
    if jobs < 1:
        raise argparse.ArgumentTypeError('Expected --jobs >= 1')
    return jobs


def add_jobs(parser, default: int):
    parser.add_argument('--jobs', type=positive_jobs, default=default,
                        help=f'Maximum concurrent tasks in this command (default: {default})')
    parser.add_argument('--verbose', action='store_true', help='Include detailed results')


def progress(total, *, verbose=False):
    finished = 0

    def report(key, state, result, reason):
        nonlocal finished
        finished += 1
        if verbose:
            print(json.dumps(dict(index=finished,total=total,id=key,status=state,result=result,reason=reason),
                             ensure_ascii=False,default=str),file=sys.stderr,flush=True)
            return
        details=[reason] if reason else []
        if isinstance(result,dict):
            details.extend(result.get(k) for k in ('summary','warning','warnings','path') if result.get(k))
        elif result and not reason:
            details.append(result)
        suffix=''.join(' · '+' '.join(str(value).split()) for value in details)
        print(f'[{finished}/{total}] {key} · {state}{suffix}', file=sys.stderr, flush=True)
    return report


def _completed(items, fn, jobs):
    # Partition the budget between lanes. A parent never waits on its own executor.
    if type(jobs) is not int or jobs < 1:
        raise ValueError('Expected --jobs >= 1')
    limit = min(jobs, _budget.get() or jobs)
    if not items:
        return
    width = min(len(items), limit)

    def call(i):
        # Only divide spare slots when every item can run at once.
        spare = limit - width
        token = _budget.set(1 + spare // width + int(i < spare % width))
        try:
            return fn(items[i])
        finally:
            _budget.reset(token)

    if width == 1:
        for i in range(len(items)):
            yield i, call(i)
        return
    with ThreadPoolExecutor(max_workers=width) as pool:
        futures = {pool.submit(copy_context().run, call, i):i for i in range(len(items))}
        for future in as_completed(futures):
            yield futures[future], future.result()


def map_jobs(items, fn, *, jobs: int) -> list:
    items = list(items)
    results = [None] * len(items)
    for i, value in _completed(items, fn, jobs):
        results[i] = value
    return results


def run_items(ids: list[str], process: Callable, *, errors=None, jobs=1, on_done=None) -> dict[str, str]:
    ids = list(ids)
    if len(set(ids)) != len(ids):
        raise ValueError('Duplicate item ID')

    def attempt(key):
        try:
            return 'ready', process(key), None
        except ITEM_ERRORS as error:
            if getattr(error,'winerror',None)==32 or isinstance(error,KeyError) or '--verbose' in sys.argv:
                from .diagnostics import failure
                return 'blocked', None, failure(error,str(key))
            return 'blocked', None, str(error) or type(error).__name__

    states, failures = {}, {}
    for i, (state, result, reason) in _completed(ids, attempt, jobs):
        key = ids[i]
        states[key] = state
        if reason is not None:
            if errors is not None:
                failures[key] = reason
            elif on_done is None:
                print(f'blocked {key}: {reason}', file=sys.stderr, flush=True)
        if on_done is not None:
            on_done(key, state, result, reason)
    if errors is not None:
        errors.update((key,failures[key]) for key in ids if key in failures)
    return {key:states[key] for key in ids}


def raise_blocked(errors):
    if errors:
        reasons = "\n".join(f"blocked {key}: {reason}" for key, reason in errors.items())
        raise ValueError(f"{reasons}\nНе готовы — {', '.join(errors)}.")
