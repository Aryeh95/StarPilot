import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { routeStatsLabel, validLocalHistory } from "../web/js/recording-data.js"

assert.equal(routeStatsLabel(null, false), "")
assert.equal(routeStatsLabel({ distanceMeters: null, engagedPercent: 50 }, false), "")
assert.equal(routeStatsLabel({ distanceMeters: 19956, engagedPercent: 87.4 }, false), "12.4 mi · 87% openpilot")
assert.equal(routeStatsLabel({ distanceMeters: 19956, engagedPercent: 87.4 }, true), "20.0 km · 87% openpilot")
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, engagedPercent: null }, false), "1.0 mi")
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, engagedPercent: 0, aolPercent: 12.6 }, false), "1.0 mi · 0% openpilot · 13% steering only")
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, engagedPercent: 40, aolPercent: 0.2 }, false), "1.0 mi · 40% openpilot")
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, engagedPercent: 140 }, false), "1.0 mi")
assert.equal(routeStatsLabel({ distanceMeters: -5, engagedPercent: 10 }, false), "")
// average speed over the whole drive (stops included) and the sustained top speed
assert.equal(routeStatsLabel({ distanceMeters: 55040, durationSeconds: 3000, engagedPercent: 87.4, maxSpeedMps: 33.1 }, false),
  "34.2 mi · 87% openpilot · avg 41 mph · top 74 mph")
assert.equal(routeStatsLabel({ distanceMeters: 55040, durationSeconds: 3000, maxSpeedMps: 33.1 }, true), "55.0 km · avg 66 km/h · top 119 km/h")
assert.equal(routeStatsLabel({ distanceMeters: 50, durationSeconds: 10, maxSpeedMps: null }, false), "0.0 mi")  // too short to average
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, durationSeconds: 120, maxSpeedMps: 400 }, false), "1.0 mi · avg 30 mph")

// extra fields on a route and the list don't break the strict list check
const segment = { number: 0, segmentName: "00000042--abcdef1234--0",
  files: Object.fromEntries(["qlog", "rlog", "qcamera", "fcamera", "dcamera", "ecamera"].map(key => [key, key === "qlog"])) }
const history = { schemaVersion: 1, source: "local", partialHistory: true, scanIncomplete: false, isMetric: false,
  routes: [{ routeId: "00000042--abcdef1234", segmentCount: 1, segments: [segment], stats: { distanceMeters: 5, engagedPercent: 1 } }] }
assert.ok(validLocalHistory(history))

const page = readFileSync(new URL("../web/js/record-history.js", import.meta.url), "utf8")
assert.match(page, /routeStatsLabel\(route\.stats, data\.isMetric\)/)
console.log("route stats ok")
