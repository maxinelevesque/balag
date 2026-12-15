// PCG-XSH-RR 64/32 with a fixed odd increment, initialized per stable address.
// Use at schedule time, outside the audio callback.
export function randomStream(seed: number, address: string): () => number {
  let state = 14695981039346656037n
  const key = seed + '/' + address
  for (let i = 0; i < key.length; ++i) {
    const byte = key.charCodeAt(i)
    if (byte > 127) throw new Error('Expected an ASCII score address')
    state = BigInt.asUintN(64, (state ^ BigInt(byte)) * 1099511628211n)
  }
  return () => {
    const old = state
    state = BigInt.asUintN(64, old * 6364136223846793005n + 1442695040888963407n)
    const word = Number(BigInt.asUintN(32, ((old >> 18n) ^ old) >> 27n))
    const rot = Number(old >> 59n)
    return ((word >>> rot) | (word << (32 - rot))) >>> 0
  }
}
