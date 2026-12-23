"""Plan review pages in groups, before decoding. Coordinates exclude captions."""
from dataclasses import dataclass

SIZES = dict(overview=(320, 180), reaction=(320, 240), detail=(960, 540),
             cuts=(480, 270), compare=(640, 360))
MAX_PIXELS = 64_000_000
LAYOUT_VERSION = 'balanced-1'


@dataclass(frozen=True)
class Layout:
    size: tuple[int, int]
    boxes: tuple[tuple[int, int, int, int], ...]


def positive(*values):
    if any(type(n) is not int or n < 1 for n in values):
        raise ValueError('Invalid page geometry')


def defaults(plan: dict) -> tuple[int, int]:
    mode = plan.get('preset')
    if mode is not None and (not isinstance(mode, str) or mode not in SIZES):
        raise ValueError('Unknown sheet preset')
    size = plan.get('cell', SIZES[mode] if mode else (480, 270))
    if not isinstance(size, (list, tuple)) or len(size) != 2:
        raise ValueError('Expected cell [width, height]')
    positive(*size)
    return tuple(size)


def grid(plan, panels, caption):
    positive(panels)
    w, h = defaults(plan)
    for k in ('adaptive', 'upscale'):
        if k in plan and type(plan[k]) is not bool:
            raise ValueError(f'Expected boolean {k}')
    cols = plan.get('columns', max(1, 1920 // (panels*w)))
    rows = plan.get('rows', max(1, 1080 // h))
    positive(rows, cols)
    if cols*rows*panels*w*(h+caption) > MAX_PIXELS:
        raise ValueError('Invalid page geometry')
    return cols, rows


def capacity(plan: dict, panels: int) -> int:
    cols, rows = grid(plan, panels, 26)
    return cols*rows


def page_counts(total: int, capacity: int) -> list[int]:
    positive(capacity)
    if total == 0:
        return []
    positive(total)
    pages = (total+capacity-1)//capacity
    n, extra = divmod(total, pages)
    return [n+1]*extra + [n]*(pages-extra)


def fit(source, bounds, upscale=False):
    """Contain the entire picture. Never stretch a crop to another aspect."""
    w, h = source
    positive(w, h)
    scale = min(bounds[0]/w, bounds[1]/h)
    if not upscale:
        scale = min(1., scale)
    return max(1, round(w*scale)), max(1, round(h*scale))


def layout(groups, plan: dict, *, caption=26) -> Layout:
    if not groups or any(not group for group in groups):
        raise ValueError('Empty sheet group')
    panels = max(map(len, groups))
    cols, rows = grid(plan, panels, caption)
    w, h = defaults(plan)
    count = len(groups)
    adaptive = plan.get('adaptive', True)
    upscale = plan.get('upscale', False)
    sizes = [size for group in groups for size in group]
    if adaptive and len(sizes) == 1 and sizes[0]:
        sw, sh = sizes[0]
        if upscale:
            sw, sh = fit((sw, sh), (max(sw, w), max(sh, h)), True)
        positive(sw, sh)
        if sw*(sh+caption) > MAX_PIXELS:
            raise ValueError('Single frame exceeds sheet limit, choose a fixed cell')
        return Layout((sw, sh+caption), ((0, 0, sw, sh),))

    best = None
    # Explicit row and column counts are upper bounds. For automatic grids,
    # try other aspect ratios at the same group capacity.
    lower = (count+rows-1)//rows if 'rows' in plan else 1
    upper = min(cols if 'columns' in plan else count, count)
    if not adaptive:
        lower = upper = min(cols, count)
    for across in range(lower, upper+1):
        down = (count+across-1)//across
        if adaptive:
            limits = (max(w, 1920//(across*panels)), max(h, 1080//down))
            # A larger base rectangle is allowed only if the requested layout
            # already needs it. Otherwise favour compact rows and columns.
            budget = max(1920, cols*panels*w), max(1080, rows*h)
        else:
            limits = w,h
        fitted = [fit(s, limits, upscale) if s else None for s in sizes]
        valid = [s for s in fitted if s]
        cw, ch = (max(x for x,y in valid), max(y for x,y in valid)) if adaptive and valid else (w,h)
        width = across*panels*cw
        height = down*(ch+caption)
        if width*height > MAX_PIXELS:
            continue
        if adaptive and (width > budget[0] or down*ch > budget[1]):
            continue
        key = (sum(x*y for x,y in valid), -width*height, -abs(width-height*16/9), -height)
        if best is None or key > best[0]:
            best = key, across, cw, ch, (width, height)
    if best is None:
        raise ValueError('Groups do not fit sheet bounds')
    _, across, cw, ch, size = best
    boxes = []
    for i, group in enumerate(groups):
        x = i%across*panels*cw
        y = i//across*(ch+caption)
        boxes.extend((x+j*cw, y, cw, ch) for j in range(len(group)))
    return Layout(size, tuple(boxes))

def page_slices(total, limit):
    start = 0
    for length in page_counts(total, limit):
        yield slice(start, start+length)
        start += length


def paint(groups, labels, plan, *, caption=26):
    """One bounded page of images. A missing side keeps its slot and label."""
    from PIL import Image, ImageDraw, ImageFont
    sizes = [[pic.size if pic is not None else None for pic in group] for group in groups]
    page = layout(sizes, plan, caption=caption)
    result = Image.new("RGB", page.size, (18, 20, 24))
    font = ImageFont.truetype("seguisb.ttf", max(10, min(18, caption-5))) if caption else None
    pictures = (pic for group in groups for pic in group)
    for pic, (x, y, w, h), label in zip(pictures, page.boxes, labels, strict=True):
        if pic is not None:
            iw, ih = fit(pic.size, (w,h), plan.get('upscale', False))
            if pic.size != (iw,ih):
                pic = pic.resize((iw,ih), Image.Resampling.LANCZOS)
            result.paste(pic,(x+(w-iw)//2, y+(h-ih)//2))
        if caption and label:
            # Keep long labels out of the adjacent frame.
            strip = Image.new('RGB',(w,caption),(18,20,24))
            pen = ImageDraw.Draw(strip)
            face = font
            length = pen.textlength(label,font=font)
            if length > w-8:
                face = font.font_variant(size=max(7,int(font.size*(w-8)/length)))
            pen.text((3,caption//2),label,anchor='lm',font=face,fill='white' if pic is not None else '#ffba9b')
            result.paste(strip,(x,y+h))
    return result
