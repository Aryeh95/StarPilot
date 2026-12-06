import { requestJson } from "./startup.js"
import { GxNotice } from "./notice.js"
import { TRACE_STATES, formatSpeed } from "./route-trace.js"

// Driving data under the footage, following the video frame on screen.
export const SERIES = ["speed", "setSpeed", "accel", "gas", "brake", "steerAngle", "driverTorque", "steerPressed", "torqueOutput",
  "desiredLatAccel", "actualLatAccel", "state", "longActive", "experimental", "leadDistance", "leadSpeed"]
export const WINDOW_BEFORE = 15, WINDOW_AFTER = 5
const finite = value => typeof value === "number" && Number.isFinite(value)
const STATE_LABELS = ["Driver", "Engaged", "Steering"]

const PREFERENCE = "galaxy.footage.telemetry"
export function telemetryPreference() {
  try { return localStorage.getItem(PREFERENCE) !== "0" } catch { return true }
}
export function rememberTelemetry(open) {
  try { localStorage.setItem(PREFERENCE, open ? "1" : "0") } catch { /* a remembered choice only */ }
}

export const telemetryUrl = (routeId, segment, camera) =>
  `./api/recordings/segment-telemetry?routeId=${encodeURIComponent(routeId)}&segment=${segment}&camera=${encodeURIComponent(camera)}`

export function validTelemetry(data) {
  if (data?.schemaVersion !== 1 || data.hz !== 10 || !Number.isSafeInteger(data.count) || data.count < 1 ||
    data.count > 90 * data.hz || !data.series || typeof data.series !== "object" || !Array.isArray(data.alerts) ||
    !(data.frames === null || Array.isArray(data.frames) && data.frames.length <= 2400 && data.frames.every(t => t === null || finite(t))) ||
    data.frameRate !== 20 || !(data.startNs === undefined || Number.isSafeInteger(data.startNs) && data.startNs > 0)) return false
  return SERIES.every(name => Array.isArray(data.series[name]) && data.series[name].length === data.count &&
    data.series[name].every(value => value === null || finite(value))) &&
    data.alerts.every(row => Array.isArray(row) && row.length === 3 && finite(row[0]) && finite(row[1]) && typeof row[2] === "string")
}

// Seconds from the segment start when the frame on screen was captured; without frame times the video is taken to
// start with the segment.
export function logTime(data, videoSeconds) {
  if (!finite(videoSeconds)) return null
  const frames = data?.frames
  if (!frames?.length) return videoSeconds
  const frame = Math.max(0, Math.min(frames.length - 1, Math.floor(videoSeconds * data.frameRate + 1e-6)))
  for (let k = frame; k >= 0 && k > frame - 40; k--) if (finite(frames[k])) return frames[k] + (frame - k) / data.frameRate
  return videoSeconds
}

// The video time showing the moment `seconds` into the segment: the first frame captured at or after it. Only clicks
// call this, so a scan of at most 2400 frames is fine and skips dropped frames simply.
export function videoTime(data, seconds) {
  const frames = data?.frames
  if (!finite(seconds)) return null
  if (!frames?.length) return Math.max(0, seconds)
  const index = frames.findIndex(time => finite(time) && time >= seconds)
  return (index < 0 ? frames.length - 1 : index) / data.frameRate
}

export const sampleIndex = (data, seconds) => finite(seconds) ? Math.max(0, Math.min(data.count - 1, Math.floor(seconds * data.hz + 1e-6))) : -1

export function sampleAt(data, index) {
  if (index < 0 || index >= data.count) return null
  return Object.fromEntries(SERIES.map(name => [name, data.series[name][index]]))
}

export function alertAt(data, seconds) {
  return data.alerts.find(([start, end]) => start <= seconds && seconds < end)?.[2] || ""
}

const signed = (value, digits, unit) => `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(digits)}${unit}`

export function readout(sample, isMetric) {
  if (!sample) return []
  const rows = [
    { key: "speed", label: "Speed", value: formatSpeed(sample.speed, isMetric) },
    { key: "set", label: "Set speed", value: finite(sample.setSpeed) ? formatSpeed(sample.setSpeed, isMetric) : "Off" },
    { key: "state", label: "openpilot", value: STATE_LABELS[sample.state] + (sample.experimental ? " · Experimental" : "") +
      (sample.longActive ? " · Speed control" : ""), state: sample.state },
    { key: "angle", label: "Steering angle", value: finite(sample.steerAngle) ? signed(sample.steerAngle, 1, "°") : "—" },
    { key: "torque", label: "openpilot torque", value: finite(sample.torqueOutput) ? signed(sample.torqueOutput * 100, 0, "%") : "—" },
    { key: "driver", label: "Driver torque", value: (finite(sample.driverTorque) ? signed(sample.driverTorque, 0, "") : "—") +
      (sample.steerPressed ? " · hands on" : "") },
    { key: "lateral", label: "Lateral accel", value: finite(sample.desiredLatAccel) && finite(sample.actualLatAccel) && (sample.desiredLatAccel || sample.actualLatAccel)
      ? `${signed(sample.desiredLatAccel, 2, "")} wanted · ${signed(sample.actualLatAccel, 2, "")} actual` : "—" },
    { key: "lead", label: "Lead car", value: finite(sample.leadDistance)
      ? `${isMetric ? Math.round(sample.leadDistance) + " m" : Math.round(sample.leadDistance * 3.28084) + " ft"} · ${formatSpeed(sample.leadSpeed, isMetric)}` : "None" },
    { key: "pedals", label: "Pedals", value: sample.brake ? "Brake" : sample.gas ? "Gas" : "—" },
  ]
  return rows
}

// Fixed per-segment scales so lines don't jump while playing. Symmetric lanes centre on zero.
export function laneScales(data) {
  const values = names => names.flatMap(name => data.series[name].filter(finite))
  const peak = (names, floor) => values(names).reduce((top, value) => Math.max(top, Math.abs(value)), floor)
  const speeds = values(["speed", "setSpeed"]), low = speeds.reduce((a, b) => Math.min(a, b), Infinity)
  const high = speeds.reduce((a, b) => Math.max(a, b), -Infinity)
  const pad = Math.max(1, (high - low) * .1)
  return {
    speed: speeds.length ? [Math.max(0, low - pad), Math.max(low + 2, high + pad)] : [0, 5],
    angle: [-peak(["steerAngle"], 5) * 1.1, peak(["steerAngle"], 5) * 1.1],
    torque: [-peak(["torqueOutput"], .1) * 1.1, peak(["torqueOutput"], .1) * 1.1],
    driver: [-peak(["driverTorque"], 50) * 1.1, peak(["driverTorque"], 50) * 1.1],
    lateral: [-peak(["desiredLatAccel", "actualLatAccel"], .5) * 1.1, peak(["desiredLatAccel", "actualLatAccel"], .5) * 1.1],
  }
}

const LANES = [
  { key: "speed", label: "Speed", lines: [["speed", "--secondary"], ["setSpeed", "--on-surface-variant", [4, 3]]] },
  { key: "angle", label: "Steering angle", lines: [["steerAngle", "--primary"]] },
  { key: "torque", label: "openpilot torque", lines: [["torqueOutput", TRACE_STATES[2].color]] },
  { key: "driver", label: "Driver torque", lines: [["driverTorque", "--warning"]] },
  { key: "lateral", label: "Lateral accel · wanted / actual", lines: [["desiredLatAccel", "--primary", [4, 3]], ["actualLatAccel", "--secondary"]] },
]
export const CHART = { strip: 6, gap: 4, lane: 44, label: 12, axis: 14 }
export const chartHeight = () => CHART.strip + LANES.length * (CHART.lane + CHART.gap) + CHART.axis

export function drawTelemetry(canvas, data, seconds, scales, dpr = globalThis.devicePixelRatio || 1) {
  if (!canvas || !data) return
  const { width } = canvas.getBoundingClientRect(), height = chartHeight(), style = getComputedStyle(canvas)
  const color = token => token.startsWith("--") ? style.getPropertyValue(token).trim() || "#888" : token
  canvas.width = Math.max(1, Math.round(width * dpr)); canvas.height = Math.round(height * dpr)
  const ctx = canvas.getContext("2d")
  if (!ctx || !finite(seconds)) return
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.font = `11px ${style.fontFamily || "sans-serif"}`
  const span = WINDOW_BEFORE + WINDOW_AFTER, left = seconds - WINDOW_BEFORE
  const x = t => (t - left) / span * width
  const first = Math.max(0, Math.floor(left * data.hz)), last = Math.min(data.count - 1, Math.ceil((left + span) * data.hz))
  const series = data.series
  for (let i = first; i <= last; i++) {
    const state = series.state[i]
    ctx.fillStyle = TRACE_STATES[state]?.color || TRACE_STATES[0].color
    ctx.fillRect(x(i / data.hz), 0, width / span / data.hz + 1, CHART.strip)
  }
  LANES.forEach((lane, n) => {
    const top = CHART.strip + CHART.gap + n * (CHART.lane + CHART.gap), [lo, hi] = scales[lane.key]
    const y = value => top + CHART.lane - (value - lo) / (hi - lo) * CHART.lane
    ctx.fillStyle = color("--outline"); ctx.fillRect(0, top, width, CHART.lane)
    if (lo < 0) { ctx.fillStyle = color("--outline"); ctx.fillRect(0, Math.round(y(0)), width, 1) }
    for (const [name, token, dash] of lane.lines) {
      ctx.strokeStyle = color(token); ctx.lineWidth = 1.5; ctx.setLineDash(dash || [])
      ctx.beginPath()
      let drawing = false
      for (let i = first; i <= last; i++) {
        const value = series[name][i]
        if (!finite(value)) { drawing = false; continue }
        const px = x(i / data.hz), py = Math.max(top, Math.min(top + CHART.lane, y(value)))
        if (drawing) ctx.lineTo(px, py); else ctx.moveTo(px, py)
        drawing = true
      }
      ctx.stroke()
    }
    ctx.setLineDash([])
    const labelWidth = ctx.measureText(lane.label).width
    ctx.fillStyle = color("--chart-label-bg"); ctx.fillRect(0, top, labelWidth + 8, CHART.label + 4)
    ctx.fillStyle = color("--on-surface-variant")
    ctx.fillText(lane.label, 4, top + CHART.label)
  })
  const base = height - CHART.axis
  ctx.fillStyle = color("--on-surface-variant"); ctx.textAlign = "center"
  for (let mark = -10; mark <= WINDOW_AFTER; mark += 5) {
    const px = x(seconds + mark)
    ctx.fillRect(Math.round(px), base, 1, 3)
    ctx.fillText(mark === 0 ? "now" : `${mark > 0 ? "+" : "−"}${Math.abs(mark)} s`, Math.min(width - 16, Math.max(16, px)), base + CHART.axis - 2)
  }
  ctx.textAlign = "start"
  ctx.fillStyle = color("--on-surface"); ctx.fillRect(Math.round(x(seconds)), 0, 1.5, base)
}

export const SegmentTelemetry = {
  components: { GxNotice },
  props: { routeId: { type: String, required: true }, segment: { type: Object, required: true }, camera: { type: String, required: true },
    // footage passes its video element; Replay with UI passes the log clock (ns) of the frame on screen instead
    video: { type: Function, default: null }, monoClock: { type: Function, default: null }, unauthorized: { type: Function, required: true } },
  emits: ["seek", "seek-log"],
  data: () => ({ status: "loading", error: "", data: null, index: -1, seconds: null, isMetric: false }),
  computed: {
    key() { return `${this.routeId}/${this.segment.number}/${this.camera}` },
    sample() { return this.data ? sampleAt(this.data, this.index) : null },
    rows() { return readout(this.sample, this.isMetric) },
    alert() { return this.data && finite(this.seconds) ? alertAt(this.data, this.seconds) : "" },
    height() { return chartHeight() },
    states() { return TRACE_STATES },
  },
  watch: { key() { this.load() } },
  mounted() { this.load(); this.tick() },
  beforeUnmount() { this.controller?.abort(); cancelAnimationFrame(this.frame) },
  methods: {
    async load() {
      this.controller?.abort()
      const controller = this.controller = new AbortController()
      this.status = "loading"; this.error = ""; this.data = null; this.index = -1; this.drawn = null
      try {
        const result = await requestJson(telemetryUrl(this.routeId, this.segment.number, this.camera), { timeout: 30000, request: { signal: controller.signal } })
        if (controller !== this.controller) return
        if (!validTelemetry(result)) throw new Error("Driving data for this segment is unreadable")
        this.data = Object.freeze(result); this.isMetric = !!result.isMetric; this.scales = laneScales(result); this.status = "ready"
      } catch (error) {
        if (controller !== this.controller || error.name === "AbortError") return
        if (error.status === 401 || ["setup_required", "access_unavailable"].includes(error.code)) return this.unauthorized()
        this.status = "unavailable"; this.error = error.message || "Driving data is unavailable"
      }
    },
    tick() {
      this.frame = requestAnimationFrame(() => this.tick())
      const canvas = this.$refs.chart
      if (!this.data || !canvas) return
      let seconds = null
      if (this.monoClock) {
        const mono = this.monoClock()
        if (finite(mono) && Number.isSafeInteger(this.data.startNs)) seconds = (mono - this.data.startNs) / 1e9
      } else {
        const video = this.video?.()
        if (video) seconds = logTime(this.data, video.currentTime)
      }
      if (!finite(seconds)) return
      const width = canvas.clientWidth
      if (seconds === this.drawn?.seconds && width === this.drawn?.width) return
      this.drawn = { seconds, width }
      this.seconds = seconds
      const index = sampleIndex(this.data, seconds)
      if (index !== this.index) this.index = index
      drawTelemetry(canvas, this.data, seconds, this.scales)
    },
    seek(event) {
      if (!this.data || !finite(this.seconds)) return
      const rect = event.currentTarget.getBoundingClientRect()
      const target = this.seconds - WINDOW_BEFORE + (event.clientX - rect.left) / rect.width * (WINDOW_BEFORE + WINDOW_AFTER)
      if (this.monoClock) {
        if (Number.isSafeInteger(this.data.startNs)) this.$emit("seek-log", this.data.startNs + Math.max(0, target) * 1e9)
      } else this.$emit("seek", videoTime(this.data, Math.max(0, target)))
    },
  },
  template: `<div class="gx-telemetry">
    <p v-if="status === 'loading'" class="gx-note" role="status">Reading this segment’s driving data…</p>
    <GxNotice v-else-if="status === 'unavailable'" tone="warn">{{ error }}<template #actions><button class="gx-btn gx-btn--tonal" @click="load()">Retry</button></template></GxNotice>
    <template v-else>
      <dl class="gx-telemetry__readout">
        <div v-for="row in rows" :key="row.key" :class="'gx-telemetry__item gx-telemetry__item--' + row.key"><dt>{{ row.label }}</dt><dd><span v-if="row.state !== undefined" class="gx-telemetry__dot" :style="{ background: states[row.state].color }" aria-hidden="true"></span>{{ row.value }}</dd></div>
      </dl>
      <p v-if="alert" class="gx-telemetry__alert" role="status"><i class="bi bi-exclamation-triangle" aria-hidden="true"></i>{{ alert }}</p>
      <canvas ref="chart" class="gx-telemetry__chart" :style="{ height: height + 'px' }" role="img" aria-label="Speed, steering and torque over the 20 seconds around the video frame. Click to jump there." @click="seek($event)"></canvas>
      <p class="gx-note gx-telemetry__source">Quick log · {{ data.hz }} samples a second · strip: <span v-for="item in states" :key="item.state" class="gx-telemetry__legend"><span class="gx-telemetry__dot" :style="{ background: item.color }" aria-hidden="true"></span>{{ item.label }}</span></p>
    </template>
  </div>`,
}
