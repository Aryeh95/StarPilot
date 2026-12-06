import { markRaw } from "../vendor/vue/vue.esm-browser.js"
import { GxNotice } from "./notice.js"
import { RasterMap, metersPerPixelInverse } from "./navigation-map.js"
import { requestJson } from "./startup.js"
import { TRACE_STATES, traceUrl, validTrace, traceRuns, toLocation, nearestPoint, formatElapsed, formatSpeed,
  traceDistance } from "./route-trace.js"

const POLL_MS = 1200      // while the device reads more of the route
const MAX_POLLS = 120
const TAP_PX = 28

// A saved route's GPS trace on the navigation map, coloured by who was steering.
export const RouteMap = {
  components: { GxNotice },
  props: { routeId: { type: String, required: true }, unauthorized: { type: Function, required: true } },
  emits: ["segment"],
  data: () => ({ trace: null, status: "loading", error: "", tileError: "", selected: -1, provider: null, polls: 0 }),
  computed: {
    states() { return TRACE_STATES.filter(item => this.trace?.points.some(point => point[4] === item.state)) },
    point() { return this.selected >= 0 ? this.trace?.points[this.selected] : null },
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
      const { points, breaks } = this.trace
      const style = Object.fromEntries(TRACE_STATES.map(item => [item.state, item]))
      this.map.traces = traceRuns(points, breaks).map(run => ({ points: run.points, color: style[run.state].color,
        casing: style[run.state].casing, size: 5 }))
      const markers = []
      if (points.length) {
        markers.push({ ...toLocation(points[0]), color: "#3ccf7a", size: 7 })
        if (this.trace.complete) markers.push({ ...toLocation(points[points.length - 1]), color: "#e5484d", size: 7 })
      }
      if (this.point) markers.push({ ...toLocation(this.point), color: "#ffb224", size: 8 })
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
      this.selected = nearestPoint(this.trace.points, place, limit)
      this.draw(false)
    },
    speed(point) { return formatSpeed(point[3], this.trace?.isMetric) },
    elapsed(point) { return formatElapsed(point[2]) },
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
      <ul class="gx-route-map__legend" aria-label="Line colours">
        <li v-for="item in states" :key="item.key"><span class="gx-route-map__swatch" :style="{ background: item.color }"></span>{{ item.label }}</li>
        <li><span class="gx-route-map__swatch gx-route-map__swatch--dot" style="background:#3ccf7a"></span>Start</li>
        <li v-if="trace.complete"><span class="gx-route-map__swatch gx-route-map__swatch--dot" style="background:#e5484d"></span>End</li>
        <li class="gx-note">{{ distance }}</li>
      </ul>
      <div v-if="point" class="gx-route-map__point" role="status">
        <span><strong>{{ elapsed(point) }}</strong> into the drive · {{ speed(point) }} · {{ states.find(item => item.state === point[4])?.label || '' }}</span>
        <button v-if="point[5] !== null && point[5] !== undefined" type="button" class="gx-btn gx-btn--tonal" @click="$emit('segment', point[5])">Show segment {{ point[5] }}</button>
      </div>
      <p v-else class="gx-note">Tap the line to see the time and speed there.</p>
    </template>
  </div>`,
}
