/*!
 * 智枢 · 摄像头手势控制（纯前端，视频不出本机）
 *
 * 组成：
 *   SwipeDetector    —— 纯判定逻辑（滑动窗口 + 防抖 + 冷却），零依赖、可单测
 *   GestureController —— 摄像头 + MediaPipe Hands + Canvas 渲染
 *
 * 设计取舍：
 *   * 只有调用 start() 才会申请摄像头权限，stop() 立刻 stop 掉所有 track 并关闭模型；
 *   * 判定只用「手掌基部（中指 MCP, 21 点里的第 9 点）的横向位移」，纵向抖动不参与；
 *   * 摄像头画面镜像显示（像照镜子），因此判定用 (1 - x)；
 *   * 模型走 CDN 懒加载，加载失败就停止摄像头并回调错误，不留半开状态。
 */

(function (root) {
  'use strict';

  var DEFAULT_OPTIONS = {
    minRatio: 1 / 3, // 水平位移至少占画面宽度的 1/3
    maxMs: 500, // 这个位移必须在 500ms 内完成
    minMs: 40, // 太快（同一帧抖动）不算
    cooldownMs: 2000, // 两次触发之间的冷却
  };

  function SwipeDetector(options) {
    var cfg = Object.assign({}, DEFAULT_OPTIONS, options || {});
    this.cfg = cfg;
    this.samples = [];
    this.lastTriggerAt = -Infinity;
    this.lastDirection = null;
  }

  SwipeDetector.prototype.reset = function () {
    this.samples = [];
  };

  /**
   * 喂一个采样点。
   * 判定条件：最近 `maxMs`(默认 500ms) 内的水平位移达到画面宽度的 `minRatio`(默认 1/3)，
   * 等价于平均速度 ≥ 画面宽度 0.67 倍/秒；之后进入 `cooldownMs` 冷却。
   * @param {{x:number, y:number, t:number, width:number}} sample  x 为镜像后的归一化坐标 0..1
   * @returns {{direction:'left'|'right', distance:number, duration:number, ratio:number}|null}
   */
  SwipeDetector.prototype.push = function (sample) {
    var cfg = this.cfg;
    if (!sample || typeof sample.x !== 'number' || typeof sample.t !== 'number') return null;

    var width = sample.width > 0 ? sample.width : 1;
    this.samples.push({ x: sample.x, t: sample.t });

    // 滑动窗口 = 最多 maxMs 内的采样：判定看的是「最近这 500ms 划了多远」，
    // 这样既不会用很久以前的漂移当位移，也不会让采样点无限堆积。
    var cutoff = sample.t - cfg.maxMs;
    while (this.samples.length && this.samples[0].t < cutoff) this.samples.shift();

    if (sample.t - this.lastTriggerAt < cfg.cooldownMs) {
      return null; // 冷却中：继续采样但不判定
    }

    var first = this.samples[0];
    if (!first || first === this.samples[this.samples.length - 1]) return null;

    var duration = sample.t - first.t;
    if (duration < cfg.minMs || duration > cfg.maxMs) return null;

    var dx = sample.x - first.x; // 像素比（归一化坐标差）
    var distance = Math.abs(dx) * width;
    var ratio = Math.abs(dx);
    if (ratio < cfg.minRatio) return null;

    var direction = dx < 0 ? 'left' : 'right';
    this.lastTriggerAt = sample.t;
    this.lastDirection = direction;
    this.samples = [];
    return { direction: direction, distance: Math.round(distance), duration: Math.round(duration), ratio: ratio };
  };

  /** 手离开画面时调用：清窗口，但不影响冷却计时。 */
  SwipeDetector.prototype.lost = function () {
    this.reset();
  };

  var HAND_CONNECTIONS = [
    [0, 1], [1, 2], [2, 3], [3, 4],
    [0, 5], [5, 6], [6, 7], [7, 8],
    [5, 9], [9, 10], [10, 11], [11, 12],
    [9, 13], [13, 14], [14, 15], [15, 16],
    [13, 17], [17, 18], [18, 19], [19, 20],
    [0, 17],
  ];

  var DEFAULT_MODEL_URL = 'https://cdn.jsdelivr.net/npm/@mediapipe/hands@0.4.1675469240/hands.js';

  /**
   * @param {{video:HTMLVideoElement, canvas:HTMLCanvasElement,
   *          onSwipe?:(info)=>void, onState?:(state:string, detail?:object)=>void,
   *          onError?:(message:string)=>void, detector?:SwipeDetector,
   *          modelUrl?:string, enableDraw?:boolean}} options
   */
  function GestureController(options) {
    this.video = options.video;
    this.canvas = options.canvas;
    this.ctx = this.canvas ? this.canvas.getContext('2d') : null;
    this.onSwipe = options.onSwipe || function () {};
    this.onState = options.onState || function () {};
    this.onError = options.onError || function () {};
    this.detector = options.detector || new SwipeDetector(options.detectorOptions);
    this.modelUrl = options.modelUrl || DEFAULT_MODEL_URL;
    this.enableDraw = options.enableDraw !== false;

    this.state = 'idle';
    this.hands = null;
    this.stream = null;
    this.rafId = 0;
    this.running = false;
    this.lastHandAt = 0;
    this._modelPromise = null;
    this._paused = false;
  }

  GestureController.prototype._setState = function (state, detail) {
    this.state = state;
    this.onState(state, detail || {});
  };

  /** 加载 MediaPipe 脚本（同一个实例只加载一次）。 */
  GestureController.prototype._ensureModel = function () {
    var self = this;
    if (root.Hands) return Promise.resolve(root.Hands);
    if (this._modelPromise) return this._modelPromise;

    this._modelPromise = new Promise(function (resolve, reject) {
      var script = document.createElement('script');
      script.src = self.modelUrl;
      script.crossOrigin = 'anonymous';
      script.onload = function () {
        if (root.Hands) resolve(root.Hands);
        else reject(new Error('模型脚本已加载，但没有暴露 Hands'));
      };
      script.onerror = function () {
        reject(new Error('手势模型加载失败（网络或 CDN 不可用）'));
      };
      document.head.appendChild(script);
    });
    return this._modelPromise;
  };

  GestureController.prototype.start = async function () {
    if (this.running) return true;
    var self = this;
    this._setState('starting');

    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        throw new Error('当前浏览器不支持摄像头（需要 https 或 localhost）');
      }
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { width: { ideal: 640 }, height: { ideal: 480 }, facingMode: 'user' },
      });
      this.video.srcObject = this.stream;
      this.video.muted = true;
      this.video.playsInline = true;
      await this.video.play();

      var HandsCtor = await this._ensureModel();
      this.hands = new HandsCtor({ locateFile: function (file) {
        return 'https://cdn.jsdelivr.net/npm/@mediapipe/hands@0.4.1675469240/' + file;
      } });
      this.hands.setOptions({
        maxNumHands: 1,
        modelComplexity: 0,
        minDetectionConfidence: 0.6,
        minTrackingConfidence: 0.5,
      });
      this.hands.onResults(function (results) { self._onResults(results); });

      this.running = true;
      this._busy = false;
      this.gotFirstFrame = false;
      this._setState('active');
      this._loop();
      return true;
    } catch (err) {
      this.onError(err && err.message ? err.message : String(err));
      await this.stop();
      this._setState('error', { message: err && err.message });
      return false;
    }
  };

  GestureController.prototype._loop = function () {
    var self = this;
    if (!this.running) return;
    // MediaPipe 的 send() 不允许并发：上一帧没回来就跳过这一帧，
    // 否则内部 wasm 状态机会被打乱（表现为 preloadedPackages 相关报错）。
    var step = function () {
      if (!self.running) return;
      if (!self._paused && !self._busy && self.video.readyState >= 2 && self.hands) {
        self._busy = true;
        self.hands
          .send({ image: self.video })
          .catch(function () { /* 单帧失败忽略 */ })
          .then(function () {
            self._busy = false;
          });
      }
      self.rafId = root.requestAnimationFrame(step);
    };
    this.rafId = root.requestAnimationFrame(step);
  };

  GestureController.prototype._onResults = function (results) {
    var now = performance.now();
    if (!this.gotFirstFrame) {
      this.gotFirstFrame = true;
      this._setState('active', { ready: true });
    }
    var width = this.canvas ? this.canvas.width : (this.video.videoWidth || 640);
    var lm = results && results.multiHandLandmarks && results.multiHandLandmarks[0];

    if (this.enableDraw) this._draw(results, lm);

    if (!lm) {
      if (now - this.lastHandAt > 400) this.detector.lost();
      return;
    }
    this.lastHandAt = now;

    // 第 9 点 = 中指根部（手掌基部），比指尖稳，抖动少
    var palm = lm[9] || lm[8] || lm[0];
    var mirroredX = 1 - palm.x; // 画面是镜像的，判定也用镜像坐标
    var hit = this.detector.push({ x: mirroredX, y: palm.y, t: now, width: width });
    if (hit) this.onSwipe(hit);
  };

  GestureController.prototype._draw = function (results, lm) {
    var ctx = this.ctx;
    if (!ctx) return;
    var w = this.canvas.width;
    var h = this.canvas.height;
    ctx.save();
    ctx.clearRect(0, 0, w, h);
    // 镜像绘制视频帧
    ctx.translate(w, 0);
    ctx.scale(-1, 1);
    if (this.video.videoWidth) ctx.drawImage(this.video, 0, 0, w, h);
    ctx.restore();

    if (!lm) return;
    ctx.save();
    ctx.lineWidth = Math.max(2, w / 220);
    ctx.strokeStyle = 'rgba(124, 200, 255, 0.9)';
    ctx.shadowColor = 'rgba(96, 165, 250, 0.9)';
    ctx.shadowBlur = Math.max(6, w / 60);
    for (var i = 0; i < HAND_CONNECTIONS.length; i += 1) {
      var a = lm[HAND_CONNECTIONS[i][0]];
      var b = lm[HAND_CONNECTIONS[i][1]];
      if (!a || !b) continue;
      ctx.beginPath();
      ctx.moveTo((1 - a.x) * w, a.y * h);
      ctx.lineTo((1 - b.x) * w, b.y * h);
      ctx.stroke();
    }
    for (var k = 0; k < lm.length; k += 1) {
      var p = lm[k];
      ctx.beginPath();
      ctx.fillStyle = k === 9 ? 'rgba(255, 210, 90, 0.95)' : 'rgba(160, 230, 255, 0.95)';
      ctx.arc((1 - p.x) * w, p.y * h, Math.max(2, w / 200), 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  };

  GestureController.prototype.pause = function () {
    this._paused = true;
  };

  GestureController.prototype.resume = function () {
    this._paused = false;
  };

  GestureController.prototype.stop = async function () {
    this.running = false;
    if (this.rafId) {
      root.cancelAnimationFrame(this.rafId);
      this.rafId = 0;
    }
    if (this.hands) {
      try { await this.hands.close(); } catch (e) { /* 忽略关闭异常 */ }
      this.hands = null;
    }
    if (this.stream) {
      this.stream.getTracks().forEach(function (track) { track.stop(); });
      this.stream = null;
    }
    if (this.video) {
      try { this.video.pause(); } catch (e) { /* 忽略 */ }
      this.video.srcObject = null;
    }
    if (this.ctx) this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    this.detector.reset();
    this._setState('idle');
    return true;
  };

  root.NexusGesture = {
    GestureController: GestureController,
    SwipeDetector: SwipeDetector,
    HAND_CONNECTIONS: HAND_CONNECTIONS,
    DEFAULT_OPTIONS: DEFAULT_OPTIONS,
  };

  if (typeof module === 'object' && module.exports) {
    module.exports = root.NexusGesture;
  }
})(typeof window !== 'undefined' ? window : globalThis);
