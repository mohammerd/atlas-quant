"use client";

import { useEffect, useRef, useState } from "react";
import { useTheme } from "next-themes";
import type { CSSProperties } from "react";
import type { IChartApi, UTCTimestamp } from "lightweight-charts";

export type EquityCurvePoint = {
  timestamp: string;
  equity: number;
  drawdown: number;
};

type EquityAnalyticsChartsProps = {
  strategy: EquityCurvePoint[];
  buyAndHold: EquityCurvePoint[];
  currency: string;
  sourcePoints: number;
  displayPoints: number;
};

function chartData(
  points: EquityCurvePoint[],
  field: "equity" | "drawdown"
): { time: UTCTimestamp; value: number }[] {
  return points.flatMap((point) => {
    const seconds = Math.floor(Date.parse(point.timestamp) / 1000);
    const value = point[field];
    return Number.isFinite(seconds) && Number.isFinite(value)
      ? [{ time: seconds as UTCTimestamp, value }]
      : [];
  });
}

export function EquityAnalyticsCharts({
  strategy,
  buyAndHold,
  currency,
  sourcePoints,
  displayPoints
}: EquityAnalyticsChartsProps) {
  const equityContainer = useRef<HTMLDivElement>(null);
  const drawdownContainer = useRef<HTMLDivElement>(null);
  const [chartError, setChartError] = useState(false);
  const { resolvedTheme } = useTheme();
  const isDark = resolvedTheme === "dark";

  useEffect(() => {
    const equityElement = equityContainer.current;
    const drawdownElement = drawdownContainer.current;
    if (!equityElement || !drawdownElement) return;

    let disposed = false;
    let equityChart: IChartApi | null = null;
    let drawdownChart: IChartApi | null = null;
    let equityResizeObserver: ResizeObserver | null = null;
    let drawdownResizeObserver: ResizeObserver | null = null;
    setChartError(false);

    void import("lightweight-charts").then((library) => {
      if (disposed) return;

      const palette = isDark
        ? {
            text: "#bdc7cd",
            background: "#111a20",
            grid: "#26343d",
            border: "#34444e"
          }
        : {
            text: "#637581",
            background: "#ffffff",
            grid: "#edf1f3",
            border: "#dfe6e9"
          };
      const baseOptions = {
        layout: {
          textColor: palette.text,
          background: { type: library.ColorType.Solid, color: palette.background }
        },
        grid: {
          vertLines: { color: palette.grid },
          horzLines: { color: palette.grid }
        },
        rightPriceScale: { borderColor: palette.border },
        timeScale: {
          borderColor: palette.border,
          timeVisible: true,
          secondsVisible: false
        },
        crosshair: {
          vertLine: { labelBackgroundColor: "#344c5a" },
          horzLine: { labelBackgroundColor: "#344c5a" }
        }
      };

      const formatCurrency = (value: number) =>
        value.toLocaleString(undefined, { maximumFractionDigits: 2 }) +
        (currency ? " " + currency : "");

      equityChart = library.createChart(equityElement, {
        ...baseOptions,
        width: Math.max(300, equityElement.clientWidth),
        height: 270,
        localization: { priceFormatter: formatCurrency }
      });
      const strategyEquity = equityChart.addSeries(library.LineSeries, {
        color: "#176b63",
        lineWidth: 2,
        title: "Strategy"
      });
      const benchmarkEquity = equityChart.addSeries(library.LineSeries, {
        color: isDark ? "#a9bac4" : "#8b9aa4",
        lineWidth: 2,
        title: "Buy and hold"
      });
      strategyEquity.setData(chartData(strategy, "equity"));
      benchmarkEquity.setData(chartData(buyAndHold, "equity"));
      equityChart.timeScale().fitContent();

      drawdownChart = library.createChart(drawdownElement, {
        ...baseOptions,
        width: Math.max(300, drawdownElement.clientWidth),
        height: 175,
        localization: {
          priceFormatter: (value: number) => (value * 100).toFixed(2) + "%"
        }
      });
      const strategyDrawdown = drawdownChart.addSeries(library.LineSeries, {
        color: "#b36d45",
        lineWidth: 2,
        title: "Strategy drawdown"
      });
      const benchmarkDrawdown = drawdownChart.addSeries(library.LineSeries, {
        color: isDark ? "#a9bac4" : "#8b9aa4",
        lineWidth: 2,
        title: "Buy-and-hold drawdown"
      });
      strategyDrawdown.setData(chartData(strategy, "drawdown"));
      benchmarkDrawdown.setData(chartData(buyAndHold, "drawdown"));
      drawdownChart.timeScale().fitContent();

      equityResizeObserver = new ResizeObserver((entries) => {
        const width = entries[0]?.contentRect.width;
        if (width && equityChart) equityChart.applyOptions({ width: Math.floor(width) });
      });
      drawdownResizeObserver = new ResizeObserver((entries) => {
        const width = entries[0]?.contentRect.width;
        if (width && drawdownChart) drawdownChart.applyOptions({ width: Math.floor(width) });
      });
      equityResizeObserver.observe(equityElement);
      drawdownResizeObserver.observe(drawdownElement);
    }).catch(() => {
      if (!disposed) setChartError(true);
    });

    return () => {
      disposed = true;
      equityResizeObserver?.disconnect();
      drawdownResizeObserver?.disconnect();
      equityChart?.remove();
      drawdownChart?.remove();
    };
  }, [strategy, buyAndHold, currency, isDark]);

  return (
    <section className="experiment-analytics">
      <div className="experiment-analytics-heading">
        <div>
          <h4>Equity curve</h4>
          <p>Historical simulated account value, including the saved execution-cost assumptions.</p>
        </div>
        <span className="experiment-chart-count">
          {displayPoints.toLocaleString()} of {sourcePoints.toLocaleString()} points
        </span>
      </div>
      <div className="experiment-chart-legend">
        <span><i className="experiment-chart-swatch" style={{ "--swatch-color": "#176b63" } as CSSProperties} />Strategy</span>
        <span><i className="experiment-chart-swatch" style={{ "--swatch-color": isDark ? "#a9bac4" : "#8b9aa4" } as CSSProperties} />Buy and hold</span>
      </div>
      <div ref={equityContainer} className="experiment-equity-chart" aria-label="Strategy and buy-and-hold equity curves" />
      <div className="experiment-analytics-heading experiment-drawdown-heading">
        <div>
          <h4>Drawdown profile</h4>
          <p>Peak-to-trough decline calculated against each full-history high-water mark.</p>
        </div>
      </div>
      <div className="experiment-chart-legend">
        <span><i className="experiment-chart-swatch" style={{ "--swatch-color": "#b36d45" } as CSSProperties} />Strategy drawdown</span>
        <span><i className="experiment-chart-swatch" style={{ "--swatch-color": isDark ? "#a9bac4" : "#8b9aa4" } as CSSProperties} />Buy-and-hold drawdown</span>
      </div>
      <div ref={drawdownContainer} className="experiment-drawdown-chart" aria-label="Strategy and buy-and-hold drawdown series" />
      {chartError ? (
        <div className="experiment-chart-error" role="status">
          The chart library could not be loaded. The saved run metrics and artefact remain available.
        </div>
      ) : null}
      <p className="experiment-chart-note">
        Display data is an evenly spaced sample; all reported performance metrics use the full observation history.
      </p>
      <div className="experiment-chart-attribution">
        Charts by <a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer">TradingView</a>
      </div>
    </section>
  );
}
