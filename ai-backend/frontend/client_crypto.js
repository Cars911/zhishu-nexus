// ============================================================
//  client_crypto.js - 浏览器端端到端加密核心
//  与服务端 crypto_core.py 协议完全一致：
//  AES-256-GCM + HKDF-SHA256 密钥派生 + HMAC-SHA256 三重校验
//  使用 Web Crypto API (SubtleCrypto)
// ============================================================
(function (global) {
  'use strict';

  // 常量（与 Python 端一致）
  const MAGIC = new Uint8Array([0x41, 0x49, 0x47, 0x57]); // "AIGW"
  const VERSION = 1;
  const CHUNK_SIZE = 256 * 1024; // 256KB
  const NONCE_SIZE = 12;
  const TAG_SIZE = 16;
  const HMAC_SIZE = 32;
  const KEY_SIZE = 32;
  const HEADER_SIZE = 4 + 1 + 4 + 8 + HMAC_SIZE; // 49

  // ============================================================
  //  工具函数
  // ============================================================
  function hexToBytes(hex) {
    const bytes = new Uint8Array(hex.length / 2);
    for (let i = 0; i < bytes.length; i++) {
      bytes[i] = parseInt(hex.substr(i * 2, 2), 16);
    }
    return bytes;
  }

  function bytesToHex(bytes) {
    return Array.from(bytes).map(b => b.toString(16).padStart(2, '0')).join('');
  }

  function utf8Encode(str) {
    return new TextEncoder().encode(str);
  }

  function utf8Decode(bytes) {
    return new TextDecoder().decode(bytes);
  }

  function concatBytes(...arrays) {
    let total = 0;
    for (const a of arrays) total += a.length;
    const result = new Uint8Array(total);
    let offset = 0;
    for (const a of arrays) {
      result.set(a, offset);
      offset += a.length;
    }
    return result;
  }

  function bufferToUint8(buffer) {
    return new Uint8Array(buffer);
  }

  // gzip 压缩 / 解压（使用浏览器内置 CompressionStream）
  async function gzipCompress(data) {
    const stream = new CompressionStream('gzip');
    const writer = stream.writable.getWriter();
    writer.write(data);
    writer.close();
    const reader = stream.readable.getReader();
    const chunks = [];
    let done = false;
    while (!done) {
      const { value, done: d } = await reader.read();
      done = d;
      if (value) chunks.push(bufferToUint8(value));
    }
    return concatBytes(...chunks);
  }

  async function gzipDecompress(data) {
    const stream = new DecompressionStream('gzip');
    const writer = stream.writable.getWriter();
    writer.write(data);
    writer.close();
    const reader = stream.readable.getReader();
    const chunks = [];
    let done = false;
    while (!done) {
      const { value, done: d } = await reader.read();
      done = d;
      if (value) chunks.push(bufferToUint8(value));
    }
    return concatBytes(...chunks);
  }

  // ============================================================
  //  HKDF 密钥派生（与 Python 端一致）
  // ============================================================
  async function deriveKeys(masterKeyBytes) {
    const encSalt = utf8Encode('aigw-encryption-v1');
    const encInfo = utf8Encode('archive-encryption-key');
    const macSalt = utf8Encode('aigw-mac-v1');
    const macInfo = utf8Encode('archive-mac-key');

    const masterKey = await crypto.subtle.importKey(
      'raw', masterKeyBytes, 'HKDF', false, ['deriveKey', 'deriveBits']
    );

    const encKey = await crypto.subtle.deriveKey(
      { name: 'HKDF', hash: 'SHA-256', salt: encSalt, info: encInfo },
      masterKey,
      { name: 'AES-GCM', length: 256 },
      false,
      ['encrypt', 'decrypt']
    );

    const macKeyRaw = await crypto.subtle.deriveBits(
      { name: 'HKDF', hash: 'SHA-256', salt: macSalt, info: macInfo },
      masterKey,
      256
    );

    const macKey = await crypto.subtle.importKey(
      'raw', macKeyRaw, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign', 'verify']
    );

    return { encKey, macKey };
  }

  // ============================================================
  //  ECDH 密钥交换（P-256 / secp256r1）
  //  与服务端 crypto_core.ecdh_server_handshake 协议一致
  // ============================================================
  async function ecdhGenerateKeyPair() {
    const keyPair = await crypto.subtle.generateKey(
      { name: 'ECDH', namedCurve: 'P-256' },
      false,  // private key 不可导出（安全）
      ['deriveBits']
    );
    const pubkeyDer = await crypto.subtle.exportKey('spki', keyPair.publicKey);
    const pubkeyB64 = bytesToBase64(bufferToUint8(pubkeyDer));
    return { keyPair, pubkeyB64 };
  }

  async function ecdhComputeSharedSecret(keyPair, serverPubkeyB64) {
    const serverPubkeyDer = base64ToBytes(serverPubkeyB64);
    const serverPubkey = await crypto.subtle.importKey(
      'spki',
      serverPubkeyDer,
      { name: 'ECDH', namedCurve: 'P-256' },
      false,
      []   // 公钥不直接执行操作，usages 为空
    );
    const sharedBits = await crypto.subtle.deriveBits(
      { name: 'ECDH', public: serverPubkey },
      keyPair.privateKey,
      256
    );
    return bufferToUint8(sharedBits);
  }

  async function deriveKeysFromShared(sharedSecretBytes) {
    // ECDH 共享密钥作为 master_key 走相同的 HKDF 派生
    return deriveKeys(sharedSecretBytes);
  }

  // ============================================================
  //  HMAC-SHA256
  // ============================================================
  async function hmacSha256(macKey, data) {
    const sig = await crypto.subtle.sign('HMAC', macKey, data);
    return bufferToUint8(sig);
  }

  async function hmacVerify(macKey, data, expected) {
    return crypto.subtle.verify('HMAC', macKey, expected, data);
  }

  // ============================================================
  //  AES-GCM 加密 / 解密
  // ============================================================
  async function encryptChunk(encKey, plaintext) {
    const nonce = crypto.getRandomValues(new Uint8Array(NONCE_SIZE));
    const ct = await crypto.subtle.encrypt(
      { name: 'AES-GCM', iv: nonce },
      encKey,
      plaintext
    );
    return concatBytes(nonce, bufferToUint8(ct)); // nonce + ciphertext+tag
  }

  async function decryptChunk(encKey, blob) {
    if (blob.length < NONCE_SIZE + TAG_SIZE) {
      throw new Error('密文过短');
    }
    const nonce = blob.slice(0, NONCE_SIZE);
    const ct = blob.slice(NONCE_SIZE);
    const pt = await crypto.subtle.decrypt(
      { name: 'AES-GCM', iv: nonce },
      encKey,
      ct
    );
    return bufferToUint8(pt);
  }

  // ============================================================
  //  头部 / 尾部构建
  // ============================================================
  function buildHeaderCore(totalChunks) {
    const ts = Math.floor(Date.now() / 1000);
    const buf = new ArrayBuffer(17);
    const view = new DataView(buf);
    // magic (4)
    view.setUint8(0, MAGIC[0]);
    view.setUint8(1, MAGIC[1]);
    view.setUint8(2, MAGIC[2]);
    view.setUint8(3, MAGIC[3]);
    // version (1)
    view.setUint8(4, VERSION);
    // total_chunks (4, big-endian)
    view.setUint32(5, totalChunks, false);
    // timestamp (8, big-endian) - DataView 只支持 32 位，用高低位
    view.setUint32(9, Math.floor(ts / 0x100000000), false);
    view.setUint32(13, ts >>> 0, false);
    return new Uint8Array(buf);
  }

  async function buildHeader(totalChunks, macKey) {
    const core = buildHeaderCore(totalChunks);
    const hmac = await hmacSha256(macKey, core);
    return concatBytes(core, hmac);
  }

  async function verifyHeader(header, macKey) {
    if (header.length !== HEADER_SIZE) return { ok: false };
    if (header[0] !== MAGIC[0] || header[1] !== MAGIC[1] ||
        header[2] !== MAGIC[2] || header[3] !== MAGIC[3]) return { ok: false };
    if (header[4] !== VERSION) return { ok: false };

    const core = header.slice(0, 17);
    const expectedHmac = header.slice(17, 17 + HMAC_SIZE);
    const valid = await hmacVerify(macKey, core, expectedHmac);
    if (!valid) return { ok: false };

    const view = new DataView(header.buffer, header.byteOffset, header.byteLength);
    const totalChunks = view.getUint32(5, false);
    return { ok: true, totalChunks };
  }

  async function buildTail(chunkHmacs, macKey) {
    const concatenated = concatBytes(...chunkHmacs);
    return hmacSha256(macKey, concatenated);
  }

  // ============================================================
  //  打包（客户端保存时调用）
  //  plaintext: Uint8Array (JSON 序列化后的对话上下文)
  //  返回 { header, chunks: [{index, data, hmac}], tail, totalChunks, fileHash }
  // ============================================================
  async function packContext(plaintext, masterKeyHex) {
    const masterKey = hexToBytes(masterKeyHex);
    if (masterKey.length < KEY_SIZE) {
      throw new Error('主密钥长度不足，至少需要 32 字节');
    }

    const { encKey, macKey } = await deriveKeys(masterKey);

    // 1. gzip 压缩
    const compressed = await gzipCompress(plaintext);

    // 2. 分片
    const chunksRaw = [];
    for (let i = 0; i < compressed.length; i += CHUNK_SIZE) {
      chunksRaw.push(compressed.slice(i, i + CHUNK_SIZE));
    }
    if (chunksRaw.length === 0) chunksRaw.push(new Uint8Array(0));

    const totalChunks = chunksRaw.length;

    // 3 & 4. 加密 + HMAC
    const chunks = [];
    const chunkHmacs = [];
    for (let i = 0; i < totalChunks; i++) {
      const encrypted = await encryptChunk(encKey, chunksRaw[i]);
      const chmac = await hmacSha256(macKey, encrypted);
      chunks.push({ index: i, data: encrypted, hmac: chmac });
      chunkHmacs.push(chmac);
    }

    // 5. 头部 + 尾部
    const header = await buildHeader(totalChunks, macKey);
    const tail = await buildTail(chunkHmacs, macKey);

    // 明文哈希
    const hashBuf = await crypto.subtle.digest('SHA-256', plaintext);
    const fileHash = bytesToHex(bufferToUint8(hashBuf));

    return { header, chunks, tail, totalChunks, fileHash };
  }

  // ECDH 版本：直接使用已派生的密钥
  async function packContextWithKeys(plaintext, encKey, macKey) {
    const compressed = await gzipCompress(plaintext);

    const chunksRaw = [];
    for (let i = 0; i < compressed.length; i += CHUNK_SIZE) {
      chunksRaw.push(compressed.slice(i, i + CHUNK_SIZE));
    }
    if (chunksRaw.length === 0) chunksRaw.push(new Uint8Array(0));

    const totalChunks = chunksRaw.length;
    const chunks = [];
    const chunkHmacs = [];
    for (let i = 0; i < totalChunks; i++) {
      const encrypted = await encryptChunk(encKey, chunksRaw[i]);
      const chmac = await hmacSha256(macKey, encrypted);
      chunks.push({ index: i, data: encrypted, hmac: chmac });
      chunkHmacs.push(chmac);
    }

    const header = await buildHeader(totalChunks, macKey);
    const tail = await buildTail(chunkHmacs, macKey);

    const hashBuf = await crypto.subtle.digest('SHA-256', plaintext);
    const fileHash = bytesToHex(bufferToUint8(hashBuf));

    return { header, chunks, tail, totalChunks, fileHash };
  }

  // ============================================================
  //  解包（客户端读取时调用）
  //  header, chunksData(按 index 排序的密文数组), tail
  //  返回 Uint8Array 明文
  // ============================================================
  async function unpackContext(header, chunksData, tail, masterKeyHex) {
    const masterKey = hexToBytes(masterKeyHex);
    const { encKey, macKey } = await deriveKeys(masterKey);

    // 1. 头部校验
    const hv = await verifyHeader(header, macKey);
    if (!hv.ok) throw new Error('头部校验失败：HMAC 不匹配或协议版本错误');
    if (chunksData.length !== hv.totalChunks) {
      throw new Error(`分片数量不匹配：期望 ${hv.totalChunks}，实际 ${chunksData.length}`);
    }

    // 2. 每片 HMAC 校验
    const chunkHmacs = [];
    for (let i = 0; i < chunksData.length; i++) {
      const expected = await hmacSha256(macKey, chunksData[i]);
      chunkHmacs.push(expected);
    }

    // 3. 尾部校验
    const expectedTail = await buildTail(chunkHmacs, macKey);
    if (!bytesEqual(expectedTail, tail)) {
      throw new Error('尾部校验失败：整体 HMAC 不匹配');
    }

    // 4. 解密
    const decryptedParts = [];
    for (let i = 0; i < chunksData.length; i++) {
      try {
        const plain = await decryptChunk(encKey, chunksData[i]);
        decryptedParts.push(plain);
      } catch (e) {
        throw new Error(`第 ${i} 片解密失败：认证标签不匹配`);
      }
    }

    // 5. 拼接 + 解压
    const compressed = concatBytes(...decryptedParts);
    return gzipDecompress(compressed);
  }

  // ECDH 版本：直接使用已派生的密钥
  async function unpackContextWithKeys(header, chunksData, tail, encKey, macKey) {
    const hv = await verifyHeader(header, macKey);
    if (!hv.ok) throw new Error('头部校验失败：HMAC 不匹配或协议版本错误');
    if (chunksData.length !== hv.totalChunks) {
      throw new Error(`分片数量不匹配：期望 ${hv.totalChunks}，实际 ${chunksData.length}`);
    }

    const chunkHmacs = [];
    for (let i = 0; i < chunksData.length; i++) {
      const expected = await hmacSha256(macKey, chunksData[i]);
      chunkHmacs.push(expected);
    }

    const expectedTail = await buildTail(chunkHmacs, macKey);
    if (!bytesEqual(expectedTail, tail)) {
      throw new Error('尾部校验失败：整体 HMAC 不匹配');
    }

    const decryptedParts = [];
    for (let i = 0; i < chunksData.length; i++) {
      try {
        const plain = await decryptChunk(encKey, chunksData[i]);
        decryptedParts.push(plain);
      } catch (e) {
        throw new Error(`第 ${i} 片解密失败：认证标签不匹配`);
      }
    }

    const compressed = concatBytes(...decryptedParts);
    return gzipDecompress(compressed);
  }

  function bytesEqual(a, b) {
    if (a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) {
      if (a[i] !== b[i]) return false;
    }
    return true;
  }

  // ============================================================
  //  Base64 编解码（用于网络传输）
  // ============================================================
  function bytesToBase64(bytes) {
    let binary = '';
    for (let i = 0; i < bytes.length; i++) {
      binary += String.fromCharCode(bytes[i]);
    }
    return btoa(binary);
  }

  function base64ToBytes(b64) {
    const binary = atob(b64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
  }

  // 导出
  global.ClientCrypto = {
    // ECDH 密钥交换
    ecdhGenerateKeyPair,
    ecdhComputeSharedSecret,
    deriveKeysFromShared,
    // 打包/解包（主密钥版本，兼容旧代码）
    packContext,
    unpackContext,
    // 打包/解包（ECDH 派生密钥版本）
    packContextWithKeys,
    unpackContextWithKeys,
    // 工具
    bytesToBase64,
    base64ToBytes,
    bytesToHex,
    hexToBytes,
    utf8Encode,
    utf8Decode,
    CHUNK_SIZE,
  };

})(typeof window !== 'undefined' ? window : this);
