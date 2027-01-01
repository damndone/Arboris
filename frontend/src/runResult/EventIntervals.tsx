import { formatEstimate, formatInterval, intervalBounds, intervalLabel } from "../format/numbers";

type Limits = (readonly (number | null)[] | null | undefined)[];
type Series = {
  name: string;
  times: number[];
  estimates: (number | null)[];
  pointwise?: Limits;
  simultaneous?: Limits;
  level?: number;
};

export function EventIntervals({name, times, estimates, pointwise, simultaneous, level}: Series) {
  if (!times.length || estimates.length !== times.length) return null;
  const points = times.flatMap((time, i) => {
    const value = estimates[i];
    if (value == null || !Number.isFinite(value) || !Number.isFinite(time)) return [];
    return [{time, value,
      pointwise: intervalBounds(pointwise?.length === times.length ? pointwise[i] : null),
      simultaneous: intervalBounds(simultaneous?.length === times.length ? simultaneous[i] : null),
    }];
  });
  if (!points.length) return null;
  const bands = [
    {key: "simultaneous" as const, title: "simultaneous band", width: 6, opacity: .36},
    {key: "pointwise" as const, title: "pointwise CI", width: 2, opacity: 1},
  ].map((b) => ({...b, label: intervalLabel({confidence_level: level}, b.title, null)}));
  const displayed = bands.filter(({key}) => points.some((p) => p[key]));
  const missing = bands.some(({key}) => (key === "pointwise" ? pointwise : simultaneous) && points.some((p) => !p[key]));
  const values = [0, ...points.flatMap((p) => [p.value, ...p.pointwise ?? [], ...p.simultaneous ?? []])];
  const axis = (domain: number[], start: number, end: number) => {
    const unit = Math.max(...domain.map(Math.abs)) || 1;
    const lo = Math.min(...domain) / unit;
    const span = Math.max(...domain) / unit - lo;
    return (value: number) => span ? start + (value / unit - lo) / span * (end - start) : (start + end) / 2;
  };
  const sx = axis([0, ...points.map((p) => p.time)], 8, 252);
  const sy = axis(values, 82, 8);
  return (
    <div>
      <svg width="100%" viewBox="0 0 260 104" aria-label={name} role="img">
        <line x1={8} y1={sy(0)} x2={252} y2={sy(0)} stroke="var(--chart-grid)" />
        <line x1={sx(0)} y1={0} x2={sx(0)} y2={90} stroke="var(--status-fails-fg)" strokeDasharray="4 3" />
        {displayed.map(({key, width, opacity}) => points.map((p) => {
          const limits = p[key];
          return limits && <line data-interval={key} key={p.time} x1={sx(p.time)} x2={sx(p.time)}
            y1={sy(limits[0])} y2={sy(limits[1])} stroke="var(--chart-1)" strokeWidth={width} opacity={opacity} />;
        }))}
        <polyline points={points.map((p) => `${sx(p.time)},${sy(p.value)}`).join(" ")}
          fill="none" stroke="var(--chart-1)" strokeWidth={1} />
        {points.map((p, i) => (
          <g key={p.time}>
            <circle cx={sx(p.time)} cy={sy(p.value)} r={2.6} fill="var(--chart-1)">
              <title>{[`Event ${p.time} · ${formatEstimate(p.value)}`, ...displayed.map(({key, label}) =>
                `${label} ${p[key] ? formatInterval(...p[key]) : "unavailable"}`)].join(" · ")}</title>
            </circle>
            {(points.length <= 9 || i === 0 || i === points.length - 1 || p.time === 0) &&
              <text x={sx(p.time)} y={100} fontSize={9} textAnchor="middle" fill="currentColor">{p.time}</text>}
          </g>
        ))}
      </svg>
      {displayed.map(({key, width, opacity, label}) => (
        <span key={key}><svg width="22" height="12" aria-hidden="true">
          <line x1={4} y1={6} x2={18} y2={6} stroke="var(--chart-1)" strokeWidth={width} opacity={opacity}/>
        </svg>{label} </span>
      ))}
      {(!displayed.length || missing) && <span>{displayed.length ? "Some intervals unavailable" : "Intervals unavailable"}</span>}
    </div>
  );
}
