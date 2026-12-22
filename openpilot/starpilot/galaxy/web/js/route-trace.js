// Helpers for a route's GPS trace (./api/recordings/route-trace): no DOM or Vue, so they test in Node.

export const TRACE_STATES = [
  { state: 0, key: "manual", label: "Driver", color: "#c2c9d3", casing: "#6b7685" },
  { state: 1, key: "engaged", label: "Engaged, not steering", color: "#56a8fb", casing: "#2f7ac6" },
  { state: 2, key: "steering", label: "openpilot steering", color: "#3ccf7a", casing: "#1f8a4c" },
]

export const EVENT_TYPES = [
  { kind: "bookmark", label: "Bookmark", color: "#ffb224" },
  { kind: "fcw", label: "Forward collision alert", color: "#e5484d" },
  { kind: "takeover", label: "Takeover", color: "#f76b15" },
  { kind: "attention", label: "Driver alert", color: "#a855f7" },
]

const VALID_EVENT_KINDS = new Set(EVENT_TYPES.map(item => item.kind))

export const traceUrl = (routeId) => `./api/recordings/route-trace?routeId=${encodeURIComponent(routeId)}`

const finite = (value) => typeof value === "number" && Number.isFinite(value)

export function validTrace(result) {
  return !!result && result.schemaVersion === 1 && Array.isArray(result.points) && Array.isArray(result.breaks) &&
    result.points.every(point => Array.isArray(point) && point.length >= 5 && finite(point[0]) && finite(point[1]) &&
      Math.abs(point[0]) <= 90 && Math.abs(point[1]) <= 180 && finite(point[2]) && [0, 1, 2].includes(point[4])) &&
    result.breaks.every(index => Number.isInteger(index) && index > 0 && index < result.points.length) &&
    (result.events === undefined || (Array.isArray(result.events) && result.events.every(ev =>
      Array.isArray(ev) && ev.length >= 4 && finite(ev[0]) && finite(ev[1]) &&
      Math.abs(ev[0]) <= 90 && Math.abs(ev[1]) <= 180 && finite(ev[2]) && VALID_EVENT_KINDS.has(ev[3]))))
}

export const toLocation = (point) => ({ latitude: point[0], longitude: point[1] })

// Lines to draw: one per run of the same state, split at gaps. A run ends on the next run's first point so the line
// stays continuous where the state changes, but never across a gap.
export function traceRuns(points, breaks) {
  const gaps = new Set(breaks), runs = []
  let run = null
  points.forEach((point, index) => {
    if (gaps.has(index)) run = null
    if (run && run.state !== point[4]) {
      run.points.push(toLocation(point))
      run = null
    }
    if (!run) {
      run = { state: point[4], points: [] }
      runs.push(run)
    }
    run.points.push(toLocation(point))
  })
  return runs.filter(item => item.points.length > 1)
}

export function speedBands(metric) {
  return metric ? [
    { key: "slow", maxMps: 30 / 3.6, label: "Under 30 km/h", color: "#6b9eff", casing: "#345ea8" },
    { key: "urban", maxMps: 65 / 3.6, label: "30–65 km/h", color: "#3ccf7a", casing: "#1f8a4c" },
    { key: "highway", maxMps: 100 / 3.6, label: "65–100 km/h", color: "#ffb224", casing: "#a36a00" },
    { key: "fast", maxMps: Infinity, label: "100+ km/h", color: "#f05545", casing: "#9e281d" },
  ] : [
    { key: "slow", maxMps: 20 / 2.23694, label: "Under 20 mph", color: "#6b9eff", casing: "#345ea8" },
    { key: "urban", maxMps: 45 / 2.23694, label: "20–45 mph", color: "#3ccf7a", casing: "#1f8a4c" },
    { key: "highway", maxMps: 65 / 2.23694, label: "45–65 mph", color: "#ffb224", casing: "#a36a00" },
    { key: "fast", maxMps: Infinity, label: "65+ mph", color: "#f05545", casing: "#9e281d" },
  ]
}

export function speedRuns(points, breaks, metric) {
  const bands = speedBands(metric), gaps = new Set(breaks), runs = []
  const bandFor = (mps) => {
    if (!finite(mps) || mps < 0) return { key: "unknown", color: "#9ba4b2", casing: "#5d6673" }
    return bands.find(item => mps < item.maxMps) || bands[bands.length - 1]
  }
  let run = null
  points.forEach((point, index) => {
    const band = bandFor(point[3])
    if (gaps.has(index)) run = null
    if (run && run.key !== band.key) {
      run.points.push(toLocation(point))
      run = null
    }
    if (!run) {
      run = { key: band.key, color: band.color, casing: band.casing, points: [] }
      runs.push(run)
    }
    run.points.push(toLocation(point))
  })
  return runs.filter(item => item.points.length > 1)
}

export function peakSpeedIndex(points) {
  let best = -1, bestSpeed = -1
  points.forEach((point, index) => {
    if (finite(point[3]) && point[3] > bestSpeed) { bestSpeed = point[3]; best = index }
  })
  return best
}

export function segmentSliceRuns(points, breaks, segmentNumber) {
  if (segmentNumber === null || segmentNumber === undefined || !points?.length) return []
  const gaps = new Set(breaks), runs = []
  let current = []
  for (let i = 0; i < points.length; i++) {
    if (gaps.has(i) && current.length) {
      if (current.length > 1) runs.push(current)
      current = []
    }
    if (points[i][5] === segmentNumber) {
      if (!current.length && i > 0 && !gaps.has(i)) current.push(toLocation(points[i - 1]))
      current.push(toLocation(points[i]))
    } else if (current.length) {
      if (!gaps.has(i)) current.push(toLocation(points[i]))
      if (current.length > 1) runs.push(current)
      current = []
    }
  }
  if (current.length > 1) runs.push(current)
  return runs
}

// Seconds into its segment's footage for a point ([…, segment, offset] at 5, 6) or an event ([…, segment, offset] at 4, 5).
// A segment without control messages has no recorded start: estimate from its first kept point.
export function momentOffset(item, segmentIndex, points) {
  if (!Array.isArray(item)) return null
  const stored = item[segmentIndex + 1]
  if (finite(stored) && stored >= 0) return Math.round(stored * 10) / 10
  return segmentOffsetSeconds(points, item[segmentIndex], item[2])
}

export function segmentOffsetSeconds(points, segmentNumber, elapsedSeconds) {
  if (segmentNumber === null || segmentNumber === undefined || !finite(elapsedSeconds) || !Array.isArray(points)) return null
  let first = Infinity
  for (const point of points) {
    if (point[5] === segmentNumber && finite(point[2]) && point[2] < first) first = point[2]
  }
  return Number.isFinite(first) ? Math.max(0, Math.round((elapsedSeconds - first) * 10) / 10) : null
}

function meters(a, b) {
  const north = (b.latitude - a.latitude) * 111320
  const east = (b.longitude - a.longitude) * 111320 * Math.cos((a.latitude + b.latitude) / 2 * Math.PI / 180)
  return Math.hypot(north, east)
}

// The index of the point nearest `place`, projecting onto drawn polyline segments and skipping gaps, if within `limit` meters.
export function nearestPoint(points, place, limit, breaks = undefined) {
  if (!points?.length) return -1
  const explicitBreaks = Array.isArray(breaks) ? new Set(breaks) : null
  const scaleEast = 111320 * Math.cos(place.latitude * Math.PI / 180)
  const localXY = (point) => [(point[1] - place.longitude) * scaleEast, (point[0] - place.latitude) * 111320]
  let best = -1, bestDistance = Infinity
  points.forEach((point, index) => {
    const [x, y] = localXY(point)
    const distance = Math.hypot(x, y)
    if (distance < bestDistance) { best = index; bestDistance = distance }
  })
  for (let i = 1; i < points.length; i++) {
    const isGap = explicitBreaks ? explicitBreaks.has(i) : (points[i][2] - points[i - 1][2] > 10)
    if (isGap) continue
    const [ax, ay] = localXY(points[i - 1]), [bx, by] = localXY(points[i])
    const dx = bx - ax, dy = by - ay, lenSq = dx * dx + dy * dy
    if (lenSq <= 0) continue
    const t = Math.max(0, Math.min(1, -(ax * dx + ay * dy) / lenSq))
    const segDistance = Math.hypot(ax + t * dx, ay + t * dy)
    if (segDistance < bestDistance) {
      bestDistance = segDistance
      best = t < 0.5 ? i - 1 : i
    }
  }
  return bestDistance <= limit ? best : -1
}

export function formatElapsed(seconds) {
  const total = Math.max(0, Math.round(seconds)), hours = Math.floor(total / 3600), minutes = Math.floor(total / 60) % 60
  const rest = String(total % 60).padStart(2, "0")
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`
}

export function formatSpeed(metersPerSecond, metric) {
  if (!finite(metersPerSecond)) return "Speed unknown"
  return metric ? `${Math.round(metersPerSecond * 3.6)} km/h` : `${Math.round(metersPerSecond * 2.23694)} mph`
}

// Distance along the drawn trace, skipping gaps, in meters.
export function traceDistance(points, breaks) {
  const gaps = new Set(breaks)
  let total = 0
  for (let index = 1; index < points.length; index++) {
    if (!gaps.has(index)) total += meters(toLocation(points[index - 1]), toLocation(points[index]))
  }
  return total
}
