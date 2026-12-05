import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { LocalWorkspaceSettings, type LocalWorkspaceSettingsData } from "./LocalWorkspaceSettings";

function renderSettings(data: LocalWorkspaceSettingsData) {
  const q = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  q.setQueryData(["local-workspace-settings"], data);
  const html = renderToStaticMarkup(
    createElement(
      QueryClientProvider,
      { client: q },
      createElement(LocalWorkspaceSettings),
    ),
  );
  q.clear();
  return html;
}

describe("LocalWorkspaceSettings", () => {
  it("renders empty state and security boundary guidance", () => {
    const html = renderSettings({ revision: 0, directories: [] });
    expect(html).toContain("授权作业目录");
    expect(html).toContain("绝不开放整个用户主目录");
    expect(html).toContain("尚未授权任何本地作业目录");
  });

  it("renders authorized directories with remove actions", () => {
    const html = renderSettings({
      revision: 2,
      directories: [
        "/Users/student/Documents/CS-Homework",
        "/Users/student/Documents/Math-Labs",
      ],
    });
    expect(html).toContain("/Users/student/Documents/CS-Homework");
    expect(html).toContain("/Users/student/Documents/Math-Labs");
    expect(html).toContain("移除");
  });
});
