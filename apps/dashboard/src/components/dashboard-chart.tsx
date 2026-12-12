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

// Synthetic bars are retained only as a local component-development fixture.
// This component is not mounted by the primary dashboard overview.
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
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "#ffffff" },
        textColor: "#526876",
        attributionLogo: true,
        fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif",
        fontSize: 12
      },
      grid: {
        vertLines: { color: "#edf1f3" },
        horzLines: { color: "#e8edf0" }
      },
      rightPriceScale: { borderColor: "#dfe6ea" },
      timeScale: {
        borderColor: "#dfe6ea",
        rightOffset: 3,
        timeVisible: false
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#9db8b2", labelBackgroundColor: "#356d65" },
        horzLine: { color: "#9db8b2", labelBackgroundColor: "#356d65" }
      },
      handleScroll: true,
      handleScale: true
    });

    const series = chart.addSeries(CandlestickSeries, {
      upColor: "#238578",
      downColor: "#bd6268",
      borderVisible: false,
      wickUpColor: "#238578",
      wickDownColor: "#bd6268"
    });
    series.setData(visibleBars);
    chart.timeScale().fitContent();

    return () => {
      chart.remove();
    };
  }, [visibleBars]);

  return (
    <section className="panel chart-panel" aria-label="Synthetic chart component development fixture">
      <div className="chart-header">
        <div>
          <div className="chart-heading">Illustrative price series</div>
          <div className="chart-disclaimer">Synthetic development fixture · not market data</div>
        </div>
        <div className="range-switch" role="group" aria-label="Preview chart range">
          {(["1W", "1M", "3M"] as const).map((item) => (
            <button
              type="button"
              key={item}
              className={"range-button" + (range === item ? " selected" : "")}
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
        <span>Generated values for component development only</span>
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
