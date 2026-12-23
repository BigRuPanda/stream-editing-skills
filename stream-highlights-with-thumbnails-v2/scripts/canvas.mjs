import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { attenuateNeon, drawCaptionNeon, drawPortraitNeon, silhouette } from './neon.mjs';
import { checkSubjects, protectedPolygons, subjectTouchesBadge } from './subject_visibility.mjs';

const require = createRequire(import.meta.url);
const { createCanvas, GlobalFonts, loadImage, Path2D } = require('@napi-rs/canvas');
const WIDTH = 1280;
const HEIGHT = 720;
const MOBILE_WIDTH = 320;
const MOBILE_HEIGHT = 180;
const CORNER_CENTERS = {
  'top-left': [8, 13],
  'top-right': [WIDTH - 8, 13],
  'bottom-left': [8, HEIGHT - 13],
  'bottom-right': [WIDTH - 8, HEIGHT - 13],
};

function check(condition, message) {
  if (!condition) throw new Error(message);
}

function clamp(value, low, high) {
  return Math.max(low, Math.min(high, value));
}

function rectangle(value, label) {
  check(Array.isArray(value) && value.length === 4 && value.every(Number.isFinite) &&
    value[2] > 0 && value[3] > 0, label + ' needs [x, y, width, height]');
  return value;
}

function crop(image, requested) {
  const range = rectangle(requested ?? [0, 0, image.width, image.height], 'Crop');
  const [x, y, width, height] = range;
  check(range.every(Number.isInteger) && x >= 0 && y >= 0 &&
    x + width <= image.width && y + height <= image.height, 'Crop must fit inside the image');
  return range;
}

function alphaColor(color, opacity) {
  check(/^#[0-9a-f]{6}$/i.test(color), 'Use a #RRGGBB color');
  check(Number.isFinite(opacity) && opacity >= 0 && opacity <= 1, 'Tint opacity must be between 0 and 1');
  return color + Math.round(255 * opacity).toString(16).padStart(2, '0');
}

function strength(value, label) {
  const opacity = value ?? 0;
  check(Number.isFinite(opacity) && opacity >= 0 && opacity <= 1, label + ' must be between 0 and 1');
  return opacity;
}

function picture(ctx, image, layer, box) {
  const [x, y, width, height] = rectangle(box, 'Picture box');
  const [sx, sy, sw, sh] = crop(image, layer.crop);
  const [fx, fy] = layer.focus ?? [0.5, 0.5];
  const scale = Math.max(width / sw, height / sh);
  const vw = width / scale;
  const vh = height / scale;
  const source = [sx + (sw - vw) * clamp(fx, 0, 1), sy + (sh - vh) * clamp(fy, 0, 1), vw, vh];
  ctx.save();
  ctx.filter = layer.filter ?? 'contrast(1.08) saturate(1.05)';
  ctx.drawImage(image, ...source, x, y, width, height);
  ctx.restore();
  return { source, target: [x, y, width, height] };
}

function backgroundColor(data, width, height, color) {
  if (color) {
    check(/^#[0-9a-f]{6}$/i.test(color), 'Use #RRGGBB for the mask background');
    return [1, 3, 5].map(at => parseInt(color.slice(at, at + 2), 16));
  }
  const groups = new Map();
  function sample(index) {
    const [r, g, b] = data.subarray(index * 4, index * 4 + 3);
    const key = (r >> 4) * 256 + (g >> 4) * 16 + (b >> 4);
    if (!groups.has(key)) groups.set(key, [0, 0, 0, 0]);
    const bin = groups.get(key);
    bin[0]++;
    bin[1] += r;
    bin[2] += g;
    bin[3] += b;
  }
  for (let x = 0; x < width; x++) sample(x);
  for (let y = 1; y < height; y++) {
    sample(y * width);
    sample(y * width + width - 1);
  }
  const [count, ...sums] = [...groups.values()].sort((a, b) => b[0] - a[0])[0];
  return sums.map(value => value / count);
}

function removeBackground(ctx, width, height, mask) {
  const image = ctx.getImageData(0, 0, width, height);
  const data = image.data;
  for (let i = 3; i < data.length; i += 4) {
    if (data[i] === 0) return;
  }
  const [r, g, b] = backgroundColor(data, width, height, mask.background);
  const limit = mask.tolerance ?? 38;
  check(Number.isFinite(limit) && limit > 0 && limit <= 255, 'Mask tolerance must be between 0 and 255');
  const queue = new Int32Array(width * height);
  let tail = 0;
  function distance(index) {
    const i = index * 4;
    return Math.max(Math.abs(data[i] - r), Math.abs(data[i + 1] - g), Math.abs(data[i + 2] - b));
  }
  function add(index) {
    const alpha = index * 4 + 3;
    if (data[alpha] && distance(index) <= limit) {
      data[alpha] = 0;
      queue[tail++] = index;
    }
  }
  for (let x = 0; x < width; x++) {
    add(x);
    add((height - 1) * width + x);
  }
  for (let y = 1; y < height - 1; y++) {
    add(y * width);
    add(y * width + width - 1);
  }
  if (mask.background) {
    // A known key color can also appear in a hole enclosed by an arm or hand.
    const exact = Math.min(limit, 18);
    for (let i = 0; i < width * height; i++) {
      if (distance(i) <= exact) add(i);
    }
  }
  for (let head = 0; head < tail; head++) {
    const index = queue[head];
    const x = index % width;
    if (x > 0) add(index - 1);
    if (x + 1 < width) add(index + 1);
    if (index >= width) add(index - width);
    if (index + width < width * height) add(index + width);
  }
  check(tail > 0 && tail < width * height, 'Automatic mask could not separate the webcam background. Use a contour or a mask PNG.');
  ctx.putImageData(image, 0, 0);
}

async function applyMask(ctx, width, height, mask) {
  const matte = await loadImage(mask.file);
  check(matte.width === width && matte.height === height, 'Mask PNG and portrait crop must have the same dimensions');
  const m = createCanvas(width, height).getContext('2d');
  m.drawImage(matte, 0, 0);
  const pixels = m.getImageData(0, 0, width, height).data;
  const hasAlpha = pixels.some((value, index) => index % 4 === 3 && value < 255);
  const image = ctx.getImageData(0, 0, width, height);
  for (let i = 0; i < pixels.length; i += 4) {
    const alpha = hasAlpha ? pixels[i + 3] : (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3;
    image.data[i + 3] = Math.round(image.data[i + 3] * alpha / 255);
  }
  ctx.putImageData(image, 0, 0);
}

function cleanEdge(ctx, width, height, inset) {
  // Measure distance from the transparent area so the webcam fringe is removed
  // before either decorative stroke is drawn.
  const pixels = ctx.getImageData(0, 0, width, height);
  check(Number.isFinite(inset) && inset >= 0, 'Mask inset must be a nonnegative number of pixels');
  const distance = new Float32Array(width * height);
  for (let i = 0; i < distance.length; i++) {
    distance[i] = pixels.data[i * 4 + 3] < 128 ? 0 : width + height;
  }
  const diagonal = Math.SQRT2;
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      if (x > 0) distance[i] = Math.min(distance[i], distance[i - 1] + 1);
      if (y === 0) continue;
      distance[i] = Math.min(distance[i], distance[i - width] + 1);
      if (x > 0) distance[i] = Math.min(distance[i], distance[i - width - 1] + diagonal);
      if (x + 1 < width) distance[i] = Math.min(distance[i], distance[i - width + 1] + diagonal);
    }
  }
  for (let y = height - 1; y >= 0; y--) {
    for (let x = width - 1; x >= 0; x--) {
      const i = y * width + x;
      if (x + 1 < width) distance[i] = Math.min(distance[i], distance[i + 1] + 1);
      if (y + 1 === height) continue;
      distance[i] = Math.min(distance[i], distance[i + width] + 1);
      if (x > 0) distance[i] = Math.min(distance[i], distance[i + width - 1] + diagonal);
      if (x + 1 < width) distance[i] = Math.min(distance[i], distance[i + width + 1] + diagonal);
    }
  }
  let hasPortrait = false;
  let hasTransparency = false;
  for (let i = 0; i < distance.length; i++) {
    const index = i * 4 + 3;
    pixels.data[index] *= clamp((distance[i] - inset) / 1.2, 0, 1);
    hasPortrait ||= pixels.data[index] >= 128;
    hasTransparency ||= pixels.data[index] === 0;
  }
  check(hasPortrait && hasTransparency, 'Choose a mask with both a portrait and transparency');
  ctx.putImageData(pixels, 0, 0);
}

async function portrait(layer, cache) {
  if (cache?.image) {
    try {
      const png = await readFile(cache.image);
      if (createHash('sha256').update(png).digest('hex') === cache.sha256) {
        return { image: await loadImage(png), png };
      }
    } catch {
      // The cutout can be rebuilt from the portrait source and mask.
    }
  }
  const face = await loadImage(layer.image);
  const [x, y, width, height] = crop(face, layer.crop);
  const raw = createCanvas(width, height);
  const ctx = raw.getContext('2d');
  const mask = layer.mask ?? {};
  check(!mask.contour || !mask.file, 'Choose one mask outline or PNG');
  if (mask.contour) ctx.clip(new Path2D(mask.contour), 'evenodd');
  ctx.drawImage(face, x, y, width, height, 0, 0, width, height);
  if (mask.file) await applyMask(ctx, width, height, mask);
  if (!mask.contour && !mask.file) removeBackground(ctx, width, height, mask);
  cleanEdge(ctx, width, height, mask.inset ?? 1.5);
  const result = createCanvas(width, height);
  const adjusted = result.getContext('2d');
  adjusted.filter = layer.filter ?? 'saturate(0.94) brightness(1.08) contrast(1.06)';
  adjusted.drawImage(raw, 0, 0);
  const png = await result.encode('png');
  // Compose from the same pixels on a cache hit and on a fresh cutout.
  return { image: cache ? await loadImage(png) : result, png };
}

function portraitLighting(ctx, image, lighting, accent, left, top, width, height) {
  const shadow = strength(lighting.shadow, 'Portrait shadow');
  const glow = strength(lighting.glow, 'Portrait glow');
  const color = lighting.color ?? accent;
  for (const [opacity, tint, blur, offset] of [[shadow, '#090a10', 17, 15], [glow, color, 12, 0]]) {
    if (!opacity) continue;
    ctx.save();
    ctx.filter = 'blur(' + blur + 'px)';
    ctx.globalAlpha = opacity;
    ctx.drawImage(silhouette(image, alphaColor(tint, 1)), left, top + offset, width, height);
    ctx.restore();
  }
}

function outlinedPortrait(ctx, image, layer, accent, neon) {
  const [fitX, fitY, fitW, fitH] = crop(image, layer.head);
  const defaultBox = layer.head ? [680, 24, 560, 560] : [615, 25, 665, 708];
  const [x, y, width, height] = rectangle(layer.box ?? defaultBox, 'Portrait box');
  const scale = Math.min(width / fitW, height / fitH);
  const drawW = image.width * scale;
  const drawH = image.height * scale;
  const left = x + (width - fitW * scale) / 2 - fitX * scale;
  const top = y + height - (fitY + fitH) * scale;
  if (neon) {
    const lighting = layer.lighting;
    const color = alphaColor(lighting.color ?? accent, 1);
    drawPortraitNeon(neon, image, [left, top, drawW, drawH], color, strength(lighting.glow, 'Portrait glow'));
  } else if (layer.lighting) {
    portraitLighting(ctx, image, layer.lighting, accent, left, top, drawW, drawH);
  }
  const outline = layer.outline ?? 'double';
  check(['double', 'dark', 'off'].includes(outline), 'Portrait outline must be double, dark, or off');
  const strokes = [['#0b0b13', 7], [accent, 3.5]].slice(0, neon ? 0 : { double: 2, dark: 1, off: 0 }[outline]);
  for (const [color, radius] of strokes) {
    const tint = silhouette(image, color);
    for (let step = 0; step < 24; step++) {
      const angle = step * Math.PI / 12;
      ctx.drawImage(tint, left + radius * Math.cos(angle), top + radius * Math.sin(angle), drawW, drawH);
    }
  }
  ctx.drawImage(image, left, top, drawW, drawH);
  function transformedBox(range) {
    const [sx, sy, sw, sh] = crop(image, range);
    return [left + sx * scale, top + sy * scale, sw * scale, sh * scale];
  }
  return {
    head: layer.head ? transformedBox(layer.head) : null,
    gesture: layer.gesture ? transformedBox(layer.gesture) : null,
  };
}

function captionReview(caption) {
  check(typeof caption.text === 'string' && caption.text.trim(), 'Add the complete caption text');
  const normalized = text => {
    const tokens = text.normalize('NFC').toLocaleUpperCase('ru-RU').match(/[\p{L}\p{N}]+|[^\p{L}\p{N}\s]/gu);
    return JSON.stringify(tokens ?? []);
  };
  if (caption.runs !== undefined) {
    check(Array.isArray(caption.runs) && caption.runs.length > 0 &&
      caption.runs.every(run => typeof run?.text === 'string' && run.text.trim() && !/[\r\n]/u.test(run.text)),
      'Every caption run needs one line of text');
    check(normalized(caption.runs.map(run => run.text).join(' ')) === normalized(caption.text),
      'Caption runs must contain the complete phrase, including punctuation');
  }
  const original = caption.original_text ?? caption.text;
  check(typeof original === 'string' && original.trim(), 'Add the original caption phrase');
  const changed = normalized(original) !== normalized(caption.text);
  const reason = caption.shortening_reason;
  check(!changed || typeof reason === 'string' && reason.trim(),
    'Explain shortening_reason when replacing the original caption phrase');
  return { original, rendered: caption.text, reason: changed ? reason.trim() : null };
}

function captionBounds(box) {
  const [x, y, width, height] = box;
  check(x >= 0 && y >= 0 && x + width <= WIDTH && y + height <= HEIGHT,
    'Caption extends outside the canvas. Adjust its position or line breaks');
  return box;
}

function captionLightLine(ctx, text, ink, x = 0, y = 0) {
  const { a, b, c, d, e, f } = ctx.getTransform();
  return {
    text,
    font: ctx.font,
    transform: [a, b, c, d, e + a * x + c * y, f + b * x + d * y],
    stroke: ctx.lineWidth,
    inkHeight: ink.actualBoundingBoxAscent + ink.actualBoundingBoxDescent,
  };
}

function title(ctx, caption, box, accent, light) {
  if (caption.runs) return headline(ctx, caption.runs, accent, light);
  const [x, y, width, height] = rectangle(box, 'Caption box');
  const lines = caption.text.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  check(lines.length > 0, 'Add one short caption');
  let size = Math.min(caption.size ?? 172, height / (0.99 * lines.length));
  ctx.font = size + 'px "Stream Cover"';
  size = Math.floor(Math.min(size, ...lines.map(line => size * width / ctx.measureText(line).width)));
  check(size >= 48, 'Rework line breaks or enlarge the caption box for readability at 320×180');
  ctx.save();
  ctx.font = size + 'px "Stream Cover"';
  ctx.textBaseline = 'alphabetic';
  ctx.lineJoin = 'round';
  ctx.strokeStyle = '#090a10';
  ctx.lineWidth = Math.min(18, size * .105);
  const lineHeight = size * .94;
  const first = y + (height - lineHeight * lines.length) / 2 + size * .8;
  const boxes = [];
  for (let i = 0; i < lines.length; i++) {
    const baseline = first + i * lineHeight;
    const measure = ctx.measureText(lines[i]);
    const stroke = ctx.lineWidth / 2;
    boxes.push(captionBounds([x - measure.actualBoundingBoxLeft - stroke,
      baseline - measure.actualBoundingBoxAscent - stroke,
      measure.actualBoundingBoxRight + measure.actualBoundingBoxLeft + 2 * stroke,
      measure.actualBoundingBoxAscent + measure.actualBoundingBoxDescent + 2 * stroke]));
    if (light) light.push(captionLightLine(ctx, lines[i], measure, x, baseline));
    const gradient = ctx.createLinearGradient(x, baseline - size * .77, x, baseline + 4);
    gradient.addColorStop(0, '#fff9ee');
    gradient.addColorStop(1, accent);
    ctx.shadowColor = '#000b';
    ctx.shadowBlur = 15;
    ctx.shadowOffsetY = 8;
    ctx.strokeText(lines[i], x, baseline);
    ctx.shadowColor = '#0000';
    ctx.fillStyle = gradient;
    ctx.fillText(lines[i], x, baseline);
  }
  ctx.restore();
  return boxes;
}

function reserveCaptionInk(ctx, text, previous) {
  const glyphs = createCanvas(WIDTH, HEIGHT);
  const mask = glyphs.getContext('2d');
  const { a, b, c, d, e, f } = ctx.getTransform();
  mask.setTransform(a, b, c, d, e, f);
  mask.font = ctx.font;
  mask.textBaseline = ctx.textBaseline;
  mask.fillStyle = '#fff';
  mask.fillText(text, 0, 0);
  const currentGlyphs = mask.getImageData(0, 0, WIDTH, HEIGHT).data;
  const earlierGlyphs = previous.getContext('2d').getImageData(0, 0, WIDTH, HEIGHT).data;
  for (let index = 3; index < currentGlyphs.length; index += 4) {
    check(!(currentGlyphs[index] >= 128 && earlierGlyphs[index] >= 128),
      'Caption runs overlap. Adjust the line breaks or positions: ' + text);
  }
  previous.getContext('2d').drawImage(glyphs, 0, 0);
}

function headline(ctx, runs, accent, light) {
  const previous = createCanvas(WIDTH, HEIGHT);
  return runs.map(run => {
    const [x, y, width, height] = rectangle(run.box, 'Headline text box');
    check(Number.isFinite(run.size) && run.size >= 48, 'Set a readable headline size');
    const stroke = run.stroke ?? 12;
    check(Number.isFinite(stroke) && stroke >= 0 && stroke < Math.min(width, height),
      'Headline stroke must fit inside its text box');
    const align = { left: 0, center: .5, right: 1 }[run.align ?? 'center'];
    check(Number.isFinite(align), 'Use left, center, or right headline alignment');
    ctx.save();
    ctx.textBaseline = 'alphabetic';
    ctx.font = run.size + 'px "Stream Cover"';
    const measured = ctx.measureText(run.text);
    const naturalHeight = measured.actualBoundingBoxAscent + measured.actualBoundingBoxDescent;
    const size = Math.min(run.size, Math.floor(run.size * (height - stroke) / naturalHeight));
    check(size >= 48, 'Enlarge the headline box to preserve readability');
    ctx.font = size + 'px "Stream Cover"';
    const ink = ctx.measureText(run.text);
    const inkHeight = ink.actualBoundingBoxAscent + ink.actualBoundingBoxDescent;
    const inkWidth = ink.actualBoundingBoxLeft + ink.actualBoundingBoxRight;
    const widthScale = Math.min(1, (width - stroke) / inkWidth);
    check(widthScale >= .70, 'Headline is too condensed. Rework the line breaks or layout: ' + run.text);
    const left = x + (width - inkWidth * widthScale) * align;
    const top = y + (height - inkHeight) / 2;
    ctx.translate(left + ink.actualBoundingBoxLeft * widthScale, top + ink.actualBoundingBoxAscent);
    ctx.scale(widthScale, 1);
    ctx.lineJoin = 'round';
    ctx.lineWidth = stroke;
    const bounds = captionBounds([left - stroke * widthScale / 2, top - stroke / 2,
      (inkWidth + stroke) * widthScale, inkHeight + stroke]);
    reserveCaptionInk(ctx, run.text, previous);
    if (light) light.push(captionLightLine(ctx, run.text, ink));
    ctx.strokeStyle = '#10111a';
    ctx.shadowColor = '#08090cca';
    ctx.shadowBlur = 12;
    ctx.shadowOffsetY = 7;
    ctx.strokeText(run.text, 0, 0);
    ctx.shadowColor = '#0000';
    const gradient = ctx.createLinearGradient(0, -ink.actualBoundingBoxAscent, 0, ink.actualBoundingBoxDescent);
    gradient.addColorStop(0, run.top ?? '#fff9e8');
    gradient.addColorStop(1, run.bottom ?? accent);
    ctx.fillStyle = gradient;
    ctx.fillText(run.text, 0, 0);
    ctx.restore();
    return bounds;
  });
}

function captionConflicts(surface, portraitLayer, geometry) {
  const ctx = surface.getContext('2d');
  const conflicts = [];
  for (const [name, box] of [['head', geometry.head], ['gesture', geometry.gesture]]) {
    if (!box) continue;
    const [x, y, width, height] = box;
    const left = Math.max(0, Math.floor(x)), top = Math.max(0, Math.floor(y));
    const right = Math.min(WIDTH, Math.ceil(x + width)), bottom = Math.min(HEIGHT, Math.ceil(y + height));
    if (left >= right || top >= bottom) continue;
    const pixels = ctx.getImageData(left, top, right - left, bottom - top).data;
    const portrait = portraitLayer.getContext('2d').getImageData(left, top, right - left, bottom - top).data;
    if (pixels.some((value, index) => index % 4 === 3 && value >= 128 && portrait[index] >= 128)) conflicts.push(name);
  }
  return conflicts;
}

function route(ctx, points, accent) {
  check(Array.isArray(points) && points.length >= 2 &&
    points.every(point => point.length === 2 && point.every(Number.isFinite)), 'Route needs at least two [x, y] points');
  ctx.save();
  ctx.lineWidth = 7;
  ctx.lineCap = 'round';
  ctx.strokeStyle = accent;
  ctx.shadowColor = '#000a';
  ctx.shadowBlur = 12;
  ctx.beginPath();
  ctx.moveTo(...points[0]);
  for (const point of points.slice(1)) ctx.lineTo(...point);
  ctx.stroke();
  for (const point of [points[0], points.at(-1)]) {
    ctx.fillStyle = '#fff9ee';
    ctx.beginPath();
    ctx.arc(...point, 11, 0, 2 * Math.PI);
    ctx.fill();
    ctx.stroke();
  }
  ctx.restore();
}

function cornerLights(settings = [], accent) {
  check(Array.isArray(settings) && settings.length <= 2, 'Corner glow must be an array of at most two lights');
  const used = new Set();
  return settings.map(light => {
    const corner = light?.corner;
    check(typeof corner === 'string' && Object.hasOwn(CORNER_CENTERS, corner), 'Unknown corner for corner glow: ' + corner);
    check(!used.has(corner), 'Use each corner only once for corner glow');
    used.add(corner);
    const color = light.color ?? accent;
    check(typeof color === 'string', 'Use a #RRGGBB color for corner glow');
    alphaColor(color, 1);
    const intensity = strength(light.strength ?? .24, 'Corner glow strength');
    return { center: CORNER_CENTERS[corner], color, intensity };
  }).filter(light => light.intensity > 0);
}

function drawCornerLights(ctx, lights) {
  for (const { center: [x, y], color, intensity } of lights) {
    for (const [radius, peak, middle] of [[228, .72, .29], [96, .64, .25]]) {
      const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius);
      gradient.addColorStop(0, alphaColor(color, peak * intensity));
      gradient.addColorStop(.42, alphaColor(color, middle * intensity));
      gradient.addColorStop(1, alphaColor(color, 0));
      ctx.fillStyle = gradient;
      ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
    }
  }
}

async function build(input, folder, cachePath) {
  const layout = JSON.parse(await readFile(input, 'utf8'));
  const cache = cachePath ? JSON.parse(await readFile(cachePath, 'utf8')) : null;
  const review = captionReview(layout.caption);
  const [dark, accent] = layout.palette ?? ['#151c2d', '#f7bb62'];
  const captionBox = rectangle(layout.caption.box ?? [54, 345, 585, 310], 'Caption box');
  const font = layout.font ?? 'C:/Windows/Fonts/impact.ttf';
  check(GlobalFonts.registerFromPath(font, 'Stream Cover'), 'Could not load the font: ' + font);
  const output = createCanvas(WIDTH, HEIGHT);
  const ctx = output.getContext('2d');
  const pictures = [];
  const overlays = [];
  const base = ctx.createLinearGradient(0, HEIGHT, WIDTH, 0);
  base.addColorStop(0, dark);
  base.addColorStop(1, accent);
  ctx.fillStyle = base;
  ctx.fillRect(0, 0, WIDTH, HEIGHT);
  if (layout.scene) {
    const image = await loadImage(layout.scene.image);
    const placement = picture(ctx, image, layout.scene, [0, 0, WIDTH, HEIGHT]);
    pictures.push({ image, placement, parts: layout.scene.protected, above: 0, name: 'scene' });
    const tint = layout.tint ?? {};
    ctx.fillStyle = alphaColor(tint.color ?? dark, tint.opacity ?? 0);
    ctx.fillRect(0, 0, WIDTH, HEIGHT);
  }
  const look = layout.look ?? {};
  const vignette = strength(look.vignette, 'Vignette');
  if (vignette) {
    const radius = Math.hypot(WIDTH / 2, HEIGHT / 2);
    const shading = ctx.createRadialGradient(WIDTH / 2, HEIGHT / 2, radius * .44, WIDTH / 2, HEIGHT / 2, radius);
    shading.addColorStop(0, '#0000');
    shading.addColorStop(1, alphaColor('#080a14', vignette));
    ctx.fillStyle = shading;
    ctx.fillRect(0, 0, WIDTH, HEIGHT);
  }
  const lights = cornerLights(look.cornerGlow, accent);
  if (lights.length) {
    const layer = createCanvas(WIDTH, HEIGHT);
    const light = layer.getContext('2d');
    drawCornerLights(light, lights);
    attenuateNeon(light, protectedPolygons(pictures));
    ctx.save();
    ctx.globalCompositeOperation = 'screen';
    ctx.drawImage(layer, 0, 0);
    ctx.restore();
    overlays.push(layer);
  }
  if (look.overlay) {
    const decoration = await loadImage(look.overlay);
    check(decoration.width === WIDTH && decoration.height === HEIGHT, 'Decorative overlay must be 1280×720');
    const layer = createCanvas(WIDTH, HEIGHT);
    layer.getContext('2d').drawImage(decoration, 0, 0);
    ctx.drawImage(layer, 0, 0);
    overlays.push(layer);
  }
  if (layout.detail) {
    const layer = createCanvas(WIDTH, HEIGHT);
    const image = await loadImage(layout.detail.image);
    const placement = picture(layer.getContext('2d'), image, layout.detail, layout.detail.box);
    ctx.drawImage(layer, 0, 0);
    overlays.push(layer);
    pictures.push({ image, placement, parts: layout.detail.protected, above: overlays.length, name: 'detail' });
  }
  if (layout.route) {
    const layer = createCanvas(WIDTH, HEIGHT);
    route(layer.getContext('2d'), layout.route, accent);
    ctx.drawImage(layer, 0, 0);
    overlays.push(layer);
  }
  const { image: face, png: cutout } = await portrait(layout.face, cache);
  const portraitLayer = createCanvas(WIDTH, HEIGHT);
  const style = layout.face.lighting?.style ?? 'soft';
  check(['soft', 'neon'].includes(style), 'Portrait lighting style must be soft or neon');
  const portraitNeon = style === 'neon' ? createCanvas(WIDTH, HEIGHT) : null;
  const portraitLight = portraitNeon?.getContext('2d');
  const captionNeon = layout.caption.neon;
  check(captionNeon === undefined || (captionNeon && typeof captionNeon === 'object' && !Array.isArray(captionNeon)),
    'Caption neon must be an object with an optional color');
  const protection = portraitNeon || captionNeon ? protectedPolygons(pictures) : [];
  const geometry = outlinedPortrait(portraitLayer.getContext('2d'), face, layout.face, accent, portraitLight);
  if (portraitNeon) {
    attenuateNeon(portraitLight, protection);
    ctx.drawImage(portraitNeon, 0, 0);
    overlays.push(portraitNeon);
  }
  ctx.drawImage(portraitLayer, 0, 0);
  overlays.push(portraitLayer);
  const captionLayer = createCanvas(WIDTH, HEIGHT);
  const lines = captionNeon ? [] : null;
  const textLayer = lines ? createCanvas(WIDTH, HEIGHT) : captionLayer;
  geometry.caption = title(textLayer.getContext('2d'), layout.caption, captionBox, accent, lines);
  if (lines) {
    const captionContext = captionLayer.getContext('2d');
    drawCaptionNeon(captionContext, lines, alphaColor(captionNeon.color ?? accent, 1));
    attenuateNeon(captionContext, protection, { image: portraitLayer, boxes: [geometry.head, geometry.gesture] });
    captionContext.drawImage(textLayer, 0, 0);
  }
  geometry.caption_review = review;
  geometry.caption_conflicts = captionConflicts(captionLayer, portraitLayer, geometry);
  ctx.drawImage(captionLayer, 0, 0);
  overlays.push(captionLayer);
  geometry.subjects = await checkSubjects(output, pictures, overlays, folder);
  const mobile = createCanvas(MOBILE_WIDTH, MOBILE_HEIGHT);
  mobile.getContext('2d').drawImage(output, 0, 0, MOBILE_WIDTH, MOBILE_HEIGHT);
  await writeFile(join(folder, 'cover.jpg'), await output.encode('jpeg', 94));
  await writeFile(join(folder, 'mobile.jpg'), await mobile.encode('jpeg', 92));
  await writeFile(join(folder, 'portrait.png'), cutout);
  await writeFile(join(folder, 'layout-check.json'), JSON.stringify(geometry));
  if (geometry.caption_conflicts.length) {
    await writeFile(join(folder, 'caption-check.jpg'), await output.encode('jpeg', 93));
  }
  const hidden = geometry.subjects.filter(part => !part.valid).map(part => part.id);
  check(!hidden.length, 'Protected subject is cropped or covered: ' + hidden.join(', ') + '. Check subject-check.jpg');
  check(!geometry.caption_conflicts.length, 'Caption covers ' + geometry.caption_conflicts.join(', ') +
    '. Adjust the layout and check caption-check.jpg');
}

async function grid(input, output) {
  const shot = await loadImage(input);
  const result = createCanvas(shot.width, shot.height);
  const ctx = result.getContext('2d');
  ctx.drawImage(shot, 0, 0);
  ctx.font = '12px Consolas';
  const step = Math.max(20, Math.round(shot.width / 100) * 10);
  for (let x = step; x < shot.width; x += step) {
    ctx.fillStyle = '#fff7';
    ctx.fillRect(x, 0, 1, shot.height);
    ctx.fillStyle = '#fff';
    ctx.fillText(x, x + 2, 13);
  }
  for (let y = step; y < shot.height; y += step) {
    ctx.fillStyle = '#fff7';
    ctx.fillRect(0, y, shot.width, 1);
    ctx.fillStyle = '#fff';
    ctx.fillText(y, 2, y + 13);
  }
  await writeFile(output, await result.encode('png'));
}

function durationBadge(ctx, x, y, duration) {
  check(/^\d+:\d{2}(?::\d{2})?$/.test(duration), 'Use a duration like 28:34 or 1:28:34');
  ctx.save();
  ctx.font = '700 12px Arial';
  const width = Math.max(50, Math.ceil(ctx.measureText(duration).width) + 12);
  const height = 19;
  const left = MOBILE_WIDTH - width - 6;
  const top = MOBILE_HEIGHT - height - 5;
  ctx.fillStyle = '#0c0c0cee';
  const box = new Path2D();
  box.roundRect(x + left, y + top, width, height, 4);
  ctx.fill(box);
  ctx.fillStyle = '#fff';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(duration, x + left + width / 2, y + top + height / 2);
  ctx.restore();
  // A five-pixel margin on the mobile proof covers small UI differences.
  return [left - 5, top - 5, width + 10, height + 10];
}

function overlapsBadge(box, badge) {
  const [x, y, width, height] = rectangle(box, 'Content bounds').map(value => value / 4);
  const [left, top, badgeWidth, badgeHeight] = badge;
  return x < left + badgeWidth && left < x + width && y < top + badgeHeight && top < y + height;
}

async function overview(input, output, withDuration = false) {
  const paths = JSON.parse(await readFile(input, 'utf8'));
  check(paths.length, 'Pass at least one cover');
  const cols = Math.min(paths.length, 3);
  const rows = Math.ceil(paths.length / cols);
  const gap = 8;
  const sheet = createCanvas(cols * MOBILE_WIDTH + (cols + 1) * gap, rows * MOBILE_HEIGHT + (rows + 1) * gap);
  const ctx = sheet.getContext('2d');
  ctx.fillStyle = '#141820';
  ctx.fillRect(0, 0, sheet.width, sheet.height);
  const conflicts = [];
  for (const [index, entry] of paths.entries()) {
    const spec = typeof entry === 'string' ? { image: entry } : entry;
    const image = await loadImage(spec.image);
    check(image.width === WIDTH && image.height === HEIGHT, 'Expected a 1280×720 cover: ' + spec.image);
    const mobile = withDuration && spec.mobile ? await loadImage(spec.mobile) : null;
    check(!mobile || (mobile.width === MOBILE_WIDTH && mobile.height === MOBILE_HEIGHT),
      'Expected a 320×180 cover: ' + spec.mobile);
    const x = gap + index % cols * (MOBILE_WIDTH + gap);
    const y = gap + Math.floor(index / cols) * (MOBILE_HEIGHT + gap);
    ctx.drawImage(mobile ?? image, x, y, MOBILE_WIDTH, MOBILE_HEIGHT);
    if (withDuration) {
      const badge = durationBadge(ctx, x, y, spec.duration);
      const layout = spec.layout ?? {};
      for (const name of layout.caption_conflicts ?? []) {
        conflicts.push((spec.episode ?? spec.image) + ': caption covers ' + name);
      }
      for (const part of layout.subjects ?? []) {
        const readable = part.valid && part.views.some(view => view.valid &&
          !subjectTouchesBadge(view, badge, MOBILE_WIDTH, MOBILE_HEIGHT));
        if (!readable) conflicts.push((spec.episode ?? spec.image) + ': protected subject ' + part.id +
          ' is hidden or overlaps the duration badge margin');
      }
      for (const [name, box] of [['head', layout.head], ['gesture', layout.gesture],
        ...(layout.caption ?? []).map(box => ['caption', box])]) {
        if (box && overlapsBadge(box, badge)) {
          conflicts.push((spec.episode ?? spec.image) + ': ' + name + ' overlaps the duration badge margin');
        }
      }
    }
  }
  await writeFile(output, await sheet.encode('jpeg', 92));
  check(!conflicts.length, conflicts.join('; ') + '. Adjust the layout and check ' + output);
}

try {
  const [command, input, output, cache] = process.argv.slice(2);
  const commands = { build, grid, overview, 'duration-check': (input, output) => overview(input, output, true) };
  check(commands[command] && input && output, 'Use canvas.mjs build|grid|overview|duration-check input output');
  await commands[command](input, output, cache);
} catch (error) {
  console.error('thumbnails: ' + error.message);
  process.exitCode = 1;
}
