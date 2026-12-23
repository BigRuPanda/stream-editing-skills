"""Draw the active word's gold spring over a fixed subtitle layout."""

from math import floor, pi, sin

from PIL import Image, ImageChops, ImageDraw


GOLD = '#ffda47'
OUTLINE = '#101217'
SPRING_FRAMES = 14


def draw_spring_word(image, font, word, x, y, progress):
    left, top, right, bottom = font.getbbox(word, anchor='lm', stroke_width=5)
    # Keep subpixel text placement, with room for the original antialiasing.
    left, top, right, bottom = left - 2, top - 2, right + 2, bottom + 2
    origin_x, origin_y = floor(x), floor(y)
    anchor = (x - origin_x - left, y - origin_y - top)
    width, height = right - left, bottom - top
    glyph = Image.new('RGBA', (width, height))
    ImageDraw.Draw(glyph).text(anchor, word, font=font, fill=GOLD,
                               stroke_width=5, stroke_fill=OUTLINE, anchor='lm')

    ink = Image.new('L', glyph.size)
    ImageDraw.Draw(ink).text(anchor, word, font=font, fill=255, anchor='lm')
    radius = max(6, min(22, width * .13))
    slant = .48
    travel = width + slant * height + 2 * radius
    center = travel * progress - radius
    streak = Image.new('L', glyph.size)
    streak.putdata([round(236 * max(0, 1 - abs(column + slant * row - center) / radius) ** 2)
                    for row in range(height) for column in range(width)])
    gold_light = Image.new('RGBA', glyph.size, '#fff3aa')
    gold_light.putalpha(ImageChops.multiply(ink, streak))
    glyph.alpha_composite(gold_light)

    bounce = sin(progress * pi * 2.45) * (1 - progress) ** 2
    scale_x = 1 + .11 * bounce
    scale_y = 1 + .24 * bounce
    expanded = glyph.resize((round(width * scale_x), round(height * scale_y)), Image.Resampling.BICUBIC)
    image.alpha_composite(expanded, (
        origin_x + left + (width - expanded.width) // 2,
        origin_y + top + (height - expanded.height) // 2 - round(11 * bounce),
    ))
