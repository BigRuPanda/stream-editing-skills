"""Confirmed layout intervals, normalized coordinates, exclusive end."""
import math

UNKNOWN=dict(mode='unknown',confirmed=False,screen='unknown')


def validate(layout):
    last=0
    for row in layout:
        start,end=row["in"],row["out"]
        if not (last<=start<end and math.isfinite(end)):
            raise ValueError("Invalid or overlapping layout intervals")
        last=end
        if row["mode"] not in ('corner','full','none','unknown'):
            raise ValueError("Unknown camera layout")
        for key in ('webcam','game','chat'):
            if row.get(key) is not None:
                x,y,w,h=row[key]
                if not (0<=x<x+w<=1.000001 and 0<=y<y+h<=1.000001):
                    raise ValueError(f"Invalid {key} rectangle")
    return layout


def regions(layout: list[dict], t: float) -> dict:
    for row in layout:
        if row['in']<=t<row['out']:
            if row.get('confirmed') is not True:
                return dict(UNKNOWN,screen='desktop') if row.get('screen')=='desktop' else UNKNOWN
            # Adjacent technical windows with the same visible geometry share history.
            return {k:row[k] for k in ('mode','confirmed','webcam','game','chat','screen') if k in row}
    return UNKNOWN
