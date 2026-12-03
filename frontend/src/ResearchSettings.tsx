import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { Button } from "./components/ui/button";
import "./research-settings.css";

export type IntegrationsView = {
  semantic: { enabled: boolean; available: boolean; status: string; model: string; error?: string | null };
  search: SearchSettings;
};

type KeyName = "bocha" | "tavily" | "exa";
type ProviderName = "bocha" | "tavily" | "exa_key" | "exa_public";
type SearchSettings = { enabled: boolean; providers: {provider: ProviderName; configured: boolean}[] };
type KeyChanges = Partial<Record<KeyName, string | null>>;
type HealthReason = "ok" | "unconfigured" | "timeout" | "rate_limited" | "auth_failed" | "network_error";
type SearchHealthStatus = { provider: ProviderName; ok: boolean; latency_ms: number | null; reason: HealthReason };

const keyFields: { key: KeyName; provider: ProviderName; label: string }[] = [
  { key: "bocha", provider: "bocha", label: "博查 Key" },
  { key: "tavily", provider: "tavily", label: "Tavily Key" },
  { key: "exa", provider: "exa_key", label: "Exa Key" },
];
const providerLabels: Record<ProviderName, string> = {
  bocha: "博查", tavily: "Tavily", exa_key: "Exa Key", exa_public: "免 Key Exa",
};
const healthLabels: Record<HealthReason, string> = {
  ok: "正常", unconfigured: "未配置", timeout: "连接超时", rate_limited: "请求受限",
  auth_failed: "认证失败", network_error: "连接失败",
};

export function ResearchSettings() {
  const qc = useQueryClient(), keys = useRef(new Map<string, string>());
  const [keyChanges, setKeyChanges] = useState<KeyChanges>({});
  const [health, setHealth] = useState<SearchHealthStatus[]>([]);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");

  const integrations = useQuery({
    queryKey: ["integrations"],
    queryFn: () => api<IntegrationsView>("/integrations"),
    refetchInterval: (q) => (q.state.data?.semantic.status === "preparing" ? 1500 : false),
  });

  const getKey = (sig: string) => {
    const k = keys.current.get(sig) ?? crypto.randomUUID();
    keys.current.set(sig, k);
    return k;
  };

  async function act(sig: string, fn: (key: string) => Promise<void>, doneMsg = "") {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await fn(getKey(sig));
      keys.current.delete(sig);
      if (doneMsg) setNotice(doneMsg);
      await qc.invalidateQueries({ queryKey: ["integrations"] });
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  const sem = integrations.data?.semantic, search = integrations.data?.search;
  const isPreparing = sem?.status === "preparing";

  function editKey(name: KeyName, value: string | null) {
    keys.current.delete("search-keys");
    setKeyChanges((current) => {
      const next = { ...current };
      if (value === "") delete next[name];
      else next[name] = value;
      return next;
    });
  }

  async function saveSearch(enabled: boolean, key: string, credentials?: KeyChanges) {
    await api<SearchSettings>("/integrations/search", {
      method: "PUT",
      headers: { "Idempotency-Key": key },
      body: JSON.stringify({ enabled, keys: credentials }),
    });
    setHealth([]);
    if (credentials) setKeyChanges({});
  }


  return (
    <section className="card research-settings" aria-label="检索与语义扩展" style={{ maxWidth: "100%" }}>
      <h2>检索与语义模型</h2>
      <p className="muted">语义检索为可选扩展：未准备、不可用或关闭时，记忆和资料检索会自动回退为本地关键词匹配，不会自动后台下载模型。</p>
      {(integrations.error || error || sem?.error) && <p role="alert">{error || sem?.error || String(integrations.error)}</p>}
      {notice && <p role="status">{notice}</p>}
      {integrations.isPending && <p className="muted">正在读取检索配置…</p>}
      {sem && (
        <div className="grid2" style={{ maxWidth: "100%", alignItems: "start" }}>
          <div>
            <h3>本地语义向量模型</h3>
            <p className="muted">模型：{sem.model || "未指定"} · 状态：{sem.status} · {sem.available ? "已就绪" : "未就绪（当前回退为关键词检索）"}</p>
            <p className="muted">首次准备需下载并加载本地向量模型，可能耗时并占用网络与磁盘空间；仅在手动确认后开始准备。</p>
            {isPreparing && <p role="status">正在下载并准备语义模型，请稍候…</p>}
            <div className="research-settings-actions">
              <label className="research-semantic-toggle">
                <input
                  type="checkbox"
                  checked={sem.enabled}
                  disabled={busy || isPreparing}
                  onChange={(e) => {
                    const next = e.target.checked;
                    void act(`sem-toggle:${next}`, (key) =>
                      api("/integrations/semantic", { method: "PUT", headers: { "Idempotency-Key": key }, body: JSON.stringify({ enabled: next }) }),
                    );
                  }}
                />
                <span>启用语义检索</span>
              </label>
              <Button
                type="button"
                variant="outline"
                disabled={busy || isPreparing}
                onClick={() => {
                  if (!window.confirm(`确认下载并准备语义模型（${sem.model}）？下载过程可能需要较长时间，失败或未完成时仍回退为关键词检索。`)) return;
                  void act("sem-prepare", (key) =>
                    api("/integrations/semantic/prepare", { method: "POST", headers: { "Idempotency-Key": key }, body: JSON.stringify({}) }),
                  );
                }}
              >{isPreparing ? "准备中…" : "准备语义模型"}</Button>
            </div>
          </div>
          {search && (
            <div className="web-search-settings">
              <h3>联网搜索</h3>
              <p className="muted">默认可使用免 Key 的 Exa。关闭联网搜索后，仍可读取和保存你指定的公开网页。</p>
              <label className="research-semantic-toggle">
                <input
                  type="checkbox"
                  checked={search.enabled}
                  disabled={busy}
                  onChange={(event) => {
                    const enabled = event.target.checked;
                    void act(`search-enabled:${enabled}`, (key) => saveSearch(enabled, key));
                  }}
                />
                <span>启用联网搜索</span>
              </label>
              <details>
                <summary>Search API Key（可选）</summary>
                <form
                  onSubmit={(event) => {
                    event.preventDefault();
                    void act("search-keys", (key) => saveSearch(search.enabled, key, keyChanges), "搜索密钥已更新");
                  }}
                >
                  {keyFields.map(({ key, provider, label }) => {
                    const configured = search.providers.some((entry) => entry.provider === provider && entry.configured);
                    return (
                      <div className="web-search-key" key={key}>
                        <label>
                          {label}
                          <input
                            type="password"
                            autoComplete="off"
                            maxLength={4096}
                            value={keyChanges[key] ?? ""}
                            onChange={(event) => editKey(key, event.target.value)}
                            disabled={busy}
                            placeholder={configured ? "已配置" : "未配置"}
                          />
                        </label>
                        {configured && keyChanges[key] !== null && (
                          <Button type="button" variant="outline" disabled={busy} onClick={() => editKey(key, null)}>
                            移除 {label}
                          </Button>
                        )}
                        {keyChanges[key] === null && <span className="muted">保存后移除</span>}
                      </div>
                    );
                  })}
                  <Button variant="outline" disabled={busy || Object.keys(keyChanges).length === 0}>保存搜索密钥</Button>
                </form>
              </details>
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={() => {
                  setHealth([]);
                  void act("search-test", async () => {
                    setHealth(await api<SearchHealthStatus[]>("/integrations/search/test", { method: "POST", body: "{}" }));
                  });
                }}
              >测试搜索连通性</Button>
              {health.length > 0 && (
                <ul aria-live="polite" aria-label="搜索连通性">
                  {health.map(({ provider, reason, latency_ms }) => (
                    <li key={provider}>
                      {providerLabels[provider]}：{healthLabels[reason]}
                      {latency_ms !== null && `（${Math.round(latency_ms)} ms）`}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
export default ResearchSettings;
