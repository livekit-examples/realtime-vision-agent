type Point = [number, number];

// OpenPose's COCO-18 order, mapped from the model's COCO-17 joints.
// The neck (index 1) is the midpoint of two visible shoulders.
const JOINTS = [0, -1, 6, 8, 10, 5, 7, 9, 12, 14, 16, 11, 13, 15, 2, 1, 4, 3];
const LIMBS = [
  [1, 2],
  [1, 5],
  [2, 3],
  [3, 4],
  [5, 6],
  [6, 7],
  [1, 8],
  [8, 9],
  [9, 10],
  [1, 11],
  [11, 12],
  [12, 13],
  [1, 0],
  [0, 14],
  [14, 16],
  [0, 15],
  [15, 17],
];
// The rainbow palette used by the OpenPose body visualization.
const COLORS = [
  '#ff0000',
  '#ff5500',
  '#ffaa00',
  '#ffff00',
  '#aaff00',
  '#55ff00',
  '#00ff00',
  '#00ff55',
  '#00ffaa',
  '#00ffff',
  '#00aaff',
  '#0055ff',
  '#0000ff',
  '#5500ff',
  '#aa00ff',
  '#ff00ff',
  '#ff00aa',
  '#ff0055',
];

export function paintBodyPose(ctx: CanvasRenderingContext2D, coco: (Point | null)[]) {
  const points = JOINTS.map((index) => coco[index] ?? null);
  const left = coco[5],
    right = coco[6];
  if (left && right) points[1] = [(left[0] + right[0]) / 2, (left[1] + right[1]) / 2];
  const radius = Math.max(2, ctx.canvas.width / 160);
  ctx.save();
  ctx.globalAlpha = 0.6;
  for (const [index, [a, b]] of LIMBS.entries()) {
    const start = points[a],
      end = points[b];
    if (!start || !end) continue;
    const dx = end[0] - start[0],
      dy = end[1] - start[1];
    const length = Math.hypot(dx, dy);
    if (!length) continue;
    ctx.fillStyle = COLORS[index];
    ctx.beginPath();
    ctx.ellipse(
      (start[0] + end[0]) / 2,
      (start[1] + end[1]) / 2,
      length / 2,
      radius,
      Math.atan2(dy, dx),
      0,
      2 * Math.PI
    );
    ctx.fill();
  }
  ctx.globalAlpha = 1;
  for (const [index, point] of points.entries()) {
    if (!point) continue;
    ctx.fillStyle = COLORS[index];
    ctx.beginPath();
    ctx.arc(...point, radius, 0, 2 * Math.PI);
    ctx.fill();
  }
  ctx.restore();
}
