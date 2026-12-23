"""Compile frame-aligned, non-overshooting zoom curves shared by both renderers."""

from fractions import Fraction


def minimum_ramp(fps):
    return max(2, round(Fraction(1, 10) * fps))


def usable_ramp(requested, room, minimum):
    length = min(requested, room)
    return length if length >= minimum else 0


def share_gap(left, right, gap, minimum):
    if left + right <= gap:
        return left, right
    if not (left and right):
        return usable_ramp(left, gap, minimum), usable_ramp(right, gap, minimum)
    if gap < 2 * minimum:
        return 0, 0
    surplus = gap - 2 * minimum
    split = minimum + round(Fraction((left - minimum) * surplus, left + right - 2 * minimum))
    return split, gap - split


def eased_ramp(first, last, rising):
    # Sample smoothstep at up to nine frame-aligned points. Both consumers
    # interpolate these exact knots linearly, so they share the same curve.
    frames = last - first
    steps = min(8, frames)
    values = {}
    for step in range(steps + 1):
        offset = round(Fraction(step * frames, steps))
        t = offset / frames
        eased = t * t * (3 - 2 * t)
        values[first + offset] = eased if rising else 1 - eased
    return values


def motion_keys(first, end, enter, exit, host_in, host_out):
    """Use absolute source frames. `end` and `host_out` are exclusive."""
    if (enter, exit, first, end) == (0, 0, host_in, host_out):
        return []
    keys = {first: 1, end - 1: 1}
    if enter:
        keys.update(eased_ramp(first - enter, first, True))
    if exit:
        keys.update(eased_ramp(end - 1, end + exit - 1, False))
    if host_in < first - enter:
        keys[host_in] = 0
        keys[first - enter - 1] = 0
    if end + exit < host_out:
        keys[end + exit] = 0
        keys[host_out - 1] = 0
    return [[frame, value] for frame, value in sorted(keys.items())]


def zoom_source_bounds(clip):
    """Return the active zoom and its immediate identity endpoints, in source frames."""
    keys = clip.get("motion")
    if not keys:
        return clip["in"], clip["out"]
    active = [index for index, (_, progress) in enumerate(keys) if progress > 0]
    first = keys[max(0, active[0] - 1)][0]
    last = keys[min(len(keys) - 1, active[-1] + 1)][0]
    return first, last + 1


def apply_webcam_ramps(approved, minimum):
    """Allocate retained handles between adjacent approved webcam cores."""
    for previous, following in zip(approved, approved[1:]):
        if previous["host"] is following["host"]:
            gap = following["core"]["in"] - previous["core"]["out"]
            previous["exit"], following["enter"] = share_gap(previous["exit"], following["enter"], gap, minimum)
    webcams = []
    for item in approved:
        core, host = item["core"], item["host"]
        enter, exit = item["enter"], item["exit"]
        start, end = core["in"] - enter, core["out"] + exit
        webcam = {**core, "in": start, "out": end, "at": host["at"] + start - host["in"]}
        if keys := motion_keys(core["in"], core["out"], enter, exit, start, end):
            webcam["motion"] = keys
        webcams.append(webcam)
    return webcams


def progress_expression(keys, origin, frame_variable):
    """FFmpeg expression for the same piecewise-linear progress used in Premiere."""
    terms = [f"{keys[0][1]:.12g}"]
    for (first, start), (last, end) in zip(keys, keys[1:]):
        if end != start:
            terms.append(f"({end - start:.12g})*clip((({frame_variable})-({first - origin}))/{last - first},0,1)")
    return "+".join(terms)


def affine_axis(source_start, source_size, destination_start, destination_size):
    """Return the scale and offset mapping a source interval into its destination."""
    scale = destination_size / source_size
    return scale, destination_start - source_start * scale
