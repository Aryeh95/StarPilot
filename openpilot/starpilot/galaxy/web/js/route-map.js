import { markRaw } from "../vendor/vue/vue.esm-browser.js"
import { GxNotice } from "./notice.js"
import { RasterMap, metersPerPixelInverse } from "./navigation-map.js"
import { requestJson } from "./startup.js"
import { TRACE_STATES, EVENT_TYPES, traceUrl, validTrace, traceRuns, speedBands, speedRuns, peakSpeedIndex,
  segmentSliceRuns, momentOffset, toLocation, nearestPoint, formatElapsed, formatSpeed,
  traceDistance, buildGpx } from "./route-trace.js"

const POLL_MS = 1200      // while the device reads more of the route
const MAX_POLLS = 120
const TAP_PX = 28

const EVENT_STYLE = Object.fromEntries(EVENT_TYPES.map(item => [item.kind, item]))

// A saved route's GPS trace on the navigation map, coloured by engagement or speed.
export const RouteMap = {
  components: { GxNotice },
  props: {
    routeId: { type: String, required: true },
    unauthorized: { type: Function, required: true },
    activeSegment: { type: Number, default: null },
    availableSegments: { type: Array, default: null },
    startTime: { type: Number, default: null },
    title: { type: String, default: "" },
  },
  emits: ["segment", "seek"],
  data: () => ({ trace: null, status: "loading", error: "", tileError: "", selected: -1, selectedEvent: -1,
    colorMode: "engagement", provider: null, polls: 0 }),
  computed: {
    states() { return TRACE_STATES.filter(item => this.trace?.points.some(point => point[4] === item.state)) },
    bands() { return speedBands(Boolean(this.trace?.isMetric)) },
    peakIndex() { return this.trace?.points.length ? peakSpeedIndex(this.trace.points) : -1 },
    peakPoint() { return this.peakIndex >= 0 ? this.trace?.points[this.peakIndex] : null },
    point() { return this.selected >= 0 ? this.trace?.points[this.selected] : null },
    events() { return this.trace?.events || [] },
    activeEvent() { return this.selectedEvent >= 0 ? this.events[this.selectedEvent] : null },
    googleMap() { return this.provider?.mapProvider === "google" && !!this.provider?.hasGoogleKey && !this.provider?.googleMap?.failure },
    distance() {
      if (!this.trace) return ""
      const metres = traceDistance(this.trace.points, this.trace.breaks)
      return this.trace.isMetric ? `${(metres / 1000).toFixed(1)} km` : `${(metres / 1609.344).toFixed(1)} mi`
    },
    progress() {
      if (!this.trace || this.trace.complete) return ""
      const read = this.trace.segments - this.trace.pending - this.trace.unavailable
      return this.trace.waitingForParked
        ? `GPS read for ${read} of ${this.trace.segments} segments. The rest is read while the car is parked and off.`
        : `Reading GPS… ${read} of ${this.trace.segments} segments`
    },
  },
  watch: {
    activeSegment() { if (this.trace?.points.length) this.draw(false) },
    colorMode() { if (this.trace?.points.length) this.draw(false) },
  },
  mounted() {
    this.map = markRaw(new RasterMap(this.$refs.canvas, (error) => { if (error !== undefined) this.tileError = error }))
    this.map.follow = false
    this.map.onTap = (place) => this.choose(place)
    this.controller = new AbortController()
    this.start()
  },
  beforeUnmount() {
    this.closed = true
    clearTimeout(this.timer)
    this.controller.abort()
    this.map.close()
  },
  methods: {
    async start() {
      try {
        // The same tiles and provider as Navigation; Mapbox when it can't be read.
        this.provider = await requestJson("./api/navigation/status", { request: { signal: this.controller.signal } })
      } catch (error) {
        if (error.status === 401) return this.unauthorized()
        this.provider = null
      }
      if (this.closed) return
      this.map.update({ mapProvider: this.provider?.mapProvider, hasGoogleKey: this.provider?.hasGoogleKey,
        googleMap: this.provider?.googleMap }, false)
      this.load()
    },
    async load() {
      clearTimeout(this.timer)
      try {
        const result = await requestJson(traceUrl(this.routeId), { timeout: 20000, request: { signal: this.controller.signal } })
        if (this.closed) return
        if (!validTrace(result) || result.routeId !== this.routeId) throw new Error("This route's GPS could not be read.")
        const first = !this.trace?.points.length
        this.trace = result
        this.status = result.points.length ? "ready" : result.complete ? "empty" : "loading"
        this.draw(first)
        if (!result.complete && !result.waitingForParked && this.polls++ < MAX_POLLS) this.timer = setTimeout(() => this.load(), POLL_MS)
      } catch (error) {
        if (this.closed || error.name === "AbortError") return
        if (error.status === 401 || ["setup_required", "access_unavailable"].includes(error.code)) return this.unauthorized()
        this.status = "unavailable"
        this.error = error.message || "This route's GPS is unavailable."
      }
    },
    draw(fit) {
      if (!this.trace) return
      const { points, breaks } = this.trace
      const traces = []
      if (this.activeSegment !== null) {
        for (const slice of segmentSliceRuns(points, breaks, this.activeSegment)) {
          traces.push({ points: slice, color: "#ffffff", casing: "#ffb224", size: 9 })
        }
      }
      if (this.colorMode === "speed") {
        for (const run of speedRuns(points, breaks, this.trace.isMetric)) {
          traces.push({ points: run.points, color: run.color, casing: run.casing, size: 5 })
        }
      } else {
        const style = Object.fromEntries(TRACE_STATES.map(item => [item.state, item]))
        for (const run of traceRuns(points, breaks)) {
          traces.push({ points: run.points, color: style[run.state].color, casing: style[run.state].casing, size: 5 })
        }
      }
      this.map.traces = traces
      const markers = []
      if (points.length) {
        markers.push({ ...toLocation(points[0]), color: "#3ccf7a", size: 7 })
        if (this.trace.complete) markers.push({ ...toLocation(points[points.length - 1]), color: "#e5484d", size: 7 })
      }
      if (this.colorMode === "speed" && this.peakPoint) {
        markers.push({ ...toLocation(this.peakPoint), color: "#f05545", size: 7 })
      }
      for (const ev of this.events) {
        markers.push({ latitude: ev[0], longitude: ev[1], color: EVENT_STYLE[ev[3]]?.color || "#ffb224", size: 6.5 })
      }
      if (this.activeEvent) {
        markers.push({ latitude: this.activeEvent[0], longitude: this.activeEvent[1], color: "#ffb224", size: 9 })
      } else if (this.point) {
        markers.push({ ...toLocation(this.point), color: "#ffb224", size: 8 })
      }
      this.map.markers = markers
      if (fit) this.overview()
      else this.map.draw()
    },
    overview() {
      if (this.trace?.points.length && this.map.fit(this.trace.points.map(toLocation))) this.map.draw()
    },
    choose(place) {
      if (!this.trace?.points.length) return
      const limit = TAP_PX / metersPerPixelInverse(place.latitude, this.map.zoom)
      if (this.events.length) {
        const eventPoints = this.events.map(ev => [ev[0], ev[1], ev[2], null, 0, ev[4]])
        const hitEvent = nearestPoint(eventPoints, place, limit, eventPoints.map((_, idx) => idx).slice(1))
        if (hitEvent >= 0) {
          this.selectedEvent = hitEvent
          this.selected = -1
          this.draw(false)
          return
        }
      }
      this.selectedEvent = -1
      this.selected = nearestPoint(this.trace.points, place, limit, this.trace.breaks)
      this.draw(false)
    },
    selectEvent(index) {
      const ev = this.events[index]
      if (!ev) return
      this.selectedEvent = index
      this.selected = -1
      this.map.center = { latitude: ev[0], longitude: ev[1] }
      this.draw(false)
    },
    selectPeak() {
      if (this.peakIndex < 0) return
      this.selectedEvent = -1
      this.selected = this.peakIndex
      this.map.center = toLocation(this.trace.points[this.peakIndex])
      this.draw(false)
    },
    canShowSegment(seg) {
      return seg !== null && seg !== undefined && (!Array.isArray(this.availableSegments) || this.availableSegments.includes(seg))
    },
    // seconds into the item's segment footage: points carry [segment, offset] at 5, 6; events at 4, 5
    pointOffset(item, segmentIndex = 5) {
      return momentOffset(item, segmentIndex, this.trace?.points)
    },
    jumpTo(item, segmentIndex = 5) {
      const seg = item[segmentIndex], offset = this.pointOffset(item, segmentIndex)
      if (offset !== null) this.$emit("seek", { segment: seg, seconds: offset })
      this.$emit("segment", seg)
    },
    downloadGpx() {
      if (!this.trace?.points.length) return
      const xml = buildGpx(this.trace, { routeId: this.routeId, startTime: this.startTime, title: this.title })
      const url = URL.createObjectURL(new Blob([xml], { type: "application/gpx+xml" }))
      const link = document.createElement("a")
      link.href = url
      link.download = `${this.routeId.replace(/[^a-zA-Z0-9_-]+/g, "_")}.gpx`
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    },
    eventLabel(kind) { return EVENT_STYLE[kind]?.label || kind },
    eventColor(kind) { return EVENT_STYLE[kind]?.color || "#ffb224" },
    speed(point) { return formatSpeed(point[3], this.trace?.isMetric) },
    elapsed(seconds) { return formatElapsed(seconds) },
  },
  template: `<div class="gx-route-map">
    <section class="gx-navigation-map gx-route-map__map" aria-label="Map of this drive">
      <canvas tabindex="0" ref="canvas" aria-label="Map of this drive. Drag to pan, pinch to zoom, tap the line for details" />
      <div class="gx-navigation-map__controls">
        <button type="button" class="gx-navigation-map__control" :disabled="!trace?.points.length" @click="overview" aria-label="Show whole drive" title="Show whole drive"><i class="bi bi-bounding-box" aria-hidden="true"></i></button>
        <button type="button" class="gx-navigation-map__control" @click="map.changeZoom(1)" aria-label="Zoom in"><i class="bi bi-plus-lg" aria-hidden="true"></i></button>
        <button type="button" class="gx-navigation-map__control" @click="map.changeZoom(-1)" aria-label="Zoom out"><i class="bi bi-dash-lg" aria-hidden="true"></i></button>
      </div>
      <GxNotice v-if="tileError" tone="danger">{{ tileError }}</GxNotice>
      <div v-if="googleMap" class="gx-navigation-map__credits">
        <a class="gx-link" href="https://www.google.com/maps" target="_blank" rel="noopener noreferrer">Google Maps</a> · <span>{{ provider?.googleMap?.copyright || 'Map data © Google' }}</span>
      </div>
      <div v-else class="gx-navigation-map__credits">
        <a class="gx-link" href="https://www.mapbox.com/about/maps/" target="_blank" rel="noopener noreferrer">© Mapbox</a> · <a class="gx-link" href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">© OpenStreetMap</a>
      </div>
    </section>
    <p v-if="status === 'loading'" class="gx-note" role="status">{{ progress || 'Reading this drive’s GPS…' }}</p>
    <GxNotice v-else-if="status === 'unavailable'" tone="danger">{{ error }}<template #actions><button class="gx-btn gx-btn--tonal" @click="status = 'loading'; polls = 0; load()">Retry</button></template></GxNotice>
    <p v-else-if="status === 'empty'" class="gx-note">No GPS fixes were recorded on this drive.</p>
    <template v-else>
      <p v-if="progress" class="gx-note" role="status">{{ progress }}</p>
      <div class="gx-route-map__toolbar">
        <div class="gx-tabs" role="group" aria-label="Map colour mode">
          <button type="button" class="gx-btn gx-btn--tonal" :aria-pressed="colorMode === 'engagement'" @click="colorMode = 'engagement'">Engagement</button>
          <button type="button" class="gx-btn gx-btn--tonal" :aria-pressed="colorMode === 'speed'" @click="colorMode = 'speed'">Speed</button>
        </div>
        <button type="button" class="gx-btn gx-btn--tonal" :disabled="!trace?.points.length" @click="downloadGpx"><i class="bi bi-download" aria-hidden="true"></i>Download GPX</button>
      </div>
      <ul class="gx-route-map__legend" aria-label="Line colours">
        <template v-if="colorMode === 'engagement'">
          <li v-for="item in states" :key="item.key"><span class="gx-route-map__swatch" :style="{ background: item.color }"></span>{{ item.label }}</li>
        </template>
        <template v-else>
          <li v-for="band in bands" :key="band.key"><span class="gx-route-map__swatch" :style="{ background: band.color }"></span>{{ band.label }}</li>
          <li v-if="peakPoint"><button type="button" class="gx-route-map__chip" @click="selectPeak"><span class="gx-route-map__swatch gx-route-map__swatch--dot" style="background:#f05545"></span>Top {{ speed(peakPoint) }}</button></li>
        </template>
        <li><span class="gx-route-map__swatch gx-route-map__swatch--dot" style="background:#3ccf7a"></span>Start</li>
        <li v-if="trace.complete"><span class="gx-route-map__swatch gx-route-map__swatch--dot" style="background:#e5484d"></span>End</li>
        <li v-if="activeSegment !== null"><span class="gx-route-map__swatch" style="background:#ffb224"></span>Segment {{ activeSegment }}</li>
        <li class="gx-note">{{ distance }}</li>
      </ul>
      <div v-if="events.length" class="gx-route-map__events" aria-label="Notable drive moments">
        <button v-for="(ev, idx) in events" :key="idx" type="button" class="gx-route-map__chip" :aria-pressed="selectedEvent === idx" @click="selectEvent(idx)">
          <span class="gx-route-map__swatch gx-route-map__swatch--dot" :style="{ background: eventColor(ev[3]) }"></span>{{ eventLabel(ev[3]) }} · {{ elapsed(ev[2]) }}
        </button>
      </div>
      <div v-if="activeEvent" class="gx-route-map__point" role="status">
        <span><strong>{{ eventLabel(activeEvent[3]) }}</strong> at {{ elapsed(activeEvent[2]) }} into the drive</span>
        <button v-if="canShowSegment(activeEvent[4])" type="button" class="gx-btn gx-btn--tonal" @click="jumpTo(activeEvent, 4)">Show segment {{ activeEvent[4] }}<template v-if="pointOffset(activeEvent, 4) !== null"> · {{ elapsed(pointOffset(activeEvent, 4)) }}</template></button>
      </div>
      <div v-else-if="point" class="gx-route-map__point" role="status">
        <span><strong>{{ elapsed(point[2]) }}</strong> into the drive · {{ speed(point) }} · {{ states.find(item => item.state === point[4])?.label || '' }}</span>
        <button v-if="canShowSegment(point[5])" type="button" class="gx-btn gx-btn--tonal" @click="jumpTo(point, 5)">Show segment {{ point[5] }}<template v-if="pointOffset(point, 5) !== null"> · {{ elapsed(pointOffset(point, 5)) }}</template></button>
      </div>
      <p v-else class="gx-note">Tap the line or an event pin to see the time and speed there.</p>
    </template>
  </div>`,
}
