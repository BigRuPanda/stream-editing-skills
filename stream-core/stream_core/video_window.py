"""Seek on the original playback clock before sampling a sequence window."""
from fractions import Fraction


def video_window(start, fps):
    """Return FFmpeg input options and the initial video filters for a cut."""
    rate = Fraction(fps)
    if start < 0 or rate <= 0:
        raise ValueError("Invalid source window")
    # Keep the preceding picture across VFR gaps. An accurate seek to the
    # cut itself would discard it and pull the next picture into the gap.
    seek = ["-copyts", "-start_at_zero"]
    preroll = start // rate - 1
    if preroll > 0:
        seek.extend(["-ss", str(preroll), "-noaccurate_seek"])
    # Sample absolute PTS first, then move the cut to local zero. This also
    # preserves the phase of fractional rates across independently read cuts.
    filters = [f"fps={rate}:start_time=0", f"trim=start_pts={start}", "setpts=PTS-STARTPTS"]
    return seek, filters
