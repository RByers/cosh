// The Review Load page's data and arithmetic (review-load.html,
// docs/review-load.md), kept apart from the DOM so unit tests can run it.
// cosh/review_load.py writes all.json (every quarter's figures and the
// directory table) and, per reviewer, a file per year and one per quarter of
// the table, named by the Feedback Index's `personKey` of their address.

import type { DataSpan } from './data-span.ts';

/** A reviewer turn's working hours (the reviewer's) at the 50th, 75th and 90th percentile. */
export type Pcts = [number, number, number];
/** A directory of the table: [path, lines reviewed in each of `table_quarters`, the percentiles of
 * reviewers' turns there (stays in the attention set that ended before the change closed) in each of
 * the last four (null without turns), the turns in each, the percentiles over the four, OWNERS figures]. */
export type DirEntry = [string, number[], (Pcts | null)[], number[], Pcts | null, OwnFigures?];
/** A listed directory's "Other" row (what its listed children don't cover): [path, percentiles per
 * quarter, turns per quarter, percentiles over the four]. */
export type OtherEntry = [string, (Pcts | null)[], number[], Pcts | null];
/** A spread per quarter: percentiles, mean and count (null where there is no data). */
export interface Spread {
  p10: (number | null)[];
  p25: (number | null)[];
  p50: (number | null)[];
  p75: (number | null)[];
  p90: (number | null)[];
  p99?: (number | null)[];
  /** 1st..99th percentiles for the latest period (`cur`) and a year earlier (`prev`), when available. */
  yoy?: { prev: number[]; cur: number[] };
  mean: (number | null)[];
  n: number[];
}
/** Who reviewed, against the OWNERS files, over the table's four quarters: [reviewers, how many of them did
 * half the review, people listed in an OWNERS file there or below, how many of those reviewed there, lines
 * reviewed by an owner of the file, lines of changes by people not yet committers, those two owners approved]. */
export type OwnFigures = [number, number, number, number, number, number, number];

export interface OwnersRoster {
  at: string;
  all: OwnFigures;
  /** Sorted exact-identity addresses of everyone listed in any OWNERS file. */
  people?: string[];
  /** 3-level-clamped directory ("a/", "a/b/c/") -> sorted indices into `people`. */
  dirs?: Record<string, number[]>;
  /** For a listed directory with no OWNERS in it or below: [fromDir, indices into `people`]. */
  inherited?: Record<string, [string, number[]]>;
}

export interface Series {
  commits: number[];
  human: number[];
  reviewed: number[];
  reviewed_lines: number[];
  reviewers: number[];
  /** Reviewed commits per period: their lines counted once, their reviewers summed, and those with two or more. */
  reviewers_per_commit: { lines: number[]; reviews: number[]; multi: number[]; every: number[] };
  /** Lines reviewed per reviewer, over the people who reviewed anything in the period. */
  reviewer_lines: Spread;
  /** A reviewer's wait: entering the attention set to their first answer, in the reviewer's working hours. */
  reply: Spread;
  /** Reviewers' turns that ended before their change closed. */
  turns: Spread;
  /** Non-bot review comments added per period (unanchored stamps excluded). */
  comments?: number[];
  /** Of `comments`, those in addressed reviewer-started threads. */
  addressed?: number[];
}

export interface Weekly extends Series {
  weeks: string[];
}

export interface TopReviewer {
  email: string;
  name?: string;
  cls: number;
  dirs?: string[];
  lines: number[];
  comments: number[];
  addressed: number[];
}

export interface TopReviewers {
  weeks: string[];
  people: TopReviewer[];
}

/** Excluded non-production directory rules (from cosh/review_load.py) shown in the info popup. */
export interface ProdExcluded {
  dirs: string[];
  segments: string[];
  third_party_kept: string[];
}

/** Production-code slice of `All` (omitting shared metadata like `quarters`, `table_quarters` and `weekly.weeks`). */
export interface ProdView extends Series {
  weekly?: Series;
  dirs: DirEntry[];
  others: OtherEntry[];
  owners?: OwnersRoster | null;
  top_reviewers?: { people: TopReviewer[] } | null;
  excluded?: ProdExcluded;
}

export interface All extends Series {
  /** The dates the data covers (cosh.data_span). */
  data_span?: DataSpan;
  quarters: string[];
  /** The first quarter with attention-set figures. */
  attention_from: string;
  min_dir_lines: number;
  /** The last two years of whole weeks, for the weekly timeframe option. */
  weekly?: Weekly;
  /** The table's quarters, oldest first: the one before its first, then its four. */
  table_quarters: string[];
  dirs: DirEntry[];
  others: OtherEntry[];
  /** Everything's OWNERS figures, the day of the OWNERS files read, and the roster; null when unread. */
  owners?: OwnersRoster | null;
  /** Past-year top 50 reviewers' weekly lines reviewed, comments added and addressed comments. */
  top_reviewers?: TopReviewers | null;
  /** Same figures restricted to production code (tests, autogenerated files, non-production directories and vendored third_party code removed). */
  prod?: ProdView | null;
}

export const PERIODS = ['quarter', 'week'] as const;
export type Period = (typeof PERIODS)[number];
export const CODES = ['prod', 'all'] as const;
export type Code = (typeof CODES)[number];

/** A reviewer's quarter: [commits reviewed, lines reviewed, weekday hours in the attention set, changes in it,
 * the reviewer's working hours from asked to first answer (summed), answers]. */
export type PersonQuarter = [number, number, number, number, number, number];
/** A reviewer's year: its quarters by number ("1".."4"). */
export interface PersonYear {
  q: Record<string, PersonQuarter>;
}
/** A reviewer's directories in one quarter: [3-level directory, lines reviewed]. */
export type PersonDir = [string, number];
/** A reviewer's figures in a table row over the four quarters: [50th, 75th, 90th percentile, turns]. */
export type PersonRow = [number, number, number, number];
/** One code scope's figures for a reviewer (`PersonFile` at top level, or `PersonFile.prod`). */
export interface PersonPayload {
  years?: Record<string, PersonYear>;
  dirs?: Record<string, PersonDir[]>;
  /** By quarter ("2026Q3"): [median working hours of their turns, turns]. */
  turns?: Record<string, [number, number]>;
  /** By table row key ("d:a/b/", "o:a/", "o:"). */
  rows?: Record<string, PersonRow>;
}
/** <name>.json (cosh/review_load.py): one reviewer's years, and their directories in the table's
 * quarters. `prod` is omitted when identical to the top-level all-code figures, and `{}` when the
 * reviewer reviewed only test files. */
export interface PersonFile extends PersonPayload {
  v: 2;
  years: Record<string, PersonYear>;
  dirs: Record<string, PersonDir[]>;
  prod?: PersonPayload;
}

export interface Person {
  /** By quarter ("2026Q3"). */
  quarters: Map<string, PersonQuarter>;
  /** By table quarter, the files that exist. */
  dirs: Map<string, PersonDir[]>;
  /** By quarter: [median working hours of their turns, turns]. */
  turns: Map<string, [number, number]>;
  /** By table row key. */
  rows: Map<string, PersonRow>;
}

/** "2026Q3" as "Q3 2026". */
export const quarterLabel = (q: string) => `Q${q.slice(5)} ${q.slice(0, 4)}`;

/** UTC midnight (ms) opening quarter "2026Q3". */
export const quarterStartMs = (q: string) => Date.UTC(Number(q.slice(0, 4)), (Number(q.slice(5)) - 1) * 3, 1);

/** Parses `#period=week` / `#period=quarter` from `location.hash`; null for a bare section anchor (`#dirs`). */
export function readPeriodHash(hash: string): Period | null {
  const raw = hash.replace(/^#/, '');
  if (!raw) return 'quarter';
  if (!raw.includes('=')) return null;
  const p = new URLSearchParams(raw).get('period');
  return p === 'week' || p === 'weeks' ? 'week' : 'quarter';
}

/** Parses `#code=all` / `#code=prod` from `location.hash`; defaults to `'prod'` (null for a bare section anchor `#dirs`). */
export function readCodeHash(hash: string): Code | null {
  const raw = hash.replace(/^#/, '');
  if (!raw) return 'prod';
  if (!raw.includes('=')) return null;
  const c = new URLSearchParams(raw).get('code');
  return c === 'all' ? 'all' : 'prod';
}

/** Formats non-default `period` and `code` into a URL hash (`""`, `"#period=week"`, `"#code=all"`, `"#period=week&code=all"`). */
export function formatLoadHash(period: Period, code: Code): string {
  const params = new URLSearchParams();
  if (period === 'week') params.set('period', 'week');
  if (code === 'all') params.set('code', 'all');
  const s = params.toString();
  return s ? `#${s}` : '';
}

/** Projects `All` onto the chosen code scope (`'all'` or `'prod'`), sharing `quarters`, `table_quarters` and `weekly.weeks`. */
export function codeAll(all: All, code: Code): All {
  if (code !== 'prod' || !all.prod) return all;
  const p = all.prod;
  return {
    ...all,
    ...p,
    weekly: all.weekly && p.weekly ? { weeks: all.weekly.weeks, ...p.weekly } : undefined,
    top_reviewers: all.top_reviewers && p.top_reviewers
      ? { weeks: all.top_reviewers.weeks, people: p.top_reviewers.people }
      : undefined,
    prod: all.prod,
  };
}

/** The years `quarters` span, oldest first. */
export const yearsOf = (quarters: string[]) => [...new Set(quarters.map((q) => q.slice(0, 4)))];

/** Builds a `Person` from a `PersonPayload` (`PersonFile` or `PersonFile.prod`). */
export function buildPersonFromPayload(all: Pick<All, 'quarters' | 'table_quarters'>, f: PersonPayload | null | undefined): Person | null {
  if (!f) return null;
  const years = yearsOf(all.quarters);
  const tq = all.table_quarters.slice(1);
  return buildPerson(
    all,
    new Map(years.flatMap((y) => (f.years?.[y] ? [[y, f.years[y]] as [string, PersonYear]] : []))),
    new Map(tq.flatMap((q) => (f.dirs?.[q] ? [[q, f.dirs[q]] as [string, PersonDir[]]] : []))),
    f.turns,
    f.rows,
  );
}

/** A reviewer's files, merged; null when none of the years has one. */
export function buildPerson(all: Pick<All, 'quarters' | 'table_quarters'>, years: Map<string, PersonYear>,
  dirs: Map<string, PersonDir[]>, turns: Record<string, unknown> = {}, rows: Record<string, unknown> = {}): Person | null {
  const quarters = new Map<string, PersonQuarter>();
  for (const q of all.quarters) {
    const v = years.get(q.slice(0, 4))?.q?.[q.slice(5)];
    if (Array.isArray(v) && v.length === 6 && v.every((x) => Number.isFinite(x))) quarters.set(q, v);
  }
  if (!quarters.size) return null;
  const kept = new Map<string, PersonDir[]>();
  for (const q of all.table_quarters.slice(1)) {
    const rows = dirs.get(q);
    if (Array.isArray(rows)) kept.set(q, rows.filter((r) => Array.isArray(r) && typeof r[0] === 'string'));
  }
  const nums = (v: unknown, n: number): boolean => Array.isArray(v) && v.length === n && v.every((x) => Number.isFinite(x));
  return { quarters, dirs: kept,
    turns: new Map(Object.entries(turns ?? {}).filter((e): e is [string, [number, number]] => nums(e[1], 2))),
    rows: new Map(Object.entries(rows ?? {}).filter((e): e is [string, PersonRow] => nums(e[1], 4))) };
}

export const ratio = (a: number | null | undefined, b: number | null | undefined) =>
  (a !== null && a !== undefined && b ? a / b : null);

/** Mean lines reviewed per reviewer, per period. */
export const meanLines = (all: Pick<Series, 'reviewed_lines' | 'reviewers'>) =>
  all.reviewed_lines.map((v, i) => ratio(v, all.reviewers[i]));

export interface CommentRates {
  /** Total review comments added per 100 lines reviewed (null when lines = 0). */
  comments: (number | null)[];
  /** Addressed review comments per 100 lines reviewed (null when lines = 0). */
  addressed: (number | null)[];
  /** Share of comments that were addressed (addressed / comments; null when comments = 0). */
  share: (number | null)[];
}

/** Overall review comments added and addressed per 100 lines reviewed, per period; null when comment counts are absent. */
export function commentRates(s: Pick<Series, 'reviewed_lines' | 'comments' | 'addressed'>): CommentRates | null {
  if (!s.comments || !s.addressed) return null;
  const n = Math.min(s.reviewed_lines.length, s.comments.length, s.addressed.length);
  if (!n) return null;
  const comments: (number | null)[] = [];
  const addressed: (number | null)[] = [];
  const share: (number | null)[] = [];
  for (let i = 0; i < n; i++) {
    const ln = s.reviewed_lines[i];
    const c = s.comments[i];
    const a = s.addressed[i];
    comments.push(ln > 0 ? (100 * c) / ln : null);
    addressed.push(ln > 0 ? (100 * a) / ln : null);
    share.push(c > 0 ? a / c : null);
  }
  return { comments, addressed, share };
}

export interface LinesYoyPoint {
  /** Cumulative share of reviewers (percentile, 1..99). */
  pct: number;
  prev: number;
  cur: number;
  /** Relative year-over-year change: (cur - prev) / prev. */
  growth: number;
}

export interface LinesYoyCurve {
  points: LinesYoyPoint[];
  /** Looked-up reviewer's position (interpolated percentile of `cur`) and YoY growth, if active in both periods. */
  you: LinesYoyPoint | null;
}

/** Year-over-year growth in lines reviewed per reviewer across the cumulative distribution of
 * reviewers (1st through 99th percentile when `s.yoy` is present, else the sparse percentiles). */
export function linesYoyCurve(
  s: Spread,
  curIdx: number,
  prevIdx: number,
  you?: readonly (number | null)[] | null,
): LinesYoyCurve {
  if (prevIdx < 0 || curIdx < 0 || prevIdx >= curIdx) return { points: [], you: null };
  const points: LinesYoyPoint[] = [];
  if (s.yoy && s.yoy.prev.length === 99 && s.yoy.cur.length === 99) {
    for (let k = 0; k < 99; k++) {
      const prev = s.yoy.prev[k];
      const cur = s.yoy.cur[k];
      if (Number.isFinite(prev) && Number.isFinite(cur) && prev > 0) {
        points.push({ pct: k + 1, prev, cur, growth: (cur - prev) / prev });
      }
    }
  } else {
    const pairs: [number, number | null | undefined, number | null | undefined][] = [
      [10, s.p10[prevIdx], s.p10[curIdx]],
      [25, s.p25[prevIdx], s.p25[curIdx]],
      [50, s.p50[prevIdx], s.p50[curIdx]],
      [75, s.p75[prevIdx], s.p75[curIdx]],
      [90, s.p90[prevIdx], s.p90[curIdx]],
      ...(s.p99 ? [[99, s.p99[prevIdx], s.p99[curIdx]] as [number, number | null | undefined, number | null | undefined]] : []),
    ];
    for (const [pct, prev, cur] of pairs) {
      if (typeof prev === 'number' && typeof cur === 'number' && Number.isFinite(prev) && Number.isFinite(cur) && prev > 0) {
        points.push({ pct, prev, cur, growth: (cur - prev) / prev });
      }
    }
  }
  let youPt: LinesYoyPoint | null = null;
  if (you && points.length) {
    const prev = you[prevIdx];
    const cur = you[curIdx];
    if (typeof prev === 'number' && typeof cur === 'number' && Number.isFinite(prev) && Number.isFinite(cur) && prev > 0) {
      let pct = points[0].pct;
      if (cur >= points.at(-1)!.cur) {
        pct = points.at(-1)!.pct;
      } else if (cur > points[0].cur) {
        for (let j = 0; j + 1 < points.length; j++) {
          const a = points[j];
          const b = points[j + 1];
          if (cur <= b.cur) {
            const span = b.cur - a.cur;
            pct = span > 0 ? a.pct + ((cur - a.cur) / span) * (b.pct - a.pct) : b.pct;
            break;
          }
        }
      }
      youPt = { pct: Math.round(pct * 10) / 10, prev, cur, growth: (cur - prev) / prev };
    }
  }
  return { points, you: youPt };
}


/** Reviewers per reviewed commit, per period: the mean per commit; per line, how many reviewers read
 * each changed line (`reviewed_lines` over the commits' lines: those who read its file, by the split of a
 * change's files among its reviewers) and, at most, how many would have had every reviewer read every
 * file (each commit weighted by its lines); and the share of commits with two or more. */
export function reviewersPerCommit(all: Pick<Series, 'reviewed' | 'reviewed_lines' | 'reviewers_per_commit'>) {
  const r = all.reviewers_per_commit;
  return { perCommit: r.reviews.map((v, i) => ratio(v, all.reviewed[i])),
    perLine: all.reviewed_lines.map((v, i) => ratio(v, r.lines[i])),
    perLineAll: r.every.map((v, i) => ratio(v, r.lines[i])),
    multi: r.multi.map((v, i) => ratio(v, all.reviewed[i])) };
}

/** `v`'s place on a log scale from `lo` (0) to `hi` (1), clamped; null without a positive `v`. */
export function logShade(v: number, lo: number, hi: number): number | null {
  if (!(v > 0) || !(lo > 0) || !(hi > lo)) return null;
  return Math.min(1, Math.max(0, Math.log(v / lo) / Math.log(hi / lo)));
}

/** The change from `prev` to `v`, as a fraction (0.1: 10% more); null without both. */
export const change = (v: number | null | undefined, prev: number | null | undefined) =>
  (v !== null && v !== undefined && prev ? v / prev - 1 : null);

/** A reviewer's figure per quarter of `quarters` (null where they have none). */
export function personSeries(p: Person, quarters: string[], f: (q: PersonQuarter) => number | null): (number | null)[] {
  return quarters.map((q) => {
    const v = p.quarters.get(q);
    return v ? f(v) : null;
  });
}

// ---- The directory table

/** A row's sums over the table's quarters. */
export interface DirStats {
  /** Lines reviewed in each of the five `table_quarters`. */
  lines: number[];
  /** Reviewers' turns' percentiles and the turns in each of the last four, and the percentiles over the four. */
  pcts: (Pcts | null)[];
  turns: number[];
  all4: Pcts | null;
}

export interface DirNode extends DirStats {
  /** "d:<path>" for a directory, "o:<path>" for a directory's unlisted rest. */
  key: string;
  kind: 'dir' | 'other';
  path: string;
  name: string;
  children: DirNode[];
  /** The looked-up reviewer's lines there and their turns' figures, over the last four quarters. */
  you: { lines: number; row: PersonRow | null };
  /** The OWNERS figures; an "Other" row has only the lines (its head counts are null). */
  own: OwnRow | null;
}

/** A row of the OWNERS table. */
export interface OwnRow {
  reviewers: number | null;
  half: number | null;
  listed: number | null;
  active: number | null;
  /** Lines reviewed by an owner of the file. */
  ownerLines: number;
  /** Lines of changes by people not yet committers, and those two owners approved. */
  newLines: number;
  newTwo: number;
}

export const ownRow = (f: OwnFigures): OwnRow => ({ reviewers: f[0], half: f[1], listed: f[2], active: f[3],
  ownerLines: f[4], newLines: f[5], newTwo: f[6] });

const zeros = (n: number) => Array.from({ length: n }, () => 0);
const parentOf = (path: string) => path.replace(/[^/]+\/$/, '');

/** The table's tree: the listed directories under their parents, each with an "Other" child for what
 * its listed children don't cover (the smaller directories and the files directly in it), and a root
 * "Other" likewise. With `p`, each node also carries that reviewer's figures over the four quarters:
 * a directory of theirs that isn't listed counts in its nearest listed parent's "Other". */
export function dirTree(all: Pick<All, 'dirs' | 'others' | 'table_quarters'>, p: Person | null): DirNode[] {
  const nq = all.table_quarters.length;
  const nodes = new Map<string, DirNode>();
  const otherOf = new Map((all.others ?? []).map((e) => [e[0], e]));
  const node = (key: string, kind: DirNode['kind'], path: string, s?: DirEntry): DirNode => {
    const t = kind === 'dir' ? s : otherOf.get(path);
    const k = kind === 'dir' ? 2 : 1;
    return { key, kind, path, name: kind === 'other' ? '' : path.replace(/^(?:.*\/)?([^/]+\/)$/, '$1'), children: [],
      lines: s ? [...s[1]] : zeros(nq),
      pcts: t ? [...(t[k] as (Pcts | null)[])] : Array<Pcts | null>(nq - 1).fill(null),
      turns: t ? [...(t[k + 1] as number[])] : zeros(nq - 1), all4: t ? (t[k + 2] as Pcts | null) : null,
      you: { lines: 0, row: p?.rows.get(key) ?? null }, own: s?.[5] ? ownRow(s[5]) : null };
  };
  for (const e of all.dirs) nodes.set(e[0], node(`d:${e[0]}`, 'dir', e[0], e));
  const roots: DirNode[] = [];
  for (const n of nodes.values()) {
    const parent = nodes.get(parentOf(n.path));
    (parent ? parent.children : roots).push(n);
  }
  // What a directory's listed children leave: its "Other".
  const others = new Map<string, DirNode>();
  for (const n of nodes.values()) {
    if (!n.children.length) continue;
    const o = node(`o:${n.path}`, 'other', n.path);
    o.lines = n.lines.map((v, i) => Math.max(0, v - n.children.reduce((s, c) => s + c.lines[i], 0)));
    if (n.own && n.children.every((c) => c.own)) {
      const left = (f: (r: OwnRow) => number) => Math.max(0, f(n.own!) - n.children.reduce((s, c) => s + f(c.own!), 0));
      o.own = { reviewers: null, half: null, listed: null, active: null, ownerLines: left((r) => r.ownerLines),
        newLines: left((r) => r.newLines), newTwo: left((r) => r.newTwo) };
    }
    others.set(n.path, o);
  }
  if (p) {
    const add = (n: DirNode, r: PersonDir) => {
      n.you.lines += r[1];
    };
    let rootOther: DirNode | null = p.rows.has('o:') ? node('o:', 'other', '') : null;
    for (const rows of p.dirs.values()) {
      for (const r of rows) {
        // Every listed ancestor counts it; the deepest one's "Other" does when the directory itself isn't listed.
        let path = r[0];
        let deepest: DirNode | null = null;
        for (; path; path = parentOf(path)) {
          const n = nodes.get(path);
          if (!n) continue;
          deepest ??= n;
          add(n, r);
        }
        if (!deepest) {
          rootOther ??= node('o:', 'other', '');
          add(rootOther, r);
        } else if (deepest.path !== r[0]) {
          const o = others.get(deepest.path);
          if (o) add(o, r);
        }
      }
    }
    if (rootOther) roots.push(rootOther);
  }
  for (const [path, o] of others) {
    if (o.lines.some((v) => v > 0) || o.turns.some((v) => v > 0) || o.you.lines || o.you.row) nodes.get(path)!.children.push(o);
  }
  return roots;
}

/** One visible row of the table: a node, or a level's "N more" row. */
export interface DirRow {
  key: string;
  node: DirNode | null;
  more?: number;
  depth: number;
  expandable: boolean;
  expanded: boolean;
}

const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0);
/** A node's lines reviewed over the table's four quarters. */
export const totalLines = (n: DirStats) => sum(n.lines.slice(1));

/** The rows to show, given which are open (`expanded`, by key): each level by lines reviewed, the
 * reviewer's first when `byYou`, "Other" last. A level lists its first `shown` directories and a
 * "more" row (key "m:" + the parent's key) that shows the rest. */
export function dirRows(roots: DirNode[], expanded: ReadonlySet<string>, byYou: boolean, shown = 12): DirRow[] {
  const out: DirRow[] = [];
  const order = (a: DirNode, b: DirNode) => Number(a.kind === 'other') - Number(b.kind === 'other') ||
    (byYou ? b.you.lines - a.you.lines : 0) || totalLines(b) - totalLines(a) || (a.key < b.key ? -1 : 1);
  const walk = (ns: DirNode[], depth: number, parentKey: string) => {
    const sorted = [...ns].sort(order);
    const dirs = sorted.filter((n) => n.kind === 'dir').length;
    const moreKey = `m:${parentKey}`;
    const all = dirs <= shown + 1 || expanded.has(moreKey);
    sorted.forEach((n, i) => {
      if (!all && i === shown) out.push({ key: moreKey, node: null, more: dirs - shown, depth, expandable: true, expanded: false });
      if (!all && i >= shown && n.kind === 'dir') return;
      const expandable = n.children.length > 0;
      const open = expandable && expanded.has(n.key);
      out.push({ key: n.key, node: n, depth, expandable, expanded: open });
      if (open) walk(n.children, depth + 1, n.key);
    });
  };
  walk(roots, 0, 'root');
  return out;
}

/** The table's percentiles, as indices into `Pcts`. */
export const PCT_KEYS = ['p50', 'p75', 'p90'] as const;
export type PctKey = (typeof PCT_KEYS)[number];

/** A row's working hours per turn at percentile `k`, per quarter (null under `minTurns` turns). */
export const pctHours = (n: DirStats, k: PctKey, minTurns = 5) =>
  n.pcts.map((v, i) => (v && n.turns[i] >= minTurns ? v[PCT_KEYS.indexOf(k)] : null));

/** Everyone's turn hours at percentile `k` in each of the table's four quarters. */
export const overallPct = (all: Pick<All, 'turns' | 'quarters' | 'table_quarters'>, k: PctKey) =>
  all.table_quarters.slice(1).map((q) => all.turns[k][all.quarters.indexOf(q)] ?? null);

/** A wait's shade against the typical one: -1 (half or less: green) .. 0 (typical) .. 1 (twice or more: red). */
export function waitShade(v: number | null, typical: number | null): number {
  if (v === null || !typical || !(v > 0)) return 0;
  return Math.max(-1, Math.min(1, Math.log2(v / typical)));
}

// ---- Individual OWNERS review load and distribution

export interface QuarterSlice {
  /** "" for all of Chromium, then sorted 1-, 2- and 3-level directories. */
  dirs: string[];
  /** Parallel to `dirs`: flat triples [personIndex, clsReviewed, commentsAdded, ...]. */
  rows: number[][];
}

/** <quarter>.json in review-load/quarters/v1/: one whole quarter's active reviewers and counts. */
export interface QuarterLoadFile extends QuarterSlice {
  v: 1;
  quarter: string;
  people: string[];
  /** Production-code slice (omitted when identical to all code). */
  prod?: QuarterSlice;
}

export type OwnerMetric = 'cls' | 'comments';
export type OwnerSortKey = 'cls' | 'comments' | 'factor' | 'allFactor' | 'owner';

export interface OwnerLoadEntry {
  email: string;
  /** CLs reviewed and comments added in the selected directory (or across Chromium when `dir` is ""). */
  cls: number;
  comments: number;
  /** CLs reviewed and comments added across all of Chromium over the selected quarters. */
  allCls: number;
  allComments: number;
  /** Ratio of this owner's active metric in `dir` (or overall when `dir` is "") to the mean per owner there; null when the mean is 0. */
  factor: number | null;
  /** Ratio of this owner's active metric across all of Chromium to the mean across all Chromium owners; null when the mean is 0. */
  allFactor: number | null;
  /** 3-level OWNERS directories listing this person, ordered by their review volume (highest first). */
  ownedDirs: string[];
}

export interface OwnerDistPoint {
  /** Cumulative share of owners (percentile, 0..100, lightest to busiest). */
  pct: number;
  /** CLs reviewed or comments added at this point in the distribution. */
  value: number;
}

/** Transformed y-coordinate for a non-negative count on a log10(1 + v) scale, so 0 sits at 0. */
export const log1pY = (v: number): number => Math.log10(Math.max(0, v) + 1);

/** Nice tick values for a log10(1 + v) axis spanning 0 .. maxVal. */
export function log1pTicks(maxVal: number): number[] {
  const top = Math.max(0, maxVal);
  const candidates = top <= 300
    ? [0, 1, 3, 10, 30, 100, 300]
    : [0, 1, 10, 100, 1000, 10000, 100000, 1000000];
  const ticks: number[] = [];
  for (const c of candidates) {
    ticks.push(c);
    if (c >= top && c >= 10) break;
  }
  return ticks;
}

export interface OwnerLoadView {
  /** "" for all of Chromium, else the selected directory ("a/b/"). */
  dir: string;
  /** Non-null when `dir` had no OWNERS file of its own and fell back to `inheritedFrom`. */
  inheritedFrom: string | null;
  owners: OwnerLoadEntry[];
  /** Owners with at least 1 CL reviewed in `dir` (or overall when `dir` is ""). */
  activeOwners: number;
  /** Owners with 0 of the active `metric` in `dir` (or overall when `dir` is ""). */
  zeroCount: number;
  /** Fewest owners whose `metric` counts make up half the owners' total there. */
  halfBy: number;
  /** Median of the active `metric` per listed owner in `dir` (or across Chromium when `dir` is ""). */
  median: number;
  /** Mean of the active `metric` per listed owner in `dir` (or across Chromium when `dir` is ""). */
  mean: number;
  /** Mean of the active `metric` per listed owner across all of Chromium. */
  allMean: number;
  /** Cumulative distribution curve of the active `metric` across listed owners (lightest to busiest, 0..100%). */
  curve: OwnerDistPoint[];
  allTotal: number;
}

export function parseQuarterLoad(raw: unknown): QuarterLoadFile | null {
  if (!raw || typeof raw !== 'object') return null;
  const f = raw as Partial<QuarterLoadFile>;
  const hasSlice = (s: unknown): boolean => Boolean(
    s && typeof s === 'object' && Array.isArray((s as QuarterSlice).dirs) &&
    Array.isArray((s as QuarterSlice).rows) && (s as QuarterSlice).dirs.length === (s as QuarterSlice).rows.length,
  );
  if (f.v !== 1 || typeof f.quarter !== 'string' || !Array.isArray(f.people) || !hasSlice(f)) return null;
  if (f.prod !== undefined && !hasSlice(f.prod)) return null;
  return f as QuarterLoadFile;
}

/** How many of the largest values make up at least half the total (as cosh.review_load.half_by). */
export function halfBy(values: readonly number[]): number {
  let need = values.reduce((a, b) => a + b, 0) / 2;
  let n = 0;
  for (const v of [...values].sort((a, b) => b - a)) {
    if (need <= 0) break;
    need -= v;
    n++;
  }
  return n;
}

/** Continuous cumulative distribution curve (0..100%, lightest to busiest) of `values`.
 * Up to 101 owners: exact sorted points at their rank percentile. Larger groups: 101 inclusive
 * percentile points (0th through 100th). */
export function ownerDistCurve(values: readonly number[]): OwnerDistPoint[] {
  const n = values.length;
  if (!n) return [];
  const sorted = [...values].sort((a, b) => a - b);
  if (n === 1) return [{ pct: 0, value: sorted[0] }, { pct: 100, value: sorted[0] }];
  if (n <= 101) {
    return sorted.map((value, i) => ({
      pct: Math.round((i / (n - 1)) * 1000) / 10,
      value,
    }));
  }
  const out: OwnerDistPoint[] = [];
  for (let p = 0; p <= 100; p++) {
    const pos = (p / 100) * (n - 1);
    const lo = Math.floor(pos);
    const hi = Math.ceil(pos);
    const raw = sorted[lo] + (pos - lo) * (sorted[hi] - sorted[lo]);
    out.push({ pct: p, value: Math.round(raw * 10) / 10 });
  }
  return out;
}

/** Normalises a typed or picked directory against the known table and OWNERS directories: "" for all
 * of Chromium, "a/b/" when known, or null when no directory matches. */
export function resolveOwnerDir(raw: string, all: Pick<All, 'dirs' | 'owners'>): string | null {
  const t = raw.trim().replace(/^\/+/, '');
  if (!t) return '';
  const d = t === '(root)' || t === '(root)/' ? '(root)/' : t.endsWith('/') ? t : `${t}/`;
  if (all.dirs.some((e) => e[0] === d)) return d;
  const own = all.owners;
  if (own?.inherited && d in own.inherited) return d;
  if (own?.dirs && Object.keys(own.dirs).some((k) => k === d || k.startsWith(d))) return d;
  return null;
}

/** Sums `quarterFiles` for `roster` overall and (when `dir` is non-empty) in `dir`, returning the
 * owners of `dir` (in it or below, or inherited when none), their cumulative distribution curve,
 * and factors against the directory and all-Chromium means. */
export function buildOwnerLoad(roster: OwnersRoster | null | undefined,
  quarterFiles: readonly QuarterLoadFile[], dir: string, metric: OwnerMetric, prod = false): OwnerLoadView | null {
  const people = roster?.people;
  if (!people?.length) return null;
  const dirsMap = roster!.dirs ?? {};
  const ownedByPerson: string[][] = Array.from({ length: people.length }, () => []);
  for (const [d3, ixs] of Object.entries(dirsMap)) {
    for (const idx of ixs) {
      if (idx >= 0 && idx < people.length) ownedByPerson[idx].push(d3);
    }
  }
  // Sort each person's owned directories by their review volume in those directories over the
  // selected quarters (active metric first, then the other metric, then alphabetical).
  const multiOwnedDirs = new Map<string, Set<number>>();
  for (const [d3, ixs] of Object.entries(dirsMap)) {
    let set: Set<number> | undefined;
    for (const idx of ixs) {
      if (idx >= 0 && idx < people.length && ownedByPerson[idx].length > 1) {
        if (!set) {
          set = new Set<number>();
          multiOwnedDirs.set(d3, set);
        }
        set.add(idx);
      }
    }
  }
  const perPersonDir: (Map<string, [number, number]> | null)[] = Array.from({ length: people.length }, () => null);
  if (multiOwnedDirs.size && quarterFiles.length) {
    const emailToIdx = new Map<string, number>();
    people.forEach((email, i) => emailToIdx.set(email, i));
    for (const qf of quarterFiles) {
      const slice: QuarterSlice = prod && qf.prod ? qf.prod : qf;
      const qToRoster = qf.people.map((e) => emailToIdx.get(e) ?? -1);
      for (let di = 0; di < slice.dirs.length; di++) {
        const d = slice.dirs[di];
        const ownersSet = multiOwnedDirs.get(d);
        if (!ownersSet) continue;
        const flat = slice.rows[di];
        for (let k = 0; k + 2 < flat.length; k += 3) {
          const rIdx = qToRoster[flat[k]];
          if (rIdx < 0 || !ownersSet.has(rIdx)) continue;
          let dm = perPersonDir[rIdx];
          if (!dm) {
            dm = new Map<string, [number, number]>();
            perPersonDir[rIdx] = dm;
          }
          const cur = dm.get(d);
          if (cur) {
            cur[0] += flat[k + 1];
            cur[1] += flat[k + 2];
          } else {
            dm.set(d, [flat[k + 1], flat[k + 2]]);
          }
        }
      }
    }
  }
  const primaryIdx = metric === 'cls' ? 0 : 1;
  const secondaryIdx = metric === 'cls' ? 1 : 0;
  for (let i = 0; i < ownedByPerson.length; i++) {
    const ds = ownedByPerson[i];
    if (ds.length <= 1) continue;
    const dm = perPersonDir[i];
    if (!dm) {
      ds.sort();
      continue;
    }
    ds.sort((a, b) => {
      const ca = dm.get(a);
      const cb = dm.get(b);
      return ((cb?.[primaryIdx] ?? 0) - (ca?.[primaryIdx] ?? 0))
        || ((cb?.[secondaryIdx] ?? 0) - (ca?.[secondaryIdx] ?? 0))
        || (a < b ? -1 : a > b ? 1 : 0);
    });
  }

  const sumDir = (target: string) => {
    const m = new Map<string, [number, number]>();
    for (const qf of quarterFiles) {
      const slice: QuarterSlice = prod && qf.prod ? qf.prod : qf;
      const di = slice.dirs.indexOf(target);
      if (di < 0) continue;
      const flat = slice.rows[di];
      for (let k = 0; k + 2 < flat.length; k += 3) {
        const email = qf.people[flat[k]];
        if (!email) continue;
        const cur = m.get(email);
        if (cur) {
          cur[0] += flat[k + 1];
          cur[1] += flat[k + 2];
        } else {
          m.set(email, [flat[k + 1], flat[k + 2]]);
        }
      }
    }
    return m;
  };

  const overall = sumDir('');
  const inDir = dir ? sumDir(dir) : overall;

  let indices: number[] = [];
  let inheritedFrom: string | null = null;
  if (!dir) {
    indices = people.map((_, i) => i);
  } else {
    const set = new Set<number>();
    for (const [d3, ixs] of Object.entries(dirsMap)) {
      if (d3 === dir || d3.startsWith(dir)) {
        for (const i of ixs) set.add(i);
      }
    }
    if (set.size) {
      indices = [...set].sort((a, b) => a - b);
    } else if (roster!.inherited?.[dir]) {
      [inheritedFrom, indices] = roster!.inherited[dir];
    } else {
      for (let anc = parentOf(dir); anc; anc = parentOf(anc)) {
        if (dirsMap[anc]?.length) {
          inheritedFrom = anc;
          indices = [...dirsMap[anc]];
          break;
        }
        if (roster!.inherited?.[anc]) {
          [inheritedFrom, indices] = roster!.inherited[anc];
          break;
        }
      }
    }
  }

  const pick = (e: { cls: number; comments: number }) => (metric === 'cls' ? e.cls : e.comments);
  const pickAll = (e: { allCls: number; allComments: number }) => (metric === 'cls' ? e.allCls : e.allComments);
  let allSum = 0;
  for (const email of people) {
    const t = overall.get(email);
    allSum += metric === 'cls' ? (t?.[0] ?? 0) : (t?.[1] ?? 0);
  }
  const allMean = people.length ? allSum / people.length : 0;

  const rawOwners = indices
    .filter((i) => i >= 0 && i < people.length)
    .map((i) => {
      const email = people[i];
      const d = inDir.get(email);
      const a = overall.get(email);
      return {
        email,
        cls: d?.[0] ?? 0,
        comments: d?.[1] ?? 0,
        allCls: a?.[0] ?? 0,
        allComments: a?.[1] ?? 0,
        ownedDirs: ownedByPerson[i],
      };
    });

  const values = rawOwners.map(pick);
  const mean = rawOwners.length ? values.reduce((a, b) => a + b, 0) / rawOwners.length : 0;
  const sortedValues = [...values].sort((a, b) => a - b);
  const mid = (sortedValues.length - 1) / 2;
  const median = sortedValues.length
    ? (sortedValues[Math.floor(mid)] + sortedValues[Math.ceil(mid)]) / 2
    : 0;
  const zeroCount = values.filter((v) => v === 0).length;
  const owners: OwnerLoadEntry[] = rawOwners.map((o) => ({
    ...o,
    factor: mean > 0 ? pick(o) / mean : null,
    allFactor: allMean > 0 ? pickAll(o) / allMean : null,
  }));
  return {
    dir,
    inheritedFrom,
    owners,
    activeOwners: owners.filter((o) => o.cls > 0).length,
    zeroCount,
    halfBy: halfBy(values),
    median,
    mean,
    allMean,
    curve: ownerDistCurve(values),
    allTotal: people.length,
  };
}

export function sortOwnerLoad(entries: readonly OwnerLoadEntry[], key: OwnerSortKey, asc: boolean): OwnerLoadEntry[] {
  const s = asc ? 1 : -1;
  const cmpNum = (a: number, b: number) => (a - b) * s;
  const cmpOpt = (a: number | null, b: number | null) => cmpNum(a ?? -1, b ?? -1);
  return [...entries].sort((a, b) => {
    if (key === 'owner') return (a.email < b.email ? -1 : a.email > b.email ? 1 : 0) * s;
    const primary = key === 'cls'
      ? cmpNum(a.cls, b.cls) || cmpNum(a.comments, b.comments) || cmpNum(a.allCls, b.allCls)
      : key === 'comments'
        ? cmpNum(a.comments, b.comments) || cmpNum(a.cls, b.cls) || cmpNum(a.allComments, b.allComments)
        : key === 'factor'
          ? cmpOpt(a.factor, b.factor) || cmpOpt(a.allFactor, b.allFactor) || cmpNum(a.cls, b.cls) || cmpNum(a.comments, b.comments)
          : cmpOpt(a.allFactor, b.allFactor) || cmpOpt(a.factor, b.factor) || cmpNum(a.allCls, b.allCls) || cmpNum(a.allComments, b.allComments);
    return primary || (a.email < b.email ? -1 : a.email > b.email ? 1 : 0);
  });
}

export interface TopReviewerSeries {
  weeks: string[];
  windowStarts: string[];
  lines: number[];
  comments: number[];
  addressed: number[];
  /** Total comments per 100 lines reviewed (ratio of sums over each smoothing window; null when lines = 0). */
  commentRate: (number | null)[];
  /** Addressed comments per 100 lines reviewed (ratio of sums over each smoothing window; null when lines = 0). */
  addressedRate: (number | null)[];
}

/** Smooths a top reviewer's weekly series with a trailing `window`-week mean (1 = raw weekly)
 * and computes comment and addressed rates per 100 lines reviewed from each window's sums. */
export function topReviewerSeries(weeks: readonly string[], r: TopReviewer, window: number): TopReviewerSeries {
  const n = Math.min(weeks.length, r.lines.length, r.comments.length, r.addressed.length);
  const w = Math.max(1, Math.floor(window));
  const eff = w <= 1 || n < w ? 1 : w;
  const outWeeks: string[] = [];
  const windowStarts: string[] = [];
  const lines: number[] = [];
  const comments: number[] = [];
  const addressed: number[] = [];
  const commentRate: (number | null)[] = [];
  const addressedRate: (number | null)[] = [];
  for (let i = eff - 1; i < n; i++) {
    let sl = 0, sc = 0, sa = 0;
    for (let j = i - eff + 1; j <= i; j++) {
      sl += r.lines[j];
      sc += r.comments[j];
      sa += r.addressed[j];
    }
    outWeeks.push(weeks[i]);
    windowStarts.push(weeks[i - eff + 1]);
    lines.push(sl / eff);
    comments.push(sc / eff);
    addressed.push(sa / eff);
    commentRate.push(sl > 0 ? (100 * sc) / sl : null);
    addressedRate.push(sl > 0 ? (100 * sa) / sl : null);
  }
  return { weeks: outWeeks, windowStarts, lines, comments, addressed, commentRate, addressedRate };
}

export interface TopReviewerSummary {
  totalLines: number;
  lines1: number;
  lines2: number;
  linesChange: number | null;
  linesRatio: number | null;
  totalComments: number;
  totalAddressed: number;
  addressedShare: number | null;
  addrShare1: number | null;
  addrShare2: number | null;
  totalRate1: number | null;
  totalRate2: number | null;
  afr1: number | null;
  afr2: number | null;
}

/** First-half vs second-half totals, volume ratio, comment rate and reviewer AFR (per 100 lines reviewed). */
export function topReviewerSummary(r: TopReviewer): TopReviewerSummary {
  const n = Math.min(r.lines.length, r.comments.length, r.addressed.length);
  const mid = Math.floor(n / 2);
  let lines1 = 0, lines2 = 0, comm1 = 0, comm2 = 0, addr1 = 0, addr2 = 0;
  for (let i = 0; i < n; i++) {
    if (i < mid) {
      lines1 += r.lines[i];
      comm1 += r.comments[i];
      addr1 += r.addressed[i];
    } else {
      lines2 += r.lines[i];
      comm2 += r.comments[i];
      addr2 += r.addressed[i];
    }
  }
  const totalLines = lines1 + lines2;
  const totalComments = comm1 + comm2;
  const totalAddressed = addr1 + addr2;
  return {
    totalLines,
    lines1,
    lines2,
    linesChange: lines1 > 0 ? (lines2 - lines1) / lines1 : null,
    linesRatio: lines1 > 0 ? lines2 / lines1 : null,
    totalComments,
    totalAddressed,
    addressedShare: totalComments > 0 ? totalAddressed / totalComments : null,
    addrShare1: comm1 > 0 ? addr1 / comm1 : null,
    addrShare2: comm2 > 0 ? addr2 / comm2 : null,
    totalRate1: lines1 > 0 ? (100 * comm1) / lines1 : null,
    totalRate2: lines2 > 0 ? (100 * comm2) / lines2 : null,
    afr1: lines1 > 0 ? (100 * addr1) / lines1 : null,
    afr2: lines2 > 0 ? (100 * addr2) / lines2 : null,
  };
}
