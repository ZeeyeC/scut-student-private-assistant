import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Globe, RefreshCw } from "lucide-react";
import { api } from "./api";
import type { Resource } from "./types";
import { Button } from "./components/ui/button";

export const activeImportStatuses = [
  "queued",
  "waiting_login",
  "waiting_timetable",
  "extracting",
  "preview_ready",
];

export const importStatusLabels: Record<string, string> = {
  queued: "准备打开校园浏览器",
  waiting_login: "校园浏览器已打开，请本人登录华工教务并进入个人课表",
  waiting_timetable: "请在右侧校园浏览器选择学期并点击「查询」，再点击提取",
  extracting: "正在从校园浏览器提取课表",
  preview_ready: "课表已提取，请在下方校对并确认保存",
  completed: "课表已保存",
  cancelled: "本次导入已取消",
  expired: "本次导入已过期",
  failed: "本次导入失败",
};

export function SchoolImportContent({
  onRequireOpen,
}: {
  onRequireOpen: () => void;
}) {
  const q = useQueryClient();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const pending = useRef<Resource | null>(null);
  const openRef = useRef(onRequireOpen);
  openRef.current = onRequireOpen;

  const mode = useQuery({
    queryKey: ["app-mode"],
    queryFn: () => api<{ mode: string }>("/app-mode"),
  });
  const bridgeStatus = useQuery({
    queryKey: ["browser-bridge-status"],
    queryFn: () => api<{ connected: boolean }>("/local/browser-bridge/status"),
    enabled: mode.data?.mode === "local",
    refetchInterval: 3000,
  });
  const sessions = useQuery({
    queryKey: ["browser-imports"],
    queryFn: () => api<Resource[]>("/browser-imports"),
    refetchInterval: 2000,
  });

  const latest = sessions.data?.at(-1);
  const isActive =
    !!latest && activeImportStatuses.includes(latest.data.status);
  const canExtract =
    !!latest &&
    ["waiting_login", "waiting_timetable", "extracting"].includes(
      latest.data.status,
    );
  const canRestart =
    !!latest &&
    ["preview_ready", "completed", "expired", "failed", "cancelled"].includes(
      latest.data.status,
    );

  useEffect(() => {
    if (latest?.data.draft_id) {
      void q.invalidateQueries({ queryKey: ["drafts"] });
    }
  }, [q, latest?.data.draft_id, latest?.data.status]);

  useEffect(() => {
    const agent = (event: Event) => {
      pending.current = (event as CustomEvent<Resource>).detail;
      setError("");
      openRef.current();
      void q.invalidateQueries({ queryKey: ["browser-imports"] });
    };
    window.addEventListener("campus-agent-import", agent);
    return () => window.removeEventListener("campus-agent-import", agent);
  }, [q]);

  async function openCampusBrowser(restart = false) {
    if (busy || syncing) return;
    setBusy(true);
    setError("");
    try {
      let session = pending.current;
      if (session) {
        const current = await api<Resource>(`/browser-imports/${session.id}`);
        if (
          ["queued", "waiting_login", "waiting_timetable", "extracting"].includes(
            current.data.status,
          )
        ) {
          session = current;
        } else {
          session = null;
          pending.current = null;
        }
      }
      if (restart && latest && !session) {
        const current = await api<Resource>(`/browser-imports/${latest.id}`);
        if (activeImportStatuses.includes(current.data.status)) {
          await api(`/browser-imports/${current.id}/cancel`, {
            method: "POST",
            body: JSON.stringify({ revision: current.revision }),
          });
          await q.invalidateQueries({ queryKey: ["drafts"] });
        }
      }
      if (!session) {
        const reusable = !restart
          ? [...(sessions.data ?? [])]
              .reverse()
              .find(
                (s) =>
                  activeImportStatuses.includes(s.data.status) &&
                  s.data.status !== "preview_ready",
              )
          : null;
        session =
          reusable ??
          (await api<Resource>("/browser-imports", {
            method: "POST",
            body: JSON.stringify({ school_id: "scut" }),
          }));
      }
      pending.current = session;
      await api<Resource>(`/browser-imports/${session.id}/open-campus-browser`, {
        method: "POST",
        body: "{}",
      });
      pending.current = null;
      await q.invalidateQueries({ queryKey: ["browser-imports"] });
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function extractFromCampusBrowser() {
    if (!latest || busy || syncing) return;
    setSyncing(true);
    setError("");
    try {
      await api<Resource>(`/browser-imports/${latest.id}/sync`, {
        method: "POST",
        body: "{}",
      });
      await q.invalidateQueries({ queryKey: ["browser-imports"] });
      await q.invalidateQueries({ queryKey: ["drafts"] });
    } catch (err) {
      setError(String(err));
      await q.invalidateQueries({ queryKey: ["browser-imports"] });
    } finally {
      setSyncing(false);
    }
  }

  const bridgeDisconnected =
    mode.data?.mode === "local" && bridgeStatus.data?.connected === false;

  return (
    <section className="import-school-primary">
      <div className="import-school-heading">
        <Globe size={22} />
        <div>
          <h3>从学校导入</h3>
          <small>右侧内置校园浏览器 · 华工教务零扩展直连</small>
        </div>
      </div>
      <p>
        在右侧内置校园浏览器完成华工统一身份认证，进入「信息查询 → 学生课表查询」选择学期并点击查询，再点击下方按钮提取课表到草稿校对。
      </p>
      <div className="import-browser-controls">
        <Button
          disabled={busy || syncing}
          onClick={() => void openCampusBrowser(canRestart)}
        >
          {busy
            ? "正在打开校园浏览器…"
            : canRestart
              ? "重新打开校园浏览器"
              : "打开校园浏览器"}
        </Button>
        {canExtract && (
          <Button
            variant="outline"
            disabled={busy || syncing}
            onClick={() => void extractFromCampusBrowser()}
          >
            <RefreshCw size={15} />
            {syncing ? "正在提取课表…" : "提取当前页课表"}
          </Button>
        )}
      </div>
      {bridgeDisconnected && (
        <p role="status">
          当前未检测到桌面端右侧校园浏览器，可直接展开下方「.ics 日历文件」或「课表截图 / PDF」零插件导入。
        </p>
      )}
      {latest && (
        <p className="import-status" role="status">
          {importStatusLabels[latest.data.status] ?? latest.data.status}
        </p>
      )}
      {isActive && latest && (
        <Button
          variant="outline"
          disabled={busy || syncing}
          onClick={async () => {
            try {
              await api(`/browser-imports/${latest.id}/cancel`, {
                method: "POST",
                body: JSON.stringify({ revision: latest.revision }),
              });
              pending.current = null;
              await q.invalidateQueries();
            } catch (err) {
              setError(String(err));
            }
          }}
        >
          取消导入
        </Button>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
