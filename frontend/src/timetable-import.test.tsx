import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import { TimetableImportPanel } from "./TimetableImportPanel";
import { TimetableIcsImport } from "./TimetableIcsImport";
import type { Resource } from "./types";

vi.mock("./layout/DetailPanel", () => ({
  DetailPanel: ({ children }: { children: import("react").ReactNode }) =>
    createElement("section", null, children),
}));

function makeClient(sessions: Resource[] = []) {
  const q = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  q.setQueryData(["app-mode"], { mode: "local" });
  q.setQueryData(["browser-bridge-status"], { connected: true });
  q.setQueryData(["browser-imports"], sessions);
  q.setQueryData(["drafts"], []);
  q.setQueryData(["timetable-jobs"], []);
  return q;
}

it("renders right-pane campus browser sync, .ics file import, and screenshot import with no Chrome/Edge extension copy", () => {
  const q = makeClient();
  const html = renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: q },
      createElement(TimetableImportPanel, { open: true, onClose: () => {} }),
    ),
  );
  expect(html).toContain("从学校导入");
  expect(html).toContain("打开校园浏览器");
  expect(html).toContain(".ics 日历文件");
  expect(html).toContain("课表截图 / PDF");
  expect(html).toContain("文字导入");
  expect(html).not.toContain("Chrome");
  expect(html).not.toContain("Edge");
  expect(html).not.toContain("安装课表扩展");
  expect(html).not.toContain("chrome://extensions");
  q.clear();
});

it("shows extract button when campus browser session is waiting for login or timetable", () => {
  const q = makeClient([
    {
      id: "session-1",
      kind: "browser_import",
      revision: 2,
      data: {
        status: "waiting_login",
        entry_url: "http://xsjw2018.jw.scut.edu.cn/",
      },
    },
  ]);
  const html = renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: q },
      createElement(TimetableImportPanel, { open: true, onClose: () => {} }),
    ),
  );
  expect(html).toContain("提取当前页课表");
  expect(html).toContain("取消导入");
  q.clear();
});

it("renders .ics file input accepting .ics and text/calendar", () => {
  const q = makeClient();
  const html = renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: q },
      createElement(TimetableIcsImport),
    ),
  );
  expect(html).toContain(".ics 日历课表导入");
  expect(html).toContain('accept=".ics,text/calendar"');
  expect(html).toContain("单双周");
  q.clear();
});
