import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { Button } from "./components/ui/button";
import type { Resource } from "./types";

export function TimetableIcsImport() {
  const q = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const importKey = useRef(crypto.randomUUID());

  return (
    <section className="card timetable-input" aria-label=".ics 日历文件导入">
      <h2>.ics 日历课表导入</h2>
      <p>
        支持标准 iCalendar（.ics）课表文件（≤5 MiB），自动识别单双周、跨节次与时区换算。结果仅生成校对草稿，确认后才写入课表。
      </p>
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          if (busy) return;
          const form = e.currentTarget;
          const data = new FormData(form);
          const file = data.get("ics-file") as File | null;
          if (!file || !file.name) {
            setError("请先选择 .ics 课表文件");
            return;
          }
          setBusy(true);
          setError("");
          setNotice("");
          try {
            const body = new FormData();
            body.set("file", file);
            const draft = await api<Resource>("/timetable-ics/import", {
              method: "POST",
              body,
              headers: { "Idempotency-Key": importKey.current },
            });
            const count = Array.isArray(draft.data.payload?.courses)
              ? draft.data.payload.courses.length
              : 0;
            setNotice(`已解析 ${count} 门课程，请在下方校对并确认保存。`);
            importKey.current = crypto.randomUUID();
            await q.invalidateQueries({ queryKey: ["drafts"] });
          } catch (err) {
            setError(String(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <label>
          .ics 课表文件
          <input
            type="file"
            name="ics-file"
            required
            accept=".ics,text/calendar"
            disabled={busy}
            onChange={() => {
              importKey.current = crypto.randomUUID();
              setError("");
              setNotice("");
            }}
          />
        </label>
        <Button disabled={busy}>
          {busy ? "正在解析 .ics 课表…" : "解析 .ics，生成校对草稿"}
        </Button>
      </form>
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
