/**
 * Canvas renderers for the chart-like display kinds of quanta.visualization (and any extension
 * that emits the same specs): "plot", "bars" and "candles". Pure drawing; no Vue.
 *
 * A plot spec is {x: Axis, y: Axis, series: [{name, color, mode: line|step|scatter, x[], y[], size?}],
 * stacked?, lines?: [{axis: x|y, value, color, label}], peak?: {x, y}, status?}.
 */
export interface Axis { label?: string; unit?: string; log?: boolean; min?: number | null; max?: number | null; time?: boolean }
export interface Series { name: string; color: string; mode?: string; x: (number | null)[]; y: (number | null)[]; size?: number }
export interface Cursor { x: number; y: number }

const GRID = '#ffffff14'
const TEXT = '#9aa3b2'
const FONT = '11px ui-sans-serif, system-ui, sans-serif'

type Range = [number, number]
const ok = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

export function fmt(v: number, span = Math.abs(v)): string {
  if (!ok(v)) return '-'
  const a = Math.abs(v)
  if (a !== 0 && (a >= 1e6 || a < 1e-3)) return v.toExponential(2).replace('e+', 'e')
  const digits = span >= 100 ? 0 : span >= 10 ? 1 : span >= 1 ? 2 : Math.min(6, Math.ceil(-Math.log10(span || 1)) + 2)
  return String(Number(v.toFixed(digits)))
}

function range(values: Iterable<number | null>, ax: Axis, pad = 0.05): Range {
  let lo = Infinity, hi = -Infinity
  for (const v of values) {
    if (!ok(v) || (ax.log && v <= 0)) continue
    if (v < lo) lo = v
    if (v > hi) hi = v
  }
  if (ok(ax.min) && (!ax.log || ax.min > 0)) lo = ax.min
  if (ok(ax.max) && (!ax.log || ax.max > 0)) hi = ax.max
  if (!ok(lo) || !ok(hi)) return ax.log ? [1, 10] : [0, 1]
  if (ax.log) {
    let a = Math.log10(lo), b = Math.log10(hi)
    if (b - a < 1e-9) { a -= 0.5; b += 0.5 }
    return [a, b]
  }
  if (hi - lo < 1e-12 * Math.max(1, Math.abs(hi))) { const d = Math.abs(hi) * 0.1 || 1; lo -= d; hi += d }
  else if (!ok(ax.min) && !ok(ax.max)) { const d = (hi - lo) * pad; lo -= d; hi += d }
  return [lo, hi]
}

function ticks([a, b]: Range, log: boolean | undefined, n: number): number[] {
  if (log) {
    const out: number[] = []
    const step = Math.max(1, Math.ceil((b - a) / n))
    for (let e = Math.ceil(a); e <= b + 1e-9; e += step) out.push(e)
    return out
  }
  const raw = (b - a) / Math.max(1, n)
  const mag = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw
  const out: number[] = []
  for (let v = Math.ceil(a / step) * step; v <= b + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v)
  return out
}

interface Frame { l: number; t: number; w: number; h: number; xr: Range; yr: Range; x: Axis; y: Axis }
const tx = (f: Frame, v: number) => f.l + ((f.x.log ? Math.log10(v) : v) - f.xr[0]) / (f.xr[1] - f.xr[0]) * f.w
const ty = (f: Frame, v: number) => f.t + f.h - ((f.y.log ? Math.log10(v) : v) - f.yr[0]) / (f.yr[1] - f.yr[0]) * f.h

/** Timestamp axes: wall-clock values (seconds since 1970) read as time of day. */
const wall = (ax: Axis, r: Range) => !!ax.time && !ax.log && r[0] > 1e8
function clock(v: number, span: number): string {
  const d = new Date(v * 1000)
  const p2 = (n: number) => String(n).padStart(2, '0')
  const s = `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`
  return span < 10 ? `${s}.${String(d.getMilliseconds()).padStart(3, '0').slice(0, span < 1 ? 3 : 1)}` : s
}
function xText(ax: Axis, r: Range, v: number) { return wall(ax, r) ? clock(v, r[1] - r[0]) : fmt(v, r[1] - r[0]) }

function label(ax: Axis) {
  return [ax.label, ax.unit && `(${ax.unit})`].filter(Boolean).join(' ')
}

function drawAxes(c: CanvasRenderingContext2D, f: Frame, compact: boolean, showX = true) {
  c.font = FONT
  c.fillStyle = TEXT
  c.strokeStyle = GRID
  c.lineWidth = 1
  const span = (r: Range) => r[1] - r[0]
  const xt = ticks(f.xr, f.x.log, compact ? 2 : Math.max(2, Math.floor(f.w / (wall(f.x, f.xr) ? 100 : 80))))
  const yt = ticks(f.yr, f.y.log, compact ? 3 : Math.max(2, Math.floor(f.h / 40)))
  c.textAlign = 'right'; c.textBaseline = 'middle'
  for (const v of yt) {
    const y = f.t + f.h - (v - f.yr[0]) / span(f.yr) * f.h
    c.beginPath(); c.moveTo(f.l, Math.round(y) + 0.5); c.lineTo(f.l + f.w, Math.round(y) + 0.5); c.stroke()
    c.fillText(f.y.log ? `1e${v}` : fmt(v, span(f.yr)), f.l - 4, y)
  }
  if (showX) {
    c.textAlign = 'center'; c.textBaseline = 'top'
    for (const v of xt) {
      const x = f.l + (v - f.xr[0]) / span(f.xr) * f.w
      c.beginPath(); c.moveTo(Math.round(x) + 0.5, f.t); c.lineTo(Math.round(x) + 0.5, f.t + f.h); c.stroke()
      c.fillText(f.x.log ? `1e${v}` : xText(f.x, f.xr, v), x, f.t + f.h + 3)
    }
  }
  c.strokeStyle = '#ffffff33'
  c.strokeRect(f.l + 0.5, f.t + 0.5, f.w, f.h)
  if (!compact) {
    c.fillStyle = TEXT
    const xl = wall(f.x, f.xr) ? 'time of day' : label(f.x)
    if (showX && xl) { c.textAlign = 'center'; c.textBaseline = 'bottom'; c.fillText(xl, f.l + f.w / 2, f.t + f.h + 30) }
    if (label(f.y)) {
      c.save(); c.translate(12, f.t + f.h / 2); c.rotate(-Math.PI / 2)
      c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText(label(f.y), 0, 0); c.restore()
    }
  }
}

function margins(compact: boolean, y: Axis) {
  return compact ? { l: 36, r: 6, t: 6, b: 16 } : { l: label(y) ? 64 : 54, r: 14, t: 12, b: 36 }
}

function drawSeries(c: CanvasRenderingContext2D, f: Frame, s: Series) {
  c.save()
  c.beginPath(); c.rect(f.l, f.t, f.w, f.h); c.clip()
  c.strokeStyle = s.color; c.fillStyle = s.color; c.lineWidth = 1.25
  const n = Math.min(s.x.length, s.y.length)
  if (s.mode === 'scatter') {
    const r = Math.max(1, (s.size ?? 3) / 2)
    for (let i = 0; i < n; i++) {
      const x = s.x[i], y = s.y[i]
      if (!ok(x) || !ok(y) || (f.x.log && x <= 0) || (f.y.log && y <= 0)) continue
      c.fillRect(tx(f, x) - r, ty(f, y) - r, r * 2, r * 2)
    }
  } else {
    c.beginPath()
    let pen = false, py = 0
    for (let i = 0; i < n; i++) {
      const x = s.x[i], y = s.y[i]
      if (!ok(x) || !ok(y) || (f.x.log && x <= 0) || (f.y.log && y <= 0)) { pen = false; continue }
      const X = tx(f, x), Y = ty(f, y)
      if (!pen) c.moveTo(X, Y)
      else if (s.mode === 'step') { c.lineTo(X, py); c.lineTo(X, Y) }
      else c.lineTo(X, Y)
      pen = true; py = Y
    }
    c.stroke()
  }
  c.restore()
}

function legend(c: CanvasRenderingContext2D, f: Frame, series: Series[]) {
  c.font = FONT; c.textAlign = 'left'; c.textBaseline = 'middle'
  let y = f.t + 9
  const w = Math.max(...series.map((s) => c.measureText(s.name).width)) + 22
  c.fillStyle = '#0009'; c.fillRect(f.l + f.w - w - 6, f.t + 2, w + 4, series.length * 14 + 4)
  for (const s of series) {
    c.fillStyle = s.color; c.fillRect(f.l + f.w - w, y - 1, 12, 3)
    c.fillStyle = TEXT; c.fillText(s.name, f.l + f.w - w + 16, y)
    y += 14
  }
}

function nearest(xs: (number | null)[], x: number): number {
  let best = -1, d = Infinity
  for (let i = 0; i < xs.length; i++) { const v = xs[i]; if (ok(v) && Math.abs(v - x) < d) { d = Math.abs(v - x); best = i } }
  return best
}

function hover(c: CanvasRenderingContext2D, frames: [Frame, Series[]][], cur: Cursor) {
  for (const [f, series] of frames) {
    if (cur.x < f.l || cur.x > f.l + f.w || cur.y < f.t || cur.y > f.t + f.h) continue
    const xv = f.xr[0] + (cur.x - f.l) / f.w * (f.xr[1] - f.xr[0])
    const x = f.x.log ? 10 ** xv : xv
    c.strokeStyle = '#ffffff55'; c.setLineDash([3, 3])
    c.beginPath(); c.moveTo(cur.x + 0.5, f.t); c.lineTo(cur.x + 0.5, f.t + f.h); c.stroke(); c.setLineDash([])
    const lines = [wall(f.x, f.xr) ? clock(x, 0) : `x ${fmt(x, f.xr[1] - f.xr[0])}${f.x.unit ? ` ${f.x.unit}` : ''}`]
    for (const s of series) {
      const i = nearest(s.x, x)
      if (i < 0) continue
      const y = s.y[i]
      if (ok(y) && ok(s.x[i])) {
        c.fillStyle = s.color; c.beginPath(); c.arc(tx(f, s.x[i] as number), ty(f, y), 3, 0, Math.PI * 2); c.fill()
      }
      lines.push(`${s.name}: ${ok(y) ? fmt(y, f.yr[1] - f.yr[0]) : '-'}${f.y.unit ? ` ${f.y.unit}` : ''}`)
    }
    box(c, f, cur, lines)
  }
}

function box(c: CanvasRenderingContext2D, f: Frame, cur: Cursor, lines: string[]) {
  c.font = FONT; c.textAlign = 'left'; c.textBaseline = 'top'
  const w = Math.max(...lines.map((l) => c.measureText(l).width)) + 10, h = lines.length * 14 + 6
  const x = cur.x + w + 12 > f.l + f.w ? cur.x - w - 8 : cur.x + 8
  const y = Math.min(Math.max(f.t, cur.y - h / 2), f.t + f.h - h)
  c.fillStyle = '#000c'; c.fillRect(x, y, w, h)
  c.fillStyle = '#e6e9ef'
  lines.forEach((l, i) => c.fillText(l, x + 5, y + 4 + i * 14))
}

export function drawPlot(c: CanvasRenderingContext2D, W: number, H: number, d: any, compact: boolean, cur?: Cursor | null) {
  const x: Axis = d.x ?? {}, y: Axis = d.y ?? {}
  const series: Series[] = Array.isArray(d.series) ? d.series : []
  const m = margins(compact, y)
  const groups: Series[][] = d.stacked && series.length > 1 ? series.map((s) => [s]) : [series]
  const xr = range(series.flatMap((s) => s.x), x, 0)
  const gap = compact ? 4 : 8
  const ph = (H - m.t - m.b - gap * (groups.length - 1)) / groups.length
  const frames: [Frame, Series[]][] = []
  groups.forEach((g, i) => {
    const vals = g.flatMap((s) => s.y)
    for (const l of d.lines ?? []) if (l.axis === 'y' && !d.stacked) vals.push(l.value)
    const f: Frame = { l: m.l, t: m.t + i * (ph + gap), w: W - m.l - m.r, h: ph, xr, yr: range(vals, y), x, y }
    if (f.w < 10 || f.h < 6) return
    drawAxes(c, f, compact, i === groups.length - 1)
    for (const l of d.lines ?? []) refLine(c, f, l)
    for (const s of g) drawSeries(c, f, s)
    if (d.peak && ok(d.peak.x) && ok(d.peak.y)) {
      c.fillStyle = '#f2c94c'; c.beginPath(); c.arc(tx(f, d.peak.x), ty(f, d.peak.y), 3, 0, Math.PI * 2); c.fill()
      if (!compact) {
        c.font = FONT; c.textAlign = 'left'; c.textBaseline = 'bottom'
        c.fillText(`${fmt(d.peak.x)}${x.unit ? ` ${x.unit}` : ''}`, tx(f, d.peak.x) + 5, ty(f, d.peak.y) - 2)
      }
    }
    if ((g.length > 1 || (d.stacked && !compact)) && (!compact || g.length <= 4)) legend(c, f, g)
    frames.push([f, g])
  })
  if (!series.length) empty(c, W, H, 'no data')
  if (d.status) {
    c.font = FONT; c.textAlign = 'left'; c.textBaseline = 'top'
    c.fillStyle = d.status === 'triggered' || d.status === 'armed' ? '#6fcf97' : TEXT
    c.fillText(d.status + (d.triggers ? ` (${d.triggers})` : ''), m.l + 4, m.t + 2)
  }
  if (cur && !compact) hover(c, frames, cur)
}

function refLine(c: CanvasRenderingContext2D, f: Frame, l: any) {
  if (!ok(l.value)) return
  const v = l.axis === 'x' ? tx(f, l.value) : ty(f, l.value)
  if (!ok(v) || (l.axis === 'x' ? v < f.l || v > f.l + f.w : v < f.t || v > f.t + f.h)) return
  c.save(); c.strokeStyle = l.color || '#888'; c.setLineDash([4, 3]); c.beginPath()
  if (l.axis === 'x') { c.moveTo(v, f.t); c.lineTo(v, f.t + f.h) } else { c.moveTo(f.l, v); c.lineTo(f.l + f.w, v) }
  c.stroke(); c.restore()
  if (l.label) { c.font = FONT; c.fillStyle = l.color || TEXT; c.textAlign = 'right'; c.textBaseline = 'bottom'; c.fillText(l.label, f.l + f.w - 3, v - 2) }
}

function empty(c: CanvasRenderingContext2D, W: number, H: number, text: string) {
  c.font = FONT; c.fillStyle = TEXT; c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText(text, W / 2, H / 2)
}

export function drawBars(c: CanvasRenderingContext2D, W: number, H: number, d: any, compact: boolean, cur?: Cursor | null) {
  const edges: number[] = d.edges ?? [], counts: number[] = d.counts ?? []
  const x: Axis = d.x ?? {}, y: Axis = { ...(d.y ?? {}) }
  if (!counts.length) return empty(c, W, H, 'no data')
  const m = margins(compact, y)
  const yr = range([0, ...counts], y.log ? y : { ...y, min: ok(y.min) ? y.min : 0 })
  const f: Frame = { l: m.l, t: m.t, w: W - m.l - m.r, h: H - m.t - m.b, xr: range(edges, { ...x, log: false }, 0), yr, x: { ...x, log: false }, y }
  drawAxes(c, f, compact)
  c.fillStyle = d.color || '#4ea1ff'
  let hit = -1
  counts.forEach((n, i) => {
    if (!ok(n) || (y.log && n <= 0)) return
    const x0 = tx(f, edges[i]), x1 = tx(f, edges[i + 1]), top = ty(f, n), base = y.log ? f.t + f.h : ty(f, Math.max(yr[0], 0))
    c.globalAlpha = cur && cur.x >= x0 && cur.x < x1 ? 1 : 0.8
    if (cur && cur.x >= x0 && cur.x < x1) hit = i
    c.fillRect(x0 + 0.5, Math.min(top, base), Math.max(1, x1 - x0 - 1), Math.abs(base - top))
  })
  c.globalAlpha = 1
  if (!compact && d.n != null) {
    c.font = FONT; c.fillStyle = TEXT; c.textAlign = 'left'; c.textBaseline = 'top'
    c.fillText(`n ${d.n}  mean ${fmt(d.mean ?? NaN)}  std ${fmt(d.std ?? NaN)}`, f.l + 4, f.t + 3)
  }
  if (cur && hit >= 0 && !compact) box(c, f, cur, [`${fmt(edges[hit])} .. ${fmt(edges[hit + 1])}`, `count ${fmt(counts[hit])}`])
}

export function drawCandles(c: CanvasRenderingContext2D, W: number, H: number, d: any, compact: boolean, cur?: Cursor | null) {
  const rows: number[][] = d.candles ?? []
  if (!rows.length) return empty(c, W, H, 'no data')
  const x: Axis = { ...(d.x ?? {}), log: false }, y: Axis = d.y ?? {}
  const m = margins(compact, y)
  const ts = rows.map((r) => r[0])
  const step = ts.length > 1 ? (ts[ts.length - 1] - ts[0]) / (ts.length - 1) : 1
  const xr = range([ts[0] - step / 2, ts[ts.length - 1] + step / 2], x, 0)
  const f: Frame = { l: m.l, t: m.t, w: W - m.l - m.r, h: H - m.t - m.b, xr, yr: range(rows.flatMap((r) => [r[2], r[3]]), y), x, y }
  drawAxes(c, f, compact)
  const bw = Math.max(1, (f.w / Math.max(1, (xr[1] - xr[0]) / (step || 1))) * 0.7)
  let hit = -1
  c.save(); c.beginPath(); c.rect(f.l, f.t, f.w, f.h); c.clip()
  rows.forEach((r, i) => {
    const [t, o, h, l, cl] = r
    if (![t, o, h, l, cl].every(ok)) return
    const X = tx(f, t), up = cl >= o
    c.strokeStyle = c.fillStyle = up ? d.up_color || '#26a69a' : d.down_color || '#ef5350'
    c.beginPath(); c.moveTo(X + 0.5, ty(f, h)); c.lineTo(X + 0.5, ty(f, l)); c.stroke()
    const a = ty(f, o), b = ty(f, cl)
    c.globalAlpha = d.open && i === rows.length - 1 ? 0.5 : 1
    c.fillRect(X - bw / 2, Math.min(a, b), bw, Math.max(1, Math.abs(a - b)))
    c.globalAlpha = 1
    if (cur && Math.abs(cur.x - X) <= Math.max(bw / 2, 3)) hit = i
  })
  c.restore()
  if (cur && hit >= 0 && !compact) {
    const [t, o, h, l, cl, v] = rows[hit]
    box(c, f, cur, [wall(x, f.xr) ? clock(t, 0) : `t ${fmt(t)}`, `open ${fmt(o)}`, `high ${fmt(h)}`, `low ${fmt(l)}`, `close ${fmt(cl)}`, ...(ok(v) ? [`count ${v}`] : [])])
  }
}
