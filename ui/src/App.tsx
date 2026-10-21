import {Badge} from "@astryxdesign/core/Badge";
import {Button} from "@astryxdesign/core/Button";
import {Switch} from "@astryxdesign/core/Switch";
import {TextInput} from "@astryxdesign/core/TextInput";
import {Download, FileJson, FlaskConical, Layers3, Menu, ScanSearch, Search, Upload, X} from "lucide-react";
import {useCallback, useEffect, useMemo, useRef, useState} from "react";
import {ChanlunChart} from "./components/ChanlunChart";
import {EvidencePanel} from "./components/EvidencePanel";
import {parseOhlcvCsv} from "./lib/csv";
import {boundedReplayCount} from "./lib/replay";
import type {Analysis, AnalysisBundle, LayerVisibility, P21Result, ScreenResult, Timeframe} from "./types";

const TIMEFRAMES: Array<{key: Timeframe; label: string}> = [
  {key: "1d", label: "日线"},
  {key: "60m", label: "60 分"},
  {key: "30m", label: "30 分"},
  {key: "5m", label: "5 分"},
];

const STRUCTURE_LABEL: Record<string, string> = {
  center_oscillation: "中枢震荡",
  trend_up: "中枢上方 / 上行",
  trend_down: "中枢下方 / 下行",
  insufficient_history: "历史不足",
  unknown: "结构未明",
};

type DataSource = "auto" | "baostock" | "tencent" | "eastmoney";

const DATA_SOURCES: Array<{key: DataSource; label: string}> = [
  {key: "auto", label: "自动（Baostock）"},
  {key: "baostock", label: "Baostock 免费"},
  {key: "tencent", label: "腾讯"},
  {key: "eastmoney", label: "东财 MCP"},
];

const HISTORY_YEARS = [3, 6, 10, 15, 21];

interface SampleResponse {
  symbol: string;
  bars: Array<{date: string; open: number; high: number; low: number; close: number; volume: number | null}>;
}

const initialLayers: LayerVisibility = {
  fractals: false,
  strokes: true,
  segments: false,
  centers: true,
  divergence: true,
  signals: true,
  p21: true,
  volume: true,
  macd: true,
};

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  const contentType = response.headers.get("content-type") ?? "";
  if (!response.ok) {
    const body = contentType.includes("json") ? await response.json() : await response.text();
    const detail = typeof body === "object" && body && "detail" in body ? body.detail : body;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return (contentType.includes("json") ? response.json() : response.text()) as Promise<T>;
}

function saveBlob(blob: Blob, filename: string) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  link.click();
  URL.revokeObjectURL(link.href);
}

export default function App() {
  const [bundle, setBundle] = useState<AnalysisBundle | null>(null);
  const fullFrames = useRef<AnalysisBundle["frames"]>({});
  const [timeframe, setTimeframe] = useState<Timeframe>("1d");
  const [symbol, setSymbol] = useState("DEMO");
  const [dataSource, setDataSource] = useState<DataSource>("auto");
  const [historyYears, setHistoryYears] = useState(21);
  const [screenOpen, setScreenOpen] = useState(false);
  const [watchlistText, setWatchlistText] = useState("");
  const [screenResult, setScreenResult] = useState<ScreenResult | null>(null);
  const [scanning, setScanning] = useState(false);
  const [layers, setLayers] = useState(initialLayers);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [useU1, setUseU1] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [asOfCount, setAsOfCount] = useState(0);
  const [p21, setP21] = useState<P21Result | null>(null);
  const [p21Loading, setP21Loading] = useState(false);
  const [p21Error, setP21Error] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const active = bundle?.frames[timeframe];
  const availableFrames = useMemo(
    () => TIMEFRAMES.filter((item) => Boolean(bundle?.frames[item.key])),
    [bundle],
  );

  const acceptBundle = useCallback((next: AnalysisBundle) => {
    setBundle(next);
    fullFrames.current = next.frames;
    const first = TIMEFRAMES.find((item) => next.frames[item.key])?.key ?? "1d";
    setTimeframe(first);
    setSymbol(next.symbol);
    setAsOfCount(next.frames[first]?.bars.length ?? 0);
    setSelectedId(null);
  }, []);

  useEffect(() => {
    api<AnalysisBundle>("/api/demo")
      .then(acceptBundle)
      .catch((reason) => setError(reason.message))
      .finally(() => setLoading(false));
  }, [acceptBundle]);

  useEffect(() => {
    if (!layers.p21 || !active) return;
    let cancelled = false;
    setP21Loading(true);
    setP21Error(null);
    api<P21Result>("/api/p21/labels", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        symbol: active.meta.symbol,
        timeframe,
        source: `${active.meta.source}:p21`,
        bars: active.bars.map((bar) => ({
          date: bar.date,
          open: bar.open,
          high: bar.high,
          low: bar.low,
          close: bar.close,
          volume: bar.volume,
        })),
        numeric: true,
        trigger_mode: "next_bar",
      }),
    })
      .then((result) => {
        if (!cancelled) setP21(result);
      })
      .catch((reason) => {
        if (cancelled) return;
        setP21(null);
        setP21Error(reason instanceof Error ? reason.message : "P2.1 标签计算失败");
      })
      .finally(() => {
        if (!cancelled) setP21Loading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [active, timeframe, layers.p21]);

  const fetchQuote = async (clean: string, source: DataSource, years: number) => {
    if (!clean) return;
    setLoading(true);
    setError(null);
    try {
      acceptBundle(
        await api<AnalysisBundle>(
          `/api/quote?symbol=${encodeURIComponent(clean)}&source=${source}&years=${years}`,
        ),
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "公开行情加载失败");
    } finally {
      setLoading(false);
    }
  };

  const loadQuote = (source: DataSource = dataSource, years: number = historyYears) =>
    fetchQuote(symbol.trim(), source, years);

  const changeDataSource = (next: DataSource) => {
    setDataSource(next);
    const clean = symbol.trim();
    if (clean && clean !== "DEMO") void loadQuote(next, historyYears);
  };

  const changeHistoryYears = (next: number) => {
    setHistoryYears(next);
    const clean = symbol.trim();
    if (clean && clean !== "DEMO") void loadQuote(dataSource, next);
  };

  const openScreener = () => {
    setScreenOpen(true);
    api<{symbols: string[]}>("/api/watchlist")
      .then((data) => setWatchlistText(data.symbols.join(" ")))
      .catch(() => undefined);
  };

  const runScreen = async () => {
    const codes = watchlistText.split(/[\s,，;；]+/).map((item) => item.trim()).filter(Boolean);
    if (!codes.length) {
      setError("自选池为空，请先填写证券代码");
      return;
    }
    setScanning(true);
    setError(null);
    try {
      await api("/api/watchlist", {
        method: "PUT",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({symbols: codes}),
      });
      setScreenResult(
        await api<ScreenResult>("/api/screen", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({codes, scope: "watchlist"}),
        }),
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "选股扫描失败");
    } finally {
      setScanning(false);
    }
  };

  const openStock = (raw: string) => {
    const clean = raw.replace(/^(sh|sz)\./i, "");
    setSymbol(clean);
    setScreenOpen(false);
    void fetchQuote(clean, "auto", historyYears);
  };

  const loadP21Sample = async () => {
    setLoading(true);
    setError(null);
    try {
      const sample = await api<SampleResponse>("/api/p21/sample");
      const analysis = await api<Analysis>("/api/analyze", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({symbol: sample.symbol, timeframe: "1d", source: "bundled_hl_sample", bars: sample.bars}),
      });
      acceptBundle({symbol: analysis.meta.symbol, source: "bundled_hl_sample", is_synthetic: false, frames: {"1d": analysis}});
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "P2.1 样本加载失败");
    } finally {
      setLoading(false);
    }
  };

  const importCsv = async (file: File) => {
    setLoading(true);
    setError(null);
    try {
      const bars = parseOhlcvCsv(await file.text());
      const analysis = await api<Analysis>("/api/analyze", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({symbol: symbol || file.name.replace(/\.csv$/i, ""), timeframe, source: "user_csv", bars}),
      });
      acceptBundle({symbol: analysis.meta.symbol, source: "user_csv", is_synthetic: false, frames: {[timeframe]: analysis}});
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "CSV 导入失败");
    } finally {
      setLoading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  };

  const changeTimeframe = (next: Timeframe) => {
    setTimeframe(next);
    setAsOfCount(fullFrames.current[next]?.bars.length ?? 0);
    setSelectedId(null);
  };

  const commitAsOf = async (requestedCount = asOfCount) => {
    const full = fullFrames.current[timeframe];
    if (!full) return;
    const targetCount = boundedReplayCount(requestedCount, full.bars.length);
    setAsOfCount(targetCount);
    if (targetCount >= full.bars.length) {
      if (full && bundle) setBundle({...bundle, frames: {...bundle.frames, [timeframe]: full}});
      return;
    }
    try {
      const sliced = await api<Analysis>("/api/analyze", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          symbol: full.meta.symbol,
          timeframe,
          source: `${full.meta.source}:as_of_replay`,
          bars: full.bars.slice(0, targetCount),
        }),
      });
      if (bundle) setBundle({...bundle, frames: {...bundle.frames, [timeframe]: sliced}});
      setSelectedId(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "时点回放失败");
    }
  };

  const exportJson = () => {
    if (!active) return;
    saveBlob(new Blob([JSON.stringify(active, null, 2)], {type: "application/json"}), `${active.meta.symbol}-${timeframe}-chanlun.json`);
  };

  const exportHtml = async () => {
    if (!active) return;
    try {
      const result = await api<string>("/api/export/html", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({analysis: active}),
      });
      saveBlob(new Blob([result], {type: "text/html;charset=utf-8"}), `${active.meta.symbol}-${timeframe}-chanlun.html`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "HTML 导出失败");
    }
  };

  const selectEvidence = useCallback((id: string) => {
    setSelectedId(id);
    if (window.matchMedia("(max-width: 900px)").matches) setDrawerOpen(true);
  }, []);

  if (!active) {
    return (
      <main className="loading-screen">
        <FlaskConical size={34} />
        <h1>缠论可视研究工作台</h1>
        <p>{loading ? "正在生成本地示例…" : error ?? "没有可用数据"}</p>
      </main>
    );
  }

  const currentCenter = active.layers.centers.find((item) => item.id === active.state.current_center_id);
  const divergence = active.layers.divergences.at(-1);
  const fullCount = fullFrames.current[timeframe]?.bars.length ?? active.bars.length;

  return (
    <main className="app-shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark"><Layers3 size={19} /></div>
          <div><strong>缠论可视研究</strong><span>CHANLUN WORKBENCH</span></div>
        </div>
        <div className="symbol-search">
          <TextInput label="证券代码" isLabelHidden value={symbol} onChange={setSymbol} onEnter={() => void loadQuote()} placeholder="600671 / AAPL / 0700.HK" size="lg" width="100%" />
          <Button label="加载公开行情" variant="primary" size="lg" icon={<Search size={16} />} onClick={() => void loadQuote()} isLoading={loading} />
        </div>
        <div className="top-actions">
          <Button label="选股" variant="secondary" icon={<ScanSearch size={16} />} onClick={openScreener} />
          <Button label="P2.1 样本" variant="secondary" icon={<FlaskConical size={16} />} onClick={loadP21Sample} />
          <input ref={fileInput} type="file" accept=".csv,text/csv" hidden onChange={(event) => event.target.files?.[0] && importCsv(event.target.files[0])} />
          <Button label="导入 CSV" variant="secondary" icon={<Upload size={16} />} onClick={() => fileInput.current?.click()} />
          <Button label="导出 JSON" variant="ghost" icon={<FileJson size={16} />} onClick={exportJson} />
          <Button label="导出 HTML" variant="ghost" icon={<Download size={16} />} onClick={exportHtml} />
          <button className="mobile-evidence" aria-label="打开证据抽屉" onClick={() => setDrawerOpen(true)}><Menu size={20} /></button>
        </div>
      </header>

      {error && <div className="error-banner" role="alert"><span>{error}</span><button onClick={() => setError(null)}>关闭</button></div>}

      <section className="status-strip" aria-label="当前研究状态">
        <div><span>结构状态</span><strong>{STRUCTURE_LABEL[active.state.structure] ?? active.state.structure}</strong></div>
        <div><span>当前中枢</span><strong>{currentCenter ? `${currentCenter.zd.toFixed(2)} — ${currentCenter.zg.toFixed(2)}` : "未完成"}</strong></div>
        <div><span>背驰</span><strong>{divergence?.decision === "candidate" ? "候选 · 待复核" : divergence ? "未见基线背驰" : "证据不足"}</strong></div>
        <div><span>P2.1 标签</span><strong>{!layers.p21 ? "图层关闭" : p21Loading ? "计算中…" : p21 ? `${p21.summary.hit_count} 成立 / ${p21.summary.total} 标签` : "无结果"}</strong></div>
        <div><span>数据</span><strong>{active.quality.row_count} bars · {active.quality.status.toUpperCase()}</strong></div>
        <div className="governance-state"><span>治理</span><Badge variant="warning" label="DRAFT_REVIEW · NO_ACTION" /></div>
      </section>

      <section className="workspace">
        <div className="chart-column">
          <div className="chart-toolbar">
            <div className="timeframe-tabs" role="tablist" aria-label="周期">
              {TIMEFRAMES.map((item) => (
                <button key={item.key} role="tab" disabled={!bundle.frames[item.key]} aria-selected={timeframe === item.key} onClick={() => changeTimeframe(item.key)}>
                  {item.label}
                </button>
              ))}
            </div>
            <div className="provider-controls">
              <select aria-label="数据源" value={dataSource} onChange={(event) => changeDataSource(event.target.value as DataSource)}>
                {DATA_SOURCES.map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
              </select>
              <select aria-label="历史长度" value={historyYears} onChange={(event) => changeHistoryYears(Number(event.target.value))} disabled={dataSource === "tencent" || dataSource === "eastmoney"}>
                {HISTORY_YEARS.map((year) => <option key={year} value={year}>{year} 年日线</option>)}
              </select>
            </div>
            <div className="source-meta">
              <span>{bundle.is_synthetic ? "内置合成示例" : active.meta.source}</span>
              <i className={`quality-dot ${active.quality.status}`} />
              <span>as of {active.meta.as_of.slice(0, 16)}</span>
            </div>
          </div>

          <div className="layer-row" aria-label="图层控制">
            {(
              [
                ["fractals", "分型"], ["strokes", "笔"], ["segments", "线段 β"], ["centers", "中枢"],
                ["divergence", "背驰"], ["signals", "买卖点候选"], ["p21", "P2.1 标签"], ["volume", "成交量"], ["macd", "MACD"],
              ] as Array<[keyof LayerVisibility, string]>
            ).map(([key, label]) => (
              <button key={key} className={layers[key] ? "is-active" : ""} onClick={() => setLayers({...layers, [key]: !layers[key]})} aria-pressed={layers[key]}>{label}</button>
            ))}
            <div className="u1-switch"><Switch label="U1 力度对照" value={useU1} onChange={setUseU1} size="sm" /></div>
          </div>

          <div className="chart-frame">
            <div className="chart-caption">
              <div><strong>{active.meta.symbol}</strong><span>{TIMEFRAMES.find((item) => item.key === timeframe)?.label} · {active.meta.definition_mode}</span></div>
              <div className="legend"><span className="up">上涨</span><span className="down">下跌</span><span className="stroke">笔</span><span className="center">中枢</span></div>
            </div>
            <ChanlunChart analysis={active} layers={layers} selectedId={selectedId} p21={p21} onSelect={selectEvidence} />
          </div>

          <div className="replay-bar">
            <div><strong>时点回放</strong><span>拖到历史时点后松开，结构将重新计算，不读取未来确认。</span></div>
            <div className="replay-control">
              <input
                aria-label="时点回放"
                type="range"
                min={Math.min(20, fullCount)}
                max={fullCount}
                value={asOfCount || fullCount}
                onChange={(event) => setAsOfCount(Number(event.target.value))}
                onPointerUp={() => void commitAsOf()}
                onKeyUp={() => void commitAsOf()}
              />
              <div className="replay-actions">
                <button type="button" onClick={() => void commitAsOf(asOfCount - 20)} disabled={asOfCount <= Math.min(20, fullCount)}>回退 20 根</button>
                <button type="button" onClick={() => void commitAsOf(fullCount)} disabled={asOfCount >= fullCount}>恢复全部</button>
              </div>
            </div>
            <output>{asOfCount || fullCount} / {fullCount}</output>
          </div>

          {active.quality.warnings.length > 0 && (
            <div className="quality-warnings"><strong>数据提示</strong>{active.quality.warnings.map((warning) => <span key={warning}>{warning}</span>)}</div>
          )}
        </div>

        <EvidencePanel analysis={active} selectedId={selectedId} p21={p21} p21Loading={p21Loading} p21Error={p21Error} useU1={useU1} isOpen={drawerOpen} onSelect={selectEvidence} onClose={() => setDrawerOpen(false)} />
      </section>
      {drawerOpen && <button className="drawer-scrim" aria-label="关闭证据抽屉" onClick={() => setDrawerOpen(false)} />}
      {screenOpen && (
        <>
          <button className="drawer-scrim" aria-label="关闭选股面板" onClick={() => setScreenOpen(false)} />
          <aside className="screen-panel" aria-label="自选池选股">
            <header>
              <div><strong>自选池选股</strong><span>v7.92 · 不复权日线 · 窗口 30/60</span></div>
              <button className="panel-close" aria-label="关闭选股面板" onClick={() => setScreenOpen(false)}><X size={18} /></button>
            </header>
            <textarea
              value={watchlistText}
              onChange={(event) => setWatchlistText(event.target.value)}
              placeholder="空格或换行分隔：300059 600671 sh.600519"
              spellCheck={false}
            />
            <div className="screen-actions">
              <Button label="扫描自选池" variant="primary" onClick={() => void runScreen()} isLoading={scanning} icon={<ScanSearch size={16} />} />
              {screenResult && (
                <span className="screen-meta">
                  {screenResult.asof} · {screenResult.total} 只 · {screenResult.elapsed ?? 0}s · 选中 {screenResult.hits.length} / 剔除 {screenResult.rejected.length}
                </span>
              )}
            </div>
            <div className="screen-table">
              <table>
                <thead>
                  <tr><th>代码</th><th>窗口</th><th>方向</th><th>起点</th><th>终1</th><th>dev</th><th>端点距</th></tr>
                </thead>
                <tbody>
                  {screenResult?.hits.map((hit) => (
                    <tr key={`${hit.code}-${hit.win}-${hit.tag}`} onClick={() => openStock(hit.code)} title="点击在工作台打开">
                      <td>{hit.code}</td>
                      <td>{hit.win}</td>
                      <td>{hit.up ? "涨" : "跌"}</td>
                      <td>{hit.date}</td>
                      <td>{hit.nm} · {hit.pos}</td>
                      <td>{hit.dev}</td>
                      <td>{hit.seg_dist ?? "-"}</td>
                    </tr>
                  ))}
                  {screenResult && !screenResult.hits.length && (
                    <tr><td colSpan={7} className="screen-empty">本池无命中</td></tr>
                  )}
                </tbody>
              </table>
              {screenResult && screenResult.rejected.length > 0 && (
                <details>
                  <summary>数字边已中、严格边剔除 {screenResult.rejected.length} 条</summary>
                  <ul>
                    {screenResult.rejected.map((item) => (
                      <li key={`${item.code}-${item.win}-${item.tag}`}>
                        {item.code} · {item.win} · {item.tag} · dev {item.dev} · 端点距 {item.seg_dist}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
              {screenResult && screenResult.errors.length > 0 && (
                <p className="screen-errors">{screenResult.errors.map((item) => `${item.code}: ${item.error}`).join("；")}</p>
              )}
            </div>
            <p className="screen-note">点表格行直接在工作台打开该票。选股与看图同为不复权口径。</p>
          </aside>
        </>
      )}
      <footer><span>{active.meta.schema_version} · engine {active.meta.engine_version}</span><span>本地运行 · 无遥测 · 不连接券商</span></footer>
    </main>
  );
}
