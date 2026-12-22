import { indexedMask, maskPalette } from './mask-palette';
import { paintBodyPose } from './openpose';

type Point = [number, number];
export interface OverlayResult {
  mask?: { data: string };
  items?: {
    bbox_xywh?: [number, number, number, number];
    text?: string;
    label?: string;
    side?: string;
    kpts_xy?: Point[];
    kpts_score?: number[];
  }[];
}

const COLORS: Record<string, string> = {
  objects: '#5af8bd',
  body: '#ffcc55',
  hands: '#ff83cd',
  text: '#7bc9ff',
  segments: '#b69bff',
  highlight: '#ff915c',
};
const HAND = [1, 5, 9, 13, 17].flatMap((i) => [
  [0, i],
  [i, i + 1],
  [i + 1, i + 2],
  [i + 2, i + 3],
]);

// The fallback's readback and composite run synchronously after decode. All
// layers can share this scratch surface, including masks of different sizes.
let maskPixels: CanvasRenderingContext2D | null = null;

async function paintMask(ctx: CanvasRenderingContext2D, data: string, model: string) {
  if (!data?.startsWith('data:image/png;base64,')) return;
  const indexed = typeof createImageBitmap === 'function' && indexedMask(data, model);
  if (indexed) {
    const image = await createImageBitmap(indexed);
    try {
      ctx.drawImage(image, 0, 0, ctx.canvas.width, ctx.canvas.height);
    } finally {
      image.close();
    }
    return;
  }
  // Other PNG encodings use the decoded red channel as the instance ID.
  const image = new Image();
  image.src = data;
  await image.decode();
  const pixels = (maskPixels ??= document
    .createElement('canvas')
    .getContext('2d', { willReadFrequently: true }));
  if (!pixels) return;
  const mask = pixels.canvas;
  if (mask.width !== image.width) mask.width = image.width;
  if (mask.height !== image.height) mask.height = image.height;
  pixels.clearRect(0, 0, mask.width, mask.height);
  pixels.drawImage(image, 0, 0);
  const bitmap = pixels.getImageData(0, 0, mask.width, mask.height);
  const colors = maskPalette(model).pixels;
  const rgba = new Uint32Array(bitmap.data.buffer, bitmap.data.byteOffset, bitmap.data.length / 4);
  for (let i = 0; i < rgba.length; i++) rgba[i] = colors[bitmap.data[i * 4]];
  pixels.putImageData(bitmap, 0, 0);
  ctx.drawImage(mask, 0, 0, ctx.canvas.width, ctx.canvas.height);
}

export async function paint(ctx: CanvasRenderingContext2D, model: string, result: OverlayResult) {
  if (result.mask) await paintMask(ctx, result.mask.data, model);
  paintItems(ctx, model, result);
}

export function paintItems(ctx: CanvasRenderingContext2D, model: string, result: OverlayResult) {
  const { width, height } = ctx.canvas;
  const color = COLORS[model] ?? '#fff';
  ctx.strokeStyle = color;
  ctx.lineWidth = Math.max(2, width / 350);
  const font = Math.max(14, Math.round(width / 45));
  ctx.font = `600 ${font}px system-ui`;
  for (const item of result.items ?? []) {
    if (item.bbox_xywh && model !== 'body') {
      const [x, y, w, h] = item.bbox_xywh;
      ctx.strokeRect(x * width, y * height, w * width, h * height);
      const label = item.text ?? item.label ?? item.side;
      if (label) {
        const top = Math.max(0, y * height - font - 5);
        ctx.fillStyle = '#111c';
        ctx.fillRect(x * width, top, ctx.measureText(label).width + 8, font + 5);
        ctx.fillStyle = color;
        ctx.fillText(label, x * width + 4, top + font);
      }
    }
    const points = (item.kpts_xy ?? []).map(([x, y], i): Point | null =>
      (item.kpts_score?.[i] ?? 1) >= 0.5 ? [x * width, y * height] : null
    );
    if (!points.length) continue;
    if (model === 'body') {
      paintBodyPose(ctx, points);
      continue;
    }
    ctx.fillStyle = color;
    for (const [a, b] of HAND) {
      const start = points[a],
        end = points[b];
      if (!start || !end) continue;
      ctx.beginPath();
      ctx.moveTo(...start);
      ctx.lineTo(...end);
      ctx.stroke();
    }
    for (const point of points) {
      if (!point) continue;
      ctx.beginPath();
      ctx.arc(...point, ctx.lineWidth * 1.5, 0, 2 * Math.PI);
      ctx.fill();
    }
  }
}
