import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { SERIES, telemetryUrl, validTelemetry, logTime, videoTime, sampleIndex, sampleAt, alertAt, readout, laneScales }
  from "../web/js/segment-telemetry.js"

const count = 30
const series = Object.fromEntries(SERIES.map(name => [name, Array(count).fill(0)]))
series.speed = Array.from({ length: count }, (_, i) => 20 + i / 10)
series.setSpeed = Array(count).fill(30)
series.steerAngle = Array.from({ length: count }, (_, i) => i % 2 ? 3 : -3)
series.leadDistance = Array(count).fill(null)
series.leadSpeed = Array(count).fill(null)
series.state = Array.from({ length: count }, (_, i) => i < 10 ? 0 : 2)
// 20 fps, first frame 40 ms before the segment start, frame 7 dropped
const frames = Array.from({ length: 60 }, (_, i) => i === 7 ? null : Math.round((i / 20 - .04) * 1000) / 1000)
const data = { schemaVersion: 1, hz: 10, count, series, alerts: [[1.2, 2.05, "Steer Assist"]], frameRate: 20, frames }

assert.equal(telemetryUrl("00000042--abc|x", 3, "qcamera"), "./api/recordings/segment-telemetry?routeId=00000042--abc%7Cx&segment=3&camera=qcamera")
assert.ok(validTelemetry(data))
assert.ok(validTelemetry({ ...data, frames: null }))
assert.ok(validTelemetry({ ...data, startNs: 5000000000000 }))
assert.equal(validTelemetry({ ...data, startNs: -1 }), false)
for (const bad of [null, { ...data, schemaVersion: 2 }, { ...data, hz: 7 }, { ...data, hz: 20 }, { ...data, count: 0 },
  { ...data, series: { ...series, speed: [1] } }, { ...data, series: { ...series, speed: Array(count).fill("x") } },
  { ...data, alerts: [[0, 1]] }, { ...data, frames: ["x"] }, { ...data, frameRate: 30 }]) {
  assert.equal(validTelemetry(bad), false, JSON.stringify(bad)?.slice(0, 80))
}

// the frame on screen decides the moment: video 0.5 s is frame 10, captured 0.46 s into the segment
assert.equal(logTime(data, .5), .46)
assert.ok(Math.abs(logTime(data, .36) - .31) < 1e-9)  // dropped frame 7: frame 6 plus one frame period
assert.equal(logTime({ ...data, frames: null }, 12.3), 12.3)
assert.equal(logTime(data, NaN), null)
// and back: the first frame captured at or after the moment
assert.equal(videoTime(data, .46), .5)
assert.equal(videoTime(data, .45), .5)
assert.equal(videoTime(data, .3), .4)  // past the dropped frame
assert.equal(videoTime(data, -1), 0)
assert.equal(videoTime({ ...data, frames: null }, 4.2), 4.2)

assert.equal(sampleIndex(data, 0), 0)
assert.equal(sampleIndex(data, 1.25), 12)
assert.equal(sampleIndex(data, 99), count - 1)
assert.equal(sampleIndex(data, -3), 0)
assert.equal(sampleAt(data, 12).speed, 21.2)
assert.equal(sampleAt(data, count), null)
assert.equal(alertAt(data, 1.5), "Steer Assist")
assert.equal(alertAt(data, 2.05), "")

const rows = Object.fromEntries(readout(sampleAt(data, 12), false).map(row => [row.key, row.value]))
assert.equal(rows.speed, "47 mph")
assert.equal(rows.set, "67 mph")
assert.equal(rows.state, "Steering")
assert.equal(rows.angle, "−3.0°")
assert.equal(rows.lead, "None")
assert.equal(rows.lateral, "—")
const metric = Object.fromEntries(readout({ ...sampleAt(data, 12), leadDistance: 31.2, leadSpeed: 24, torqueOutput: .253, steerPressed: 1, driverTorque: -40, setSpeed: null, brake: 1 }, true).map(row => [row.key, row.value]))
assert.equal(metric.lead, "31 m · 86 km/h")
assert.equal(metric.torque, "+25%")
assert.equal(metric.driver, "−40 · hands on")
assert.equal(metric.set, "Off")
assert.equal(metric.pedals, "Brake")

const scales = laneScales(data)
assert.deepEqual(scales.speed, [19, 31])  // the drive's range plus a margin, not from zero
assert.deepEqual(scales.angle.map(v => Math.round(v * 10) / 10), [-5.5, 5.5])  // 5° floor
assert.ok(Math.abs(scales.driver[1] - 55) < 1e-9)  // 50-unit floor

// footage mounts the panel, the workspace passes the route
const viewer = readFileSync(new URL("../web/js/camera-viewer.js", import.meta.url), "utf8")
assert.match(viewer, /<SegmentTelemetry v-if="telemetryOpen" :route-id="routeId"/)
assert.match(viewer, /@seek="seekTo\(\$event\)"/)
assert.match(viewer, /<details v-if="url && routeId && segment.files.qlog"/)  // qlog only
const workspace = readFileSync(new URL("../web/js/route-workspace.js", import.meta.url), "utf8")
assert.match(workspace, /<CameraViewer [^>]*:route-id="routeId"/)
console.log("segment telemetry ok")
