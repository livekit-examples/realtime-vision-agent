import assert from 'node:assert/strict';
import test from 'node:test';
import { paintBodyPose } from '../components/app/vision/openpose.ts';

function canvas() {
  const joints = [],
    limbs = [];
  return {
    canvas: { width: 640 },
    joints,
    limbs,
    save() {},
    restore() {},
    beginPath() {},
    fill() {},
    arc(x, y) {
      joints.push({ x, y, color: this.fillStyle });
    },
    ellipse(x, y, length, radius, angle) {
      limbs.push({ x, y, length, radius, angle, color: this.fillStyle, alpha: this.globalAlpha });
    },
  };
}

test('maps COCO sides to OpenPose colors and connects limbs through the shoulder midpoint', () => {
  const coco = Array.from({ length: 17 }, (_, i) => [i * 10, i * 20]);
  const ctx = canvas();
  paintBodyPose(ctx, coco);
  assert.equal(ctx.joints.length, 18);
  assert.equal(ctx.limbs.length, 17);
  assert.deepEqual(ctx.joints[1], { x: 55, y: 110, color: '#ff5500' });
  assert.deepEqual(ctx.joints[2], { x: 60, y: 120, color: '#ffaa00' });
  assert.deepEqual(ctx.joints[5], { x: 50, y: 100, color: '#55ff00' });
  assert.deepEqual(ctx.joints[8], { x: 120, y: 240, color: '#00ffaa' });
  assert.deepEqual(ctx.joints[11], { x: 110, y: 220, color: '#0055ff' });
  assert.equal(ctx.limbs[0].color, '#ff0000');
  assert.equal(ctx.limbs[0].alpha, 0.6);
  assert.equal(ctx.limbs[0].x, 57.5);
});

test('omits the derived neck and connected limbs when a shoulder is hidden', () => {
  const coco = Array.from({ length: 17 }, (_, i) => [i * 10, i * 20]);
  coco[5] = null;
  const ctx = canvas();
  paintBodyPose(ctx, coco);
  assert.equal(ctx.joints.length, 16);
  assert.equal(ctx.limbs.length, 11);
  assert.ok(!ctx.joints.some(({ color }) => color === '#ff5500'));
  for (const color of ['#ff0000', '#ff5500', '#aaff00', '#00ff00', '#00ffff', '#0000ff'])
    assert.ok(!ctx.limbs.some((limb) => limb.color === color));
});
