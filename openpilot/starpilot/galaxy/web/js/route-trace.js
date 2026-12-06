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
// Traces saved before offsets were recorded fall back to an estimate from the segment's first kept point.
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

function metres(a, b) {
  const north = (b.latitude - a.latitude) * 111320
  const east = (b.longitude - a.longitude) * 111320 * Math.cos((a.latitude + b.latitude) / 2 * Math.PI / 180)
  return Math.hypot(north, east)
}

// The index of the point nearest `place`, projecting onto drawn polyline segments and skipping gaps, if within `limit` metres.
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

export function formatSpeed(metresPerSecond, metric) {
  if (!finite(metresPerSecond)) return "Speed unknown"
  return metric ? `${Math.round(metresPerSecond * 3.6)} km/h` : `${Math.round(metresPerSecond * 2.23694)} mph`
}

// Distance along the drawn trace, skipping gaps, in metres.
export function traceDistance(points, breaks) {
  const gaps = new Set(breaks)
  let total = 0
  for (let index = 1; index < points.length; index++) {
    if (!gaps.has(index)) total += metres(toLocation(points[index - 1]), toLocation(points[index]))
  }
  return total
}

const xmlEscape = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;")
  .replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&apos;")

export function buildGpx(trace, { routeId = "", startTime = null, title = "" } = {}) {
  const points = trace?.points || []
  const gaps = new Set(trace?.breaks || [])
  // the first point's GPS time when the trace has it; the route's start otherwise (a little early: before the first fix)
  const baseEpochMs = finite(trace?.startWallMs) && trace.startWallMs > 0 ? trace.startWallMs
    : finite(startTime) && startTime > 0 ? startTime * 1000 : null
  const name = xmlEscape(title || routeId || "StarPilot Drive")
  const stateName = Object.fromEntries(TRACE_STATES.map(item => [item.state, item.key]))
  const eventLabel = Object.fromEntries(EVENT_TYPES.map(item => [item.kind, item.label]))
  const isoAt = (elapsed) => baseEpochMs !== null && finite(elapsed) ? new Date(baseEpochMs + elapsed * 1000).toISOString() : null
  const lines = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<gpx version="1.1" creator="StarPilot Galaxy" xmlns="http://www.topografix.com/GPX/1/1">',
    `  <metadata><name>${name}</name>${baseEpochMs !== null ? `<time>${new Date(baseEpochMs).toISOString()}</time>` : ""}</metadata>`,
  ]
  for (const ev of trace?.events || []) {
    const when = isoAt(ev[2])
    const label = xmlEscape(eventLabel[ev[3]] || ev[3])
    lines.push(`  <wpt lat="${ev[0]}" lon="${ev[1]}"><name>${label}</name>${when ? `<time>${when}</time>` : ""}</wpt>`)
  }
  lines.push(`  <trk><name>${name}</name>`)
  let open = false
  points.forEach((point, index) => {
    if (!open || gaps.has(index)) {
      if (open) lines.push("    </trkseg>")
      lines.push("    <trkseg>")
      open = true
    }
    const when = isoAt(point[2])
    const parts = [`      <trkpt lat="${point[0]}" lon="${point[1]}">`]
    if (when) parts.push(`<time>${when}</time>`)
    const ext = []
    if (finite(point[3])) ext.push(`<speed>${point[3]}</speed>`)
    if (stateName[point[4]]) ext.push(`<state>${stateName[point[4]]}</state>`)
    if (ext.length) parts.push(`<extensions>${ext.join("")}</extensions>`)
    parts.push("</trkpt>")
    lines.push(parts.join(""))
  })
  if (open) lines.push("    </trkseg>")
  lines.push("  </trk>", "</gpx>")
  return lines.join("\n") + "\n"
}
