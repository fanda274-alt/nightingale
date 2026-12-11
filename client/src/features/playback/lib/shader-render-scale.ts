/**
 * Resolution for full-screen shader backgrounds.
 *
 * The procedural backgrounds are soft (noise, gradients, glow) and run every
 * fragment of a full-window quad 60 times a second, which an integrated GPU
 * (e.g. Intel UHD 730) cannot keep up with at 1080p or 1440p next to video
 * decode and the HUD. They render into a buffer of at most ~720p worth of
 * pixels and the browser upscales it; small windows keep full resolution.
 * The shaders use UVs only (no gl_FragCoord), so the image is the same, just
 * softer.
 */

/** 1280 × 720 pixels. */
export const SHADER_PIXEL_BUDGET = 1280 * 720;

/** Never go blurrier than half resolution. */
export const MIN_SHADER_RENDER_SCALE = 0.5;

/** Canvas pixel ratio for a shader filling `width` × `height` CSS pixels. */
export function shaderRenderScale(width: number, height: number): number {
  const area = width * height;
  if (!Number.isFinite(area) || area <= SHADER_PIXEL_BUDGET) {
    return 1;
  }
  const scale = Math.sqrt(SHADER_PIXEL_BUDGET / area);
  // Round to 1/20 steps so small window resizes don't reallocate the buffer.
  return Math.max(MIN_SHADER_RENDER_SCALE, Math.floor(scale * 20) / 20);
}
