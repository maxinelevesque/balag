import type { Quarter, Time } from './contracts.js'

const quarters = ([n, d]: Quarter) => n / d

/** Integrate a linear seconds-per-quarter ramp. The last tempo holds for tails. */
export function secondsAt(time: Time, at: Quarter): number {
  const q = quarters(at)
  if (!Number.isFinite(q) || q < 0) throw new RangeError('Invalid quarter position')
  const knots = time.knots
  let lo = 0, hi = knots.length
  while (lo + 1 < hi) {
    const mid = (lo + hi) >>> 1
    if (quarters(knots[mid].at_q) <= q) lo = mid
    else hi = mid
  }
  const here = knots[lo], next = knots[lo + 1]
  const start = quarters(here.at_q)
  const delta = q - start
  const slope = next
    ? (next.seconds_per_quarter - here.seconds_per_quarter) / (quarters(next.at_q) - start)
    : 0
  return here.seconds + here.seconds_per_quarter * delta + 0.5 * slope * delta * delta
}
