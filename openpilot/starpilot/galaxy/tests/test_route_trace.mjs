import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { TRACE_STATES, EVENT_TYPES, traceUrl, validTrace, traceRuns, speedRuns, peakSpeedIndex,
  segmentSliceRuns, segmentOffsetSeconds, momentOffset, nearestPoint, formatElapsed, formatSpeed, traceDistance, buildGpx }
  from "../web/js/route-trace.js"

// [latitude, longitude, seconds, speed, state, segment]
const p = (north, t, state = 0, segment = 0) => [41 + north / 111320, -74, t, 20, state, segment]

assert.equal(traceUrl("00000042--abcdef1234"), "./api/recordings/route-trace?routeId=00000042--abcdef1234")
assert.equal(traceUrl("a|b"), "./api/recordings/route-trace?routeId=a%7Cb")
assert.deepEqual(TRACE_STATES.map(item => item.state), [0, 1, 2])

const good = { schemaVersion: 1, points: [p(0, 0), p(10, 1)], breaks: [1] }
assert.ok(validTrace(good))
assert.ok(validTrace({ schemaVersion: 1, points: [], breaks: [] }))
for (const bad of [null, { ...good, schemaVersion: 2 }, { ...good, breaks: [0] }, { ...good, breaks: [2] },
  { ...good, points: [[91, 0, 0, 1, 0]] }, { ...good, points: [[41, -74, 0, 1, 3]] }, { ...good, points: [[41, -74]] }]) {
  assert.equal(validTrace(bad), false, JSON.stringify(bad))
}

// state changes stay joined; gaps split
const points = [p(0, 0, 0), p(10, 1, 0), p(20, 2, 2), p(30, 3, 2), p(500, 40, 2), p(510, 41, 1), p(520, 42, 1)]
const runs = traceRuns(points, [4])
assert.deepEqual(runs.map(run => [run.state, run.points.length]), [[0, 3], [2, 2], [2, 2], [1, 2]])
assert.deepEqual(runs[0].points[2], { latitude: points[2][0], longitude: points[2][1] })  // joined to the next run
assert.deepEqual(runs[1].points[1], { latitude: points[3][0], longitude: points[3][1] })  // ends before the gap
assert.deepEqual(traceRuns([p(0, 0)], []), [])  // a single point draws nothing

assert.equal(nearestPoint(points, { latitude: 41 + 19 / 111320, longitude: -74 }, 5), 2)
assert.equal(nearestPoint(points, { latitude: 41 + 260 / 111320, longitude: -74 }, 5), -1)
assert.equal(nearestPoint(points, { latitude: 41 + 260 / 111320, longitude: -74 }, 5, [4]), -1)
assert.equal(nearestPoint([], { latitude: 41, longitude: -74 }, 5), -1)
// segment-projection hit-testing hits between strided highway vertices without bridging gaps
const highway = [[41, -74, 0, 30, 2, 0], [41 + 150 / 111320, -74, 5, 32, 2, 0]]
assert.equal(nearestPoint(highway, { latitude: 41 + 70 / 111320, longitude: -74 }, 5, []), 0)
assert.equal(nearestPoint(highway, { latitude: 41 + 85 / 111320, longitude: -74 }, 5, []), 1)
assert.equal(nearestPoint(highway, { latitude: 41 + 70 / 111320, longitude: -74 }, 5, [1]), -1)

// events validation, speed bands, segment offsets, and GPX export
assert.equal(EVENT_TYPES.length, 4)
assert.ok(validTrace({ ...good, events: [[41, -74, 12.5, "bookmark", 0], [41.01, -74, 44.0, "takeover", 0]] }))
assert.equal(validTrace({ ...good, events: [[41, -74, 12.5, "unknownKind", 0]] }), false)

const variedSpeed = [[41, -74, 0, 5, 0, 10], [41.001, -74, 20, 15, 2, 10], [41.003, -74, 60, 33, 2, 11], [41.005, -74, 78, 28, 2, 11]]
assert.equal(peakSpeedIndex(variedSpeed), 2)
assert.equal(speedRuns(variedSpeed, [], false).length, 3)
assert.equal(segmentOffsetSeconds(variedSpeed, 10, 20), 20)
assert.equal(segmentOffsetSeconds(variedSpeed, 11, 78), 18)
assert.equal(segmentSliceRuns(variedSpeed, [], 11).length, 1)
// seeks use the offset saved with the point or event; older traces fall back to the first fix of the segment
assert.equal(momentOffset([41.003, -74, 60, 33, 2, 11, 47.26], 5, variedSpeed), 47.3)
assert.equal(momentOffset([41.003, -74, 60, 33, 2, 11], 5, variedSpeed), 0)
assert.equal(momentOffset([41.003, -74, 60, "fcw", 11, 52.0], 4, variedSpeed), 52)
assert.equal(momentOffset([41.003, -74, 78, "fcw", 11, null], 4, variedSpeed), 18)
assert.equal(momentOffset(null, 5, variedSpeed), null)

const gpx = buildGpx({
  points: [[41, -74, 0, 12.3, 0, 0], [41.001, -74, 10, 20.5, 2, 0], [41.01, -74, 50, 18.0, 2, 1]],
  breaks: [2],
  events: [[41.001, -74, 10, "bookmark", 0]],
}, { routeId: "00000042--abcdef1234", startTime: 1700000000, title: "Home & Work <Test>" })
assert.match(gpx, /<name>Home &amp; Work &lt;Test&gt;<\/name>/)
assert.match(gpx, /<wpt lat="41\.001" lon="-74"><name>Bookmark<\/name><time>2023-11-14T22:13:30\.000Z<\/time><\/wpt>/)
assert.equal(gpx.match(/<trkseg>/g)?.length, 2)
assert.match(gpx, /<speed>20\.5<\/speed><state>steering<\/state>/)
// GPS wall time, when the trace has it, beats the route's file-name time
const gpsTimed = buildGpx({ points: [[41, -74, 0, 12.3, 0, 0], [41.001, -74, 10, 20.5, 2, 0]], breaks: [], events: [],
  startWallMs: 1700000005250 }, { routeId: "00000042--abcdef1234", startTime: 1700000000, title: "x" })
assert.match(gpsTimed, /<time>2023-11-14T22:13:25\.250Z<\/time>/)
assert.match(gpsTimed, /<time>2023-11-14T22:13:35\.250Z<\/time>/)

assert.equal(formatElapsed(0), "0:00")
assert.equal(formatElapsed(65.4), "1:05")
assert.equal(formatElapsed(3725), "1:02:05")
assert.equal(formatSpeed(25, true), "90 km/h")
assert.equal(formatSpeed(25, false), "56 mph")
assert.equal(formatSpeed(null, false), "Speed unknown")

// distance skips the gap: 30 m before it, 20 m after
assert.ok(Math.abs(traceDistance(points, [4]) - 50) < 0.5, String(traceDistance(points, [4])))

// the route page mounts the map, lazily, and wires segment jumps
const workspace = readFileSync(new URL("../web/js/route-workspace.js", import.meta.url), "utf8")
assert.match(workspace, /<RouteMap v-if="mapOpen" :route-id="routeId"/)
assert.match(workspace, /@segment="chooseSegment\(\$event\)"/)
const map = readFileSync(new URL("../web/js/navigation-map.js", import.meta.url), "utf8")
assert.match(map, /for \(const trace of this\.traces\)/)
console.log("route trace ok")
