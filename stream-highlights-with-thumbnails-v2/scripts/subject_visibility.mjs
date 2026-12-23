import { createRequire } from 'node:module';
import { writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const require = createRequire(import.meta.url);
const { createCanvas } = require('@napi-rs/canvas');

function checkedPolygon(image, part) {
  const points = part.polygon;
  if (typeof part.id !== 'string' || !part.id.trim() || !Array.isArray(points) || points.length < 3 ||
      !points.every(point => Array.isArray(point) && point.length === 2 &&
        point.every(Number.isFinite) && point[0] >= 0 && point[0] <= image.width &&
        point[1] >= 0 && point[1] <= image.height)) {
    throw new Error('Protected part needs an id and at least three [x, y] points inside its source image');
  }
  return points;
}

export function projectPolygon(points, placement) {
  const [sx, sy, sw, sh] = placement.source;
  const [x, y, w, h] = placement.target;
  return points.map(([px, py]) => [x + (px - sx) * w / sw, y + (py - sy) * h / sh]);
}

export function protectedPolygons(pictures) {
  return pictures.flatMap(picture => (picture.parts ?? []).map(part => ({
    polygon: projectPolygon(checkedPolygon(picture.image, part), picture.placement),
    bounds: picture.placement.target,
  })));
}

function polygonMask(image, part) {
  const points = checkedPolygon(image, part);
  const mask = createCanvas(image.width, image.height);
  const ctx = mask.getContext('2d');
  ctx.fillStyle = '#fff';
  ctx.beginPath();
  ctx.moveTo(...points[0]);
  for (const point of points.slice(1)) ctx.lineTo(...point);
  ctx.closePath();
  ctx.fill('evenodd');
  return mask;
}

function cropLoss(mask, placement, width, height) {
  const pixels = mask.getContext('2d').getImageData(0, 0, mask.width, mask.height).data;
  const [sx, sy, sw, sh] = placement.source;
  const [x, y, w, h] = placement.target;
  let total = 0;
  let lost = 0;
  for (let row = 0; row < mask.height; row++) {
    for (let column = 0; column < mask.width; column++) {
      if (pixels[4 * (row * mask.width + column) + 3] < 128) continue;
      total++;
      const cx = column + .5, cy = row + .5;
      const dx = x + (cx - sx) * w / sw;
      const dy = y + (cy - sy) * h / sh;
      if (cx < sx || cx >= sx + sw || cy < sy || cy >= sy + sh ||
          dx < 0 || dx >= width || dy < 0 || dy >= height) lost++;
    }
  }
  if (!total) throw new Error('Protected part has no pixel area');
  return { total, lost };
}

export async function checkSubjects(output, pictures, overlays, folder) {
  const annotated = pictures.filter(picture => picture.parts?.length);
  if (!annotated.length) return [];
  const width = output.width, height = output.height;
  const report = createCanvas(width, height);
  const ctx = report.getContext('2d');
  ctx.drawImage(output, 0, 0);
  const blockers = new Map();
  const results = new Map();
  for (const picture of annotated) {
    if (!blockers.has(picture.above)) {
      const surface = createCanvas(width, height);
      const layer = surface.getContext('2d');
      for (const overlay of overlays.slice(picture.above)) layer.drawImage(overlay, 0, 0);
      blockers.set(picture.above, layer.getImageData(0, 0, width, height).data);
    }
    const blocking = blockers.get(picture.above);
    for (const part of picture.parts) {
      const source = polygonMask(picture.image, part);
      const { total, lost } = cropLoss(source, picture.placement, width, height);
      const projected = createCanvas(width, height);
      const mask = projected.getContext('2d');
      mask.drawImage(source, ...picture.placement.source, ...picture.placement.target);
      const alpha = mask.getImageData(0, 0, width, height).data;
      const visualization = mask.createImageData(width, height);
      let visibleArea = 0, hidden = 0;
      for (let i = 3; i < alpha.length; i += 4) {
        if (alpha[i] < 128) continue;
        visibleArea++;
        const covered = blocking[i] >= 128;
        hidden += covered;
        visualization.data[i - 3] = covered ? 255 : 62;
        visualization.data[i - 2] = covered ? 55 : 239;
        visualization.data[i - 1] = covered ? 55 : 135;
        visualization.data[i] = covered ? 200 : 100;
      }
      if (!results.has(part.id)) results.set(part.id, { id: part.id, valid: false, views: [] });
      const result = results.get(part.id);
      const view = { layer: picture.name, cropped: lost / total,
        covered: visibleArea ? hidden / visibleArea : 1, valid: !lost && !!visibleArea && !hidden,
        polygon: projectPolygon(part.polygon, picture.placement) };
      result.views.push(view);
      result.valid ||= view.valid;
      const colored = createCanvas(width, height);
      colored.getContext('2d').putImageData(visualization, 0, 0);
      ctx.drawImage(colored, 0, 0);
    }
  }
  const values = [...results.values()];
  ctx.font = '18px Arial';
  ctx.textBaseline = 'top';
  let row = 10;
  for (const result of values) {
    const text = result.id + ': ' + result.views.map(view => view.layer +
      ' / crop ' + Math.round(view.cropped * 100) + '% / covered ' +
      Math.round(view.covered * 100) + '%').join(' | ');
    ctx.fillStyle = '#111e';
    ctx.fillRect(8, row - 2, Math.min(width - 16, ctx.measureText(text).width + 16), 25);
    ctx.fillStyle = result.valid ? '#a9ffbf' : '#ffb2a5';
    ctx.fillText(text, 15, row);
    row += 29;
  }
  await writeFile(join(folder, 'subject-check.jpg'), await report.encode('jpeg', 93));
  return values;
}

export function subjectTouchesBadge(view, badge, width, height) {
  const surface = createCanvas(width, height);
  const ctx = surface.getContext('2d');
  ctx.scale(width / 1280, height / 720);
  ctx.fillStyle = '#fff';
  ctx.beginPath();
  ctx.moveTo(...view.polygon[0]);
  for (const point of view.polygon.slice(1)) ctx.lineTo(...point);
  ctx.closePath();
  ctx.fill('evenodd');
  const [x, y, w, h] = badge;
  const left = Math.max(0, Math.floor(x)), top = Math.max(0, Math.floor(y));
  const right = Math.min(width, Math.ceil(x + w)), bottom = Math.min(height, Math.ceil(y + h));
  if (left >= right || top >= bottom) return false;
  const pixels = ctx.getImageData(left, top, right - left, bottom - top).data;
  return pixels.some((value, index) => index % 4 === 3 && value >= 128);
}
