import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { after, before, test } from 'node:test';

const require = createRequire(import.meta.url);
const { createCanvas, loadImage } = require('@napi-rs/canvas');
const width = 1280;
const height = 720;
const renderer = fileURLToPath(new URL('../scripts/canvas.mjs', import.meta.url));
const baseline = process.env.THUMBNAIL_BASELINE_RENDERER;
let working;
let paths;
let count = 0;

function colorImage(imageWidth, imageHeight, fill, box = [0, 0, imageWidth, imageHeight]) {
  const image = createCanvas(imageWidth, imageHeight);
  const ctx = image.getContext('2d');
  ctx.fillStyle = fill;
  ctx.fillRect(...box);
  return image;
}

before(async () => {
  working = await mkdtemp(join(tmpdir(), 'thumbnail-neon-tests-'));
  paths = { scene: join(working, 'scene.png'), face: join(working, 'face.png') };
  await Promise.all([
    writeFile(paths.scene, colorImage(width, height, '#354451').toBuffer('image/png')),
    writeFile(paths.face, colorImage(200, 200, '#dbad86', [20, 20, 160, 160]).toBuffer('image/png')),
  ]);
});

after(async () => {
  if (working) await rm(working, { recursive: true, force: true });
});

function fixture() {
  return {
    scene: { image: paths.scene, filter: 'none' },
    face: { image: paths.face, head: [20, 20, 160, 160], box: [800, 90, 400, 400], filter: 'none' },
    look: { vignette: .2 },
    caption: { text: 'МЫ\nВЗЛЕТЕЛИ!', box: [100, 94, 550, 274], size: 130 },
  };
}

function runCaption() {
  return { text: 'МЫ\nВЗЛЕТЕЛИ!', runs: [
    { text: 'МЫ', box: [120, 115, 430, 84], size: 98, top: '#edb846', bottom: '#edb846' },
    { text: 'ВЗЛЕТЕЛИ!', box: [74, 205, 530, 142], size: 146, top: '#edb846', bottom: '#edb846' },
  ] };
}

async function build(spec, script = renderer) {
  const folder = join(working, String(++count));
  await mkdir(folder);
  const layout = join(folder, 'input.json');
  await writeFile(layout, JSON.stringify(spec));
  const result = spawnSync(process.execPath, [script, 'build', layout, folder], { encoding: 'utf8' });
  if (result.error) throw result.error;
  return { ...result, folder };
}

function checkRender(result) {
  assert.equal(result.status, 0, result.stderr);
  return result.folder;
}

async function neonModule() {
  try {
    return await import('../scripts/neon.mjs');
  } catch (error) {
    if (error.code === 'ERR_MODULE_NOT_FOUND' && String(error.message).includes('neon.mjs')) {
      assert.fail('The neon renderer is not implemented yet');
    }
    throw error;
  }
}

function rgba(ctx, x, y) {
  return [...ctx.getImageData(x, y, 1, 1).data];
}

async function pixels(folder) {
  const image = await loadImage(join(folder, 'cover.jpg'));
  const ctx = createCanvas(width, height).getContext('2d');
  ctx.drawImage(image, 0, 0);
  return ctx;
}

async function proof(folder) {
  return JSON.parse(await readFile(join(folder, 'layout-check.json'), 'utf8'));
}

function channel(data, x, y, color) {
  return data[(y * width + x) * 4 + color];
}

function haloReach(before, after, box) {
  const [left, top, boxWidth, boxHeight] = box;
  const begin = Math.floor(left);
  const end = Math.ceil(left + boxWidth);
  let furthest = 0;
  for (let distance = 4; distance <= 45; distance++) {
    const edges = [begin - distance, end + distance].filter(x => x >= 0 && x < width);
    for (let y = Math.ceil(top + 6); y < top + boxHeight - 6; y += 2) {
      if (edges.some(x => channel(after, x, y, 0) - channel(before, x, y, 0) > 14)) {
        furthest = distance;
        break;
      }
    }
  }
  return furthest;
}

function median(values) {
  values.sort((left, right) => left - right);
  return values[Math.floor(values.length / 2)];
}

test('portrait_neon_falloff', async () => {
  const { drawPortraitNeon } = await neonModule();
  const subject = colorImage(200, 200, '#dbad86');
  const ctx = createCanvas(width, height).getContext('2d');
  drawPortraitNeon(ctx, subject, [400, 190, 200, 200], '#42cfff', 1);
  const near = rgba(ctx, 399, 290);
  const middle = rgba(ctx, 388, 290);
  const far = rgba(ctx, 372, 290);
  assert.ok(near[3] > middle[3] && middle[3] > far[3] && far[3] > 4,
    `expected a smoothly fading tail at 12 and 28 pixels, got ${near[3]}, ${middle[3]}, ${far[3]}`);
  assert.ok(middle[2] > middle[0] + 45, 'the tail retains the cyan of the scene');

  const empty = createCanvas(width, height).getContext('2d');
  drawPortraitNeon(empty, subject, [400, 190, 200, 200], '#42cfff', 0);
  assert.equal(rgba(empty, 399, 290)[3], 0);
  drawPortraitNeon(empty, subject, [-35, 40, 100, 100], '#42cfff', 1);
  assert.ok(rgba(empty, 70, 90)[3] > 10, 'an edge-cropped portrait still emits light');
  assert.equal(rgba(empty, 1260, 90)[3], 0, 'light does not wrap across the canvas');
});

test('neon portrait mode suppresses the hard outline while keeping the portrait pixels', async () => {
  const spec = fixture();
  spec.face.lighting = { style: 'neon', glow: 0, color: '#42cfff' };
  const withoutGlow = checkRender(await build(spec));
  const control = fixture();
  control.face.outline = 'off';
  const expected = checkRender(await build(control));
  const actualBytes = await readFile(join(withoutGlow, 'cover.jpg'));
  const expectedBytes = await readFile(join(expected, 'cover.jpg'));
  assert.ok(actualBytes.equals(expectedBytes), 'zero-strength neon must not draw a hard outline');

  spec.face.lighting.glow = 1;
  const actual = await pixels(checkRender(await build(spec)));
  const clean = await pixels(expected);
  assert.ok(rgba(actual, 780, 290)[2] > rgba(clean, 780, 290)[2] + 9,
    'the build command emits blue light outside the mask');
  assert.deepEqual(rgba(actual, 1000, 290), rgba(clean, 1000, 290));
});

test('legacy simple and multipart captions render byte-identically', { skip: !baseline }, async () => {
  for (const caption of [fixture().caption, runCaption()]) {
    const spec = { ...fixture(), caption };
    spec.face.outline = 'double';
    spec.face.lighting = { glow: .23, color: '#f5bc40', shadow: .16 };
    const current = checkRender(await build(spec));
    const old = checkRender(await build(spec, baseline));
    for (const filename of ['cover.jpg', 'layout-check.json']) {
      assert.ok((await readFile(join(current, filename))).equals(await readFile(join(old, filename))), filename);
    }
  }
});

test('caption_radius_uses_measured_height', async () => {
  const { captionGlowRadius, drawCaptionNeon } = await neonModule();
  assert.equal(typeof captionGlowRadius, 'function', 'there is no size-dependent radius yet');
  assert.deepEqual([20, 60, 110, 180].map(captionGlowRadius), [8, 18, 33, 40]);
  function isolatedReach(size) {
    const ctx = createCanvas(width, height).getContext('2d');
    ctx.font = size + 'px Arial';
    const ink = ctx.measureText('ННН');
    const inkHeight = ink.actualBoundingBoxAscent + ink.actualBoundingBoxDescent;
    drawCaptionNeon(ctx, [{
      text: 'ННН', font: ctx.font, transform: [1, 0, 0, 1, 450, 350], stroke: 12, inkHeight,
    }], '#ffc147');
    const top = 350 - ink.actualBoundingBoxAscent;
    for (let distance = 115; distance >= 4; distance--) {
      const row = ctx.getImageData(450, top - distance, Math.floor(ink.width), 1).data;
      if (row.some((value, index) => index % 4 === 3 && value >= 22)) return distance;
    }
    return 0;
  }
  const small = isolatedReach(60);
  const large = isolatedReach(140);
  assert.ok(small >= 4 && large > small + 5, `expected a wider halo, got ${small} and ${large}`);
});

test('caption_neon_preserves_ink', async () => {
  const spec = { ...fixture(), caption: runCaption() };
  const control = checkRender(await build(spec));
  spec.caption.neon = { color: '#ffc147' };
  const lit = checkRender(await build(spec));
  const before = (await pixels(control)).getImageData(0, 0, width, height).data;
  const after = (await pixels(lit)).getImageData(0, 0, width, height).data;
  const bounds = (await proof(control)).caption;
  assert.deepEqual((await proof(lit)).caption, bounds);
  assert.ok(bounds.every(box => haloReach(before, after, box) >= 4), 'each visible line emits light');
  const expectedInk = [237, 184, 70];
  for (const [left, top, boxWidth, boxHeight] of bounds) {
    const differences = [[], [], []];
    for (let y = Math.ceil(top + 2); y < top + boxHeight - 2; y += 2) {
      for (let x = Math.ceil(left + 2); x < left + boxWidth - 2; x += 2) {
        if (expectedInk.every((value, index) => Math.abs(channel(before, x, y, index) - value) <= 5)) {
          differences.forEach((list, index) =>
            list.push(Math.abs(channel(before, x, y, index) - channel(after, x, y, index))));
        }
      }
    }
    assert.ok(differences[0].length > 100, 'the fixture has enough opaque glyph pixels');
    assert.ok(differences.every(list => median(list) <= 5), 'the glow must not recolor the letter interiors');
  }
});

test('caption neon reaches both lines of a simple caption', async () => {
  const spec = fixture();
  const control = checkRender(await build(spec));
  spec.caption.neon = { color: '#ff9419' };
  const lit = checkRender(await build(spec));
  const before = (await pixels(control)).getImageData(0, 0, width, height).data;
  const after = (await pixels(lit)).getImageData(0, 0, width, height).data;
  assert.ok((await proof(lit)).caption.every(box => haloReach(before, after, box) >= 4),
    'every line, including the first one, must emit light');
});

test('glow_yields_locally_to_subject', async () => {
  const { attenuateNeon } = await neonModule();
  const { projectPolygon } = await import('../scripts/subject_visibility.mjs');
  assert.equal(typeof attenuateNeon, 'function', 'local neon protection is not implemented yet');
  const picture = { source: [360, 140, 400, 200], target: [100, 150, 800, 400] };
  const original = [[375, 155], [425, 155], [425, 185], [375, 185]];
  const projected = [[130, 180], [230, 180], [230, 240], [130, 240]];
  assert.deepEqual(projectPolygon(original, picture), projected);
  const light = colorImage(width, height, '#39c8ffe0').getContext('2d');
  const control = rgba(light, 490, 218)[3];
  attenuateNeon(light, [{ polygon: projected, bounds: picture.target }]);
  assert.ok(rgba(light, 179, 216)[3] <= 24, 'a protected story detail remains visible');
  assert.ok(Math.abs(rgba(light, 490, 218)[3] - control) <= 5, 'light remains away from the detail');

  const caption = colorImage(width, height, '#39c8ffe0').getContext('2d');
  const portrait = createCanvas(width, height);
  const ink = portrait.getContext('2d');
  ink.fillStyle = '#dbad86';
  ink.fillRect(870, 120, 100, 160);
  ink.fillRect(1020, 330, 70, 50);
  ink.fillRect(970, 420, 120, 50);
  attenuateNeon(caption, [], {
    image: portrait,
    boxes: [[820, 100, 180, 200], [1000, 310, 120, 100], null],
  });
  assert.ok(rgba(caption, 902, 180)[3] <= 24, 'caption light clears the visible head');
  assert.ok(rgba(caption, 1040, 350)[3] <= 24, 'caption light clears the visible gesture');
  assert.ok(Math.abs(rgba(caption, 830, 180)[3] - control) <= 5, 'empty area inside the head box stays lit');
  assert.ok(Math.abs(rgba(caption, 1020, 440)[3] - control) <= 5, 'unmarked portrait area stays lit');
});

test('portrait halo yields to a protected detail at the silhouette edge', async () => {
  const spec = fixture();
  spec.face.lighting = { style: 'neon', glow: 1, color: '#42cfff' };
  spec.scene.protected = [
    { id: 'wing', polygon: [[792, 192], [798, 192], [798, 248], [792, 248]] },
  ];
  const folder = checkRender(await build(spec));
  assert.equal((await proof(folder)).subjects[0].valid, true);
  const finished = await pixels(folder);
  assert.ok(rgba(finished, 790, 367)[2] > rgba(finished, 795, 218)[2] + 8,
    'the same glow remains farther along the silhouette, away from the wing');
});

test('soft corner light fades locally and each corner has its own color and intensity', async () => {
  const normal = fixture();
  const lit = fixture();
  lit.look.cornerGlow = [
    { corner: 'top-left', color: '#63ddff', strength: .32 },
    { corner: 'bottom-left', color: '#ff6850', strength: .15 },
  ];
  const before = await pixels(checkRender(await build(normal)));
  const after = await pixels(checkRender(await build(lit)));
  const delta = (x, y) => rgba(after, x, y).map((value, i) => value - rgba(before, x, y)[i]);

  const [red, , blue] = delta(14, 18);
  const middleBlue = delta(85, 55)[2];
  const [lowerRed, , lowerBlue] = delta(14, 700);
  assert.ok(blue > 30 && blue > red + 15, 'the first corner adds colored light over the vignette');
  assert.ok(middleBlue > 7 && blue > middleBlue + 12, 'the light fades away from the corner');
  assert.ok(lowerRed > 12 && lowerRed > lowerBlue + 8 && lowerRed < blue,
    'the second corner uses a different, weaker light');
  for (const point of [[245, 20], [1266, 18], [1266, 700], [1000, 250]]) {
    assert.ok(delta(...point).every(value => Math.abs(value) <= 3), 'pixels outside the light stay unchanged');
  }
});

test('corner light fades over a protected part of the game scene', async () => {
  const lit = fixture();
  lit.look.cornerGlow = [{ corner: 'top-left', color: '#63ddff', strength: .32 }];
  const masked = structuredClone(lit);
  masked.scene.protected = [
    { id: 'wing', polygon: [[22, 23], [72, 23], [72, 75], [22, 75]] },
  ];
  const plain = await pixels(checkRender(await build(fixture())));
  const unmasked = await pixels(checkRender(await build(lit)));
  const folder = checkRender(await build(masked));
  const actual = await pixels(folder);
  const blue = (image, x, y) => rgba(image, x, y)[2];
  assert.equal((await proof(folder)).subjects[0].valid, true);
  assert.ok(blue(unmasked, 45, 50) - blue(actual, 45, 50) > 18, 'the protected part receives less light');
  assert.ok(Math.abs(blue(actual, 45, 50) - blue(plain, 45, 50)) <= 5, 'the protected colors remain visible');
  assert.ok(blue(actual, 105, 50) - blue(plain, 105, 50) > 7, 'light remains beside the part');
});

test('disabled corner light is byte-identical to the vignette-only cover', async () => {
  const expected = await readFile(join(checkRender(await build(fixture())), 'cover.jpg'));
  for (const cornerGlow of [[], [{ corner: 'top-right', color: '#63ddff', strength: 0 }]]) {
    const spec = fixture();
    spec.look.cornerGlow = cornerGlow;
    const folder = checkRender(await build(spec));
    assert.deepEqual(await readFile(join(folder, 'cover.jpg')), expected);
  }
});

test('corner light rejects unknown, duplicate or excessive corners and invalid strength or color', async () => {
  const first = { corner: 'top-left', color: '#63ddff', strength: .24 };
  for (const [cornerGlow, message] of [
    [first, /Corner glow must be an array/],
    [[first, { ...first, corner: 'top-right' }, { ...first, corner: 'bottom-left' }], /at most two/],
    [[first, first], /each corner only once/],
    [[{ ...first, corner: 'middle-left' }], /Unknown corner/],
    [[{ ...first, strength: -.1 }], /Corner glow strength must be between 0 and 1/],
    [[{ ...first, color: 'blue' }], /#RRGGBB/],
  ]) {
    const spec = fixture();
    spec.look.cornerGlow = cornerGlow;
    const result = await build(spec);
    assert.equal(result.status, 1);
    assert.match(result.stderr, message);
  }
});

test('cropped duplicate detail protects only inside its placed frame', async () => {
  const { attenuateNeon } = await neonModule();
  const { protectedPolygons } = await import('../scripts/subject_visibility.mjs');
  const light = colorImage(width, height, '#39c8ffe0').getContext('2d');
  const picture = createCanvas(200, 100);
  const parts = [{ id: 'wing', polygon: [[30, 25], [80, 25], [80, 55], [30, 55]] }];
  const masks = protectedPolygons([
    { image: picture, parts, placement: { source: [0, 0, 200, 100], target: [500, 300, 400, 200] } },
    { image: picture, parts, placement: { source: [50, 10, 120, 80], target: [200, 150, 240, 160] } },
  ]);
  attenuateNeon(light, masks);
  assert.ok(rgba(light, 170, 205)[3] >= 219, 'there is no detail at this point outside the crop');
  assert.ok(rgba(light, 230, 205)[3] <= 24, 'the visible part of the detail is protected');
  assert.ok(rgba(light, 608, 374)[3] <= 24, 'the complete view of the same subject is protected');
});

test('solid_overlap_still_fails', async () => {
  const spec = fixture();
  spec.face.lighting = { style: 'neon', glow: 1, color: '#42cfff' };
  spec.caption.neon = { color: '#42cfff' };
  spec.scene.protected = [
    { id: 'machine', polygon: [[920, 180], [965, 180], [965, 221], [920, 221]] },
  ];
  const result = await build(spec);
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Protected subject is cropped or covered: machine/);
  assert.ok((await readFile(join(result.folder, 'subject-check.jpg'))).length > 1000);
});

test('duration badge checks still reject a real overlap with neon enabled', async () => {
  const normal = fixture();
  normal.face.lighting = { style: 'neon', glow: .65, color: '#ffc147' };
  normal.caption.neon = {};
  const collision = {
    ...normal, caption: { text: 'ТЕСТ', box: [1020, 615, 220, 88], size: 72, neon: {} },
  };
  for (const [spec, status] of [[normal, 0], [collision, 1]]) {
    const cover = checkRender(await build(spec));
    const imagePath = join(cover, 'cover.jpg');
    const image = await loadImage(imagePath);
    assert.deepEqual([image.width, image.height], [1280, 720]);
    const input = join(cover, 'duration-input.json');
    const preview = join(cover, 'duration-preview.jpg');
    await writeFile(input, JSON.stringify([{ image: imagePath, layout: await proof(cover), duration: '28:31' }]));
    const result = spawnSync(process.execPath, [renderer, 'duration-check', input, preview], { encoding: 'utf8' });
    if (result.error) throw result.error;
    assert.equal(result.status, status, result.stderr);
    if (status) assert.match(result.stderr, /caption overlaps the duration badge margin/);
    assert.ok((await readFile(preview)).length > 1000, 'a visible proof is saved even when validation fails');
  }
});
