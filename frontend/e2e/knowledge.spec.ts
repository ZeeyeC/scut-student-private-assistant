import {test,expect,type Page} from '@playwright/test';
async function enter(page:Page){
 await page.goto('/');await page.getByRole('button',{name:'创建账号',exact:true}).click();
 await page.getByLabel('邮箱').fill(`knowledge-${crypto.randomUUID()}@example.com`);await page.getByLabel('密码').fill('Student!Password2026');
 await page.getByRole('button',{name:'注册并登录'}).click();await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'助手',exact:true}).click();
}
test('documents stay local before send, source tools answer with citations, retained across chats',async({page})=>{
 await enter(page);let uploads=0;page.on('request',r=>{if(r.method()==='POST'&&r.url().includes('/api/knowledge/documents'))uploads++});
 await page.getByRole('button',{name:'附件',exact:true}).click();await expect(page.getByRole('menuitem',{name:'课程资料',exact:true})).toBeVisible();
 await page.getByLabel('选择课程资料',{exact:true}).setInputFiles({name:'课程讲义.md',mimeType:'text/markdown',buffer:Buffer.from('本章作业：完成微积分习题1至3题。')});await page.keyboard.press('Escape');
 await expect(page.getByText('课程讲义.md',{exact:true})).toBeVisible();expect(uploads).toBe(0);
 await page.getByLabel('给助手的消息').fill('资料里的作业是什么');await page.getByRole('button',{name:'发送',exact:true}).click();
 await expect(page.locator('.message.assistant').last()).toContainText('微积分');await expect(page.locator('.message.assistant').last()).toContainText('段落1');
 expect(uploads).toBe(1);expect((await page.request.get('/api/tasks')).ok()).toBe(true);expect(await page.request.get('/api/tasks').then(r=>r.json())).toEqual([]);
 await page.getByRole('button',{name:'新会话',exact:true}).click();await page.getByRole('button',{name:'选择资料',exact:true}).click();
 const panel=page.getByRole('dialog',{name:'课程资料',exact:true});await expect(panel.getByText('课程讲义.md',{exact:true})).toBeVisible();
 await panel.getByRole('button',{name:'选用',exact:true}).click();await page.keyboard.press('Escape');await expect(page.getByLabel('已选课程资料')).toContainText('课程讲义.md');
 await page.getByRole('button',{name:'发送',exact:true}).click();await expect(page.locator('.message.assistant').last()).toContainText('微积分');expect(uploads).toBe(1);
});
test('settings show truthful optional semantic/search status, no automatic model download',async({page})=>{
 const retiredRequests: string[] = [];
 page.on('request', request => {
   if (new URL(request.url()).pathname.startsWith('/api/zotero/')) retiredRequests.push(request.url());
 });
 await enter(page);let prepares=0;page.on('request',r=>{if(r.url().endsWith('/semantic/prepare'))prepares++});
 await page.getByRole('button',{name:'设置',exact:true}).click();await page.getByRole('button',{name:'模型连接',exact:true}).click();
 await expect(page.getByText('未就绪（当前回退为关键词检索）',{exact:false})).toBeVisible();expect(prepares).toBe(0);
 await expect(page.getByText(/zotero/i)).toHaveCount(0);
 expect(retiredRequests).toEqual([]);
 await expect(page.getByLabel('启用联网搜索')).toBeChecked();
 await expect(page.getByText('检索服务端点（URL）', {exact:true})).toHaveCount(0);
 await expect(page.getByLabel('Exa Key', {exact:true})).not.toBeVisible();
 await page.getByText('Search API Key（可选）', {exact:true}).click();
 await page.getByLabel('Exa Key', {exact:true}).fill('fixture-search-key');
 await page.getByRole('button',{name:'保存搜索密钥'}).click();
 await expect(page.getByText('搜索密钥已更新')).toBeVisible();
 await expect(page.getByLabel('Exa Key', {exact:true})).toHaveValue('');
 await expect(page.getByRole('button', {name:'移除 Exa Key'})).toBeVisible();

 let tests=0;
 await page.route('**/api/integrations/search/test', route => {
   tests++;
   expect(route.request().postDataJSON()).toEqual({});
   return route.fulfill({json:[{provider:'exa_public',ok:true,latency_ms:15,reason:'ok'}]});
 });
 expect(tests).toBe(0);
 await page.getByRole('button',{name:'测试搜索连通性'}).click();
 await expect(page.getByText('免 Key Exa：正常（15 ms）')).toBeVisible();
 expect(tests).toBe(1);

 await page.getByRole('button', {name:'移除 Exa Key'}).click();
 await page.getByRole('button',{name:'保存搜索密钥'}).click();
 await expect(page.getByRole('button', {name:'移除 Exa Key'})).toHaveCount(0);
 const searchToggle = page.getByLabel('启用联网搜索');
 await searchToggle.click();
 await expect(searchToggle).not.toBeChecked();
 await expect.poll(()=>page.request.get('/api/integrations').then(r=>r.json()).then(r=>r.search.enabled)).toBe(false);
 await page.reload();
 await page.getByRole('button',{name:'设置',exact:true}).click();
 await page.getByRole('button',{name:'模型连接',exact:true}).click();
 await expect(page.getByLabel('启用联网搜索')).not.toBeChecked();
});

test('lost response for a reused source recovers the exact new operation',async({page})=>{
 await enter(page);
 await page.getByLabel('选择课程资料',{exact:true}).setInputFiles({name:'复习.md',mimeType:'text/markdown',buffer:Buffer.from('作业：完成微积分练习。')});
 await page.getByRole('button',{name:'发送',exact:true}).click();await expect(page.locator('.message.assistant')).toHaveCount(1);
 await expect.poll(()=>page.request.get('/api/agent/threads').then(r=>r.json()).then(async ts=>{const rs=await page.request.get(`/api/agent/threads/${ts.at(-1).id}/runs`).then(r=>r.json());return rs.every((r:any)=>r.data.status==='done');})).toBe(true);
 await page.getByRole('button',{name:'选择资料',exact:true}).click();await page.getByRole('dialog',{name:'课程资料',exact:true}).getByRole('button',{name:'选用',exact:true}).click();await page.keyboard.press('Escape');
 let lost=false;
 await page.route('**/api/agent/runs',async route=>{if(!lost){lost=true;await route.fetch();await route.abort('failed');}else await route.continue();});
 await page.getByRole('button',{name:'发送',exact:true}).click();await expect(page.locator('.message.assistant')).toHaveCount(2);await expect(page.locator('.message.assistant').last()).toContainText('微积分');
 const ts=await page.request.get('/api/agent/threads').then(r=>r.json());const rs=await page.request.get(`/api/agent/threads/${ts.at(-1).id}/runs`).then(r=>r.json());expect(rs).toHaveLength(2);
});
