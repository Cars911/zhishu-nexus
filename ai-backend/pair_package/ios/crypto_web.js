// ============================================================
//  crypto_web.js - iOS WebView 加密核心（Web Crypto API）
//  在 Scriptable 的 WebView 中运行，提供 ECDH + AES-GCM + HKDF + HMAC
//  与服务端 crypto_core.py 协议完全一致
//  挂载到 window.__crypto 供 Scriptable 调用
// ============================================================
(function () {
  'use strict';

  const MAGIC = new Uint8Array([0x41, 0x49, 0x47, 0x57]); // "AIGW"
  const VERSION = 1;
  const CHUNK_SIZE = 256 * 1024;
  const NONCE_SIZE = 12;
  const TAG_SIZE = 16;
  const HMAC_SIZE = 32;
  const KEY_SIZE = 32;
  const HEADER_SIZE = 4 + 1 + 4 + 8 + HMAC_SIZE;

  // ---------- 工具 ----------
  function hexToBytes(hex) {
    const b = new Uint8Array(hex.length / 2);
    for (let i = 0; i < b.length; i++) b[i] = parseInt(hex.substr(i * 2, 2), 16);
    return b;
  }
  function bytesToHex(bytes) {
    return Array.from(bytes).map(b => b.toString(16).padStart(2, '0')).join('');
  }
  function utf8Encode(s) { return new TextEncoder().encode(s); }
  function utf8Decode(b) { return new TextDecoder().decode(b); }
  function concatBytes() {
    let total = 0;
    for (const a of arguments) total += a.length;
    const r = new Uint8Array(total);
    let off = 0;
    for (const a of arguments) { r.set(a, off); off += a.length; }
    return r;
  }
  function bytesToBase64(bytes) {
    let s = '';
    for (let i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return btoa(s);
  }
  function base64ToBytes(b64) {
    const bin = atob(b64);
    const b = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) b[i] = bin.charCodeAt(i);
    return b;
  }

  // ---------- gzip ----------
  async function gzipCompress(data) {
    const cs = new CompressionStream('gzip');
    const w = cs.writable.getWriter();
    w.write(data); w.close();
    const r = cs.readable.getReader();
    const chunks = [];
    while (true) {
      const { value, done } = await r.read();
      if (done) break;
      if (value) chunks.push(new Uint8Array(value));
    }
    return concatBytes(...chunks);
  }
  async function gzipDecompress(data) {
    const ds = new DecompressionStream('gzip');
    const w = ds.writable.getWriter();
    w.write(data); w.close();
    const r = ds.readable.getReader();
    const chunks = [];
    while (true) {
      const { value, done } = await r.read();
      if (done) break;
      if (value) chunks.push(new Uint8Array(value));
    }
    return concatBytes(...chunks);
  }

  // ---------- HKDF 派生 enc_key + mac_key ----------
  async function deriveKeys(masterKeyBytes) {
    const master = await crypto.subtle.importKey('raw', masterKeyBytes, 'HKDF', false, ['deriveKey', 'deriveBits']);
    const encKey = await crypto.subtle.deriveKey(
      { name: 'HKDF', hash: 'SHA-256', salt: utf8Encode('aigw-encryption-v1'), info: utf8Encode('archive-encryption-key') },
      master, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']
    );
    const macRaw = await crypto.subtle.deriveBits(
      { name: 'HKDF', hash: 'SHA-256', salt: utf8Encode('aigw-mac-v1'), info: utf8Encode('archive-mac-key') },
      master, 256
    );
    const macKey = await crypto.subtle.importKey('raw', macRaw, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
    return { encKey, macKey };
  }

  // ---------- ECDH P-256 ----------
  async function ecdhGenerateKeyPair() {
    const kp = await crypto.subtle.generateKey({ name: 'ECDH', namedCurve: 'P-256' }, false, ['deriveBits']);
    const pubDer = await crypto.subtle.exportKey('spki', kp.publicKey);
    return { keyPair: kp, pubkeyB64: bytesToBase64(new Uint8Array(pubDer)) };
  }
  async function ecdhComputeShared(keyPair, serverPubkeyB64) {
    const pub = await crypto.subtle.importKey(
      'spki', base64ToBytes(serverPubkeyB64),
      { name: 'ECDH', namedCurve: 'P-256' }, false, []
    );
    const bits = await crypto.subtle.deriveBits({ name: 'ECDH', public: pub }, keyPair.privateKey, 256);
    return new Uint8Array(bits);
  }

  // ---------- AES-GCM ----------
  async function encryptChunk(encKey, plaintext) {
    const nonce = crypto.getRandomValues(new Uint8Array(NONCE_SIZE));
    const ct = await crypto.subtle.encrypt({ name: 'AES-GCM', iv: nonce }, encKey, plaintext);
    return concatBytes(nonce, new Uint8Array(ct));
  }
  async function decryptChunk(encKey, blob) {
    const nonce = blob.slice(0, NONCE_SIZE);
    const ct = blob.slice(NONCE_SIZE);
    const pt = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: nonce }, encKey, ct);
    return new Uint8Array(pt);
  }

  // ---------- HMAC ----------
  async function hmacSha256(macKey, data) {
    const sig = await crypto.subtle.sign('HMAC', macKey, data);
    return new Uint8Array(sig);
  }

  // ---------- 头部 / 尾部 ----------
  function buildHeaderCore(totalChunks) {
    const ts = Math.floor(Date.now() / 1000);
    const buf = new ArrayBuffer(17);
    const v = new DataView(buf);
    v.setUint8(0, MAGIC[0]); v.setUint8(1, MAGIC[1]);
    v.setUint8(2, MAGIC[2]); v.setUint8(3, MAGIC[3]);
    v.setUint8(4, VERSION);
    v.setUint32(5, totalChunks, false);
    v.setUint32(9, Math.floor(ts / 0x100000000), false);
    v.setUint32(13, ts >>> 0, false);
    return new Uint8Array(buf);
  }
  async function buildHeader(totalChunks, macKey) {
    const core = buildHeaderCore(totalChunks);
    return concatBytes(core, await hmacSha256(macKey, core));
  }
  async function buildTail(chunkHmacs, macKey) {
    return hmacSha256(macKey, concatBytes(...chunkHmacs));
  }

  // ---------- 打包（上传用）使用 WebView 中存储的密钥 ----------
  async function packContextWithStoredKeys(plaintextStr) {
    const encKey = window.__encKey;
    const macKey = window.__macKey;
    if (!encKey || !macKey) throw new Error("密钥未就绪，请先完成 ECDH 握手");
    const plaintextBytes = utf8Encode(plaintextStr);
    const compressed = await gzipCompress(plaintextBytes);
    const chunksRaw = [];
    for (let i = 0; i < compressed.length; i += CHUNK_SIZE) chunksRaw.push(compressed.slice(i, i + CHUNK_SIZE));
    if (chunksRaw.length === 0) chunksRaw.push(new Uint8Array(0));

    const total = chunksRaw.length;
    const chunks = [];
    const chunkHmacs = [];
    for (let i = 0; i < total; i++) {
      const enc = await encryptChunk(encKey, chunksRaw[i]);
      const hm = await hmacSha256(macKey, enc);
      chunks.push({ index: i, dataB64: bytesToBase64(enc) });
      chunkHmacs.push(hm);
    }
    const header = await buildHeader(total, macKey);
    const tail = await buildTail(chunkHmacs, macKey);
    const hashBuf = await crypto.subtle.digest('SHA-256', plaintextBytes);
    return {
      total_chunks: total,
      chunks,
      chunk_hmacs_hex: chunkHmacs.map(h => bytesToHex(h)),
      header_b64: bytesToBase64(header),
      tail_b64: bytesToBase64(tail),
      file_hash: bytesToHex(new Uint8Array(hashBuf)),
    };
  }

  // ---------- 解包（下载用）使用 WebView 中存储的密钥 ----------
  async function unpackContextWithStoredKeys(headerB64, chunksB64, tailB64) {
    const encKey = window.__encKey;
    const macKey = window.__macKey;
    if (!encKey || !macKey) throw new Error("密钥未就绪，请先完成 ECDH 握手");
    const header = base64ToBytes(headerB64);
    const chunksData = chunksB64.map(base64ToBytes);
    const tail = base64ToBytes(tailB64);

    const chunkHmacs = [];
    for (const ct of chunksData) chunkHmacs.push(await hmacSha256(macKey, ct));
    const expectedTail = await buildTail(chunkHmacs, macKey);
    if (bytesToHex(expectedTail) !== bytesToHex(tail)) {
      throw new Error('尾部 HMAC 校验失败');
    }

    const parts = [];
    for (const ct of chunksData) parts.push(await decryptChunk(encKey, ct));
    const compressed = concatBytes(...parts);
    const pt = await gzipDecompress(compressed);
    return utf8Decode(pt);
  }

  // 挂载到 window
  window.__crypto = {
    ecdhGenerateKeyPair,
    ecdhComputeShared,
    deriveKeys,
    packContextWithStoredKeys,
    unpackContextWithStoredKeys,
    utf8Encode,
    utf8Decode,
    bytesToHex,
    hexToBytes,
  };
  window.__cryptoReady = true;
})();
