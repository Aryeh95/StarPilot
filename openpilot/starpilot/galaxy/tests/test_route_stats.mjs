import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { routeStatsLabel, validLocalHistory, isShortRoute, routeMatchesSearch } from "../web/js/recording-data.js"

assert.equal(routeStatsLabel(null, false), "")
assert.equal(routeStatsLabel({ distanceMeters: null, engagedPercent: 50 }, false), "")
assert.equal(routeStatsLabel({ distanceMeters: 19956, engagedPercent: 87.4 }, false), "12.4 mi · 87% openpilot")
assert.equal(routeStatsLabel({ distanceMeters: 19956, engagedPercent: 87.4 }, true), "20.0 km · 87% openpilot")
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, engagedPercent: null }, false), "1.0 mi")
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, engagedPercent: 0, aolPercent: 12.6 }, false), "1.0 mi · 0% openpilot · 13% steering only")
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, engagedPercent: 40, aolPercent: 0.2 }, false), "1.0 mi · 40% openpilot")
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, engagedPercent: 140 }, false), "1.0 mi")
assert.equal(routeStatsLabel({ distanceMeters: -5, engagedPercent: 10 }, false), "")
// speeds over moving time only (a shop visit can sit for hours), and the sustained top speed
assert.equal(routeStatsLabel({ distanceMeters: 19473, durationSeconds: 3060, movingSeconds: 1320, engagedPercent: 0, maxSpeedMps: 44.2 }, false),
  "12.1 mi in 22 min moving · 0% openpilot · avg 33 mph · top 99 mph")
assert.equal(routeStatsLabel({ distanceMeters: 55040, durationSeconds: 4000, movingSeconds: 3000, maxSpeedMps: 33.1 }, true),
  "55.0 km in 50 min moving · avg 66 km/h · top 119 km/h")
assert.equal(routeStatsLabel({ distanceMeters: 300000, durationSeconds: 13000, movingSeconds: 12300 }, false), "186.4 mi in 3 h 25 min moving · avg 55 mph")
assert.equal(routeStatsLabel({ distanceMeters: 50, durationSeconds: 100, movingSeconds: 10 }, false), "0.0 mi")  // too little moving to average
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, durationSeconds: 120, maxSpeedMps: 33 }, false), "1.0 mi · top 74 mph")  // before re-analysis
assert.equal(routeStatsLabel({ distanceMeters: 1609.344, movingSeconds: 120, maxSpeedMps: 400 }, false), "1.0 mi in 2 min moving · avg 30 mph")
// 1 s sustained top speed never rounds below average moving speed
assert.equal(routeStatsLabel({ distanceMeters: 432, movingSeconds: 32, maxSpeedMps: 13.0 }, false), "0.3 mi in 1 min moving · avg 30 mph · top 30 mph")

// short-drive filter and offline place/model search
assert.equal(isShortRoute({ segmentCount: 1, stats: null }), false)
assert.equal(isShortRoute({ segmentCount: 1, stats: { distanceMeters: 500 } }), true)
assert.equal(isShortRoute({ segmentCount: 2, stats: { distanceMeters: 900 } }), false)
assert.equal(routeMatchesSearch({ routeId: "00000042--abcdef1234", stats: { placeLabel: "Home → Work", model: "Firehose" } }, "home work"), true)
assert.equal(routeMatchesSearch({ routeId: "00000042--abcdef1234", stats: { placeLabel: "Home → Work", model: "Firehose" } }, "firehose"), true)

// extra fields on a route and the list don't break the strict list check
const segment = { number: 0, segmentName: "00000042--abcdef1234--0",
  files: Object.fromEntries(["qlog", "rlog", "qcamera", "fcamera", "dcamera", "ecamera"].map(key => [key, key === "qlog"])) }
const history = { schemaVersion: 1, source: "local", partialHistory: true, scanIncomplete: false, isMetric: false,
  routes: [{ routeId: "00000042--abcdef1234", segmentCount: 1, segments: [segment], stats: { distanceMeters: 5, engagedPercent: 1 } }] }
assert.ok(validLocalHistory(history))

const page = readFileSync(new URL("../web/js/record-history.js", import.meta.url), "utf8")
assert.match(page, /routeStatsLabel\(route\.stats, data\.isMetric\)/)
console.log("route stats ok")
