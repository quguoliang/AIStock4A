import { useEffect, useRef } from 'react';
import * as echarts from 'echarts/core';
import { BarChart, CandlestickChart, LineChart } from 'echarts/charts';
import {
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TooltipComponent,
} from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';

echarts.use([
  LineChart,
  BarChart,
  CandlestickChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  MarkLineComponent,
  DataZoomComponent,
  CanvasRenderer,
]);

export type EChartsOption = echarts.EChartsCoreOption;

export type ChartBookKey = 'core' | 'early_one' | 'follow' | 'filtered' | 'tail_guard' | 'profit_guard';

export interface BroadsheetChartPalette {
  isDark: boolean;
  bg: string;
  panel: string;
  line: string;
  lineStrong: string;
  tdline: string;
  split: string;
  text: string;
  metric: string;
  muted: string;
  accent: string;
  up: string;
  down: string;
  warn: string;
  seriesColors: string[];
  maColors: string[];
  bookColors: Record<ChartBookKey, string>;
  tooltip: {
    backgroundColor: string;
    borderColor: string;
    borderWidth: number;
    textStyle: { color: string; fontSize: number };
  };
}

export function getBroadsheetChartPalette(theme: 'light' | 'dark'): BroadsheetChartPalette {
  const isDark = theme === 'dark';
  const panel = isDark ? '#161613' : '#faf8f2';
  const line = isDark ? '#25231e' : '#ddd7c9';
  const text = isDark ? '#f3efe6' : '#161512';
  const up = isDark ? '#ef6c59' : '#b42318';
  const down = isDark ? '#4ab888' : '#126b48';
  const accent = isDark ? '#8ec2d8' : '#1d4e63';
  const warn = isDark ? '#e6aa4c' : '#9a5b13';
  const muted = isDark ? '#a8a090' : '#5d574c';
  return {
    isDark,
    bg: isDark ? '#121210' : '#f6f3ec',
    panel,
    line,
    lineStrong: isDark ? '#3d3930' : '#686154',
    tdline: isDark ? '#1d1b17' : '#e9e4d9',
    split: isDark ? 'rgba(243,239,230,0.07)' : '#e9e4d9',
    text,
    metric: isDark ? '#d4cec0' : '#2f2c26',
    muted,
    accent,
    up,
    down,
    warn,
    seriesColors: isDark
      ? ['#8ec2d8', '#ef6c59', '#e6aa4c', '#4ab888', '#b692d4', '#a8a090']
      : ['#1d4e63', '#b42318', '#9a5b13', '#126b48', '#6b468c', '#5d574c'],
    maColors: isDark
      ? ['#e6aa4c', '#8ec2d8', '#b692d4', '#a8a090']
      : ['#9a5b13', '#1d4e63', '#6b468c', '#5d574c'],
    bookColors: isDark
      ? {
          core: '#7fb2c7',
          early_one: '#b692d4',
          follow: '#3da377',
          filtered: '#d89a3c',
          tail_guard: '#df5b48',
          profit_guard: '#67a7bd',
        }
      : {
          core: '#1d4e63',
          early_one: '#6b468c',
          follow: '#126b48',
          filtered: '#9a5b13',
          tail_guard: '#b42318',
          profit_guard: '#2b6e82',
        },
    tooltip: {
      backgroundColor: panel,
      borderColor: line,
      borderWidth: 1,
      textStyle: { color: text, fontSize: 12 },
    },
  };
}

export function EChart({
  option,
  className = '',
  style,
}: {
  option: EChartsOption | null;
  className?: string;
  style?: React.CSSProperties;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const instRef = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;
    const chart = echarts.init(el);
    instRef.current = chart;

    const ro = new ResizeObserver(() => {
      if (el.clientWidth > 0 && el.clientHeight > 0) {
        chart.resize();
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      chart.dispose();
      instRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!instRef.current || !option) return;
    instRef.current.setOption(option, true);
    instRef.current.resize();
  }, [option]);

  return <div ref={hostRef} className={`w-full min-w-0 ${className}`} style={style} />;
}
