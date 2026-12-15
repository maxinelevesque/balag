// PCG-XSH-RR 64/32 with a fixed odd increment, initialized per stable address.
// Only seeding uses BigInt. Noise draws run at audio rate.
export function randomStream(seed: number, address: string): () => number {
  let state = 14695981039346656037n
  const key = seed + '/' + address
  for (let i = 0; i < key.length; ++i) {
    const byte = key.charCodeAt(i)
    if (byte > 127) throw new Error('Expected an ASCII score address')
    state = BigInt.asUintN(64, (state ^ BigInt(byte)) * 1099511628211n)
  }
  let lo = Number(state & 0xffffffffn),
    hi = Number(state >> 32n)
  return () => {
    const word = (lo >>> 27) ^ (hi << 5) ^ (hi >>> 13)
    const rot = hi >>> 27
    // Split the low word into 16-bit halves to retain the full carry in a double.
    // LCG multiplier 0x5851f42d4c957f2d, increment 0x14057b7ef767814f.
    const low = (lo & 65535) * 0x4c957f2d + 0xf767814f
    const mid = (lo >>> 16) * 0x4c957f2d + Math.floor(low / 65536)
    hi =
      (Math.imul(hi, 0x4c957f2d) + Math.imul(lo, 0x5851f42d) + Math.floor(mid / 65536) + 0x14057b7e) >>>
      0
    lo = ((mid << 16) | (low & 65535)) >>> 0
    return ((word >>> rot) | (word << (32 - rot))) >>> 0
  }
}
