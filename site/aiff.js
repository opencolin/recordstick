// AIFF -> WAV, in memory. Chrome can't play AIFF, but AIFF is just uncompressed audio in a different wrapper
// (big-endian samples in FORM/COMM/SSND chunks), so we rewrap it as WAV, which Chrome plays. Nothing leaves the
// computer. Handles AIFF and AIFF-C with uncompressed integer (8/16/24/32-bit, either byte order) or float samples.

const id = (v, o) => String.fromCharCode(v.getUint8(o), v.getUint8(o + 1), v.getUint8(o + 2), v.getUint8(o + 3));

function extended80(v, o) {            // 80-bit IEEE 754 extended (the sample rate)
  const exp = v.getUint16(o) & 0x7fff, sign = v.getUint16(o) & 0x8000 ? -1 : 1;
  const hi = v.getUint32(o + 2), lo = v.getUint32(o + 6);
  if (!exp && !hi && !lo) return 0;
  return sign * (hi * 2 ** (exp - 16383 - 31) + lo * 2 ** (exp - 16383 - 63));
}

export function isAiff(bytes) {
  if (bytes.length < 12) return false;
  const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  return id(v, 0) === "FORM" && (id(v, 8) === "AIFF" || id(v, 8) === "AIFC");
}

export function aiffToWav(bytes) {
  const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (!isAiff(bytes)) throw new Error("not an AIFF file");
  const aifc = id(v, 8) === "AIFC";
  let comm = null, ssnd = null;
  for (let o = 12; o + 8 <= bytes.length;) {
    const ck = id(v, o), size = v.getUint32(o + 4), body = o + 8;
    if (ck === "COMM") {
      comm = { channels: v.getUint16(body), frames: v.getUint32(body + 2), bits: v.getUint16(body + 6),
               rate: extended80(v, body + 8), codec: aifc ? id(v, body + 18) : "NONE" };
    } else if (ck === "SSND") {
      ssnd = { start: body + 8 + v.getUint32(body), end: Math.min(body + size, bytes.length) };
    }
    o = body + size + (size & 1);            // chunks are padded to an even length
  }
  if (!comm || !ssnd) throw new Error("AIFF file has no COMM or SSND chunk");

  let { channels, frames, bits, rate, codec } = comm;
  let float = false, little = false;
  if (codec === "sowt") little = true;
  else if (codec === "fl32" || codec === "FL32") { float = true; bits = 32; }
  else if (codec === "fl64" || codec === "FL64") { float = true; bits = 64; }
  else if (codec === "in24") bits = 24;
  else if (codec === "in32") bits = 32;
  else if (codec !== "NONE" && codec !== "twos") throw new Error(`compressed AIFF-C (${codec.trim()}) isn't supported`);

  const width = Math.ceil(bits / 8), block = width * channels;
  const n = Math.min(frames * block, ssnd.end - ssnd.start) - (Math.min(frames * block, ssnd.end - ssnd.start) % block);
  const out = new Uint8Array(44 + n), w = new DataView(out.buffer);
  const str = (o, s) => { for (let i = 0; i < 4; i++) out[o + i] = s.charCodeAt(i); };
  str(0, "RIFF"); w.setUint32(4, 36 + n, true); str(8, "WAVE"); str(12, "fmt ");
  w.setUint32(16, 16, true); w.setUint16(20, float ? 3 : 1, true); w.setUint16(22, channels, true);
  w.setUint32(24, Math.round(rate), true); w.setUint32(28, Math.round(rate) * block, true);
  w.setUint16(32, block, true); w.setUint16(34, width * 8, true); str(36, "data"); w.setUint32(40, n, true);

  const src = bytes.subarray(ssnd.start, ssnd.start + n), dst = out.subarray(44);
  if (little) dst.set(src);                                   // already WAV byte order
  else if (width === 1) for (let i = 0; i < n; i++) dst[i] = (src[i] + 128) & 255;   // WAV 8-bit is unsigned
  else if (width === 2) for (let i = 0; i < n; i += 2) { dst[i] = src[i + 1]; dst[i + 1] = src[i]; }
  else if (width === 3) for (let i = 0; i < n; i += 3) { dst[i] = src[i + 2]; dst[i + 1] = src[i + 1]; dst[i + 2] = src[i]; }
  else for (let i = 0; i < n; i += width) for (let k = 0; k < width; k++) dst[i + k] = src[i + width - 1 - k];
  return out;
}
