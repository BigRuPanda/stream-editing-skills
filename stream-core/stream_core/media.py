from fractions import Fraction


def microsecond_timestamp(microseconds):
    whole, fraction = divmod(microseconds, 1_000_000)
    return f"{whole}.{fraction:06d}"


def timestamp(value):
    return microsecond_timestamp(int(value * 1_000_000))


def stream_duration(stream):
    if stream.get("duration_ts") not in (None, "N/A"):
        return int(stream["duration_ts"]) * Fraction(stream["time_base"])
    value = stream.get("duration")
    return Fraction(value) if value not in (None, "N/A") else None
