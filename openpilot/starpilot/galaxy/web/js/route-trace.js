// Helpers for a route's GPS trace (./api/recordings/route-trace): no DOM or Vue, so they test in Node.

export const TRACE_STATES = [
  { state: 0, key: "manual", label: "Driver", color: "#c2c9d3", casing: "#6b7685" },
  { state: 1, key: "engaged", label: "Engaged, not steering", color: "#56a8fb", casing: "#2f7ac6" },
  { state: 2, key: "steering", label: "openpilot steering", color: "#3ccf7a", casing: "#1f8a4c" },
]

export const traceUrl = (routeId) => `./api/recordings/route-trace?routeId=${encodeURIComponent(routeId)}`

const finite = (value) => typeof value === "number" && Number.isFinite(value)

export function validTrace(result) {
  return !!result && result.schemaVersion === 1 && Array.isArray(result.points) && Array.isArray(result.breaks) &&
    result.points.every(point => Array.isArray(point) && point.length >= 5 && finite(point[0]) && finite(point[1]) &&
      Math.abs(point[0]) <= 90 && Math.abs(point[1]) <= 180 && finite(point[2]) && [0, 1, 2].includes(point[4])) &&
    result.breaks.every(index => Number.isInteger(index) && index > 0 && index < result.points.length)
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

function metres(a, b) {
  const north = (b.latitude - a.latitude) * 111320
  const east = (b.longitude - a.longitude) * 111320 * Math.cos((a.latitude + b.latitude) / 2 * Math.PI / 180)
  return Math.hypot(north, east)
}

// The index of the point nearest `place`, if within `limit` metres.
export function nearestPoint(points, place, limit) {
  let best = -1, bestDistance = Infinity
  points.forEach((point, index) => {
    const distance = metres(toLocation(point), place)
    if (distance < bestDistance) { best = index; bestDistance = distance }
  })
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
