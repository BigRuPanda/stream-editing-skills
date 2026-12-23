from array import array


def pcm(samples):
    return array("h", (min(32767, max(-32768, value)) for value in samples))


def squared_error(first, second):
    return sum((a - b) ** 2 for a, b in zip(first, second, strict=True))


def align_window(expected, decoded):
    # AAC decoding and seeking can introduce a few milliseconds of offset.
    maximum = (len(decoded) - len(expected)) // 2
    indices = range(0, len(expected), 31)

    def error(offset):
        return sum((expected[i] - decoded[2 * offset + i]) ** 2 for i in indices)

    coarse = min(range(0, maximum + 1, 8), key=error)
    offset = min(range(max(0, coarse - 8), min(maximum, coarse + 8) + 1), key=error)
    return decoded[2 * offset:2 * offset + len(expected)]
