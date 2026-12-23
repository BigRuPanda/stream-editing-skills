import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { createCanvas } = require('@napi-rs/canvas');

export function silhouette(image, color) {
  const surface = createCanvas(image.width, image.height);
  const mask = surface.getContext('2d');
  mask.drawImage(image, 0, 0);
  mask.globalCompositeOperation = 'source-in';
  mask.fillStyle = color;
  mask.fillRect(0, 0, surface.width, surface.height);
  return surface;
}

export function drawPortraitNeon(ctx, image, target, color, strength) {
  if (!strength) return;
  const [left, top, width, height] = target;
  const tinted = silhouette(image, color);
  const warmWhite = silhouette(image, '#fff8ef');
  const bands = [
    [tinted, 6, 48, .47],
    [tinted, 5, 23, .62],
    [tinted, 4, 10, .82],
    [tinted, 2.8, 3.2, .95],
    [warmWhite, .85, .75, .83],
  ];
  for (const [shape, radius, blur, opacity] of bands) {
    const rim = createCanvas(ctx.canvas.width, ctx.canvas.height);
    const edge = rim.getContext('2d');
    for (let step = 0; step < 24; step++) {
      const angle = step * Math.PI / 12;
      edge.drawImage(shape, left + radius * Math.cos(angle), top + radius * Math.sin(angle), width, height);
    }
    ctx.save();
    ctx.filter = 'blur(' + blur + 'px)';
    ctx.globalAlpha = strength * opacity;
    ctx.drawImage(rim, 0, 0);
    ctx.restore();
  }
}

export function captionGlowRadius(inkHeight) {
  return Math.max(8, Math.min(40, inkHeight * .30));
}

export function drawCaptionNeon(ctx, lines, color) {
  ctx.save();
  for (const line of lines) {
    const radius = captionGlowRadius(line.inkHeight);
    const emission = createCanvas(ctx.canvas.width, ctx.canvas.height);
    const ink = emission.getContext('2d');
    ink.setTransform(...line.transform);
    ink.font = line.font;
    ink.textBaseline = 'alphabetic';
    ink.lineJoin = 'round';
    ink.lineWidth = line.stroke + radius * .25;
    ink.strokeStyle = color;
    ink.strokeText(line.text, 0, 0);
    for (const [blur, opacity] of [[radius, .90], [radius * .40, .88], [radius * .12, .94], [1.1, .90]]) {
      ctx.filter = 'blur(' + blur + 'px)';
      ctx.globalAlpha = opacity * .94;
      ctx.drawImage(emission, 0, 0);
    }
  }
  ctx.restore();
}

export function attenuateNeon(ctx, polygons, portraitProtection) {
  const boxes = portraitProtection?.boxes.filter(Boolean) ?? [];
  if (!polygons.length && !boxes.length) return;
  const mask = createCanvas(ctx.canvas.width, ctx.canvas.height);
  const edge = mask.getContext('2d');
  edge.lineWidth = 12;
  edge.lineJoin = 'round';
  for (const { polygon, bounds } of polygons) {
    edge.save();
    edge.beginPath();
    edge.rect(...bounds);
    edge.clip();
    edge.beginPath();
    edge.moveTo(...polygon[0]);
    for (const point of polygon.slice(1)) edge.lineTo(...point);
    edge.closePath();
    edge.fill('evenodd');
    edge.stroke();
    edge.restore();
  }
  if (boxes.length) {
    edge.save();
    edge.beginPath();
    for (const box of boxes) edge.rect(...box);
    edge.clip();
    edge.drawImage(portraitProtection.image, 0, 0);
    edge.restore();
  }
  ctx.save();
  ctx.globalCompositeOperation = 'destination-out';
  ctx.filter = 'blur(6px)';
  ctx.drawImage(mask, 0, 0);
  ctx.restore();
}
