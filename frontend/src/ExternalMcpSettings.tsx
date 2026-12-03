import {useQuery, useQueryClient} from "@tanstack/react-query";
import {useState, type FormEvent} from "react";
import {api} from "./api";
import {Button} from "./components/ui/button";
import type {components} from "./generated-api";

type Settings = components["schemas"]["ExternalMcpSettings"];
const endpoint = "/local/external-mcp";
const queryKey = ["external-mcp-settings"];

export function ExternalMcpSettings() {
  const query = useQuery({queryKey, queryFn: () => api<Settings>(endpoint)});
  return <details className="card">
    <summary>高级外部扩展（可选）</summary>
    {query.isPending && <p role="status">正在读取外部扩展配置…</p>}
    {query.error && <p role="alert">{String(query.error)}</p>}
    {query.data && <ExternalMcpForm key={query.data.revision} settings={query.data}/>}
  </details>;
}

function ExternalMcpForm({settings}:{settings:Settings}) {
  const client = useQueryClient();
  const [enabled, setEnabled] = useState(settings.enabled ?? false);
  const [servers, setServers] = useState(JSON.stringify(settings.servers ?? [], null, 2));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function save(event:FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const parsed: unknown = JSON.parse(servers);
      if (!Array.isArray(parsed)) throw new Error("服务器配置需要是 JSON 数组。");
      const saved = await api<Settings>(endpoint, {
        method: "PUT",
        body: JSON.stringify({revision:settings.revision, enabled, servers:parsed}),
      });
      client.setQueryData(queryKey, saved);
    } catch (error) {
      setError(error instanceof SyntaxError ? "服务器配置需要是有效的 JSON 数组。" : String(error));
    } finally {
      setBusy(false);
    }
  }

  return <form onSubmit={save}>
    <label className="check">
      <input type="checkbox" checked={enabled} disabled={busy} onChange={event=>setEnabled(event.target.checked)}/>
      启用外部 MCP 工具
    </label>
    <label>
      服务器配置（JSON）
      <textarea rows={6} value={servers} spellCheck={false} disabled={busy} onChange={event=>setServers(event.target.value)} />
    </label>
    <p className="muted">仅添加信任的服务器。使用 stdio 或 streamable_http，具体参数见使用说明。凭据请通过本机 CAMPUS_MCP_ 变量引用。</p>
    {error && <p role="alert">{error}</p>}
    <Button type="submit" variant="outline" disabled={busy}>保存外部扩展配置</Button>
  </form>;
}
