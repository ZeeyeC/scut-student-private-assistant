import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api } from "./api";
import { Button } from "./components/ui/button";
import { nativeImport } from "./native-import";

export type LocalWorkspaceSettingsData = {
  revision: number;
  directories: string[];
};

const endpoint = "/local/workspaces";
const queryKey = ["local-workspace-settings"];

export function LocalWorkspaceSettings() {
  const client = useQueryClient();
  const query = useQuery({
    queryKey,
    queryFn: () => api<LocalWorkspaceSettingsData>(endpoint),
  });
  const [manualPath, setManualPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const hasNativePicker =
    typeof window !== "undefined" && Boolean(window.__campusNative);

  async function saveDirectories(nextDirectories: string[], doneText: string) {
    if (!query.data) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const saved = await api<LocalWorkspaceSettingsData>(endpoint, {
        method: "PUT",
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({
          revision: query.data.revision,
          directories: nextDirectories,
        }),
      });
      client.setQueryData(queryKey, saved);
      setNotice(doneText);
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function chooseNativeDirectory() {
    if (busy || !query.data) return;
    setError("");
    setNotice("");
    try {
      const picked = await nativeImport<{ path?: string; cancelled?: boolean }>(
        "choose-workspace-directory",
      );
      if (picked?.cancelled || !picked?.path) return;
      if (query.data.directories.includes(picked.path)) {
        setNotice("该作业目录已在授权列表中");
        return;
      }
      await saveDirectories(
        [...query.data.directories, picked.path],
        "已添加授权作业目录",
      );
    } catch (err) {
      setError(String(err));
    }
  }

  async function addManualDirectory(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = manualPath.trim();
    if (!trimmed || !query.data || busy) return;
    if (query.data.directories.includes(trimmed)) {
      setNotice("该作业目录已在授权列表中");
      setManualPath("");
      return;
    }
    await saveDirectories(
      [...query.data.directories, trimmed],
      "已添加授权作业目录",
    );
    setManualPath("");
  }

  async function removeDirectory(target: string) {
    if (!query.data || busy) return;
    await saveDirectories(
      query.data.directories.filter((item) => item !== target),
      "已移除授权作业目录",
    );
  }

  return (
    <section className="card" aria-label="授权作业目录">
      <h2>授权作业目录</h2>
      <p className="muted">
        仅向助手开放你显式选择的本地作业目录，绝不开放整个用户主目录或系统目录。读取作业文本、代码、PDF/DOCX
        免审批；任何新建或修改本地文件的操作都会先展示目标路径与 diff 预览，经你批准后才写盘。
      </p>
      {query.isPending && <p role="status">正在读取授权作业目录…</p>}
      {query.error && <p role="alert">{String(query.error)}</p>}
      {query.data && (
        <>
          {query.data.directories.length === 0 ? (
            <p className="muted">尚未授权任何本地作业目录。</p>
          ) : (
            <ul aria-label="已授权作业目录列表" style={{ listStyle: "none", padding: 0, display: "grid", gap: 8 }}>
              {query.data.directories.map((dir) => (
                <li
                  key={dir}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "6px 10px",
                    borderRadius: 8,
                    border: "1px solid var(--border, #e2e8f0)",
                  }}
                >
                  <code style={{ overflowWrap: "anywhere", fontSize: 12 }}>{dir}</code>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy}
                    onClick={() => void removeDirectory(dir)}
                  >
                    移除
                  </Button>
                </li>
              ))}
            </ul>
          )}

          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 10 }}>
            {hasNativePicker && (
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={() => void chooseNativeDirectory()}
              >
                选择作业目录…
              </Button>
            )}
          </div>

          <form onSubmit={(event) => void addManualDirectory(event)} style={{ marginTop: 10 }}>
            <label>
              手动添加目录绝对路径
              <input
                type="text"
                placeholder="/Users/yourname/Documents/SCUT-Homework"
                value={manualPath}
                disabled={busy}
                onChange={(event) => setManualPath(event.target.value)}
              />
            </label>
            <Button
              type="submit"
              variant="outline"
              disabled={busy || !manualPath.trim()}
            >
              添加目录
            </Button>
          </form>
        </>
      )}
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}

export default LocalWorkspaceSettings;
