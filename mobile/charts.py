from __future__ import annotations

from pathlib import Path

import numpy as np

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.colors import LinearSegmentedColormap, Normalize, TwoSlopeNorm

from app.core.analytics import best_segment, build_series
from app.core.map_labels import draw_place_labels
from app.core.ride import Ride
from mobile.theme import CHART_AXIS, CHART_BG, CHART_GRID, COLORS

SPEED_CMAP = LinearSegmentedColormap.from_list(
    "ridefolio_speed", ["#C6FF3D", "#FFD60A", "#FF9F0A", "#FF453A"]
)

CHART_MAX_POINTS = 1500
CHART_DPI = 80

CHART_PX = (760, 300)
CHART_MAP_PX = (760, 360)


def _decimate(*series):
    n = len(series[0])
    if n <= CHART_MAX_POINTS:
        return series
    step = n / CHART_MAX_POINTS
    idx = [int(i * step) for i in range(CHART_MAX_POINTS)]
    if idx[-1] != n - 1:
        idx.append(n - 1)
    return tuple([s[i] for i in idx] for s in series)


def _style(ax) -> None:
    ax.set_facecolor(CHART_BG)
    for spine in ax.spines.values():
        spine.set_color(CHART_AXIS)
        spine.set_linewidth(0.8)
    ax.tick_params(colors=COLORS["muted"], labelsize=9, length=3)
    ax.xaxis.label.set_color(COLORS["muted"])
    ax.yaxis.label.set_color(COLORS["muted"])
    ax.grid(color=CHART_GRID, alpha=1.0, linewidth=0.8)
    ax.set_axisbelow(True)


def _render(
    ride: Ride, plot_fn, out_path: Path | str, size_px=CHART_PX, record_m=None
) -> None:
    fig = plt.figure(figsize=(size_px[0] / CHART_DPI, size_px[1] / CHART_DPI), dpi=CHART_DPI)
    fig.patch.set_facecolor(CHART_BG)
    ax = fig.add_subplot(111)
    _style(ax)

    dists, speeds, grades = build_series(ride)
    eles = [p.ele for p in ride.points]
    if len(dists) < 2:
        ax.text(
            0.5, 0.5, "Недостаточно данных", ha="center", va="center",
            transform=ax.transAxes, color=COLORS["muted"],
        )
    else:
        dists, speeds, grades, eles = _decimate(dists, speeds, grades, eles)
        x = np.asarray(dists) / 1000.0
        plot_fn(ax, x, np.asarray(speeds, dtype=float),
                np.asarray(eles, dtype=float), np.asarray(grades[1:], dtype=float))
        if record_m:
            _mark_record_segment(ax, ride, record_m)

    fig.subplots_adjust(left=0.10, right=0.97, top=0.95, bottom=0.15)
    fig.savefig(str(out_path), facecolor=CHART_BG)
    plt.close(fig)


def _mark_record_segment(ax, ride: Ride, record_m: float) -> None:
    """Подсветить лучший отрезок заданной длины: «с какого по какой км»."""
    seg = best_segment(ride.points, record_m)
    if not seg or seg["speed_kph"] <= 0.0:
        return
    start_km = seg["start_m"] / 1000.0
    end_km = seg["end_m"] / 1000.0
    ax.axvspan(start_km, end_km, color=COLORS["accent"], alpha=0.12, zorder=0.4)
    label = (
        f"Лучшие {record_m / 1000.0:g} км: {seg['speed_kph']:.1f} км/ч\n"
        f"с {start_km:.2f} по {end_km:.2f} км"
    )
    ax.annotate(
        label,
        xy=(0.5, 0.97),
        xycoords="axes fraction",
        ha="center",
        va="top",
        fontsize=8.5,
        fontweight="bold",
        color=COLORS["text"],
        bbox=dict(
            boxstyle="round,pad=0.35",
            fc=COLORS["card"],
            ec=COLORS["accent"],
            alpha=0.92,
            linewidth=0.9,
        ),
        zorder=6,
    )


def _plot_speed(ax, x, y_speed, y_ele, grades) -> None:
    ax.fill_between(x, 0.0, y_speed, color=COLORS["blue"], alpha=0.10, linewidth=0)
    points = np.stack([x, y_speed], axis=-1).reshape(-1, 1, 2)
    segs = np.concatenate([points[:-1], points[1:]], axis=1)
    lc = LineCollection(
        segs,
        cmap=SPEED_CMAP,
        norm=Normalize(vmin=float(y_speed.min()), vmax=float(y_speed.max())),
        linewidth=2.4,
    )
    lc.set_array(y_speed[:-1])
    ax.add_collection(lc)
    pad_x = (x.max() - x.min()) * 0.02 or 0.1
    ax.set_xlim(x.min() - pad_x, x.max() + pad_x)
    ax.set_ylim(0.0, float(y_speed.max()) * 1.06)
    ax.set_xlabel("Дистанция, км", fontsize=9)
    ax.set_ylabel("Скорость, км/ч", fontsize=9)


def _plot_elevation(ax, x, y_speed, y_ele, grades) -> None:
    segs = []
    for i in range(len(x) - 1):
        segs.append(
            [[x[i], 0.0], [x[i], y_ele[i]], [x[i + 1], y_ele[i + 1]], [x[i + 1], 0.0]]
        )
    gmax = float(np.abs(grades).max()) if len(grades) else 1.0
    norm = TwoSlopeNorm(vmin=-max(gmax, 1.0), vcenter=0.0, vmax=max(gmax, 1.0))
    pc = PolyCollection(segs, cmap="RdYlGn_r", norm=norm, array=grades,
                        edgecolors="none")
    ax.add_collection(pc)
    ax.plot(x, y_ele, color="#3B4350", linewidth=1.4, zorder=3)
    pad_x = (x.max() - x.min()) * 0.02 or 0.1
    ax.set_xlim(x.min() - pad_x, x.max() + pad_x)
    ax.set_ylim(min(0.0, float(y_ele.min()) - 5.0), float(y_ele.max()) + 6.0)
    ax.set_xlabel("Дистанция, км", fontsize=9)
    ax.set_ylabel("Высота, м", fontsize=9)


def render_speed_chart(ride: Ride, out_path: Path | str, record_m=None) -> None:
    _render(ride, _plot_speed, out_path, record_m=record_m)


def render_elevation_chart(ride: Ride, out_path: Path | str, record_m=None) -> None:
    _render(ride, _plot_elevation, out_path, record_m=record_m)


def _plot_power(ax, x, y_pow, y_ele, grades) -> None:
    ax.fill_between(x, y_pow, 0.0, color=COLORS["yellow"], alpha=0.35, linewidth=0)
    ax.plot(x, y_pow, color="#D98324", linewidth=1.6)
    ax.set_xlabel("Дистанция, км", fontsize=9)
    ax.set_ylabel("Мощность, Вт", fontsize=9)
    pad_x = (x.max() - x.min()) * 0.02 or 0.1
    ax.set_xlim(x.min() - pad_x, x.max() + pad_x)
    ax.set_ylim(0.0, float(y_pow.max()) * 1.15 + 10.0)


def render_power_chart(ride: Ride, out_path: Path | str) -> None:
    """Estimated power curve — recomputed from the ride points, so it always
    matches the live physics on the handlebar screen."""
    from mobile.engine import power_series

    def plot_fn(ax, x, y_speed, y_ele, grades) -> None:
        y_pow = np.asarray(power_series(ride.points), dtype=float)
        y_pow = np.nan_to_num(y_pow, nan=0.0, posinf=0.0, neginf=0.0)
        if len(y_pow) != len(x):
            y_pow = np.interp(
                np.arange(len(x)),
                np.linspace(0.0, len(y_pow) - 1.0, len(y_pow)),
                y_pow,
            )
        _plot_power(ax, x, y_pow, y_ele, grades)

    _render(ride, plot_fn, out_path)


GRADE_BUCKETS = (
    (-100.0, 0.0, "спуск"),
    (0.0, 3.0, "0–3"),
    (3.0, 6.0, "3–6"),
    (6.0, 9.0, "6–9"),
    (9.0, 12.0, "9–12"),
    (12.0, 100.0, "12+"),
)


def render_kcal_chart(ride: Ride, out_path: Path | str) -> None:
    """Минималистичная кривая накопленных калорий по дистанции."""
    from mobile.engine import HUMAN_EFFICIENCY, power_series

    size_px = CHART_PX
    fig = plt.figure(figsize=(size_px[0] / CHART_DPI, size_px[1] / CHART_DPI), dpi=CHART_DPI)
    fig.patch.set_facecolor(CHART_BG)
    ax = fig.add_subplot(111)
    _style(ax)

    pts = ride.points
    if len(pts) < 2:
        ax.text(
            0.5, 0.5, "Недостаточно данных", ha="center", va="center",
            transform=ax.transAxes, color=COLORS["muted"],
        )
    else:
        power = np.asarray(power_series(pts), dtype=float)
        power = np.nan_to_num(power, nan=0.0, posinf=0.0, neginf=0.0)
        if len(power) != len(pts):
            power = np.interp(
                np.arange(len(pts)),
                np.linspace(0.0, len(power) - 1.0, len(power)),
                power,
            )
        dts = np.clip(np.diff([p.sec for p in pts], prepend=pts[0].sec), 0.0, None)
        kcal = np.cumsum(power * dts) / 4184.0 / HUMAN_EFFICIENCY
        dists, _, _ = build_series(ride)
        dists, kcal = _decimate(np.asarray(dists, dtype=float), kcal)
        x = np.asarray(dists) / 1000.0
        ax.fill_between(x, kcal, color=COLORS["accent"], alpha=0.16, linewidth=0)
        ax.plot(x, kcal, color=COLORS["accent"], linewidth=2.4)
        pad_x = (x.max() - x.min()) * 0.02 or 0.1
        ax.set_xlim(x.min() - pad_x, x.max() + pad_x)
        ax.set_ylim(0.0, float(kcal.max()) * 1.1 + 5.0)
        ax.set_xlabel("Дистанция, км", fontsize=9)
        ax.set_ylabel("Калории, ккал", fontsize=9)

    fig.subplots_adjust(left=0.10, right=0.97, top=0.95, bottom=0.15)
    fig.savefig(str(out_path), facecolor=CHART_BG)
    plt.close(fig)


def render_gradient_histogram(ride: Ride, out_path: Path | str) -> None:
    """Time spent in each grade bucket — the "terrain mix" histogram."""
    size_px = (760, 320)
    fig = plt.figure(figsize=(size_px[0] / CHART_DPI, size_px[1] / CHART_DPI), dpi=CHART_DPI)
    fig.patch.set_facecolor(CHART_BG)
    ax = fig.add_subplot(111)
    _style(ax)

    pts = ride.points
    if len(pts) < 2:
        ax.text(
            0.5, 0.5, "Недостаточно данных", ha="center", va="center",
            transform=ax.transAxes, color=COLORS["muted"],
        )
    else:
        dists, speeds, grades = build_series(ride)
        secs = [0.0] * len(GRADE_BUCKETS)
        for i in range(1, len(pts)):
            dt = pts[i].sec - pts[i - 1].sec
            if dt <= 0:
                continue
            g = grades[i]
            for bi, (lo, hi, _) in enumerate(GRADE_BUCKETS):
                if lo <= g < hi:
                    secs[bi] += dt
                    break
        total = sum(secs) or 1.0
        labels = [f"{name}\n{sec / 60:.0f}м" for name, sec in zip(
            [b[2] for b in GRADE_BUCKETS], secs)]
        colors = ["#12A150", "#7BC043", "#E8A33D", "#E06C3F", "#D9481C", "#FC3F1D"]
        ax.bar(range(len(secs)), secs, color=colors, width=0.68)
        ax.set_xticks(range(len(secs)))
        ax.set_xticklabels(labels, fontsize=8)
        ax.set_ylabel("Время, с", fontsize=9)
        ax.set_title(f"Рельеф: время по уклону (всего {total / 60:.0f} мин)",
                     color=COLORS["text"], fontsize=11)
        ax.set_ylim(0.0, max(secs) * 1.12)
    fig.subplots_adjust(left=0.10, right=0.97, top=0.90, bottom=0.22)
    fig.savefig(str(out_path), facecolor=CHART_BG)
    plt.close(fig)


def render_ride_map(
    ride: Ride,
    out_path: Path | str,
    route_points=None,
    ghost_points=None,
    size_px=CHART_MAP_PX,
    labels=None,
) -> None:
    """Light offline map of ONE ride: track + optional route & ghost overlays.

    Used in the post-ride summary and the ride detail view.
    """
    import math

    def coords(points):
        return [
            (p.lat, p.lon)
            for p in points
            if p.lat is not None and p.lon is not None
        ]

    layers = []
    ride_c = coords(ride.points)
    if ride_c:
        layers.append(("ride", ride_c))
    if route_points:
        rc = coords(route_points)
        if rc:
            layers.append(("route", rc))
    if ghost_points:
        gc = coords(ghost_points)
        if gc:
            layers.append(("ghost", gc))

    fig = plt.figure(figsize=(size_px[0] / CHART_DPI, size_px[1] / CHART_DPI), dpi=CHART_DPI)
    fig.patch.set_facecolor(COLORS["map_bg"])
    ax = fig.add_subplot(111)
    ax.set_facecolor(COLORS["map_bg"])
    ax.axis("off")

    if not layers:
        ax.text(
            0.5, 0.5, "Нет координат для карты", ha="center", va="center",
            transform=ax.transAxes, color=COLORS["muted"],
        )
    else:
        all_c = [c for _, c in layers for c in c]
        lats = [c[0] for c in all_c]
        lons = [c[1] for c in all_c]
        lat0, lat1 = min(lats), max(lats)
        lon0, lon1 = min(lons), max(lons)
        span = max(
            lat1 - lat0,
            (lon1 - lon0) * math.cos(math.radians((lat0 + lat1) / 2)),
            0.003,
        )
        lat0 -= span * 0.15
        lat1 += span * 0.15
        lon0 -= span * 0.15
        lon1 += span * 0.15
        cos_lat = math.cos(math.radians((lat0 + lat1) / 2.0))
        ax.set_xlim(lon0 * cos_lat, lon1 * cos_lat)
        ax.set_ylim(lat0, lat1)

        style = {
            "route": (COLORS["route"], 3.0, 0.95, "Маршрут"),
            "ghost": (COLORS["ghost"], 2.0, 0.9, "Призрак"),
            "ride": (COLORS["green"], 3.2, 0.95, "Поездка"),
        }
        for kind, pts in layers:
            color, lw, alpha, _ = style[kind]
            arr = np.array(pts)
            ax.plot(
                arr[:, 1] * cos_lat,
                arr[:, 0],
                color="#FFFFFF", linewidth=lw + 3.0, alpha=0.9,
                solid_capstyle="round", zorder=2,
            )
            ax.plot(
                arr[:, 1] * cos_lat,
                arr[:, 0],
                color=color, linewidth=lw, alpha=alpha,
                solid_capstyle="round", zorder=3,
            )
        if ride_c:
            sx, sy = ride_c[0][1] * cos_lat, ride_c[0][0]
            ex, ey = ride_c[-1][1] * cos_lat, ride_c[-1][0]
            ax.scatter([sx], [sy], s=80, color=COLORS["start"],
                       edgecolors="#FFFFFF", zorder=10, marker="o", linewidth=2)
            ax.scatter([ex], [ey], s=80, color=COLORS["finish"],
                       edgecolors="#FFFFFF", zorder=10, marker="o", linewidth=2)
        handles = []
        legend_labels = []
        for kind, pts in layers:
            color, lw, alpha, name = style[kind]
            handles.append(
                plt.Line2D([0], [0], color=color, lw=2, alpha=alpha)
            )
            legend_labels.append(name)
        if handles:
            ax.legend(
                handles, legend_labels, loc="lower left", fontsize=9,
                facecolor=COLORS["card"], edgecolor=COLORS["border"],
                labelcolor=COLORS["text"], framealpha=0.95,
            )

        # подписи местности, как в Google Картах
        draw_place_labels(
            ax, labels, lat0, lat1, lon0, lon1, cos_lat, COLORS["map_bg"]
        )

    fig.subplots_adjust(left=0, right=1, top=1, bottom=0)
    fig.savefig(str(out_path), facecolor=COLORS["map_bg"])
    plt.close(fig)


def render_rides_distance(metas: list[dict], out_path: Path | str) -> None:
    _render_stats_bars(
        metas,
        out_path,
        value_fn=lambda m: (m.get("distance_m") or 0.0) / 1000.0,
        ylabel="Дистанция, км",
        title="Дистанция по поездкам",
    )


def render_rides_speed(metas: list[dict], out_path: Path | str) -> None:
    _render_stats_line(
        metas,
        out_path,
        value_fn=lambda m: m.get("avg_speed_kph") or 0.0,
        ylabel="Средняя скорость, км/ч",
        title="Средняя скорость по поездкам",
    )


def _render_stats_bars(
    metas: list[dict], out_path: Path | str, value_fn, ylabel: str, title: str
) -> None:
    size_px = (760, 320)
    fig = plt.figure(figsize=(size_px[0] / CHART_DPI, size_px[1] / CHART_DPI), dpi=CHART_DPI)
    fig.patch.set_facecolor(CHART_BG)
    ax = fig.add_subplot(111)
    _style(ax)
    vals = [float(value_fn(m)) for m in metas]
    x = list(range(len(vals)))
    if not vals:
        ax.text(
            0.5, 0.5, "Пока нет поездок", ha="center", va="center",
            transform=ax.transAxes, color=COLORS["muted"],
        )
    else:
        ax.bar(x, vals, color=COLORS["blue"], width=0.62)
        ax.set_xticks(x)
        ax.set_xticklabels([str(i + 1) for i in x], fontsize=8)
        ax.set_ylim(0.0, max(vals) * 1.1)
        ax.set_ylabel(ylabel, fontsize=9)
    ax.set_title(title, color=COLORS["text"], fontsize=11)
    fig.subplots_adjust(left=0.10, right=0.97, top=0.90, bottom=0.18)
    fig.savefig(str(out_path), facecolor=CHART_BG)
    plt.close(fig)


def _render_stats_line(
    metas: list[dict], out_path: Path | str, value_fn, ylabel: str, title: str
) -> None:
    size_px = (760, 320)
    fig = plt.figure(figsize=(size_px[0] / CHART_DPI, size_px[1] / CHART_DPI), dpi=CHART_DPI)
    fig.patch.set_facecolor(CHART_BG)
    ax = fig.add_subplot(111)
    _style(ax)
    vals = [float(value_fn(m)) for m in metas]
    x = list(range(len(vals)))
    if not vals:
        ax.text(
            0.5, 0.5, "Пока нет поездок", ha="center", va="center",
            transform=ax.transAxes, color=COLORS["muted"],
        )
    else:
        ax.plot(x, vals, color=COLORS["blue"], linewidth=2.2, marker="o",
                markersize=4)
        ax.fill_between(x, vals, color=COLORS["blue"], alpha=0.12)
        ax.set_xticks(x)
        ax.set_xticklabels([str(i + 1) for i in x], fontsize=8)
        ax.set_ylim(min(0.0, min(vals) - 1.0), max(vals) * 1.15)
        ax.set_ylabel(ylabel, fontsize=9)
    ax.set_title(title, color=COLORS["text"], fontsize=11)
    fig.subplots_adjust(left=0.10, right=0.97, top=0.90, bottom=0.18)
    fig.savefig(str(out_path), facecolor=CHART_BG)
    plt.close(fig)
