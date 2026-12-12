"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  createChart,
  type CandlestickData,
  type Time
} from "lightweight-charts";

type RangeKey = "1W" | "1M" | "3M";

const previewBars: CandlestickData<Time>[] = Array.from({ length: 90 }, (_, index) => {
  const date = new Date(Date.UTC(2026, 0, 1 + index));
  const open = 100 + Math.sin(index * 0.17) * 2.7 + index * 0.035;
  const move = Math.sin(index * 0.39) * 0.72 + Math.cos(index * 0.13) * 0.31;
  const close = open + move;
  const spread = 0.42 + (index % 5) * 0.075;
  return {
    time: date.toISOString().slice(0, 10) as Time,
    open: Number(open.toFixed(2)),
    high: Number((Math.max(open, close) + spread).toFixed(2)),
    low: Number((Math.min(open, close) - spread * 0.88).toFixed(2)),
    close: Number(close.toFixed(2))
  };
});

export function DashboardChart() {
  const containerRef = useRef<HTMLDivElement>(null);
  const [range, setRange] = useState<RangeKey>("1M");
  const visibleBars = useMemo(() => {
    if (range === "1W") return previewBars.slice(-7);
    if (range === "1M") return previewBars.slice(-30);
    return previewBars;
  }, [range]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const chart = createChart(container, {
      width: Math.max(300, container.clientWidth),
      height: Math.max(200, container.clientHeight),
      layout: {
        background: { type: ColorType.Solid, color: "#ffffff" },
        textColor: "#8795a3",
        attributionLogo: true,
        fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif",
        fontSize: 10
      },
      grid: {
        vertLines: { color: "#f2f5f7" },
        horzLines: { color: "#edf1f4" }
      },
      rightPriceScale: { borderColor: "#e7edf0" },
      timeScale: {
        borderColor: "#e7edf0",
        rightOffset: 3,
        timeVisible: false
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#afc4c0", labelBackgroundColor: "#356d65" },
        horzLine: { color: "#afc4c0", labelBackgroundColor: "#356d65" }
      },
      handleScroll: true,
      handleScale: true
    });

    const series = chart.addSeries(CandlestickSeries, {
      upColor: "#238578",
      downColor: "#c96e73",
      borderVisible: false,
      wickUpColor: "#238578",
      wickDownColor: "#c96e73"
    });
    series.setData(visibleBars);
    chart.timeScale().fitContent();

    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) {
        chart.applyOptions({
          width: Math.max(300, Math.floor(entry.contentRect.width)),
          height: Math.max(200, Math.floor(entry.contentRect.height))
        });
      }
    });
    observer.observe(container);

    return () => {
      observer.disconnect();
      chart.remove();
    };
  }, [visibleBars]);

  return (
    <section className="panel chart-panel" aria-label="Synthetic price chart preview">
      <div className="chart-header">
        <div>
          <div className="chart-heading">Illustrative price series</div>
          <div className="chart-disclaimer">Synthetic UI preview · not market data</div>
        </div>
        <div className="range-switch" role="group" aria-label="Preview chart range">
          {(["1W", "1M", "3M"] as const).map((item) => (
            <button
              type="button"
              key={item}
              className={`range-button${range === item ? " selected" : ""}`}
              aria-pressed={range === item}
              onClick={() => setRange(item)}
            >
              {item}
            </button>
          ))}
        </div>
      </div>
      <div ref={containerRef} className="chart-canvas" />
      <div className="chart-footer">
        <span>Static generated series for layout testing only</span>
        <a
          className="chart-attribution"
          href="https://www.tradingview.com/"
          target="_blank"
          rel="noreferrer"
        >
          TradingView Lightweight Charts™
        </a>
      </div>
    </section>
  );
}
