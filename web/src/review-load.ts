// The Review Load page (review-load.html). Wording is in the HTML; this
// loads all.json, draws the charts and the directory table, and looks a
// reviewer up by the address typed (never offering completions: their data
// is in a bucket that can't be listed) to add their figures. The
// address is never put in the URL.
import { Chart, Filler, type ChartDataset, type Plugin } from 'chart.js';
import { readTheme, weekAxis, withAlpha, type Theme } from './charts.ts';
import { weekMonday, weekSunday, weekTitle } from './data.ts';
import { isPersonFile, looksLikeEmail, personFile } from './feedback.ts';
import { fmtDay, fmtFactor, fmtInt, fmtNum } from './format.ts';
import {
  buildOwnerLoad,
  buildPersonFromPayload,
  change,
  codeAll,
  CODES,
  dirRows,
  dirTree,
  formatLoadHash,
  linesYoyCurve,
  log1pTicks,
  log1pY,
  logShade,
  meanLines,
  overallPct,
  parseQuarterLoad,
  PERIODS,
  quarterStartMs,
  readCodeHash,
  readPeriodHash,
  resolveOwnerDir,
  reviewersPerCommit,
  ownRow,
  PCT_KEYS,
  pctHours,
  personSeries,
  quarterLabel,
  ratio,
  sortOwnerLoad,
  topReviewerSeries,
  topReviewerSummary,
  totalLines,
  waitShade,
  type All,
  type Code,
  type DirRow,
  type OwnerMetric,
  type OwnerSortKey,
  type PctKey,
  type Period,
  type Person,
  type QuarterLoadFile,
  type Series,
  type Spread,
  type PersonFile,
  type TopReviewer,
} from './load.ts';
import { LOAD_PEOPLE, LOAD_QUARTERS, r2Url } from './r2.ts';
import { fragment, msg, type Vars } from './text.ts';
import { showDataSpan } from './data-span.ts';
import { initAnchors } from './anchors.ts';

declare global {
  interface Window {
    __rl?: {
      all: All | null;
      person: Person | null;
      period: Period;
      code: Code;
      charts: Record<string, Chart>;
      linesYoyChart: Chart | null;
      ownersChart: Chart | null;
      topSummaryChart: Chart | null;
      topCharts: Chart[];
    };
  }
}

Chart.register(Filler);

const $ = <T extends Element = HTMLElement>(sel: string) => document.querySelector<T>(sel)!;
const DATA = 'review-load/';
/** A table cell needs this many reviewer turns to show a percentile. */
const MIN_TURNS = 5;
/** The OWNERS table shows a share of non-committers' lines from this many. */
const MIN_NEW_LINES = 1000;
/** Rows shown initially in the individual OWNERS table before "Show all". */
const OWNERS_PAGE_SIZE = 50;

const state = {
  all: null as All | null,
  person: null as Person | null,
  personBundle: null as { all: Person; prod: Person | null } | null,
  period: (readPeriodHash(location.hash) ?? 'quarter') as Period,
  code: (readCodeHash(location.hash) ?? 'all') as Code,
  expanded: new Set<string>(),
  ownersExpanded: new Set<string>(),
  /** The table's percentile. */
  pct: 'p90' as PctKey,
  /** Owners' review load filters and sort state. */
  ownerFrom: '',
  ownerTo: '',
  ownerDir: '',
  ownerMetric: 'cls' as OwnerMetric,
  ownerSort: 'cls' as OwnerSortKey,
  ownerAsc: false,
  ownerShowAll: false,
  quarterCache: new Map<string, QuarterLoadFile | null>(),
  ownerSeq: 0,
  topSmooth: 4 as 4 | 1,
};
const charts: Record<string, Chart> = {};
let linesYoyChart: Chart | null = null;
let ownersChart: Chart | null = null;
let topSummaryChart: Chart | null = null;
const topCharts: Chart[] = [];
window.__rl = { all: null, person: null, period: state.period, code: state.code, charts, linesYoyChart: null, ownersChart: null, topSummaryChart: null, topCharts };

const put = (target: Element, key: string, vars: Vars = {}) => target.replaceChildren(fragment(key, vars));

async function getJson<T>(url: string): Promise<T | null> {
  const r = await fetch(url);
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return (await r.json()) as T;
}

function el<K extends keyof HTMLElementTagNameMap>(tag: K, text?: string, cls?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

const ok = (v: number | null | undefined): v is number => v !== null && v !== undefined && Number.isFinite(v);
const fmtBig = (v: number) =>
  fmtNum(v, { notation: 'compact', maximumFractionDigits: (v >= 1e3 && v < 1e4) || (v >= 1e6 && v < 1e7) ? 1 : 0 });
const fmtHours = (v: number | null | undefined) =>
  (ok(v) ? `${fmtNum(v, { maximumFractionDigits: v < 10 ? 1 : 0 })} h` : '–');
const fmtChange = (v: number | null | undefined) =>
  (ok(v) ? `${v >= 0 ? '+' : '−'}${fmtNum(Math.abs(v), { style: 'percent', maximumFractionDigits: 0 })}` : '–');
const fmtMean = (v: number) => fmtNum(v, { maximumFractionDigits: v < 10 ? 1 : 0 });

// ---- charts

const theme = () => readTheme();
const youColor = (t: Theme) => t.series[7];

function destroy(name: string) {
  charts[name]?.destroy();
  delete charts[name];
}

const axis = (t: Theme, title: string) => ({ grid: { color: t.grid }, title: { display: true, text: title, color: t.text },
  ticks: { color: t.text, font: { family: t.font } } });

interface Key { label: string; color: string; dash?: boolean; band?: boolean }

function legend(target: Element, items: Key[]) {
  target.replaceChildren(...items.map((l) => {
    const li = el('li');
    const sw = el('span', undefined, l.dash ? 'swatch swatch-dash' : l.band ? 'swatch swatch-band' : 'swatch');
    sw.style.setProperty('--color', l.color);
    li.append(sw, document.createTextNode(l.label));
    return li;
  }));
}

type Line = ChartDataset<'bar' | 'line', (number | null)[]>;
const line = (label: string, data: (number | null)[], color: string, more: object = {}): Line => ({
  type: 'line' as const, label, data, borderColor: color, backgroundColor: color, borderWidth: 2, pointRadius: 0, pointHoverRadius: 4,
  tension: 0, spanGaps: false, ...more });
const youLine = (t: Theme, data: (number | null)[], more: object = {}): Line =>
  line(msg('legend-you'), data, youColor(t), { borderWidth: 3, pointRadius: 2.5, spanGaps: true, order: 0, ...more });

interface View {
  weekly: boolean;
  s: Series;
  labels: string[];
  weeks: string[] | null;
  unit: string;
  yoyStep: number;
  from: string;
  to: string;
  first: string;
  last: string;
  i: number;
  attFrom: number;
  /** The looked-up reviewer's overlay stays quarterly for now. */
  you: Person | null;
}

const hasWeekly = (all: All | null): boolean => Boolean(all?.weekly && all.weekly.weeks.length > 0);
const hasProd = (all: All | null): boolean => Boolean(all?.prod);
const isProd = (): boolean => state.code === 'prod' && hasProd(state.all);
const curAll = (): All | null => (state.all ? codeAll(state.all, isProd() ? 'prod' : 'all') : null);

function syncActivePerson() {
  state.person = !state.personBundle ? null : isProd() ? state.personBundle.prod : state.personBundle.all;
  window.__rl!.person = state.person;
}

function activeView(all: All): View {
  if (state.period === 'week' && hasWeekly(all)) {
    const w = all.weekly!;
    const ws = w.weeks;
    const attStart = quarterStartMs(all.attention_from);
    const attIdx = ws.findIndex((wk) => weekMonday(wk).getTime() >= attStart);
    return {
      weekly: true,
      s: w,
      labels: ws.map(weekTitle),
      weeks: ws,
      unit: msg('unit-week'),
      yoyStep: 52,
      from: fmtDay(weekMonday(ws[0])),
      to: fmtDay(weekSunday(ws.at(-1)!)),
      first: msg('week-of', { day: fmtDay(weekMonday(ws[0])) }),
      last: msg('week-of', { day: fmtDay(weekMonday(ws.at(-1)!)) }),
      i: ws.length - 1,
      attFrom: attIdx >= 0 ? attIdx : ws.length,
      you: null,
    };
  }
  const qs = all.quarters;
  const from = quarterLabel(qs[0]);
  const last = quarterLabel(qs.at(-1)!);
  return {
    weekly: false,
    s: all,
    labels: qs.map(quarterLabel),
    weeks: null,
    unit: msg('unit-quarter'),
    yoyStep: 4,
    from,
    to: last,
    first: from,
    last,
    i: qs.length - 1,
    attFrom: Math.max(0, qs.indexOf(all.attention_from)),
    you: state.person,
  };
}

/** A chart over the active timeframe from index `from`; `format` writes a tooltip line's value, `extra`
 * adds to it (given the index into the full timeframe). */
function draw(name: string, v: View, datasets: Line[], t: Theme,
  scales: Record<string, object>, format: (val: number, dataset: number) => string,
  extra?: (dataset: number, i: number) => string, from = 0) {
  destroy(name);
  for (const d of datasets) d.data = d.data.slice(from);
  const x = v.weeks
    ? { ...weekAxis(t, v.weeks.slice(from)), title: { display: true, text: msg('axis-week'), color: t.text } }
    : { ...axis(t, msg('axis-quarter')), grid: { display: false } };
  charts[name] = new Chart<'bar' | 'line', (number | null)[], string>($<HTMLCanvasElement>(`#rl-${name}`), {
    type: 'line',
    data: { labels: v.labels.slice(from), datasets },
    options: {
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: 'index', intersect: false },
      font: { family: t.font },
      scales: { x, ...scales },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (i) => {
              const val = i.parsed.y;
              if (!ok(val)) return '';
              return `${i.dataset.label}: ${format(val, i.datasetIndex)}${extra?.(i.datasetIndex, i.dataIndex + from) ?? ''}`;
            },
          },
        },
      },
    },
  });
}

function renderCommits() {
  const all = curAll()!;
  const v = activeView(all);
  const { s, i, you: p } = v;
  const t = theme();
  put($('#rl-commits-title'), 'commits-title', { unit: v.unit });
  const keys: Key[] = [{ label: msg('legend-commits'), color: t.series[0] }, { label: msg('legend-human'), color: t.series[2] }];
  const datasets: Line[] = [line(keys[0].label, s.commits, keys[0].color), line(keys[1].label, s.human, keys[1].color)];
  const scales: Record<string, object> = { y: { ...axis(t, msg('axis-commits')), beginAtZero: true } };
  if (p) {
    keys.push({ label: msg('legend-you-commits'), color: youColor(t) });
    datasets.push(youLine(t, personSeries(p, all.quarters, (val) => val[0]), { yAxisID: 'you' }));
    scales.you = { ...axis(t, msg('axis-you-commits')), position: 'right', beginAtZero: true, grid: { display: false } };
  }
  legend($('#rl-commits-legend'), keys);
  draw('commits', v, datasets, t, scales, (val) => fmtInt(val));
  const yoy = i >= v.yoyStep ? change(s.human[i], s.human[i - v.yoyStep]) : null;
  put($('#rl-commits-note'), 'commits-note', { from: v.from, to: v.to, last: v.last, unit: v.unit,
    n: fmtInt(s.commits[i]), human: fmtInt(s.human[i]), you: !!p, prod: isProd(),
    change: ok(yoy) ? `${fmtNum(Math.abs(yoy), { style: 'percent', maximumFractionDigits: 0 })} ${msg(yoy >= 0 ? 'more' : 'fewer')}` : '' });
}

/** The datasets of a spread drawn as the Feedback Index draws one: the 10th–90th percentile and the
 * middle half shaded, the median a line (datasets 0–4); and its legend. */
function fan(sp: Spread, t: Theme): { datasets: Line[]; keys: Key[] } {
  const wide = withAlpha(t.series[0], 0.14);
  const mid = withAlpha(t.series[0], 0.3);
  const band = (label: string, data: (number | null)[], more: object): Line =>
    line(label, data, 'transparent', { borderWidth: 0, pointHoverRadius: 0, tension: 0.3, ...more });
  return {
    datasets: [
      band(msg('tip-p90'), sp.p90, { backgroundColor: wide, fill: '+1', order: 4 }),
      band(msg('tip-p10'), sp.p10, { fill: false, order: 4 }),
      band(msg('tip-p75'), sp.p75, { backgroundColor: mid, fill: '+1', order: 3 }),
      band(msg('tip-p25'), sp.p25, { fill: false, order: 3 }),
      line(msg('legend-median'), sp.p50, t.series[0], { borderWidth: 2.5, tension: 0.3, fill: false, order: 1 }),
    ],
    keys: [{ label: msg('legend-median'), color: t.series[0] },
      { label: msg('legend-mid'), color: mid, band: true }, { label: msg('legend-wide'), color: wide, band: true }],
  };
}

/** A fan with the looked-up reviewer's line (`you`, labelled `youKey`) on top. */
function fanWithYou(sp: Spread, t: Theme, you: (number | null)[] | null, youKey: string) {
  const f = fan(sp, t);
  if (you) {
    f.keys.unshift({ label: msg(youKey), color: youColor(t) });
    f.datasets.push(youLine(t, you, { label: msg(youKey) }));
  }
  return f;
}

function renderLines() {
  const all = curAll()!;
  const v = activeView(all);
  const { s: ser, i, you: p } = v;
  const t = theme();
  const mean = meanLines(ser);
  const s = ser.reviewer_lines;
  const pos = (xs: (number | null)[]) => xs.map((x) => (ok(x) && x > 0 ? x : null));
  const logSp: Spread = {
    ...s,
    p10: pos(s.p10),
    p25: pos(s.p25),
    p50: pos(s.p50),
    p75: pos(s.p75),
    p90: pos(s.p90),
    p99: s.p99 ? pos(s.p99) : undefined,
  };
  const youRaw = p ? personSeries(p, all.quarters, (val) => val[1]) : null;
  const { datasets, keys } = fanWithYou(logSp, t, youRaw ? pos(youRaw) : null, 'legend-you');
  if (logSp.p99) {
    // Drawn dashed above the 10th–90th band; inserted right after Median (index 4), before You.
    datasets.splice(5, 0, line(msg('tip-p99'), logSp.p99, t.series[0], {
      borderWidth: 1.75, borderDash: [5, 4], tension: 0.3, fill: false, order: 2,
    }));
    keys.push({ label: msg('tip-p99'), color: t.series[0], dash: true });
  }
  legend($('#rl-lines-legend'), keys);
  // The median's, 99th percentile's and reviewer's growth: each period against the one before and a year before.
  const growth = (d: number, k: number) => {
    if (d < 4) return '';
    const ds = datasets[d].data;
    const prev = k >= 1 ? fmtChange(change(ds[k], ds[k - 1])) : '–';
    const hasYoy = ds.length > v.yoyStep;
    const yoy = k >= v.yoyStep ? fmtChange(change(ds[k], ds[k - v.yoyStep])) : '–';
    return msg('growth-tip', { prev, unit: v.unit, hasYoy, yoy });
  };
  const logY = {
    ...axis(t, msg('axis-lines')),
    type: 'logarithmic',
    afterBuildTicks: (a: { ticks: { value: number }[] }) => {
      // Powers of ten keep multi-decade axes uncrowded; fall back on narrow test ranges.
      const pow10 = a.ticks.filter((tk) => tk.value > 0 && Math.abs(Math.log10(tk.value) - Math.round(Math.log10(tk.value))) < 1e-9);
      if (pow10.length >= 2) a.ticks = pow10;
    },
    ticks: { color: t.text, font: { family: t.font }, callback: (val: string | number) => fmtInt(Number(val)) },
  };
  draw('lines', v, datasets, t, { y: logY }, (val) => fmtInt(Math.round(val)), growth);
  const lines = (val: number | null | undefined) => fmtInt(Math.round(val ?? 0));
  const split = reviewersPerCommit(ser);
  const hasYoy = i >= v.yoyStep;
  put($('#rl-lines-note'), 'lines-note', { last: v.last, unit: v.unit, reviewers: fmtInt(ser.reviewers[i]), median: lines(s.p50[i]),
    factor: fmtNum(split.perLine[i] ?? 0, { maximumFractionDigits: 2 }),
    every: fmtNum(split.perLineAll[i] ?? 0, { maximumFractionDigits: 2 }),
    p25: lines(s.p25[i]), p75: lines(s.p75[i]), p10: lines(s.p10[i]), p90: lines(s.p90[i]),
    p99: ok(s.p99?.[i]) ? lines(s.p99![i]) : '',
    qoq: fmtChange(i >= 1 ? change(s.p50[i], s.p50[i - 1]) : null),
    hasYoy,
    yoy: fmtChange(hasYoy ? change(s.p50[i], s.p50[i - v.yoyStep]) : null),
    mean: lines(mean[i]),
    meanYoy: fmtChange(hasYoy ? change(mean[i], mean[i - v.yoyStep]) : null),
    you: !!p, prod: isProd() });
  renderLinesYoy(v, t, youRaw);
}

function destroyLinesYoyChart() {
  linesYoyChart?.destroy();
  linesYoyChart = null;
  if (window.__rl) window.__rl.linesYoyChart = null;
}

function ordinal(n: number): string {
  const r = Math.round(n);
  const m = r % 100;
  const suf = m >= 11 && m <= 13 ? 'th' : r % 10 === 1 ? 'st' : r % 10 === 2 ? 'nd' : r % 10 === 3 ? 'rd' : 'th';
  return `${r}${suf}`;
}

function renderLinesYoy(v: View, t: Theme, youRaw: (number | null)[] | null) {
  const prevIdx = v.i - v.yoyStep;
  const curve = linesYoyCurve(v.s.reviewer_lines, v.i, prevIdx, youRaw);
  const wrap = $('#rl-lines-yoy-wrap');
  destroyLinesYoyChart();
  if (!curve.points.length) {
    wrap.hidden = true;
    return;
  }
  wrap.hidden = false;
  const datasets: ChartDataset<'line', { x: number; y: number }[]>[] = [{
    label: msg('legend-lines-yoy'),
    data: curve.points.map((pt) => ({ x: pt.pct, y: pt.growth })),
    borderColor: t.series[0],
    backgroundColor: withAlpha(t.series[0], 0.18),
    borderWidth: 2,
    fill: 'origin',
    pointRadius: curve.points.length >= 20 ? 0 : 3,
    pointHoverRadius: 4,
    tension: 0.25,
  }];
  if (curve.you) {
    datasets.push({
      label: msg('legend-you'),
      data: [{ x: curve.you.pct, y: curve.you.growth }],
      borderColor: youColor(t),
      backgroundColor: youColor(t),
      showLine: false,
      pointRadius: 5,
      pointHoverRadius: 6,
      fill: false,
    });
  }
  const xTicks = [0, 10, 25, 50, 75, 90, 99];
  linesYoyChart = new Chart<'line', { x: number; y: number }[]>($<HTMLCanvasElement>('#rl-lines-yoy'), {
    type: 'line',
    data: { datasets },
    options: {
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: 'nearest', axis: 'x', intersect: false },
      font: { family: t.font },
      scales: {
        x: {
          ...axis(t, msg('axis-lines-yoy-x')),
          type: 'linear',
          min: 0,
          max: 100,
          grid: { display: false },
          afterBuildTicks: (a: { ticks: { value: number }[] }) => { a.ticks = xTicks.map((val) => ({ value: val })); },
          ticks: { color: t.text, font: { family: t.font }, callback: (val) => `${Number(val)}%` },
        },
        y: {
          ...axis(t, msg('axis-lines-yoy')),
          grid: { color: (c: { tick?: { value: number } }) => (c.tick?.value === 0 ? withAlpha(t.text, 0.35) : t.grid) },
          ticks: {
            color: t.text,
            font: { family: t.font },
            callback: (val) => (Number(val) === 0 ? '0%' : fmtChange(Number(val))),
          },
        },
      },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            title: (items) => {
              const first = items.find((it) => it.datasetIndex === 0);
              if (first) {
                const pt = curve.points[first.dataIndex];
                if (pt) return msg('tip-pct', { ord: ordinal(pt.pct), median: pt.pct === 50 });
              }
              return curve.you ? msg('legend-you') : '';
            },
            label: (ctx) => {
              if (ctx.datasetIndex === 1 && curve.you) {
                return msg('tip-lines-yoy-you', {
                  ord: ordinal(curve.you.pct),
                  pct: fmtChange(curve.you.growth),
                  prev: fmtInt(Math.round(curve.you.prev)),
                  cur: fmtInt(Math.round(curve.you.cur)),
                });
              }
              const pt = curve.points[ctx.dataIndex];
              if (!pt) return '';
              return msg('tip-lines-yoy', {
                pct: fmtChange(pt.growth),
                prev: fmtInt(Math.round(pt.prev)),
                cur: fmtInt(Math.round(pt.cur)),
              });
            },
          },
        },
      },
    },
  });
  window.__rl!.linesYoyChart = linesYoyChart;
  const byPct = new Map(curve.points.map((pt) => [pt.pct, pt]));
  const fmtPct = (p: number) => {
    const pt = byPct.get(p);
    return pt ? fmtChange(pt.growth) : '';
  };
  const prevLabel = v.weeks
    ? msg('week-of', { day: fmtDay(weekMonday(v.weeks[prevIdx])) })
    : quarterLabel(curAll()!.quarters[prevIdx]);
  put($('#rl-lines-yoy-note'), 'lines-yoy-note', {
    prev: prevLabel,
    last: v.last,
    prod: isProd(),
    p50: fmtPct(50),
    p90: fmtPct(90),
    p99: fmtPct(99),
    you: curve.you ? fmtChange(curve.you.growth) : '',
    youPct: curve.you ? ordinal(curve.you.pct) : '',
  });
}

/** Methodology: reviewers per changed line, as estimated and had every reviewer read every file (the
 * bounds on lines reviewed), and reviewers per commit. */
function renderSplit() {
  const v = activeView(curAll()!);
  const t = theme();
  const { s, i } = v;
  const r = reviewersPerCommit(s);
  const keys: Key[] = [{ label: msg('legend-split-all'), color: t.series[1] }, { label: msg('legend-split-line'), color: t.series[0] },
    { label: msg('legend-split-commit'), color: t.series[2] }];
  legend($('#rl-split-legend'), keys);
  draw('split', v, [line(keys[0].label, r.perLineAll, keys[0].color), line(keys[1].label, r.perLine, keys[1].color),
    line(keys[2].label, r.perCommit, keys[2].color)], t,
  { y: { ...axis(t, msg('axis-split')), min: 1 } }, (val) => fmtNum(val, { maximumFractionDigits: 2 }));
  const f = (val: number | null | undefined) => fmtNum(val ?? 0, { maximumFractionDigits: 2 });
  const pct = (val: number | null | undefined) => fmtNum(val ?? 0, { style: 'percent', maximumFractionDigits: 0 });
  const est = r.perLine[i] ?? 1;
  put($('#rl-split-note'), 'split-note', { first: v.first, last: v.last,
    lineFirst: f(r.perLine[0]), lineLast: f(est), allFirst: f(r.perLineAll[0]), allLast: f(r.perLineAll[i]),
    over: pct(est - 1), under: pct((r.perLineAll[i] ?? est) / est - 1),
    commitFirst: f(r.perCommit[0]), commitLast: f(r.perCommit[i]), multiFirst: pct(r.multi[0]), multiLast: pct(r.multi[i]),
    drift: fmtChange(change(est, r.perLine[0])) });
}

function renderReply() {
  const all = curAll()!;
  const v = activeView(all);
  const { s: ser, i, you: p } = v;
  const t = theme();
  const s = ser.reply;
  const { datasets, keys } = fanWithYou(s, t, p ? personSeries(p, all.quarters, (val) => ratio(val[4], val[5])) : null,
    'legend-you-mean');
  legend($('#rl-reply-legend'), keys);
  draw('reply', v, datasets, t, { y: { ...axis(t, msg('axis-hours')), beginAtZero: true } }, (val) => fmtHours(val),
    undefined, v.attFrom);
  put($('#rl-reply-note'), 'reply-note', { last: v.last, unit: v.unit, n: fmtInt(s.n[i] ?? 0), median: fmtHours(s.p50[i]),
    p25: fmtHours(s.p25[i]), p75: fmtHours(s.p75[i]), p10: fmtHours(s.p10[i]), p90: fmtHours(s.p90[i]),
    mean: fmtHours(s.mean[i]), you: !!p });
}

/** Reviewer response time: every turn's working hours (the reviewer's). */
function renderTurns() {
  const all = curAll()!;
  const v = activeView(all);
  const { s: ser, i, you: p } = v;
  const t = theme();
  const s = ser.turns;
  const { datasets, keys } = fanWithYou(s, t, p ? all.quarters.map((x) => p.turns.get(x)?.[0] ?? null) : null,
    'legend-you-median');
  legend($('#rl-turns-legend'), keys);
  draw('turns', v, datasets, t, { y: { ...axis(t, msg('axis-hours')), beginAtZero: true } },
    (val) => fmtHours(val), undefined, v.attFrom);
  put($('#rl-turns-note'), 'turns-note', { last: v.last, unit: v.unit, n: fmtInt(s.n[i] ?? 0), median: fmtHours(s.p50[i]),
    p25: fmtHours(s.p25[i]), p75: fmtHours(s.p75[i]), p10: fmtHours(s.p10[i]), p90: fmtHours(s.p90[i]),
    mean: fmtHours(s.mean[i]), you: !!p });
}

// ---- the directory table

/** A cell shaded green (below `typical`) to red (above it). */
function waitCell(v: number | null, typical: number | null, cls = 'num'): HTMLTableCellElement {
  const td = el('td', ok(v) ? fmtNum(v, { maximumFractionDigits: v < 10 ? 1 : 0 }) : '', cls);
  const shade = waitShade(v, typical);
  if (shade) {
    td.classList.add(shade > 0 ? 'rf-ratio-hi' : 'rf-ratio-lo');
    td.style.setProperty('--rf-shade', String(Math.abs(shade)));
  }
  return td;
}

/** The lines-reviewed cell, shaded white to dark blue on a log scale from `lo` to `hi` lines. */
function heatCell(v: number, lo: number, hi: number): HTMLTableCellElement {
  const td = el('td', fmtBig(v), 'num rl-heat');
  const shade = logShade(v, lo, hi) ?? 0;
  td.style.setProperty('--rl-heat', shade.toFixed(3));
  td.classList.toggle('rl-heat-dark', shade > 0.5);
  return td;
}

/** A row with its directory cell: the name, indented, and the button that opens it (in `expanded`).
 * When `pickDir` is given (the OWNERS directory table), directory names are buttons that filter the
 * owners' distribution and list below. */
function dirHead(r: DirRow, expanded: Set<string>, rerender: () => void, span: number,
  pickDir?: (path: string) => void): HTMLTableRowElement {
  const n = r.node;
  const tr = el('tr', undefined, `rf-dir-row rf-dir-${n ? n.kind : 'more'}`);
  tr.dataset.key = r.key;
  const th = el('th');
  th.setAttribute('scope', 'row');
  const label = el('span', undefined, 'rf-dir-label');
  label.style.setProperty('--depth', String(r.depth));
  const name = !n ? msg('dirs-more', { n: fmtInt(r.more!) })
    : n.kind === 'dir' ? n.name : n.path ? msg('dirs-other-in', { dir: n.path }) : msg('dirs-other');
  if (r.expandable) {
    const b = el('button', r.expanded ? '▾' : '▸', 'ar-toggle');
    b.type = 'button';
    b.setAttribute('aria-expanded', String(r.expanded));
    b.setAttribute('aria-label', `${r.expanded ? 'Collapse' : 'Expand'} ${n?.kind === 'dir' ? n.path : name}`);
    b.addEventListener('click', () => {
      if (expanded.has(r.key)) expanded.delete(r.key);
      else expanded.add(r.key);
      rerender();
    });
    label.append(b);
  } else {
    label.append(el('span', undefined, 'ar-toggle-space'));
  }
  if (pickDir && n?.kind === 'dir') {
    const active = state.ownerDir === n.path;
    if (active) tr.setAttribute('aria-selected', 'true');
    const b = el('button', name, 'rf-dir-name rl-dir-pick');
    b.type = 'button';
    b.title = msg('own-dir-pick-title');
    b.setAttribute('aria-pressed', String(active));
    b.addEventListener('click', () => pickDir(n.path));
    label.append(b);
  } else {
    const s = el('span', name, n?.kind === 'dir' ? 'rf-dir-name' : 'rf-dir-group');
    if (n?.kind === 'dir') s.title = n.path;
    label.append(s);
  }
  th.append(label);
  tr.append(th);
  if (!n) {
    const td = el('td');
    td.colSpan = span;
    tr.append(td);
  }
  return tr;
}

function dirRow(r: DirRow, typical: (number | null)[], you: boolean, lo: number, hi: number): HTMLTableRowElement {
  const n = r.node;
  const tr = dirHead(r, state.expanded, renderDirs, you ? 11 : 9);
  if (!n) return tr;
  tr.append(heatCell(totalLines(n), lo, hi));
  n.lines.slice(1).forEach((v, i) => {
    const c = v + n.lines[i] >= state.all!.min_dir_lines / 4 ? change(v, n.lines[i]) : null;
    tr.append(el('td', ok(c) ? fmtChange(c) : '', i ? 'num' : 'num rl-group'));
  });
  pctHours(n, state.pct, MIN_TURNS).forEach((v, i) => tr.append(waitCell(v, typical[i], i ? 'num' : 'num rl-group')));
  if (you) {
    const y = n.you.row;
    const k = PCT_KEYS.indexOf(state.pct);
    tr.append(el('td', n.you.lines ? fmtBig(n.you.lines) : '', 'num rf-you-col rf-you-start'),
      waitCell(y && y[3] >= MIN_TURNS ? y[k] : null, n.all4?.[k] ?? null, 'num rf-you-col'));
  }
  return tr;
}

function renderDirs() {
  const all = curAll()!;
  const p = state.person;
  const tq = all.table_quarters.slice(1);
  const head = $('#rl-dirs-quarters');
  const th = (text: string, cls: string, title?: string) => {
    const h = el('th', text, cls);
    h.setAttribute('scope', 'col');
    if (title) h.title = title;
    return h;
  };
  head.replaceChildren(
    ...tq.map((q, i) => th(quarterLabel(q), i ? 'num' : 'num rl-group')),
    ...tq.map((q, i) => th(quarterLabel(q), i ? 'num' : 'num rl-group')),
    th(msg('col-you-lines'), 'num rf-you-col rf-you-start', msg('title-you-lines')),
    th(msg('col-you-hours'), 'num rf-you-col', msg('title-you-hours')));
  const roots = dirTree(all, p);
  const typical = overallPct(all, state.pct);
  // The heat map's scale: from the table's threshold to its biggest directory.
  const lo = all.min_dir_lines;
  const hi = Math.max(lo * 10, ...roots.map(totalLines));
  $('#rl-dirs').classList.toggle('rf-with-you', !!p);
  $('#rl-dirs tbody').replaceChildren(...dirRows(roots, state.expanded, !!p).map((r) => dirRow(r, typical, !!p, lo, hi)));
  put($('#rl-dirs-note'), 'dirs-note', { from: quarterLabel(tq[0]), to: quarterLabel(tq.at(-1)!),
    minLines: fmtInt(all.min_dir_lines), minTurns: fmtInt(MIN_TURNS), you: !!p, pct: msg(`pct-${state.pct}`) });
}

// ---- the OWNERS table

const fmtShare = (a: number, b: number, min: number) =>
  (b >= min ? fmtNum(a / b, { style: 'percent', maximumFractionDigits: 0 }) : '');

const hasOwnerRoster = (all: All | null): boolean => Boolean(all?.owners?.people?.length);

function formatAtDate(iso: string): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-US',
    { year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC' });
}

function ownersRow(r: DirRow): HTMLTableRowElement {
  const n = r.node;
  const pick = hasOwnerRoster(curAll())
    ? (path: string) => setOwnerDir(state.ownerDir === path ? '' : path)
    : undefined;
  const tr = dirHead(r, state.ownersExpanded, renderOwnersTable, 6, pick);
  if (!n) return tr;
  const o = n.own;
  const lines = totalLines(n);
  const of = (a: number | null, b: number | null) => (ok(a) && ok(b) && b ? msg('own-of', { n: fmtInt(a), of: fmtInt(b) }) : '');
  tr.append(el('td', fmtBig(lines), 'num'),
    el('td', o ? of(o.half, o.reviewers) : '', 'num'),
    el('td', o ? of(o.active, o.listed) : '', 'num'),
    el('td', o ? fmtShare(o.ownerLines, lines, 1) : '', 'num'),
    el('td', o && o.newLines ? fmtBig(o.newLines) : '', 'num rl-group'),
    el('td', o ? fmtShare(o.newTwo, o.newLines, MIN_NEW_LINES) : '', 'num'));
  return tr;
}

function renderOwnersTable() {
  const all = curAll()!;
  if (!all.owners) return;
  $('#rl-owners tbody').replaceChildren(...dirRows(dirTree(all, null), state.ownersExpanded, false).map(ownersRow));
}

function syncOwnerDatalist(all: All) {
  const datalist = $('#rl-own-dir-list');
  const bySize = [...all.dirs].sort((a, b) =>
    b[1].slice(1).reduce((s, v) => s + v, 0) - a[1].slice(1).reduce((s, v) => s + v, 0));
  datalist.replaceChildren(...bySize.map((d) => {
    const opt = el('option');
    opt.value = d[0];
    return opt;
  }));
}

function renderOwners() {
  const all = curAll()!;
  const section = $('#owners');
  section.hidden = !all.owners;
  if (!all.owners) return;
  if (state.ownerDir && resolveOwnerDir(state.ownerDir, all) === null) {
    state.ownerDir = '';
    state.ownerShowAll = false;
    if (state.ownerSort === 'allFactor') state.ownerSort = 'factor';
    $<HTMLInputElement>('#rl-own-dir').value = '';
    $<HTMLButtonElement>('#rl-own-dir-clear').hidden = true;
    $('#rl-own-dir-status').replaceChildren();
  }
  syncOwnerDatalist(all);
  const tq = all.table_quarters.slice(1);
  const o = ownRow(all.owners.all);
  const lines = all.reviewed_lines.slice(-tq.length).reduce((a, b) => a + b, 0);
  renderOwnersTable();
  const pct = (a: number, b: number) => fmtNum(b ? a / b : 0, { style: 'percent', maximumFractionDigits: 0 });
  put($('#rl-owners-note'), 'owners-note', { from: quarterLabel(tq[0]), to: quarterLabel(tq.at(-1)!),
    at: formatAtDate(all.owners.at),
    reviewers: fmtInt(o.reviewers ?? 0), half: fmtInt(o.half ?? 0), listed: fmtInt(o.listed ?? 0), active: fmtInt(o.active ?? 0),
    idle: fmtInt((o.listed ?? 0) - (o.active ?? 0)), owner: pct(o.ownerLines, lines),
    newLines: fmtBig(o.newLines), two: pct(o.newTwo, o.newLines), twoLines: fmtBig(o.newTwo),
    minNew: fmtInt(MIN_NEW_LINES), roster: hasOwnerRoster(all) });
  const sub = $('#rl-owner-load');
  sub.hidden = !hasOwnerRoster(all);
  if (hasOwnerRoster(all)) renderOwnerLoadView();
}

// ---- individual OWNERS review load & distribution

function selectedOwnerQuarters(all: All): string[] {
  const fi = Math.max(0, all.quarters.indexOf(state.ownerFrom));
  const ti = all.quarters.indexOf(state.ownerTo);
  const end = ti >= fi ? ti : all.quarters.length - 1;
  return all.quarters.slice(fi, end + 1);
}

function syncOwnerPresets(all: All) {
  const qs = selectedOwnerQuarters(all);
  const endsAtLatest = qs.at(-1) === all.quarters.at(-1);
  for (const input of document.querySelectorAll<HTMLInputElement>('#rl-own-preset input[name="rl-own-preset"]')) {
    const n = Number(input.value);
    const wantLen = Math.min(n, all.quarters.length);
    input.checked = endsAtLatest && qs.length === wantLen;
  }
}

function initOwnerControls(all: All) {
  if (!hasOwnerRoster(all)) return;
  const tq = all.table_quarters.slice(1);
  state.ownerTo = all.quarters.at(-1)!;
  state.ownerFrom = tq[0] ?? all.quarters[Math.max(0, all.quarters.length - 4)];
  const fromSel = $<HTMLSelectElement>('#rl-own-from');
  const toSel = $<HTMLSelectElement>('#rl-own-to');
  const fillSelect = (sel: HTMLSelectElement, chosen: string) => {
    sel.replaceChildren(...all.quarters.map((q) => {
      const opt = el('option', quarterLabel(q));
      opt.value = q;
      opt.selected = q === chosen;
      return opt;
    }));
  };
  fillSelect(fromSel, state.ownerFrom);
  fillSelect(toSel, state.ownerTo);
  syncOwnerPresets(all);
}

async function ensureOwnerQuarters(): Promise<void> {
  const all = curAll();
  if (!all || !hasOwnerRoster(all)) return;
  const qs = selectedOwnerQuarters(all);
  const missing = qs.filter((q) => !state.quarterCache.has(q));
  if (!missing.length) {
    renderOwnerLoadView();
    return;
  }
  const seq = ++state.ownerSeq;
  document.body.dataset.ownersPending = '1';
  if (!ownersChart) $('#rl-own-hist-note').textContent = msg('own-hist-loading');
  const v = all.quarters.at(-1)!;
  await Promise.all(missing.map(async (q) => {
    try {
      const raw = await getJson<unknown>(r2Url(LOAD_QUARTERS, `${q}.json`, v));
      state.quarterCache.set(q, parseQuarterLoad(raw));
    } catch {
      state.quarterCache.set(q, null);
    }
  }));
  if (seq !== state.ownerSeq) return;
  delete document.body.dataset.ownersPending;
  renderOwnerLoadView();
}

function setOwnerDir(dir: string) {
  state.ownerDir = dir;
  state.ownerShowAll = false;
  if (!dir && state.ownerSort === 'allFactor') state.ownerSort = 'factor';
  const input = $<HTMLInputElement>('#rl-own-dir');
  input.value = dir;
  $<HTMLButtonElement>('#rl-own-dir-clear').hidden = !dir;
  $('#rl-own-dir-status').replaceChildren();
  if (curAll()?.owners) renderOwnersTable();
  renderOwnerLoadView();
}

function destroyOwnersChart() {
  ownersChart?.destroy();
  ownersChart = null;
  if (window.__rl) window.__rl.ownersChart = null;
}

function renderOwnerLoadView() {
  const all = curAll();
  if (!all || !hasOwnerRoster(all)) return;
  const qs = selectedOwnerQuarters(all);
  const files = qs.flatMap((q) => {
    const f = state.quarterCache.get(q);
    return f ? [f] : [];
  });
  const view = buildOwnerLoad(all.owners, files, state.ownerDir, state.ownerMetric, isProd());
  if (!view) return;

  const filterEl = $('#rl-own-filter');
  filterEl.hidden = !view.dir;
  if (view.dir) {
    put($('#rl-own-filter-name'), view.inheritedFrom ? 'own-filter-inherited' : 'own-filter-direct',
      { dir: view.dir, n: fmtInt(view.owners.length), from: view.inheritedFrom ?? '' });
  }

  const t = theme();
  const seriesLabel = view.dir
    ? msg('legend-own-dir', { dir: view.dir, n: fmtInt(view.owners.length) })
    : msg('legend-own-all', { n: fmtInt(view.allTotal) });
  const keys: Key[] = [{ label: seriesLabel, color: t.series[0] }];
  const maxVal = view.curve.length ? view.curve.at(-1)!.value : 0;
  const yTicks = log1pTicks(maxVal);
  const xTicks = [0, 10, 25, 50, 75, 90, 100];
  const datasets: ChartDataset<'line', { x: number; y: number }[]>[] = [{
    label: seriesLabel,
    data: view.curve.map((pt) => ({ x: pt.pct, y: log1pY(pt.value) })),
    borderColor: t.series[0],
    backgroundColor: withAlpha(t.series[0], 0.18),
    borderWidth: 2,
    fill: 'origin',
    pointRadius: view.curve.length >= 20 ? 0 : 3,
    pointHoverRadius: 4,
    cubicInterpolationMode: 'monotone',
  }];
  legend($('#rl-own-hist-legend'), keys);

  destroyOwnersChart();
  ownersChart = new Chart<'line', { x: number; y: number }[]>($<HTMLCanvasElement>('#rl-own-hist'), {
    type: 'line',
    data: { datasets },
    options: {
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: 'nearest', axis: 'x', intersect: false },
      font: { family: t.font },
      scales: {
        x: {
          ...axis(t, msg('axis-own-x')),
          type: 'linear',
          min: 0,
          max: 100,
          grid: { display: false },
          afterBuildTicks: (a: { ticks: { value: number }[] }) => { a.ticks = xTicks.map((val) => ({ value: val })); },
          ticks: { color: t.text, font: { family: t.font }, callback: (val) => `${Number(val)}%` },
        },
        y: {
          ...axis(t, msg(state.ownerMetric === 'cls' ? 'axis-own-cls' : 'axis-own-comments')),
          type: 'linear',
          min: 0,
          max: log1pY(yTicks.at(-1)!),
          afterBuildTicks: (a: { ticks: { value: number }[] }) => { a.ticks = yTicks.map((val) => ({ value: log1pY(val) })); },
          ticks: {
            color: t.text,
            font: { family: t.font },
            callback: (v) => fmtInt(Math.round(10 ** Number(v) - 1)),
          },
        },
      },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            title: (items) => {
              const first = items[0];
              const pt = first ? view.curve[first.dataIndex] : undefined;
              if (!pt) return '';
              return msg('tip-own-pct', {
                min: pt.pct === 0,
                max: pt.pct === 100,
                mid: pt.pct > 0 && pt.pct < 100,
                ord: ordinal(pt.pct),
                median: Math.round(pt.pct) === 50,
              });
            },
            label: (ctx) => {
              const pt = view.curve[ctx.dataIndex];
              if (!pt) return '';
              return `${ctx.dataset.label}: ${msg('tip-own-val', {
                val: fmtMean(pt.value),
                metric: state.ownerMetric,
              })}`;
            },
          },
        },
      },
    },
  });
  window.__rl!.ownersChart = ownersChart;

  put($('#rl-own-hist-note'), 'own-hist-note', {
    metric: state.ownerMetric,
    from: quarterLabel(qs[0]),
    to: quarterLabel(qs.at(-1)!),
    dir: view.dir,
    inherited: view.inheritedFrom ?? '',
    n: fmtInt(view.owners.length),
    allN: fmtInt(view.allTotal),
    active: fmtInt(view.activeOwners),
    zero: fmtInt(view.zeroCount),
    half: fmtInt(view.halfBy),
    median: fmtMean(view.median),
    mean: fmtMean(view.mean),
    allMean: fmtMean(view.allMean),
  });

  renderOwnerTable(view);
}

function renderOwnerTable(view: NonNullable<ReturnType<typeof buildOwnerLoad>>) {
  const all = curAll()!;
  const head = $('#rl-own-people-head');
  const m = state.ownerMetric;
  const sortTh = (label: string, key: OwnerSortKey, cls = '', title?: string) => {
    const th = el('th', undefined, cls || undefined);
    th.setAttribute('scope', 'col');
    const active = state.ownerSort === key;
    th.setAttribute('aria-sort', active ? (state.ownerAsc ? 'ascending' : 'descending') : 'none');
    const btn = el('button', `${label}${active ? (state.ownerAsc ? ' ↑' : ' ↓') : ''}`, 'rl-sort');
    btn.type = 'button';
    if (title) btn.title = title;
    btn.addEventListener('click', () => {
      if (state.ownerSort === key) state.ownerAsc = !state.ownerAsc;
      else {
        state.ownerSort = key;
        state.ownerAsc = key === 'owner';
      }
      renderOwnerTable(view);
    });
    th.append(btn);
    return th;
  };

  const trHead = el('tr');
  const factorLabel = msg(m === 'cls' ? 'col-own-factor-cls' : 'col-own-factor-comments');
  if (view.dir) {
    trHead.append(
      sortTh(msg('col-owner'), 'owner'),
      sortTh(msg('col-own-cls'), 'cls', 'num', msg('title-own-cls')),
      sortTh(msg('col-own-comments'), 'comments', 'num', msg('title-own-comments')),
      sortTh(factorLabel, 'factor', 'num', msg(m === 'cls' ? 'title-own-factor-cls' : 'title-own-factor-comments')),
      sortTh(msg('col-own-all-factor'), 'allFactor', 'num rl-group',
        msg(m === 'cls' ? 'title-own-all-factor-cls' : 'title-own-all-factor-comments')),
    );
  } else {
    const dirsTh = el('th', msg('col-own-dirs'));
    dirsTh.setAttribute('scope', 'col');
    dirsTh.title = msg('title-own-dirs');
    trHead.append(
      sortTh(msg('col-owner'), 'owner'),
      sortTh(msg('col-own-cls'), 'cls', 'num', msg('title-own-all-cls')),
      sortTh(msg('col-own-comments'), 'comments', 'num', msg('title-own-all-comments')),
      sortTh(factorLabel, 'factor', 'num', msg(m === 'cls' ? 'title-own-factor-all-cls' : 'title-own-factor-all-comments')),
      dirsTh,
    );
  }
  head.replaceChildren(trHead);

  const unit = m === 'cls' ? 'CLs reviewed' : 'comments';
  const meanStr = fmtMean(view.mean);
  const allMeanStr = fmtMean(view.allMean);
  const sorted = sortOwnerLoad(view.owners, state.ownerSort, state.ownerAsc);
  const shown = view.dir || state.ownerShowAll || sorted.length <= OWNERS_PAGE_SIZE
    ? sorted
    : sorted.slice(0, OWNERS_PAGE_SIZE);
  const tbody = $('#rl-own-people tbody');
  tbody.replaceChildren(...shown.map((entry) => {
    const tr = el('tr');
    const th = el('th', entry.email, 'rl-own-email');
    th.setAttribute('scope', 'row');
    tr.append(th);
    const val = m === 'cls' ? entry.cls : entry.comments;
    const factorTd = el('td', fmtFactor(entry.factor), 'num');
    if (view.mean > 0) factorTd.title = `${fmtInt(val)} ${unit} ÷ ${meanStr} mean`;
    if (view.dir) {
      const allVal = m === 'cls' ? entry.allCls : entry.allComments;
      const allFactorTd = el('td', fmtFactor(entry.allFactor), 'num rl-group');
      if (view.allMean > 0) allFactorTd.title = `${fmtInt(allVal)} ${unit} across Chromium ÷ ${allMeanStr} mean`;
      tr.append(
        el('td', fmtInt(entry.cls), 'num'),
        el('td', fmtInt(entry.comments), 'num'),
        factorTd,
        allFactorTd,
      );
    } else {
      const dirsTd = el('td', undefined, 'rl-own-dirs');
      const items: { label: string; dir: string | null }[] = [
        ...entry.ownedDirs.map((d) => ({ label: d, dir: resolveOwnerDir(d, all) })),
        ...entry.deepDirs.map((d) => ({ label: `${d}…`, dir: null })),
      ];
      if (!items.length) items.push({ label: msg('own-dirs-root'), dir: null });
      if (items.length > 3) dirsTd.title = items.map((x) => x.label).join(', ');
      items.slice(0, 3).forEach((item, idx) => {
        if (idx) dirsTd.append(document.createTextNode(', '));
        if (item.dir) {
          const b = el('button', item.label, 'rf-dir-name rl-dir-pick');
          b.type = 'button';
          b.title = msg('own-dir-pick-title');
          b.addEventListener('click', () => setOwnerDir(item.dir!));
          dirsTd.append(b);
        } else {
          dirsTd.append(el('span', item.label, 'rf-dir-name'));
        }
      });
      if (items.length > 3) {
        dirsTd.append(document.createTextNode(' '), el('span', msg('own-dirs-extra', { n: fmtInt(items.length - 3) }), 'muted'));
      }
      tr.append(
        el('td', fmtInt(entry.cls), 'num'),
        el('td', fmtInt(entry.comments), 'num'),
        factorTd,
        dirsTd,
      );
    }
    return tr;
  }));

  const moreBtn = $<HTMLButtonElement>('#rl-own-more');
  const hiddenCount = sorted.length - shown.length;
  moreBtn.hidden = hiddenCount <= 0;
  if (hiddenCount > 0) {
    put(moreBtn, 'own-more', { n: fmtInt(sorted.length) });
  }

  put($('#rl-own-people-note'), 'own-people-note', {
    metric: m,
    dir: view.dir,
    inherited: view.inheritedFrom ?? '',
    at: formatAtDate(all.owners!.at),
    mean: meanStr,
    allMean: allMeanStr,
  });
}

function renderFindDone() {
  if (!state.personBundle || !state.all) return;
  const all = curAll()!;
  const found = state.person;
  if (!found) {
    put($('#rl-find-note'), 'find-none-prod', { from: quarterLabel(all.quarters[0]), to: quarterLabel(all.quarters.at(-1)!) });
    return;
  }
  const qs = [...found.quarters.keys()];
  const total = (j: number) => [...found.quarters.values()].reduce((a, v) => a + v[j], 0);
  put($('#rl-find-note'), 'find-done', { n: fmtInt(qs.length), from: quarterLabel(qs[0]), to: quarterLabel(qs.at(-1)!),
    commits: fmtInt(total(0)), lines: fmtInt(total(1)), weekly: activeView(all).weekly, prod: isProd() });
}

function renderCharts() {
  if (!state.all) return;
  syncActivePerson();
  const hw = hasWeekly(state.all);
  const hp = hasProd(state.all);
  const v = activeView(curAll()!);
  $('#rl-filters').hidden = !hw && !hp;
  $('#rl-period').hidden = !hw;
  $('#rl-code').hidden = !hp;
  const periodRadio = document.querySelector<HTMLInputElement>(`#rl-period input[value="${v.weekly ? 'week' : 'quarter'}"]`);
  if (periodRadio) periodRadio.checked = true;
  const codeRadio = document.querySelector<HTMLInputElement>(`#rl-code input[value="${isProd() ? 'prod' : 'all'}"]`);
  if (codeRadio) codeRadio.checked = true;
  $('#rl-att-sentence').hidden = v.weekly && v.attFrom === 0;
  renderCommits();
  renderLines();
  renderSplit();
  renderReply();
  renderTurns();
  renderFindDone();
}

function destroyTopCharts() {
  topSummaryChart?.destroy();
  topSummaryChart = null;
  window.__rl!.topSummaryChart = null;
  for (const c of topCharts) c.destroy();
  topCharts.length = 0;
}

function fmtAfr(v: number | null): string {
  return ok(v) ? fmtNum(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '–';
}

function fmtPct(v: number | null): string {
  return ok(v) ? fmtNum(v, { style: 'percent', maximumFractionDigits: 0 }) : '–';
}

function fmtRate(v: number, smooth: number): string {
  return smooth > 1 && v < 100
    ? fmtNum(v, { maximumFractionDigits: 1 })
    : fmtInt(Math.round(v));
}

function renderTopReviewers() {
  const details = $<HTMLDetailsElement>('#top-reviewers');
  const grid = $('#rl-top-grid');
  const all = curAll();
  const top = all?.top_reviewers;
  if (!top || !top.weeks.length || !top.people.length) {
    destroyTopCharts();
    grid.replaceChildren();
    details.hidden = true;
    return;
  }
  details.hidden = false;
  put($('#rl-top-note'), 'top-note', {
    from: fmtDay(weekMonday(top.weeks[0])),
    to: fmtDay(weekSunday(top.weeks.at(-1)!)),
    prod: isProd(),
  });
  const t = theme();
  legend($('#rl-top-legend'), [
    { label: msg('legend-top-lines'), color: t.series[0] },
    { label: msg('legend-top-comments'), color: t.series[1], dash: true },
    { label: msg('legend-top-addressed'), color: t.series[2] },
  ]);

  destroyTopCharts();
  if (!details.open) {
    grid.replaceChildren();
    return;
  }

  const smooth = state.topSmooth;
  const smoothRadio = document.querySelector<HTMLInputElement>(`#rl-top-smooth input[value="${smooth}"]`);
  if (smoothRadio) smoothRadio.checked = true;

  const entries = top.people.map((r: TopReviewer, idx: number) => ({ r, idx, sum: topReviewerSummary(r) }));

  // Summary scatter: 2nd-half / 1st-half lines reviewed ratio (log X) vs 2nd-half addressed rate / 100 lines (Y).
  interface SumPoint { x: number; y: number; idx: number; label: string; r: TopReviewer; sum: ReturnType<typeof topReviewerSummary> }
  const sumPoints: SumPoint[] = entries
    .filter((e) => ok(e.sum.linesRatio) && e.sum.linesRatio > 0 && ok(e.sum.afr2))
    .map((e) => ({
      x: e.sum.linesRatio!,
      y: e.sum.afr2!,
      idx: e.idx,
      label: e.r.email.split('@')[0],
      r: e.r,
      sum: e.sum,
    }));

  const cards = entries.map(({ r, idx, sum }) => {
    const card = el('article', undefined, 'rl-top-card');
    card.id = `rl-top-card-${idx + 1}`;
    const head = el('div', undefined, 'rl-top-head');
    head.append(el('span', `#${idx + 1}`, 'rl-top-rank'));
    if (r.name) head.append(el('span', r.name, 'rl-top-name'));
    head.append(el('span', r.email, 'rl-top-email'));
    card.append(head);

    const stats = el('div', undefined, 'rl-top-stats');
    const sCls = el('span');
    put(sCls, 'top-stat-cls', { n: fmtInt(r.cls) });
    const sLines = el('span');
    put(sLines, 'top-stat-lines', {
      n: fmtBig(sum.totalLines),
      chg: ok(sum.linesChange) ? fmtChange(sum.linesChange) : '',
    });
    const sTot = el('span');
    put(sTot, 'top-stat-tot-rate', { r1: fmtAfr(sum.totalRate1), r2: fmtAfr(sum.totalRate2) });
    const sAddr = el('span');
    put(sAddr, 'top-stat-addr-rate', {
      a1: fmtAfr(sum.afr1),
      a2: fmtAfr(sum.afr2),
      s1: fmtPct(sum.addrShare1),
      s2: ok(sum.addrShare2) ? fmtPct(sum.addrShare2) : '',
    });
    stats.append(sCls, sLines, sTot, sAddr);
    card.append(stats);

    const wrap = el('div', undefined, 'chart rl-top-chart');
    const canvas = el('canvas');
    canvas.setAttribute('role', 'img');
    canvas.setAttribute('aria-label', msg('top-chart-aria', { who: r.name || r.email }));
    wrap.append(canvas);
    card.append(wrap);
    return { card, canvas, r };
  });

  grid.replaceChildren(...cards.map((c) => c.card));

  const sumCanvas = $<HTMLCanvasElement>('#rl-top-summary');
  const sumLabels: Plugin<'scatter'> = {
    id: 'rlTopSummaryLabels',
    afterDatasetsDraw(chart) {
      const { ctx, chartArea, scales } = chart;
      if (!chartArea) return;
      ctx.save();
      // Dashed 1x baseline on the horizontal ratio axis.
      const x1 = scales.x.getPixelForValue(1);
      if (x1 >= chartArea.left && x1 <= chartArea.right) {
        ctx.strokeStyle = t.baseline;
        ctx.lineWidth = 1;
        ctx.setLineDash([4, 4]);
        ctx.beginPath();
        ctx.moveTo(x1, chartArea.top);
        ctx.lineTo(x1, chartArea.bottom);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      // Point labels with simple collision dodging.
      ctx.font = `11px ${t.font}`;
      ctx.fillStyle = t.text;
      ctx.textBaseline = 'middle';
      const meta = chart.getDatasetMeta(0);
      const placed: { x: number; y: number; w: number; h: number }[] = [];
      const h = 13;
      const items = sumPoints.map((pt, i) => ({
        pt,
        px: meta.data[i]?.x ?? 0,
        py: meta.data[i]?.y ?? 0,
      })).sort((a, b) => a.py - b.py);
      for (const { pt, px, py } of items) {
        const w = ctx.measureText(pt.label).width;
        const rightSide = px + 8 + w <= chartArea.right - 2;
        const lx = rightSide ? px + 8 : px - 8 - w;
        let ly = py;
        for (let step = 0; step < 6; step++) {
          const hit = placed.some((b) => lx < b.x + b.w + 3 && lx + w + 3 > b.x && Math.abs(ly - b.y) < h);
          if (!hit) break;
          ly = py + (step % 2 === 0 ? 1 : -1) * Math.ceil((step + 1) / 2) * h;
        }
        ly = Math.max(chartArea.top + 7, Math.min(chartArea.bottom - 7, ly));
        placed.push({ x: lx, y: ly, w, h });
        ctx.textAlign = 'left';
        ctx.fillText(pt.label, lx, ly);
      }
      ctx.restore();
    },
  };

  topSummaryChart = new Chart<'scatter', SumPoint[]>(sumCanvas, {
    type: 'scatter',
    data: {
      datasets: [{
        data: sumPoints,
        backgroundColor: withAlpha(t.series[0], 0.8),
        borderColor: t.series[0],
        borderWidth: 1.5,
        pointRadius: 5,
        pointHoverRadius: 7,
      }],
    },
    plugins: [sumLabels],
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      onClick: (_ev, els) => {
        if (!els.length) return;
        const pt = sumPoints[els[0].index];
        const target = document.getElementById(`rl-top-card-${pt.idx + 1}`);
        if (!target) return;
        for (const elCard of grid.querySelectorAll('.rl-top-card-hit')) elCard.classList.remove('rl-top-card-hit');
        target.classList.add('rl-top-card-hit');
        target.scrollIntoView({ behavior: 'smooth', block: 'center' });
      },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            title: (items) => {
              if (!items.length) return '';
              const pt = sumPoints[items[0].dataIndex];
              return pt.r.name ? `#${pt.idx + 1} ${pt.r.name} (${pt.r.email})` : `#${pt.idx + 1} ${pt.r.email}`;
            },
            label: (ctx) => {
              const pt = sumPoints[ctx.dataIndex];
              const s = pt.sum;
              return [
                msg('top-sum-tip-lines', { l1: fmtBig(s.lines1), l2: fmtBig(s.lines2), ratio: fmtFactor(s.linesRatio) }),
                msg('top-sum-tip-tot', { r1: fmtAfr(s.totalRate1), r2: fmtAfr(s.totalRate2) }),
                msg('top-sum-tip-addr', { a1: fmtAfr(s.afr1), a2: fmtAfr(s.afr2) }),
                msg('top-sum-tip-share', { s1: fmtPct(s.addrShare1), s2: fmtPct(s.addrShare2) }),
              ];
            },
          },
        },
      },
      scales: {
        x: {
          ...axis(t, msg('axis-top-sum-x')),
          type: 'logarithmic',
          afterBuildTicks: (scale) => {
            const ticks = [0.25, 0.5, 1, 2, 4, 8, 16].filter((v) => v >= scale.min * 0.7 && v <= scale.max * 1.4);
            if (ticks.length >= 2) scale.ticks = ticks.map((value) => ({ value }));
          },
          ticks: {
            color: t.text,
            font: { family: t.font },
            callback: (v) => fmtFactor(Number(v)),
          },
        },
        y: {
          ...axis(t, msg('axis-top-sum-y')),
          beginAtZero: true,
        },
      },
    },
  });
  window.__rl!.topSummaryChart = topSummaryChart;

  for (const { canvas, r } of cards) {
    const s = topReviewerSeries(top.weeks, r, smooth);
    const labels = s.weeks.map((w, i) => (
      smooth > 1 && s.windowStarts[i] !== w
        ? msg('top-tip-range', { start: fmtDay(weekMonday(s.windowStarts[i])), end: fmtDay(weekSunday(w)) })
        : weekTitle(w)
    ));
    const datasets: Line[] = [
      line(msg('legend-top-lines'), s.lines, t.series[0], {
        yAxisID: 'y',
        fill: 'origin',
        backgroundColor: withAlpha(t.series[0], 0.10),
        borderWidth: 2,
      }),
      line(msg('legend-top-comments'), s.commentRate, t.series[1], {
        yAxisID: 'y1',
        borderDash: [5, 3],
        borderWidth: 1.75,
        spanGaps: true,
      }),
      line(msg('legend-top-addressed'), s.addressedRate, t.series[2], {
        yAxisID: 'y1',
        borderWidth: 2,
        spanGaps: true,
      }),
    ];
    const chart = new Chart<'bar' | 'line', (number | null)[], string>(canvas, {
      type: 'line',
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: (ctx) => {
                const v = ctx.parsed.y;
                if (v === null || v === undefined) return '';
                const i = ctx.dataIndex;
                if (ctx.datasetIndex === 0) return `${ctx.dataset.label}: ${fmtRate(v, smooth)} / wk`;
                if (ctx.datasetIndex === 1) {
                  return `${ctx.dataset.label}: ${fmtAfr(v)} (${fmtRate(s.comments[i], smooth)} / wk)`;
                }
                const comm = s.comments[i];
                const share = comm > 0 ? `, ${fmtPct(s.addressed[i] / comm)} addressed` : '';
                return `${ctx.dataset.label}: ${fmtAfr(v)} (${fmtRate(s.addressed[i], smooth)} / wk${share})`;
              },
            },
          },
        },
        scales: {
          x: weekAxis(t, s.weeks),
          y: {
            ...axis(t, msg('axis-top-lines')),
            position: 'left',
            beginAtZero: true,
            ticks: { color: t.series[0], font: { family: t.font }, callback: (v) => fmtBig(Number(v)) },
            title: { display: true, text: msg('axis-top-lines'), color: t.series[0] },
          },
          y1: {
            ...axis(t, msg('axis-top-rate')),
            position: 'right',
            beginAtZero: true,
            grid: { drawOnChartArea: false },
            ticks: {
              color: t.text,
              font: { family: t.font },
              callback: (v) => fmtNum(Number(v), { maximumFractionDigits: 1 }),
            },
          },
        },
      },
    });
    topCharts.push(chart);
  }
}

function render() {
  if (!state.all) return;
  syncActivePerson();
  renderCharts();
  renderDirs();
  renderOwners();
  renderTopReviewers();
  for (const id of ['#rl-att-from', '#rl-att-from-2']) $(id).textContent = quarterLabel(state.all.attention_from);
}

// ---- lookup

async function lookup(raw: string) {
  const note = $('#rl-find-note');
  const all = state.all;
  const range = all ? { from: quarterLabel(all.quarters[0]), to: quarterLabel(all.quarters.at(-1)!) } : { from: '', to: '' };
  if (!all || !looksLikeEmail(raw)) {
    put(note, 'find-none', range);
    return;
  }
  put(note, 'find-loading');
  try {
    // The per-reviewer files live in the R2 bucket, one per reviewer; they change only when a
    // quarter completes, so the newest quarter names their copies.
    const v = all.quarters.at(-1)!;
    let f = await getJson<PersonFile | { see: string }>(r2Url(LOAD_PEOPLE, `${personFile(raw)}.json`, v));
    // Another address of the reviewer points at their file (cosh/review_load.py).
    if (f && 'see' in f) f = isPersonFile(f.see) ? await getJson<PersonFile>(r2Url(LOAD_PEOPLE, `${f.see}.json`, v)) : null;
    if (f && 'see' in f) f = null;
    const foundAll = f ? buildPersonFromPayload(all, f) : null;
    if (!foundAll) {
      put(note, 'find-none', range);
      return;
    }
    const prodAll = codeAll(all, 'prod');
    const foundProd = f && 'prod' in f ? buildPersonFromPayload(prodAll, f.prod) : buildPersonFromPayload(prodAll, f);
    state.personBundle = { all: foundAll, prod: foundProd };
    syncActivePerson();
    state.expanded = new Set();
    render();
    document.body.dataset.person = '1';
  } catch (e) {
    put(note, 'find-error', { error: String(e instanceof Error ? e.message : e) });
  }
}

// ---- wiring

function syncUrl() {
  const hash = formatLoadHash(state.period, state.code);
  const url = hash || location.pathname + location.search;
  if (location.hash !== hash) history.replaceState(null, '', url);
}

function setPeriod(next: Period, writeUrl: boolean) {
  state.period = next;
  window.__rl!.period = next;
  if (writeUrl) syncUrl();
  renderCharts();
}

function setCode(next: Code, writeUrl: boolean) {
  state.code = next;
  window.__rl!.code = next;
  if (writeUrl) syncUrl();
  render();
}

function init() {
  const input = $<HTMLInputElement>('#rl-email');
  $<HTMLFormElement>('#rl-find').addEventListener('submit', (e) => {
    e.preventDefault();
    void lookup(input.value);
  });
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => render());
  $('#rl-period').addEventListener('change', (e) => {
    const v = (e.target as HTMLInputElement).value as Period;
    if (!PERIODS.includes(v)) return;
    setPeriod(v, true);
  });
  $('#rl-code').addEventListener('change', (e) => {
    const v = (e.target as HTMLInputElement).value as Code;
    if (!CODES.includes(v)) return;
    setCode(v, true);
  });
  addEventListener('hashchange', () => {
    const p = readPeriodHash(location.hash);
    const c = readCodeHash(location.hash);
    const codeChanged = Boolean(c && c !== state.code);
    const periodChanged = Boolean(p && p !== state.period);
    if (p) {
      state.period = p;
      window.__rl!.period = p;
    }
    if (c) {
      state.code = c;
      window.__rl!.code = c;
    }
    if (codeChanged) render();
    else if (periodChanged) renderCharts();
  });
  $('#rl-pct').addEventListener('change', (e) => {
    const v = (e.target as HTMLInputElement).value as PctKey;
    if (!PCT_KEYS.includes(v)) return;
    state.pct = v;
    if (state.all) renderDirs();
  });

  $('#rl-own-preset').addEventListener('change', (e) => {
    const all = state.all;
    if (!all) return;
    const n = Number((e.target as HTMLInputElement).value);
    if (!Number.isFinite(n) || n < 1) return;
    state.ownerTo = all.quarters.at(-1)!;
    state.ownerFrom = all.quarters[Math.max(0, all.quarters.length - n)];
    $<HTMLSelectElement>('#rl-own-from').value = state.ownerFrom;
    $<HTMLSelectElement>('#rl-own-to').value = state.ownerTo;
    void ensureOwnerQuarters();
  });

  const onQuarterChange = (which: 'from' | 'to') => {
    const all = state.all;
    if (!all) return;
    const fromSel = $<HTMLSelectElement>('#rl-own-from');
    const toSel = $<HTMLSelectElement>('#rl-own-to');
    let fi = all.quarters.indexOf(fromSel.value);
    let ti = all.quarters.indexOf(toSel.value);
    if (fi < 0 || ti < 0) return;
    if (fi > ti) {
      if (which === 'from') ti = fi;
      else fi = ti;
    }
    state.ownerFrom = all.quarters[fi];
    state.ownerTo = all.quarters[ti];
    fromSel.value = state.ownerFrom;
    toSel.value = state.ownerTo;
    syncOwnerPresets(all);
    void ensureOwnerQuarters();
  };
  $('#rl-own-from').addEventListener('change', () => onQuarterChange('from'));
  $('#rl-own-to').addEventListener('change', () => onQuarterChange('to'));

  $('#rl-own-metric').addEventListener('change', (e) => {
    const v = (e.target as HTMLInputElement).value as OwnerMetric;
    if (v !== 'cls' && v !== 'comments') return;
    state.ownerMetric = v;
    if (state.ownerSort === 'cls' || state.ownerSort === 'comments') state.ownerSort = v;
    renderOwnerLoadView();
  });

  const dirInput = $<HTMLInputElement>('#rl-own-dir');
  const onDirInput = () => {
    const all = curAll();
    if (!all) return;
    const raw = dirInput.value.trim();
    $<HTMLButtonElement>('#rl-own-dir-clear').hidden = !raw;
    const resolved = resolveOwnerDir(raw, all);
    if (resolved === null) {
      put($('#rl-own-dir-status'), 'own-dir-unknown', { dir: raw });
      return;
    }
    $('#rl-own-dir-status').replaceChildren();
    if (resolved !== state.ownerDir) {
      state.ownerDir = resolved;
      state.ownerShowAll = false;
      if (!resolved && state.ownerSort === 'allFactor') state.ownerSort = 'factor';
      if (all.owners) renderOwnersTable();
      renderOwnerLoadView();
    }
  };
  dirInput.addEventListener('change', onDirInput);
  dirInput.addEventListener('input', onDirInput);
  $('#rl-own-dir-clear').addEventListener('click', () => setOwnerDir(''));
  $('#rl-own-filter-clear').addEventListener('click', () => setOwnerDir(''));
  $('#rl-own-more').addEventListener('click', () => {
    state.ownerShowAll = true;
    renderOwnerLoadView();
  });
  $('#top-reviewers').addEventListener('toggle', () => renderTopReviewers());
  $('#rl-top-smooth').addEventListener('change', (e) => {
    const v = Number((e.target as HTMLInputElement).value);
    if (v !== 1 && v !== 4) return;
    state.topSmooth = v;
    renderTopReviewers();
  });

  void getJson<All>(`${DATA}all.json`).then(async (a) => {
    state.all = a;
    window.__rl!.all = a;
    if (a) {
      showDataSpan(a.data_span);
      initOwnerControls(a);
    }
    render();
    if (a && hasOwnerRoster(curAll())) await ensureOwnerQuarters();
  }).catch(() => {}).finally(() => {
    document.body.dataset.ready = '1';
  });
  initAnchors();
}

init();
