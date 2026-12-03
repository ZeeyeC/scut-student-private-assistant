import { test, expect } from "@playwright/test";

test("local entry skips login and import wizard explains first installation on narrow screen", async ({
  page,
}) => {
  test.skip(
    process.env.CAMPUS_E2E_MODE !== "local",
    "Dedicated local-mode test server",
  );
  await page.setViewportSize({ width: 390, height: 850 });
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "今日", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "登录", exact: true }),
  ).toHaveCount(0);
  const owner = (await (await page.request.get("/api/me")).json()).id;
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "今日", exact: true }),
  ).toBeVisible();
  expect((await (await page.request.get("/api/me")).json()).id).toBe(owner);
  await page.getByRole("button", { name: "日程", exact: true }).click();
  await page.getByRole("button", { name: "导入课表", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "导入课表" });
  await expect(dialog).toBeVisible();
  await dialog.getByText("首次使用：安装课表扩展", { exact: true }).click();
  await expect(dialog.getByLabel("课表导入浏览器").locator("option")).toHaveText(["Chrome", "Edge"]);
  await expect(dialog.getByRole("button", { name: "打开扩展管理页" })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "复制扩展路径" })).toBeVisible();
  await expect(dialog.getByText(/安装后刷新该页/)).toBeVisible();
  await expect(dialog.getByText(/开启.*开发者模式/)).toBeVisible();
  expect(
    (await (await page.request.get("/api/browser-imports")).json()).length,
  ).toBe(0);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({ path: test.info().outputPath("import-guide-mobile.png"), fullPage: true });
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await page.getByRole("button", { name: "模型连接", exact: true }).click();
  await expect(page.getByRole("heading", { name: "模型连接", exact: true })).toBeVisible();
  await expect(page.getByLabel("API 密钥")).toHaveValue("");
  await page.getByLabel("API 地址").fill("http://provider.example/v1");
  await page.getByLabel("API 密钥").fill("synthetic-private-secret");
  await page.getByRole("button", {name: "保存模型配置"}).click();
  await expect(page.getByRole("alert")).toContainText("HTTPS");
  await expect(page.getByRole("alert")).not.toContainText("synthetic-private-secret");
  await page.getByLabel("API 地址").fill("https://openrouter.ai/api/v1");
  await page.getByRole("button", {name: "保存模型配置"}).click();
  await expect(page.getByRole("status")).toContainText("模型配置已保存");
  await expect(page.getByLabel("API 密钥")).toHaveValue("");
});

test("external MCP is collapsed and off until explicitly enabled", async ({page}) => {
  test.skip(process.env.CAMPUS_E2E_MODE !== "local", "Dedicated local-mode test server");
  await page.goto("/");
  await page.getByRole("button", {name:"设置", exact:true}).click();
  await page.getByRole("button", {name:"模型连接", exact:true}).click();
  await expect(page.getByRole("heading", {name:"模型连接", exact:true})).toBeVisible();
  const advance = page.getByText("高级外部扩展（可选）", {exact:true});
  await expect(advance).toBeVisible();
  const enabled = page.getByRole("checkbox", {name:"启用外部 MCP 工具"});
  await expect(enabled).toBeHidden();
  await advance.click();
  await expect(enabled).not.toBeChecked();
  const servers = page.getByLabel("服务器配置（JSON）");
  await expect(servers).toHaveValue("[]");

  const save = page.getByRole("button", {name:"保存外部扩展配置"});
  await servers.fill("not json");
  await save.click();
  await expect(page.getByRole("alert")).toContainText("有效的 JSON");
  await servers.fill(JSON.stringify([{ name:"fixture", transport:"streamable_http", url:"http://127.0.0.1:8866/mcp" }]));
  await enabled.check();
  const saved = page.waitForResponse(response=>response.request().method()==="PUT" && response.url().endsWith("/api/local/external-mcp"));
  await save.click();
  expect((await saved).ok()).toBeTruthy();
  await expect(servers).toHaveValue(/127\.0\.0\.1:8866/);
  await page.reload();
  await page.getByRole("button", {name:"设置", exact:true}).click();
  await page.getByRole("button", {name:"模型连接", exact:true}).click();
  await page.getByText("高级外部扩展（可选）", {exact:true}).click();
  await expect(page.getByRole("checkbox", {name:"启用外部 MCP 工具"})).toBeChecked();
});
