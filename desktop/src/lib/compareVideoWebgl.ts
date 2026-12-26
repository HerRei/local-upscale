/**
 * Minimal GPU WebGL renderer for single-video Compare & Preview playback.
 *
 * Uploads the combined video element into one GPU texture per decoded frame
 * (avoiding Canvas2D CPU readbacks and stagingCanvas double-copies), then crops
 * either one slot or two split slots in a single fragment pass. Dragging the
 * divider or holding Before/After updates one uniform and draws two triangles
 * without re-uploading the video texture or triggering CSS clip-path compositing.
 */

export interface VideoSlotRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export type WebglUploadResult = 'ok' | 'not-ready' | 'error';

export interface CompareWebglRenderer {
  readonly lost: boolean;
  readonly failed: boolean;
  upload(video: HTMLVideoElement): WebglUploadResult;
  draw(
    targetWidth: number,
    targetHeight: number,
    slot0: VideoSlotRect,
    slot1: VideoSlotRect | null,
    sourceFrame: { width: number; height: number },
    split: number,
  ): boolean;
  destroy(): void;
}

const VERT_SRC = `
attribute vec2 a_pos;
varying vec2 v_uv;
void main() {
  v_uv = vec2(a_pos.x * 0.5 + 0.5, 0.5 - a_pos.y * 0.5);
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`;

const FRAG_SRC = `
precision mediump float;
uniform sampler2D u_tex;
uniform vec4 u_slot0;
uniform vec4 u_slot1;
uniform float u_split;
varying vec2 v_uv;
void main() {
  vec4 rect = v_uv.x < u_split ? u_slot0 : u_slot1;
  vec2 uv = rect.xy + v_uv * rect.zw;
  gl_FragColor = texture2D(u_tex, uv);
}
`;

function compileShader(
  gl: WebGLRenderingContext,
  type: number,
  source: string,
): WebGLShader | null {
  const shader = gl.createShader(type);
  if (!shader) return null;
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    gl.deleteShader(shader);
    return null;
  }
  return shader;
}

export function isAppleWebKit(): boolean {
  if (typeof navigator === 'undefined') return false;
  const ua = navigator.userAgent || '';
  const platform = navigator.platform || '';
  // In macOS WKWebView / Safari, WebGL `texSubImage2D(HTMLVideoElement)` performs a ~30 ms
  // synchronous CPU YUV->RGBA readback per frame, whereas CoreGraphics/Metal-backed 2D
  // `ctx.drawImage(video, ...)` blits the decoded IOSurface directly on the GPU in ~0.05 ms.
  // The platform names the system when it is known: WebKit on Linux can send a Macintosh user
  // agent (Playwright's does) but decodes video through GStreamer, where two `drawImage(video)`
  // calls in a row can land on different frames, so it needs the single-copy path.
  const applePlatform = platform
    ? /^(Mac|iPhone|iPad|iPod)/i.test(platform)
    : /Macintosh|Mac OS X|iPhone|iPad/i.test(ua);
  return (
    /AppleWebKit/i.test(ua) &&
    !/Chrome\/|Chromium\/|Edg\/|OPR\//i.test(ua) &&
    !/jsdom/i.test(ua) &&
    applePlatform
  );
}

function createAppleIosurfaceRenderer(canvas: HTMLCanvasElement): CompareWebglRenderer | null {
  let ctx: CanvasRenderingContext2D | null = canvas.getContext('2d', { alpha: false });
  if (!ctx || typeof ctx.drawImage !== 'function') return null;

  // Stack a second GPU-composited 2D canvas for slot 1 and clip it via CSS `clip-path`.
  // Each slot is blitted from the video's IOSurface only once per decoded video frame
  // (`upload()`), so dragging the left-right split divider at 120 Hz updates pure
  // CoreAnimation layer clipping in ~0.002 ms with zero `drawImage(video)` IPC calls.
  const overlayCanvas = canvas.ownerDocument.createElement('canvas');
  overlayCanvas.setAttribute('aria-hidden', 'true');
  let overlayCtx: CanvasRenderingContext2D | null = overlayCanvas.getContext('2d', {
    alpha: false,
  });
  if (!overlayCtx || typeof overlayCtx.drawImage !== 'function') return null;
  canvas.after(overlayCanvas);

  // Off-DOM staging canvas so a two-slot split reads `currentVideo` once per decoded frame.
  // Two consecutive `drawImage(currentVideo, ...)` calls can land on different AVPlayer frames
  // under load on macOS WebKit, causing a 1-frame left/right desync.
  let stagingCanvas: HTMLCanvasElement | null = null;
  let stagingCtx: CanvasRenderingContext2D | null = null;

  let currentVideo: HTMLVideoElement | null = null;
  let frameRevision = 0;
  let lastDrawnRevision = -1;
  let lastW = 0;
  let lastH = 0;
  let lastSlotKey = '';
  let lastOverlayVisible: boolean | null = null;
  let lastClipPath = '';
  let uploadFailed = false;
  let destroyed = false;

  return {
    get lost() {
      return destroyed;
    },
    get failed() {
      return uploadFailed;
    },
    upload(video: HTMLVideoElement): WebglUploadResult {
      if (destroyed || uploadFailed) return 'error';
      if (video.readyState < 2 || video.videoWidth <= 0 || video.videoHeight <= 0) {
        return 'not-ready';
      }
      currentVideo = video;
      frameRevision += 1;
      return 'ok';
    },
    draw(
      targetWidth: number,
      targetHeight: number,
      slot0: VideoSlotRect,
      slot1: VideoSlotRect | null,
      _sourceFrame: { width: number; height: number },
      split: number,
    ): boolean {
      if (
        !currentVideo ||
        currentVideo.readyState < 2 ||
        destroyed ||
        uploadFailed ||
        !ctx ||
        !overlayCtx
      ) {
        return false;
      }
      if (!overlayCanvas.isConnected && canvas.isConnected) {
        canvas.after(overlayCanvas);
      }
      const w = Math.max(1, Math.round(targetWidth));
      const h = Math.max(1, Math.round(targetHeight));
      const effectiveSplit = slot1 ? Math.max(0, Math.min(1, split)) : 1;
      const showOverlay = Boolean(slot1) && effectiveSplit < 1;
      if (lastOverlayVisible !== showOverlay) {
        overlayCanvas.style.display = showOverlay ? 'block' : 'none';
        lastOverlayVisible = showOverlay;
      }
      if (showOverlay) {
        const pct = effectiveSplit * 100;
        const nextClip = pct <= 0 ? 'none' : `inset(0 0 0 ${pct}%)`;
        if (lastClipPath !== nextClip) {
          overlayCanvas.style.clipPath = nextClip;
          lastClipPath = nextClip;
        }
      }

      const slotKey = `${slot0.x},${slot0.y},${slot0.width},${slot0.height}|${
        slot1 ? `${slot1.x},${slot1.y},${slot1.width},${slot1.height}` : ''
      }`;
      if (
        frameRevision === lastDrawnRevision &&
        w === lastW &&
        h === lastH &&
        slotKey === lastSlotKey
      ) {
        return true;
      }

      if (canvas.width !== w) canvas.width = w;
      if (canvas.height !== h) canvas.height = h;
      if (slot1) {
        if (overlayCanvas.width !== w) overlayCanvas.width = w;
        if (overlayCanvas.height !== h) overlayCanvas.height = h;
      }
      try {
        let source: CanvasImageSource = currentVideo;
        if (slot1) {
          if (!stagingCanvas) {
            stagingCanvas = canvas.ownerDocument.createElement('canvas');
            stagingCtx = stagingCanvas.getContext('2d', { alpha: false });
          }
          const sw = Math.max(1, currentVideo.videoWidth);
          const sh = Math.max(1, currentVideo.videoHeight);
          if (stagingCanvas && stagingCtx) {
            if (stagingCanvas.width !== sw) stagingCanvas.width = sw;
            if (stagingCanvas.height !== sh) stagingCanvas.height = sh;
            stagingCtx.drawImage(currentVideo, 0, 0, sw, sh);
            source = stagingCanvas;
          }
        }
        ctx.drawImage(source, slot0.x, slot0.y, slot0.width, slot0.height, 0, 0, w, h);
        if (slot1) {
          overlayCtx.drawImage(source, slot1.x, slot1.y, slot1.width, slot1.height, 0, 0, w, h);
        }
        lastDrawnRevision = frameRevision;
        lastW = w;
        lastH = h;
        lastSlotKey = slotKey;
        return true;
      } catch (error) {
        console.warn('LocalSR: IOSurface video draw failed:', error);
        uploadFailed = true;
        return false;
      }
    },
    destroy(): void {
      destroyed = true;
      overlayCanvas.remove();
      currentVideo = null;
      ctx = null;
      overlayCtx = null;
      stagingCanvas = null;
      stagingCtx = null;
    },
  };
}

export function createCompareWebglRenderer(
  canvas: HTMLCanvasElement,
  onContextLost?: () => void,
): CompareWebglRenderer | null {
  if (isAppleWebKit()) {
    const iosurface = createAppleIosurfaceRenderer(canvas);
    if (iosurface) return iosurface;
  }
  // preserveDrawingBuffer prevents compositor repaints from clearing a paused frame.
  const attrs: WebGLContextAttributes = {
    alpha: false,
    antialias: false,
    depth: false,
    stencil: false,
    preserveDrawingBuffer: true,
    powerPreference: 'high-performance',
  };
  let gl: WebGLRenderingContext | null = null;
  try {
    gl =
      (canvas.getContext('webgl2', attrs) as WebGLRenderingContext | null) ??
      (canvas.getContext('webgl', attrs) as WebGLRenderingContext | null);
  } catch (error) {
    console.warn('LocalSR: WebGL context creation failed:', error);
    return null;
  }
  if (!gl || typeof gl.createShader !== 'function') return null;

  const vert = compileShader(gl, gl.VERTEX_SHADER, VERT_SRC);
  const frag = compileShader(gl, gl.FRAGMENT_SHADER, FRAG_SRC);
  if (!vert || !frag) {
    if (vert) gl.deleteShader(vert);
    if (frag) gl.deleteShader(frag);
    return null;
  }
  const program = gl.createProgram();
  if (!program) {
    gl.deleteShader(vert);
    gl.deleteShader(frag);
    return null;
  }
  gl.attachShader(program, vert);
  gl.attachShader(program, frag);
  gl.linkProgram(program);
  gl.deleteShader(vert);
  gl.deleteShader(frag);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    gl.deleteProgram(program);
    return null;
  }

  const buffer = gl.createBuffer();
  const texture = gl.createTexture();
  if (!buffer || !texture) {
    if (buffer) gl.deleteBuffer(buffer);
    if (texture) gl.deleteTexture(texture);
    gl.deleteProgram(program);
    return null;
  }

  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  const aPos = gl.getAttribLocation(program, 'a_pos');
  gl.enableVertexAttribArray(aPos);
  gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);

  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

  const uTex = gl.getUniformLocation(program, 'u_tex');
  const uSlot0 = gl.getUniformLocation(program, 'u_slot0');
  const uSlot1 = gl.getUniformLocation(program, 'u_slot1');
  const uSplit = gl.getUniformLocation(program, 'u_split');
  gl.uniform1i(uTex, 0);

  let hasTexture = false;
  let texWidth = 0;
  let texHeight = 0;
  let contextLost = false;
  let uploadFailed = false;
  let destroyed = false;
  const onLost = (event: Event) => {
    event.preventDefault();
    contextLost = true;
    hasTexture = false;
    texWidth = 0;
    texHeight = 0;
    if (!destroyed) onContextLost?.();
  };
  canvas.addEventListener('webglcontextlost', onLost);

  return {
    get lost() {
      return destroyed || contextLost || gl.isContextLost();
    },
    get failed() {
      return uploadFailed;
    },
    upload(video: HTMLVideoElement): WebglUploadResult {
      if (destroyed || uploadFailed || contextLost || gl.isContextLost()) return 'error';
      if (video.readyState < 2 || video.videoWidth <= 0 || video.videoHeight <= 0) {
        return 'not-ready';
      }
      try {
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, texture);
        if (hasTexture && texWidth === video.videoWidth && texHeight === video.videoHeight) {
          gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gl.RGBA, gl.UNSIGNED_BYTE, video);
          return 'ok';
        }
        // Only check gl.getError() on initial texture allocation; calling getError() per frame
        // forces a synchronous CPU-GPU pipeline stall on multi-process WebViews.
        while (gl.getError() !== gl.NO_ERROR) {
          // drain
        }
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, video);
        const err = gl.getError();
        if (err !== gl.NO_ERROR) {
          console.warn(`LocalSR: WebGL video texture upload error 0x${err.toString(16)}`);
          uploadFailed = true;
          hasTexture = false;
          texWidth = 0;
          texHeight = 0;
          return 'error';
        }
        texWidth = video.videoWidth;
        texHeight = video.videoHeight;
        hasTexture = true;
        return 'ok';
      } catch (error) {
        console.warn('LocalSR: WebGL video texture upload threw, falling back to 2D:', error);
        uploadFailed = true;
        hasTexture = false;
        texWidth = 0;
        texHeight = 0;
        return 'error';
      }
    },
    draw(
      targetWidth: number,
      targetHeight: number,
      slot0: VideoSlotRect,
      slot1: VideoSlotRect | null,
      sourceFrame: { width: number; height: number },
      split: number,
    ): boolean {
      if (!hasTexture || destroyed || uploadFailed || contextLost || gl.isContextLost()) {
        return false;
      }
      const w = Math.max(1, Math.round(targetWidth));
      const h = Math.max(1, Math.round(targetHeight));
      if (canvas.width !== w) canvas.width = w;
      if (canvas.height !== h) canvas.height = h;
      const fw = Math.max(1, sourceFrame.width);
      const fh = Math.max(1, sourceFrame.height);
      const s0x = slot0.x / fw;
      const s0y = slot0.y / fh;
      const s0w = slot0.width / fw;
      const s0h = slot0.height / fh;
      const s1 = slot1 ?? slot0;
      const s1x = s1.x / fw;
      const s1y = s1.y / fh;
      const s1w = s1.width / fw;
      const s1h = s1.height / fh;

      gl.viewport(0, 0, w, h);
      gl.useProgram(program);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, texture);
      gl.uniform4f(uSlot0, s0x, s0y, s0w, s0h);
      gl.uniform4f(uSlot1, s1x, s1y, s1w, s1h);
      gl.uniform1f(uSplit, slot1 ? Math.max(0, Math.min(1, split)) : 2.0);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      return true;
    },
    destroy(): void {
      if (destroyed) return;
      destroyed = true;
      canvas.removeEventListener('webglcontextlost', onLost);
      if (!gl.isContextLost()) {
        gl.deleteTexture(texture);
        gl.deleteBuffer(buffer);
        gl.deleteProgram(program);
        gl.getExtension('WEBGL_lose_context')?.loseContext();
      }
      hasTexture = false;
      texWidth = 0;
      texHeight = 0;
    },
  };
}
